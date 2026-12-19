"""``create_sweep`` with a circular profile: only the path is selected, a circle swept."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from solidworks_mcp.adapters.base import SweepParameters
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter


def _adapter(monkeypatch: pytest.MonkeyPatch) -> PyWin32Adapter:
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.PYWIN32_AVAILABLE", True
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.platform.system", lambda: "Windows"
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.pywintypes",
        SimpleNamespace(com_error=RuntimeError),
        raising=False,
    )
    adapter = PyWin32Adapter({})
    executor = MagicMock()
    executor._thread.is_alive.return_value = True
    executor.run = lambda fn, timeout=None: fn()
    adapter._com = executor
    return adapter


def _model(selected: list, swept: Mock, missing: tuple[str, ...] = ()) -> Any:
    def by_name(name: str) -> Any:
        if name in missing:
            return None
        return SimpleNamespace(
            Select2=lambda append, mark: bool(
                selected.append((name, append, mark)) or 1
            )
        )

    return SimpleNamespace(
        FeatureByName=by_name,
        ClearSelection2=Mock(return_value=True),
        FeatureManager=SimpleNamespace(InsertProtrusionSwept4=swept),
    )


@pytest.mark.asyncio
async def test_a_circle_along_a_helix_selects_only_the_path(monkeypatch) -> None:
    adapter = _adapter(monkeypatch)
    selected: list = []
    swept = Mock(return_value=SimpleNamespace(Name="Sweep1", GetID=lambda: 3))
    adapter.currentModel = _model(selected, swept)

    result = await adapter.create_sweep(
        SweepParameters(
            path="Helix/Spiral1", circular_profile_diameter=1.5, merge_result=False
        )
    )

    assert result.is_success, result.error
    assert selected == [("Helix/Spiral1", False, 4)]
    args = swept.call_args.args
    assert args[12] is False  # Merge
    assert args[17] is True  # CircularProfile
    assert args[18] == pytest.approx(0.0015)  # CircularProfileDiameter, metres
    assert args[19] == 0  # Direction
    assert result.data.parameters["profile"] is None
    assert result.data.parameters["path"] == "Helix/Spiral1"
    assert result.data.parameters["circular_profile_diameter"] == 1.5


@pytest.mark.asyncio
async def test_a_circle_with_an_unselectable_path(monkeypatch) -> None:
    adapter = _adapter(monkeypatch)
    adapter.currentModel = _model([], Mock(), missing=("Helix/Spiral9",))

    result = await adapter.create_sweep(
        SweepParameters(path="Helix/Spiral9", circular_profile_diameter=2.0)
    )

    assert "Failed to select sweep path: Helix/Spiral9" in result.error


@pytest.mark.asyncio
async def test_a_circle_sweep_that_builds_nothing_names_the_bend(monkeypatch) -> None:
    adapter = _adapter(monkeypatch)
    adapter.currentModel = _model([], Mock(return_value=None))

    result = await adapter.create_sweep(
        SweepParameters(path="Helix/Spiral1", circular_profile_diameter=2.0)
    )

    assert "Failed to create sweep feature (a Ø2 mm circle along Helix/Spiral1" in (
        result.error
    )


@pytest.mark.asyncio
async def test_a_circle_of_no_size_is_refused(monkeypatch) -> None:
    adapter = _adapter(monkeypatch)
    adapter.currentModel = _model([], Mock())

    result = await adapter.create_sweep(
        SweepParameters(path="Helix/Spiral1", circular_profile_diameter=0.0)
    )

    assert result.error == (
        "Invalid request: circular_profile_diameter must be positive, not 0.0"
    )
