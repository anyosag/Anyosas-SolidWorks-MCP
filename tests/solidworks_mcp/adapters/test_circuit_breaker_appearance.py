"""The circuit breaker forwards ``replace_component``, ``get_appearance`` and ``set_appearance``."""

from __future__ import annotations

from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def test_the_breaker_passes_the_arguments_through() -> None:
    inner = MockSolidWorksAdapter({})
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    for name in ("replace_component", "get_appearance", "set_appearance"):
        setattr(inner, name, AsyncMock(return_value=ok))
    breaker = CircuitBreakerAdapter(adapter=inner)

    assert (
        await breaker.replace_component("a-1", "C:/b.sldprt", "Short", True, False)
    ) is ok
    assert (await breaker.get_appearance("a-1", None)) is ok
    assert (await breaker.set_appearance([1, 2, 3], 0.5, "steel", None, "Lid")) is ok

    inner.replace_component.assert_awaited_once_with(
        "a-1", "C:/b.sldprt", "Short", True, False
    )
    inner.get_appearance.assert_awaited_once_with("a-1", None)
    inner.set_appearance.assert_awaited_once_with([1, 2, 3], 0.5, "steel", None, "Lid")
