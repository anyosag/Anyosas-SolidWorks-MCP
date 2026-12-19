"""The circuit breaker forwards configurations, and ``configurations`` only when given."""

from __future__ import annotations

from unittest.mock import AsyncMock

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


def _breaker(
    *methods: str,
) -> tuple[CircuitBreakerAdapter, MockSolidWorksAdapter, object]:
    inner = MockSolidWorksAdapter({})
    ok = AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    for method in methods:
        setattr(inner, method, AsyncMock(return_value=ok))
    return CircuitBreakerAdapter(adapter=inner), inner, ok


async def test_manage_configurations_passes_through() -> None:
    breaker, inner, ok = _breaker("manage_configurations")

    assert (await breaker.manage_configurations("rename", "Rest", "Up")) is ok
    inner.manage_configurations.assert_awaited_once_with("rename", "Rest", "Up")


async def test_configurations_reach_the_adapter_only_when_given() -> None:
    breaker, inner, ok = _breaker("get_dimension", "set_dimension", "suppress_feature")

    assert (await breaker.get_dimension("D1@Sketch1")) is ok
    assert (await breaker.get_dimension("D1@Sketch1", "all")) is ok
    assert (await breaker.set_dimension("D1@Sketch1", 4.0)) is ok
    assert (await breaker.set_dimension("D1@Sketch1", 4.0, ["Pressed"])) is ok
    assert (await breaker.suppress_feature("Cut1", True)) is ok
    assert (await breaker.suppress_feature("Cut1", False, "this")) is ok

    assert inner.get_dimension.await_args_list[0].args == ("D1@Sketch1",)
    assert inner.get_dimension.await_args_list[1].kwargs == {"configurations": "all"}
    assert inner.set_dimension.await_args_list[0].kwargs == {}
    assert inner.set_dimension.await_args_list[1].kwargs == {
        "configurations": ["Pressed"]
    }
    assert inner.suppress_feature.await_args_list[0].kwargs == {}
    assert inner.suppress_feature.await_args_list[1].kwargs == {
        "configurations": "this"
    }
