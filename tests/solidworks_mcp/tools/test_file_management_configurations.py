"""``manage_configurations`` and ``list_configurations``' active configuration."""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP
from pydantic import ValidationError

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.file_management import (
    ManageConfigurationsInput,
    register_file_management_tools,
)


async def _tools(adapter: Any) -> dict[str, Any]:
    mcp = FastMCP("configurations")
    await register_file_management_tools(mcp, adapter, {})
    return {tool.name: tool.fn for tool in await mcp.list_tools()}


@pytest.fixture
async def part() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    return adapter


async def test_a_pump_gets_rest_and_pressed(part: MockSolidWorksAdapter) -> None:
    tools = await _tools(part)

    renamed = await tools["manage_configurations"](
        {"action": "rename", "name": "Default", "new_name": "Rest"}
    )
    added = await tools["manage_configurations"]({"action": "add", "name": "Pressed"})
    back = await tools["manage_configurations"]({"action": "activate", "name": "rest"})
    listed = await tools["list_configurations"]()

    assert renamed["message"] == "Renamed configuration Default to Rest; Rest is active"
    assert added["message"] == "Added configuration Pressed; Pressed is active"
    assert added["data"]["previously_active"] == "Rest"
    assert back["message"] == "Activated configuration rest; Rest is active"
    assert listed["configurations"] == ["Rest", "Pressed"]
    assert listed["count"] == 2
    assert listed["active"] == "Rest"

    deleted = await tools["manage_configurations"](
        {"action": "delete", "name": "Pressed"}
    )
    assert deleted["data"]["configurations"] == ["Rest"]


async def test_a_refusal_is_an_error(part: MockSolidWorksAdapter) -> None:
    tools = await _tools(part)

    reply = await tools["manage_configurations"](
        {"action": "delete", "name": "Default"}
    )

    assert reply["status"] == "error"
    assert "is the active configuration" in reply["message"]


async def test_an_adapter_without_an_active_name_says_null() -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()

    async def names_only() -> AdapterResult[list[str]]:
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data=["Default"])

    adapter.list_configurations = names_only  # type: ignore[method-assign]
    listed = await (await _tools(adapter))["list_configurations"]()

    assert listed["active"] is None


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"action": "add", "name": "  "}, "name is required"),
        ({"action": "rename", "name": "Rest"}, "rename needs new_name"),
        ({"action": "add", "name": "Rest", "new_name": "Up"}, "for rename only"),
        ({"action": "copy", "name": "Rest"}, "action"),
    ],
)
def test_the_input_is_checked(given: dict[str, Any], says: str) -> None:
    with pytest.raises(ValidationError, match=says):
        ManageConfigurationsInput.model_validate(given)
