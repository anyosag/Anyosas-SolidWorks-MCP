"""The circuit breaker forwards why the adapter isn't connected."""

from __future__ import annotations

from unittest.mock import Mock

from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


def test_the_breaker_forwards_the_connection_problem() -> None:
    inner = MockSolidWorksAdapter({})
    inner.connection_problem = Mock(return_value="Not connected to SolidWorks: x")  # type: ignore[method-assign]
    breaker = CircuitBreakerAdapter(adapter=inner)

    assert breaker.connection_problem() == "Not connected to SolidWorks: x"
