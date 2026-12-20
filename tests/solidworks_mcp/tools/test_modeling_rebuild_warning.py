"""A pattern or mirror that built, but that SolidWorks flags, says so in a warning.

The adapters read the new feature's ``GetErrorCode2`` (``built_check``): an
error fails the call, and a warning comes back as ``rebuild_issue``, which the
tools turn into the reply's ``warning``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.tools.modeling import _rebuild_warning, register_modeling_tools

_ISSUE = {"code": 1, "code_name": "swFeatureErrorUnknown", "severity": "warning"}


@pytest.fixture
async def tools(mcp_server, mock_adapter) -> dict[str, Any]:
    await register_modeling_tools(mcp_server, mock_adapter, {})
    return {t.name: t.fn for t in await mcp_server.list_tools()}


def _made(name: str, **extra: Any) -> AdapterResult[dict[str, Any]]:
    return AdapterResult(
        status=AdapterResultStatus.SUCCESS,
        data={"name": name, "faces_made": 40, **extra},
    )


@pytest.mark.parametrize(
    ("tool", "method", "arguments", "name"),
    [
        (
            "pattern_circular",
            "pattern_circular",
            {"features": ["Well"], "axis": "Axis1", "count": 24},
            "CirPattern2",
        ),
        (
            "mirror_feature",
            "mirror_feature",
            {"features": ["Well"], "mirror_plane": "Right Plane"},
            "Mirror1",
        ),
    ],
)
async def test_a_flagged_feature_that_built_is_warned_about(
    tools, mock_adapter, tool: str, method: str, arguments: dict, name: str
) -> None:
    made = AsyncMock(return_value=_made(name, rebuild_issue=_ISSUE))
    setattr(mock_adapter, method, made)

    reply = await tools[tool](arguments)

    assert reply["status"] == "success", reply
    assert reply["warning"] == (
        f"SolidWorks flags {name} with a warning (swFeatureErrorUnknown); "
        "rebuild_model describes it."
    )


async def test_a_clean_feature_gets_no_warning(tools, mock_adapter) -> None:
    mock_adapter.pattern_circular = AsyncMock(return_value=_made("CirPattern2"))

    reply = await tools["pattern_circular"](
        {"features": ["Well"], "axis": "Axis1", "count": 24}
    )

    assert "warning" not in reply
    assert reply["pattern"]["faces_made"] == 40


def test_no_issue_no_warning() -> None:
    assert _rebuild_warning({"name": "P1"}) == ""
    assert _rebuild_warning({"rebuild_issue": _ISSUE}) == (
        "SolidWorks flags the new feature with a warning (swFeatureErrorUnknown); "
        "rebuild_model describes it."
    )
