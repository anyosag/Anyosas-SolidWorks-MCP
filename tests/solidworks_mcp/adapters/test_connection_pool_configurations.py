"""The connection pool forwards configurations, and ``configurations`` only when given."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter


def _pool() -> tuple[ConnectionPoolAdapter, SimpleNamespace, object]:
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    stub = SimpleNamespace(
        manage_configurations=AsyncMock(return_value=ok),
        get_dimension=AsyncMock(return_value=ok),
        set_dimension=AsyncMock(return_value=ok),
        suppress_feature=AsyncMock(return_value=ok),
    )
    pool = ConnectionPoolAdapter(adapter_factory=lambda: stub, pool_size=1)

    async def passthrough(_name: str, operation: object) -> object:
        return await operation(stub)  # type: ignore[operator]

    pool._execute_with_pool = AsyncMock(side_effect=passthrough)  # type: ignore[method-assign]
    return pool, stub, ok


async def test_manage_configurations_passes_through() -> None:
    pool, stub, ok = _pool()

    assert (await pool.manage_configurations("add", "Pressed")) is ok
    stub.manage_configurations.assert_awaited_once_with("add", "Pressed", None)


async def test_configurations_reach_the_adapter_only_when_given() -> None:
    pool, stub, ok = _pool()

    assert (await pool.get_dimension("D1@Sketch1")) is ok
    assert (await pool.get_dimension("D1@Sketch1", ["Rest"])) is ok
    assert (await pool.set_dimension("D1@Sketch1", 4.0)) is ok
    assert (await pool.set_dimension("D1@Sketch1", 4.0, "all")) is ok
    assert (await pool.suppress_feature("Cut1")) is ok
    assert (await pool.suppress_feature("Cut1", True, ["Pressed"])) is ok

    assert stub.get_dimension.await_args_list[0].kwargs == {}
    assert stub.get_dimension.await_args_list[1].kwargs == {"configurations": ["Rest"]}
    assert stub.set_dimension.await_args_list[0].kwargs == {}
    assert stub.set_dimension.await_args_list[1].kwargs == {"configurations": "all"}
    assert stub.suppress_feature.await_args_list[0].kwargs == {}
    assert stub.suppress_feature.await_args_list[1].kwargs == {
        "configurations": ["Pressed"]
    }
