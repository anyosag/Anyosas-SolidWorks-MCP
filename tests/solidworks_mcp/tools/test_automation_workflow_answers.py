"""``execute_workflow``: a read step's summary keeps the answer it was run for.

A summary keeps a reply's small facts: its scalars, measurements and checks.
A read step's answer is often a list, or an object inside one of the reply's
objects, and the summary dropped it: a ``list_features`` step kept only its
count, a ``verify_model`` step its verdict without its checks, so the agent
called the tool again. The MMPLA Base session (2026-12-15) called
``verify_model`` after each workflow whose ``get_mass_properties`` step had
lost its volume.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.analysis import register_analysis_tools
from solidworks_mcp.tools.automation import (
    _ANSWERS,
    _summary,
    register_automation_tools,
)
from solidworks_mcp.tools.engineering_data import register_engineering_data_tools
from solidworks_mcp.tools.file_management import register_file_management_tools
from solidworks_mcp.tools.modeling import register_modeling_tools
from solidworks_mcp.tools.sketching import register_sketching_tools
from solidworks_mcp.tools.tool_hints import TOOL_HINTS

_BOX = [
    {"create_sketch": {"plane": "Top"}},
    {"add_rectangle": {"x1": 0, "y1": 0, "x2": 10, "y2": 10}},
    {"exit_sketch": {}},
    {"create_extrusion": {"depth": 5}},
]
_BOX_MM = {"min": [0.0, 0.0, 0.0], "max": [10.0, 10.0, 5.0], "size": [10.0, 10.0, 5.0]}
#: A part's geometry summary as the live adapter gives it: a box object.
_GEOMETRY = {
    "document_type": "part",
    "volume_mm3": 500.0,
    "solid_body_count": 1,
    "bounding_box_method": "extreme_points",
    "bounding_box_mm": _BOX_MM,
}


@pytest.fixture
async def part(mock_config: Any) -> tuple[MockSolidWorksAdapter, Any]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    mcp = FastMCP("answers")
    for register in (
        register_sketching_tools,
        register_modeling_tools,
        register_analysis_tools,
        register_engineering_data_tools,
        register_file_management_tools,
        register_automation_tools,
    ):
        await register(mcp, adapter, mock_config)
    run = next(t.fn for t in await mcp.list_tools() if t.name == "execute_workflow")
    return adapter, run


def test_every_listed_answer_is_a_read_tools() -> None:
    assert _ANSWERS
    assert all(TOOL_HINTS[tool].read_only for tool in _ANSWERS)


async def test_a_verify_step_keeps_its_checks_and_box(part: Any) -> None:
    adapter, run = part
    adapter.get_model_geometry_summary = AsyncMock(  # type: ignore[method-assign]
        return_value=AdapterResult(
            status=AdapterResultStatus.SUCCESS, data=dict(_GEOMETRY)
        )
    )
    check = {"volume_mm3": 500, "bounding_box_mm": [10, 10, 6]}

    result = await run({"steps": [*_BOX, {"verify_model": check}]})

    assert result["status"] == "success", result
    verified = result["steps"][-1]
    assert verified["verdict"] == "fail"
    assert [c["name"] for c in verified["checks"]] == ["volume_mm3", "bounding_box_mm"]
    assert verified["checks"][1]["actual"] == [10.0, 10.0, 5.0]
    assert verified["checks"][1]["passed"] is False
    assert verified["measured"] == {
        "document_type": "part",
        "volume_mm3": 500.0,
        "solid_body_count": 1,
        "bounding_box_method": "extreme_points",
        "bounding_box_mm": _BOX_MM,
    }


async def test_list_steps_keep_their_lists(part: Any) -> None:
    _adapter, run = part
    steps = [
        *_BOX,
        {"list_features": {}},
        {"list_configurations": {}},
        {"list_model_dimensions": {}},
        {"get_feature_definition": {"name": "Boss-Extrude1"}},
    ]

    result = await run({"steps": steps})

    assert result["status"] == "success", result
    features, configurations, dimensions, definition = result["steps"][4:]
    assert "Boss-Extrude1" in [f["name"] for f in features["features"]]
    assert configurations["configurations"] == ["Default"]
    assert "D1@Boss-Extrude1" in [d["full_name"] for d in dimensions["data"]]
    assert definition["data"]["parameters"]["direction1"]["depth_mm"] == 5.0
    assert definition["data"]["dimensions"][0]["name"] == "D1@Boss-Extrude1"
    # The small facts stay beside the answer.
    assert definition["data"]["type"] == "Extrusion"


async def test_full_detail_is_unchanged_by_the_answers(part: Any) -> None:
    _adapter, run = part

    result = await run({"steps": [*_BOX, {"list_features": {}}], "detail": "full"})

    listed = result["steps"][-1]
    assert set(listed) == {"index", "tool", "status", "message", "result"}
    assert listed["result"]["features"]


def test_an_answer_is_copied_into_the_summary_not_into_the_reply() -> None:
    reply = {
        "status": "success",
        "message": "The part has 2 solid bodies",
        "data": {"count": 2, "bodies": [{"name": "A"}, {"name": "B"}]},
    }

    summary = _summary({"index": 0}, reply, answer=("data.bodies",))

    assert summary["data"] == {"count": 2, "bodies": [{"name": "A"}, {"name": "B"}]}
    summary["data"]["extra"] = True
    assert "extra" not in reply["data"]


def test_an_answer_under_an_object_with_no_small_facts_is_kept() -> None:
    reply = {
        "status": "success",
        "message": "Read 1 custom propert(ies)",
        "data": {"properties": {"PartNo": {"value": "P-1", "resolved": "P-1"}}},
    }

    summary = _summary({"index": 0}, reply, answer=("data.properties",))

    assert summary["data"] == {
        "properties": {"PartNo": {"value": "P-1", "resolved": "P-1"}}
    }


def test_an_answer_the_reply_lacks_is_left_out() -> None:
    reply = {
        "status": "success",
        "message": "Measured",
        "data": [{"full_name": "D1@Sketch1"}],
        "rows": {"first": [1, 2]},
    }

    summary = _summary(
        {"index": 0},
        reply,
        answer=(
            "features",
            "data.bodies",
            "data.first.value",
            "rows.first.value",
            "rows.second",
        ),
    )

    assert summary == {"index": 0, "status": "success", "message": "Measured"}
