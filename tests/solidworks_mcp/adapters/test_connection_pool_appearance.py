"""The connection pool forwards ``replace_component``, ``get_appearance`` and ``set_appearance``."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter


async def test_the_pool_passes_the_arguments_through() -> None:
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    stub = SimpleNamespace(
        replace_component=AsyncMock(return_value=ok),
        get_appearance=AsyncMock(return_value=ok),
        set_appearance=AsyncMock(return_value=ok),
    )
    pool = ConnectionPoolAdapter(adapter_factory=lambda: stub, pool_size=1)

    async def passthrough(_name: str, operation: object) -> object:
        return await operation(stub)  # type: ignore[operator]

    pool._execute_with_pool = AsyncMock(side_effect=passthrough)  # type: ignore[method-assign]

    assert (await pool.replace_component("a-1", "C:/b.sldasm")) is ok
    assert (await pool.get_appearance(None, "Lid")) is ok
    assert (await pool.set_appearance(None, 0.75, "clear", "housing-1", None)) is ok
    stub.replace_component.assert_awaited_once_with(
        "a-1", "C:/b.sldasm", None, False, True
    )
    stub.get_appearance.assert_awaited_once_with(None, "Lid")
    stub.set_appearance.assert_awaited_once_with(None, 0.75, "clear", "housing-1", None)
