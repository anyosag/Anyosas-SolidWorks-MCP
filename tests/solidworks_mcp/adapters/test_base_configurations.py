"""The base adapter's ``manage_configurations`` default and ``configurations_kwargs``."""

from __future__ import annotations

from solidworks_mcp.adapters.base import SolidWorksAdapter, configurations_kwargs
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_an_adapter_without_it_says_so() -> None:
    result = await SolidWorksAdapter.manage_configurations(
        MockSolidWorksAdapter({}), "add", "Pressed"
    )

    assert result.error == "manage_configurations is not implemented by this adapter"


def test_configurations_are_passed_only_when_given() -> None:
    assert configurations_kwargs(None) == {}
    assert configurations_kwargs("all") == {"configurations": "all"}
    assert configurations_kwargs(["Rest"]) == {"configurations": ["Rest"]}
