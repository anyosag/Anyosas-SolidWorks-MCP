"""The base adapter knows no reason it isn't connected."""

from __future__ import annotations

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


def test_by_default_there_is_no_connection_problem() -> None:
    assert MockSolidWorksAdapter({}).connection_problem() is None
