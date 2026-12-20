"""``create_helix`` passes through CircuitBreakerAdapter and ConnectionPoolAdapter."""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.base import (
    AdapterResult,
    AdapterResultStatus,
    HelixParameters,
)
from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter, CircuitState


class _Stub:
    def __init__(self, error: str | None = None) -> None:
        self.calls: list[Any] = []
        self.error = error

    async def create_helix(self, params: Any) -> AdapterResult[Any]:
        self.calls.append(params)
        if self.error:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=self.error)
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data={"name": "H1"})


PARAMS = HelixParameters(diameter_mm=20.0, pitch_mm=5.0, revolutions=4.0)


@pytest.mark.asyncio
async def test_the_breaker_forwards_the_parameters() -> None:
    stub = _Stub()

    result = await CircuitBreakerAdapter(adapter=stub).create_helix(PARAMS)

    assert result.data == {"name": "H1"}
    assert stub.calls == [PARAMS]


@pytest.mark.asyncio
async def test_a_refused_request_does_not_open_the_breaker() -> None:
    breaker = CircuitBreakerAdapter(adapter=_Stub("Invalid request: give two"))

    for _ in range(8):
        await breaker.create_helix(PARAMS)

    assert breaker._get_bucket("create_helix").state == CircuitState.CLOSED
