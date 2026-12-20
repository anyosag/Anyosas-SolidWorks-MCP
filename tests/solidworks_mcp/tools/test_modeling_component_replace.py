"""The ``replace_component`` tool: a placeholder swapped for the pump sub-assembly."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP
from pydantic import ValidationError

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.modeling import ReplaceComponentInput, register_modeling_tools


async def _tools(adapter: Any, mock_config: Any) -> dict[str, Any]:
    mcp = FastMCP("replace")
    await register_modeling_tools(mcp, adapter, mock_config)
    return {tool.name: tool.fn for tool in await mcp.list_tools()}


@pytest.fixture
async def assembly() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    await adapter.insert_component("C:/pump/base.sldprt")
    await adapter.insert_component("C:/pump/Part1.sldprt")
    return adapter


@pytest.fixture
def pump(tmp_path: Path) -> str:
    path = tmp_path / "pump.SLDASM"
    path.write_bytes(b"")
    return str(path)


async def test_the_placeholder_is_replaced(
    assembly: MockSolidWorksAdapter, pump: str, mock_config: Any
) -> None:
    tools = await _tools(assembly, mock_config)

    reply = await tools["replace_component"](
        {"component": "component-2", "file_path": pump}
    )

    assert reply["status"] == "success", reply
    assert reply["message"] == "Replaced component-2 with pump-1"
    assert reply["data"]["new_components"] == ["pump-1"]
    assert "warning" not in reply


async def test_failed_mates_are_named_in_a_warning(
    assembly: MockSolidWorksAdapter, pump: str, mock_config: Any
) -> None:
    assembly.injected_mate_errors = [
        {"mate": "Concentric1", "type": "MateConcentric", "code": 43},
        {"mate": "Distance1", "type": "MateDistanceDim", "code": 46, "before": True},
    ]
    tools = await _tools(assembly, mock_config)

    reply = await tools["replace_component"](
        {"component": "component-2", "file_path": pump}
    )

    assert reply["status"] == "success"
    assert reply["warning"].startswith(
        "1 mate(s) failed after the replace: Concentric1 (A mate references"
    )
    assert "add_mate" in reply["warning"]
    assert reply["warning"].endswith("Already in error before: Distance1.")


async def test_removed_mates_are_named(mock_config: Any) -> None:
    data = {
        "replaced": ["Part1-1"],
        "component": {"name": "pump-1"},
        "mate_errors": [],
        "mates_removed": ["Parallel1"],
    }
    adapter = MockSolidWorksAdapter({})
    adapter.replace_component = AsyncMock(  # type: ignore[method-assign]
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)
    )
    tools = await _tools(adapter, mock_config)

    reply = await tools["replace_component"](
        {"component": "Part1-1", "file_path": "C:/pump.SLDASM"}
    )

    assert reply["warning"] == "SolidWorks removed mate(s): Parallel1."
    adapter.replace_component.assert_awaited_once_with(
        "Part1-1", "C:/pump.SLDASM", None, False, True
    )


@pytest.mark.parametrize(
    ("component", "error_type"),
    [("lid-1", "not_found"), ("pump-1", "invalid_input")],
    ids=["missing", "same file"],
)
async def test_errors_are_classified(
    assembly: MockSolidWorksAdapter,
    pump: str,
    mock_config: Any,
    component: str,
    error_type: str,
) -> None:
    tools = await _tools(assembly, mock_config)
    await tools["replace_component"]({"component": "component-1", "file_path": pump})

    reply = await tools["replace_component"](
        {"component": component, "file_path": pump}
    )

    assert reply["status"] == "error"
    assert reply["error_type"] == error_type


async def test_a_part_is_the_wrong_document(pump: str, mock_config: Any) -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    tools = await _tools(adapter, mock_config)

    reply = await tools["replace_component"]({"component": "a-1", "file_path": pump})

    assert reply["error_type"] == "wrong_document_type"


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"component": "frame-1/bolt-1", "file_path": "C:/b.sldprt"}, "top-level"),
        ({"component": "bolt-1", "file_path": "C:/b.STEP"}, ".sldprt or .sldasm"),
        ({"component": " ", "file_path": "C:/b.sldprt"}, "give component"),
    ],
)
def test_inputs_refused_before_the_adapter(fields: dict[str, Any], words: str) -> None:
    with pytest.raises(ValidationError, match=words):
        ReplaceComponentInput(**fields)


def test_inputs_are_trimmed() -> None:
    model = ReplaceComponentInput(
        component=" Part1-1 ", file_path=" C:/pump.SLDASM ", configuration=" "
    )

    assert model.component == "Part1-1"
    assert model.file_path == "C:/pump.SLDASM"
    assert model.configuration is None
    assert model.all_instances is False and model.reattach_mates is True
