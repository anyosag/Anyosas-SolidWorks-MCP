"""An error for want of a connection says why the server isn't connected.

``SOLIDWORKS_MCP_SOLIDWORKS_PID`` can leave a server bound to nothing (that
process isn't running, every SolidWorks has another server). The tools then
fail with "No active model" or "Not connected to SolidWorks"; the boundary
puts the adapter's reason (``connection_problem``) in front.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.tools.tool_boundary import require_success, tool_boundary

PROBLEM = (
    "Not connected to SolidWorks: SOLIDWORKS_MCP_SOLIDWORKS_PID=7, and no "
    "SolidWorks with that process id is running. No SolidWorks is running now. "
    "Set SOLIDWORKS_MCP_SOLIDWORKS_PID to the process id of the SolidWorks to "
    "use (or 'auto'), then restart the MCP server."
)


def _adapter(problem: Any) -> Any:
    adapter = Mock()
    adapter.take_document_notice = Mock(return_value=None)
    adapter.connection_problem = Mock(return_value=problem)
    adapter.use_document = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data={})
    )
    return adapter


def _failing(error: str) -> Any:
    async def tool() -> dict[str, Any]:
        require_success(AdapterResult(status=AdapterResultStatus.ERROR, error=error))
        return {"status": "success"}

    return tool


async def _succeeding() -> dict[str, Any]:
    return {"status": "success", "message": "ok"}


@pytest.mark.parametrize("error", ["No active model", "Not connected to SolidWorks"])
async def test_the_reason_comes_first(error: str) -> None:
    payload = await tool_boundary(_failing(error), adapter=_adapter(PROBLEM))()

    assert payload["message"] == f"{PROBLEM} (The tool said: {error})"
    assert payload["error_type"] == "solidworks_unavailable"
    assert "SOLIDWORKS_MCP_SOLIDWORKS_PID" in payload["hint"]


@pytest.mark.parametrize("problem", [None, "", Mock()])
async def test_without_a_reason_the_error_is_left(problem: Any) -> None:
    payload = await tool_boundary(
        _failing("No active model"), adapter=_adapter(problem)
    )()

    assert payload["message"] == "No active model"
    assert payload["error_type"] == "no_active_document"


async def test_other_errors_and_successes_are_left() -> None:
    adapter = _adapter(PROBLEM)

    failed = await tool_boundary(_failing("No active sketch"), adapter=adapter)()
    succeeded = await tool_boundary(_succeeding, adapter=adapter)()

    assert failed["message"] == "No active sketch"
    assert succeeded["message"] == "ok"
    adapter.connection_problem.assert_not_called()


async def test_an_adapter_without_the_method_changes_nothing() -> None:
    payload = await tool_boundary(_failing("No active model"), adapter=object())()

    assert payload["message"] == "No active model"
