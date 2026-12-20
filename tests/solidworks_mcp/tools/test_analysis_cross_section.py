"""The ``cross_section`` tool: one plane, the section in words, and warnings."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.analysis import CrossSectionInput, register_analysis_tools


@pytest.fixture
async def tools(mock_config: Any) -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    mcp = FastMCP("cross-section")
    await register_analysis_tools(mcp, adapter, mock_config)
    return adapter, {tool.name: tool.fn for tool in await mcp.list_tools()}


def _stub(adapter: MockSolidWorksAdapter, data: dict[str, Any]) -> AsyncMock:
    mock = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)
    )
    adapter.cross_section = mock  # type: ignore[method-assign]
    return mock


async def test_the_mock_block_cut_square(tools) -> None:
    _adapter, tool = tools

    reply = await tool["cross_section"](
        {
            "point_mm": [0, 4, 0],
            "normal": "y",
            "axis": "y",
            "axis_point_mm": [20, 0, 20],
        }
    )

    assert reply["status"] == "success", reply
    assert reply["message"] == (
        "Section at the plane through [0.0, 4.0, 0.0] mm: 1 region(s), 1 loop(s) of "
        "which 0 hole(s); net area 1600.0 mm²; 20 to 28.2843 mm from the axis"
    )
    assert "warning" not in reply


async def test_names_reach_the_adapter_as_vectors(tools) -> None:
    adapter, tool = tools
    mock = _stub(adapter, {})

    await tool["cross_section"](
        {
            "plane": " Section A ",
            "axis": "-z",
            "axis_point_mm": [1, 2, 3],
            "include": [" Tube-1 "],
        }
    )
    await tool["cross_section"]({"point_mm": [1, 2, 3], "normal": [0, 0, 2]})

    assert mock.await_args_list[0].args == (
        "Section A",
        None,
        None,
        [0.0, 0.0, -1.0],
        [1, 2, 3],
        ["Tube-1"],
    )
    assert mock.await_args_list[1].args == (
        None,
        [1, 2, 3],
        [0.0, 0.0, 1.0],
        None,
        None,
        None,
    )


async def test_an_empty_section_says_so(tools) -> None:
    adapter, tool = tools
    _stub(
        adapter,
        {"plane": {"name": "Top Plane"}, "region_count": 0, "bodies_checked": 3},
    )

    reply = await tool["cross_section"]({"plane": "Top"})

    assert reply["message"] == (
        "Top Plane cuts none of the 3 solid body(ies) checked: the section is empty"
    )


async def test_a_mismatch_curves_and_a_long_list_are_warned_of(tools) -> None:
    adapter, tool = tools
    _stub(
        adapter,
        {
            "plane": {"name": "Section A"},
            "region_count": 2,
            "loop_count": 150,
            "hole_count": 148,
            "loops": [{}] * 100,
            "net_area_mm2": 10.0,
            "loops_net_mm2": 12.0,
            "check_mm2": 2.0,
            "check_ok": False,
            "exact": False,
        },
    )

    reply = await tool["cross_section"]({"plane": "Section A"})

    assert reply["message"] == (
        "Section at Section A: 2 region(s), 150 loop(s) of which 148 hole(s); net "
        "area 10.0 mm²"
    )
    warning = reply["warning"]
    assert "neither lines nor arcs" in warning
    assert "loops_net_mm2 (12.0 mm²) is their net area" in warning
    assert "(net_area_mm2, 10.0 mm²) can be the less exact" in warning
    assert "The two are 2.0 mm² apart, more than 0.1%" in warning
    assert "read wrong" not in warning
    assert "Listed the loops of the largest regions, 100 of 150" in warning


async def test_exact_loops_that_disagree_point_at_an_edge(tools) -> None:
    adapter, tool = tools
    _stub(
        adapter,
        {
            "plane": {"name": "Section A"},
            "region_count": 1,
            "loop_count": 1,
            "loops": [{}],
            "net_area_mm2": 10.0,
            "loops_net_mm2": 12.0,
            "check_mm2": 2.0,
            "check_ok": False,
            "exact": True,
        },
    )

    reply = await tool["cross_section"]({"plane": "Section A"})

    assert reply["warning"] == (
        "The loops give 12.0 mm² where SolidWorks' face areas give 10.0 mm² (2.0 "
        "mm² apart): an edge may have been read wrong. net_area_mm2 and each "
        "region's area_mm2 are SolidWorks' own."
    )


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({}, "give plane"),
        ({"plane": "Top", "normal": "y"}, "not both"),
        ({"point_mm": [0, 0, 0], "normal": "q"}, "not 'q'"),
        ({"plane": "Top", "axis": [0, 0, 0]}, "zero vector"),
        ({"plane": "Top", "axis_point_mm": [0, 0, 0]}, "axis_point_mm needs axis"),
        ({"plane": "Top", "include": ["A", "A"]}, "blank or repeated"),
        ({"plane": "Top", "include": [" "]}, "blank or repeated"),
    ],
)
def test_bad_inputs_are_refused(payload: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        CrossSectionInput(**payload)


async def test_a_failure_is_an_error_reply(tools) -> None:
    _adapter, tool = tools

    reply = await tool["cross_section"]({"plane": "Nowhere"})

    assert reply["status"] == "error"
    assert "Plane not found: Nowhere" in reply["message"]


async def test_an_adapter_without_it(mock_config: Any) -> None:
    class _Bare:
        pass

    mcp = FastMCP("bare")
    await register_analysis_tools(mcp, _Bare(), mock_config)  # type: ignore[arg-type]
    fn = next(t.fn for t in await mcp.list_tools() if t.name == "cross_section")

    reply = await fn({"plane": "Top"})

    assert reply["error_type"] == "not_supported"
