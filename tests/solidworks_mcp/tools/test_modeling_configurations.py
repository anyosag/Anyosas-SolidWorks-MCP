"""``set_dimension``, ``get_dimension``, ``suppress_feature`` and ``add_mate`` with configurations.

A pump at rest and pressed in one assembly: the trigger's distance mate is
10 mm at rest and 4 mm pressed, and a spring cover is suppressed when pressed.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP
from pydantic import ValidationError

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.modeling import (
    GetDimensionInput,
    SetDimensionInput,
    SuppressFeatureInput,
    register_modeling_tools,
)


@pytest.fixture
async def pump() -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    await adapter.insert_component("C:/body.sldprt")
    await adapter.insert_component("C:/trigger.sldprt")
    mcp = FastMCP("configurations")
    await register_modeling_tools(mcp, adapter, {})
    return adapter, {tool.name: tool.fn for tool in await mcp.list_tools()}


async def test_the_pump_is_built_at_rest_and_pressed(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, tools = pump
    mate = await tools["add_mate"](
        {
            "component_a": "component-1",
            "component_b": "component-2",
            "mate_type": "distance",
            "distance": 10.0,
        }
    )
    assert mate["mate"]["name"] == "Distance1"
    dimension = mate["mate"]["dimension"]
    await adapter.manage_configurations("add", "Pressed")

    pressed = await tools["set_dimension"](
        {"name": dimension, "value": 4.0, "configurations": "this"}
    )
    read = await tools["get_dimension"]({"name": dimension, "configurations": "all"})
    hidden = await tools["suppress_feature"](
        {"name": "component-2", "configurations": ["Pressed"]}
    )
    mate_off = await tools["suppress_feature"](
        {"name": "Distance1", "configurations": ["Default"]}
    )

    assert pressed["message"] == "Set dimension D1@Distance1 = 4 mm in Pressed"
    assert pressed["dimension_update"]["by_configuration"] == {"Pressed": 4.0}
    assert read["message"] == (
        "Dimension D1@Distance1 = 4 mm; Default 10 mm, Pressed 4 mm"
    )
    assert read["dimension"]["by_configuration"] == {"Default": 10.0, "Pressed": 4.0}
    assert hidden["message"] == "Suppressed component-2 in Pressed"
    assert hidden["data"]["kind"] == "component"
    assert mate_off["message"] == "Suppressed Distance1 in Default"


async def test_without_configurations_the_replies_are_as_before(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, tools = pump
    await adapter.set_dimension("D1@Sketch1", 10.0)

    updated = await tools["set_dimension"]({"name": "D1@Sketch1", "value": 12.0})
    read = await tools["get_dimension"]({"name": "D1@Sketch1"})

    assert "by_configuration" not in updated["dimension_update"]
    assert updated["message"] == "Set dimension D1@Sketch1 = 12 mm"
    assert "by_configuration" not in read["dimension"]


async def test_states_that_cant_be_read_are_said(
    pump: tuple[MockSolidWorksAdapter, dict[str, Any]],
) -> None:
    adapter, tools = pump

    async def unread(*_args: Any, **_kwargs: Any) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "feature": "Cut1",
                "kind": "component",
                "by_configuration": {"Rest": True, "Pressed": None},
                "warning": "SolidWorks stayed in configuration 'Pressed'",
            },
        )

    adapter.suppress_feature = unread  # type: ignore[method-assign]
    reply = await tools["suppress_feature"]({"name": "Cut1", "configurations": "all"})

    assert reply["message"] == (
        "Suppressed Cut1 in Rest, Pressed (state could not be read back in Pressed)"
    )
    assert reply["warning"] == "SolidWorks stayed in configuration 'Pressed'"


def test_unread_values_show_as_a_question_mark() -> None:
    from solidworks_mcp.tools.modeling import _per_configuration

    assert _per_configuration({"Rest": None, "Up": 30}, "deg") == "Rest ?, Up 30 deg"


@pytest.mark.parametrize("model", [SetDimensionInput, GetDimensionInput])
def test_dimension_configurations_are_read_as_a_scope(model: Any) -> None:
    extra = {"value": 1.0} if model is SetDimensionInput else {}
    given = model(name="D1@Sketch1", configurations=["ALL"], **extra)
    assert given.configurations == "all"
    with pytest.raises(ValidationError, match="is empty"):
        model(name="D1@Sketch1", configurations=[], **extra)


def test_suppress_configurations_are_read_as_a_scope() -> None:
    assert SuppressFeatureInput(name="Cut1").configurations is None
    assert SuppressFeatureInput(
        name="Cut1", configurations="Pressed"
    ).configurations == ["Pressed"]
    with pytest.raises(ValidationError, match="goes alone"):
        SuppressFeatureInput(name="Cut1", configurations=["this", "Rest"])
