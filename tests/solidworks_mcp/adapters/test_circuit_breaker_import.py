"""The circuit breaker forwards import_model with all its arguments."""

from __future__ import annotations

from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_the_breaker_passes_every_argument() -> None:
    inner = MockSolidWorksAdapter({})
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    inner.import_model = AsyncMock(return_value=ok)  # type: ignore[method-assign]
    options = {
        "into": "assembly",
        "overwrite": True,
        "stl_units": "in",
        "stl_kind": "graphics",
        "max_triangles": 5000,
    }

    result = await CircuitBreakerAdapter(adapter=inner).import_model(
        "C:/p.stl", "C:/out", **options
    )

    assert result is ok
    inner.import_model.assert_awaited_once_with("C:/p.stl", "C:/out", **options)
