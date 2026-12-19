"""``reset_circuit_breaker`` (spec: adapters/circuit-breaker, the reset requirement),
``set_solidworks_window`` and ``server_info``."""

from __future__ import annotations

from typing import Any
from unittest.mock import ANY

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter, CircuitState
from solidworks_mcp.build_info import BuildInfo
from solidworks_mcp.tools import server_admin
from solidworks_mcp.tools.server_admin import (
    ResetCircuitBreakerInput,
    SetSolidWorksWindowInput,
    register_server_admin_tools,
)


async def _reset_tool(mcp_server: Any, adapter: Any) -> Any:
    await register_server_admin_tools(mcp_server, adapter, {})
    return next(
        t.fn for t in await mcp_server.list_tools() if t.name == "reset_circuit_breaker"
    )


def _info(commit: str | None = "b4d6d1f") -> BuildInfo:
    return BuildInfo(
        version=f"1.7.0+736.g{commit}" if commit else "1.7.0",
        commit=commit,
        branch="main" if commit else None,
        dirty=False if commit else None,
        commit_date="2026-12-15T21:53:51-05:00" if commit else None,
        commits=736 if commit else None,
        started_at="2026-12-19T09:00:00-05:00",
        python="3.13.18",
        pid=4242,
        path="C:/work/SolidworksMCP-python",
    )


async def _info_tool(
    mcp_server: Any, adapter: Any, monkeypatch: Any, info: BuildInfo, head: Any
) -> Any:
    heads: list[str] = []

    def current_head(path: str) -> Any:
        heads.append(path)
        return head

    monkeypatch.setattr(server_admin, "build_info", lambda: info)
    monkeypatch.setattr(server_admin, "current_head", current_head)
    await register_server_admin_tools(mcp_server, adapter, {})
    tool = next(t.fn for t in await mcp_server.list_tools() if t.name == "server_info")
    return tool, heads


@pytest.mark.asyncio
async def test_server_info_reports_the_version_and_commit(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    info = _info()
    tool, heads = await _info_tool(
        mcp_server, mock_adapter, monkeypatch, info, "b4d6d1f"
    )

    result = await tool()

    assert result == {
        "status": "success",
        "message": "SolidWorks MCP server 1.7.0+736.gb4d6d1f",
        "data": info.as_dict(),
        "server_time_s": ANY,
    }
    assert heads == ["C:/work/SolidworksMCP-python"]


@pytest.mark.asyncio
async def test_server_info_says_when_the_checkout_has_moved(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    tool, _ = await _info_tool(
        mcp_server, mock_adapter, monkeypatch, _info(), "0a1b2c3"
    )

    result = await tool()

    assert result["data"]["checkout_head"] == "0a1b2c3"
    assert result["data"]["commit"] == "b4d6d1f"
    assert "now at 0a1b2c3" in result["message"]


@pytest.mark.asyncio
async def test_server_info_without_a_checkout(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    tool, heads = await _info_tool(
        mcp_server, mock_adapter, monkeypatch, _info(None), None
    )

    result = await tool()

    assert result["message"] == "SolidWorks MCP server 1.7.0"
    assert result["data"]["commit"] is None
    assert "checkout_head" not in result["data"]
    assert heads == []


def _breaker_with_open(*operations: str) -> CircuitBreakerAdapter:
    breaker = CircuitBreakerAdapter(failure_threshold=1)
    for name in operations:
        breaker._get_bucket(name).state = CircuitState.OPEN
    return breaker


@pytest.mark.asyncio
async def test_registers_five_tools(mcp_server, mock_adapter) -> None:
    assert await register_server_admin_tools(mcp_server, mock_adapter, {}) == 5


async def _window_tool(mcp_server: Any, adapter: Any) -> Any:
    await register_server_admin_tools(mcp_server, adapter, {})
    return next(
        t.fn for t in await mcp_server.list_tools() if t.name == "set_solidworks_window"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "expected"), [("minimize", "minimized"), ("restore", "normal")]
)
async def test_set_solidworks_window(
    mcp_server, mock_adapter, state: str, expected: str
) -> None:
    tool = await _window_tool(mcp_server, mock_adapter)

    result = await tool(SetSolidWorksWindowInput(state=state))

    assert result == {
        "status": "success",
        "message": f"SolidWorks window is {expected}",
        "data": {"window_state": expected},
        "server_time_s": ANY,
    }


@pytest.mark.asyncio
async def test_set_solidworks_window_rejects_other_states(
    mcp_server, mock_adapter
) -> None:
    tool = await _window_tool(mcp_server, mock_adapter)

    result = await tool({"state": "maximize"})

    assert result["status"] == "error"
    assert result["error_type"] == "invalid_input"


@pytest.mark.asyncio
async def test_set_solidworks_window_without_a_window(mcp_server) -> None:
    class _NoWindow:
        async def set_window_state(self, state: str) -> AdapterResult[Any]:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="The SolidWorks window is not available (not connected)",
            )

    tool = await _window_tool(mcp_server, _NoWindow())

    result = await tool(SetSolidWorksWindowInput(state="minimize"))

    assert result["status"] == "error"
    assert "Failed to change the SolidWorks window" in result["message"]


@pytest.mark.asyncio
async def test_without_a_breaker_nothing_was_paused(mcp_server, mock_adapter) -> None:
    tool = await _reset_tool(mcp_server, mock_adapter)

    result = await tool()

    assert result["status"] == "success"
    assert result["data"] == {"reset": []}
    assert result["message"] == "No operation was paused"


@pytest.mark.asyncio
async def test_resets_every_open_operation(mcp_server) -> None:
    breaker = _breaker_with_open("create_extrusion", "add_mate")
    tool = await _reset_tool(mcp_server, breaker)

    result = await tool()

    assert result["data"] == {"reset": ["add_mate", "create_extrusion"]}
    assert result["message"] == "Reset add_mate, create_extrusion"
    assert breaker._get_bucket("add_mate").state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_resets_only_the_named_operation(mcp_server) -> None:
    breaker = _breaker_with_open("create_extrusion", "add_mate")
    tool = await _reset_tool(mcp_server, breaker)

    result = await tool(ResetCircuitBreakerInput(operation="create_extrusion"))

    assert result["data"] == {"reset": ["create_extrusion"]}
    assert breaker._get_bucket("add_mate").state == CircuitState.OPEN


@pytest.mark.asyncio
async def test_a_failed_reset_is_an_error(mcp_server) -> None:
    class _Broken:
        async def reset_circuit_breakers(
            self, operation: str | None
        ) -> AdapterResult[Any]:
            return AdapterResult(status=AdapterResultStatus.ERROR, error="pool closed")

    tool = await _reset_tool(mcp_server, _Broken())

    result = await tool()

    assert result["status"] == "error"
    assert "Failed to reset the circuit breaker" in result["message"]
