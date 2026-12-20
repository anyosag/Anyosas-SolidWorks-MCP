"""The base adapter's defaults for ``get_appearance`` and ``set_appearance``."""

from __future__ import annotations

from solidworks_mcp.adapters.base import SolidWorksAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_an_adapter_without_them_says_so() -> None:
    mock = MockSolidWorksAdapter({})

    read = await SolidWorksAdapter.get_appearance(mock, "valve-1")
    written = await SolidWorksAdapter.set_appearance(mock, [1, 2, 3])

    assert read.error == "get_appearance is not implemented by this adapter"
    assert written.error == "set_appearance is not implemented by this adapter"
