"""The ``get_appearance`` and ``set_appearance`` tools: a clear housing, a blue valve, a steel spring."""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP
from pydantic import ValidationError

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.modeling import (
    GetAppearanceInput,
    SetAppearanceInput,
    register_modeling_tools,
)


async def _tools(adapter: Any, mock_config: Any) -> dict[str, Any]:
    mcp = FastMCP("appearance")
    await register_modeling_tools(mcp, adapter, mock_config)
    return {tool.name: tool.fn for tool in await mcp.list_tools()}


@pytest.fixture
async def pump(mock_config: Any) -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    for part in ("housing", "valve", "spring"):
        await adapter.insert_component(f"C:/pump/{part}.sldprt")
    return adapter, await _tools(adapter, mock_config)


async def test_the_pump_is_coloured_for_a_render(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    _adapter, tools = pump

    housing = await tools["set_appearance"](
        {"component": "component-1", "preset": "clear"}
    )
    valve = await tools["set_appearance"](
        {"component": "component-2", "color": "#1E5AC8"}
    )
    spring = await tools["set_appearance"](
        {"component": "component-3", "preset": "steel", "transparency": 0.1}
    )
    listed = await tools["get_appearance"]({})

    assert housing["status"] == "success", housing
    assert housing["message"] == "component-1 is now #E1EEF5, transparency 0.75"
    assert valve["data"]["rgb"] == [30, 90, 200]
    assert spring["data"]["transparency"] == 0.1
    assert spring["data"]["lighting"]["shininess"] == 0.8
    assert listed["message"] == "Read 3 component colour(s)"
    assert [row["hex"] for row in listed["data"]["components"]] == [
        "#E1EEF5",
        "#1E5AC8",
        "#A0A5AA",
    ]


async def test_one_component_and_a_part_are_read(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]], mock_config: Any
) -> None:
    adapter, tools = pump
    await tools["set_appearance"]({"component": "component-2", "color": [30, 90, 200]})

    valve = await tools["get_appearance"]({"component": "component-2"})
    await adapter.create_part()
    part = await tools["get_appearance"](None)

    assert valve["message"] == "component-2: #1E5AC8, transparency 0.0"
    assert part["message"] == "the part: #CCCCCC, transparency 0.0"


async def test_a_component_the_assembly_lacks_is_an_error(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    _adapter, tools = pump

    reply = await tools["set_appearance"]({"component": "lid-1", "color": "#000"})

    assert reply["status"] == "error"
    assert reply["error_type"] == "not_found"


async def test_no_component_in_an_assembly_is_invalid(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    _adapter, tools = pump

    reply = await tools["set_appearance"]({"color": "#000"})

    assert reply["status"] == "error"
    assert reply["error_type"] == "invalid_input"
    assert "list_components" in reply["message"]


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({}, "give color, transparency or preset"),
        ({"color": "navy"}, "isn't a hex colour"),
        ({"color": [256, 0, 0]}, "whole numbers 0 to 255"),
        ({"transparency": 1.5}, "less than or equal to 1"),
        ({"preset": "gold"}, "preset"),
        ({"color": "#000", "component": "a-1", "body": "B"}, "not both"),
    ],
)
def test_inputs_refused_before_the_adapter(fields: dict[str, Any], words: str) -> None:
    with pytest.raises(ValidationError, match=words):
        SetAppearanceInput(**fields)


def test_scope_names_are_trimmed() -> None:
    model = SetAppearanceInput(color="#123456", component=" valve-1 ", body="  ")

    assert model.component == "valve-1"
    assert model.body is None
    assert model.rgb() == [18, 52, 86]
    assert SetAppearanceInput(transparency=0.3).rgb() is None
    assert GetAppearanceInput().component is None
