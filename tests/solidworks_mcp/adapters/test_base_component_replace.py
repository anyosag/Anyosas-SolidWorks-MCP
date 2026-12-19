"""The base adapter's default for ``replace_component``."""

from __future__ import annotations

from solidworks_mcp.adapters.base import SolidWorksAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_an_adapter_without_it_says_so() -> None:
    result = await SolidWorksAdapter.replace_component(
        MockSolidWorksAdapter({}), "Part1-1", "C:/pump.SLDASM"
    )

    assert result.error == "replace_component is not implemented by this adapter"
