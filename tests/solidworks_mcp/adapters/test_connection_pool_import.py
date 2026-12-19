"""The connection pool forwards import_model with all its arguments."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter


async def test_the_pool_passes_every_argument() -> None:
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    stub = SimpleNamespace(import_model=AsyncMock(return_value=ok))
    pool = ConnectionPoolAdapter(adapter_factory=lambda: stub, pool_size=1)

    async def passthrough(_name: str, operation: Any) -> Any:
        return await operation(stub)

    pool._execute_with_pool = AsyncMock(side_effect=passthrough)  # type: ignore[method-assign]

    result = await pool.import_model("C:/p.step", None, into="part", overwrite=True)

    assert result is ok
    stub.import_model.assert_awaited_once_with(
        "C:/p.step",
        None,
        into="part",
        overwrite=True,
        stl_units="mm",
        stl_kind="solid",
        max_triangles=200_000,
    )
    assert pool._execute_with_pool.await_args.args[0] == "import_model"
