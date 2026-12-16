"""The connection pool forwards why a pooled adapter isn't connected."""

from __future__ import annotations

from types import SimpleNamespace

from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter


def test_the_pool_forwards_the_first_connection_problem() -> None:
    fine = SimpleNamespace(connection_problem=lambda: None)
    stuck = SimpleNamespace(connection_problem=lambda: "Not connected to SolidWorks: x")
    pool = ConnectionPoolAdapter(adapter_factory=lambda: fine, pool_size=1)

    pool.pool = [fine]  # type: ignore[list-item]
    assert pool.connection_problem() is None
    pool.pool = [fine, stuck]  # type: ignore[list-item]
    assert pool.connection_problem() == "Not connected to SolidWorks: x"
