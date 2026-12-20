"""No command goes to a SolidWorks showing its low-memory box (2026-12-19).

"Your system is running critically low on committed memory... Do you want to
continue?" doesn't close on Esc or WM_CLOSE, and SolidWorks opens one more
for every command it refuses: 28 were stacked. The adapter now refuses the
call before any COM, quoting the box.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from solidworks_mcp.adapters import pywin32_adapter
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import limits
from solidworks_mcp.adapters.solidworks import window as window_module
from solidworks_mcp.adapters.solidworks.window import SolidWorksWindow
from solidworks_mcp.tools.error_classifier import ErrorClassifier, counts_toward_breaker

from .solidworks.fake_user32 import FakeUser32

FRAME, BOX, PID = 0x1000, 0x5000, 9396
TEXT = (
    "Your system is running critically low on committed memory. Do you want to "
    "continue?"
)


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    limits.reset()
    yield
    limits.reset()
    for keeper in list(window_module._KEEPERS.values()):
        keeper.stop()
    window_module._KEEPERS.clear()


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> PyWin32Adapter:
    monkeypatch.setattr(pywin32_adapter, "PYWIN32_AVAILABLE", True)
    monkeypatch.setattr(pywin32_adapter.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        pywin32_adapter, "pywintypes", SimpleNamespace(com_error=RuntimeError)
    )
    monkeypatch.setenv("SOLIDWORKS_MCP_DIALOG_TIMEOUT_SECONDS", "0")
    monkeypatch.setenv("SOLIDWORKS_MCP_BUSY_WAIT_SECONDS", "0")
    monkeypatch.setenv("SOLIDWORKS_MCP_KEEP_MINIMIZED", "0")
    return PyWin32Adapter({})


def _box(adapter: PyWin32Adapter, text: str) -> None:
    """SolidWorks' frame disabled by a modal box saying ``text``."""
    user32 = FakeUser32()
    user32.add(FRAME, PID, title="SOLIDWORKS", enabled=False)
    user32.add(BOX, PID, title="SOLIDWORKS Design", class_name="#32770", owner=FRAME)
    user32.add(BOX + 1, PID, class_name="Static", parent=BOX, title=text)
    user32.add(BOX + 2, PID, class_name="Button", parent=BOX, title="&Yes")
    user32.add(BOX + 3, PID, class_name="Button", parent=BOX, title="&No")
    adapter._window = SolidWorksWindow(FRAME, user32)


def test_a_call_is_refused_while_the_low_memory_box_is_open(
    adapter: PyWin32Adapter,
) -> None:
    _box(adapter, TEXT)
    calls: list[str] = []

    result = adapter._handle_com_operation("add_line", lambda: calls.append("ran"))

    assert result.is_error
    assert calls == []
    assert (result.error or "").startswith(
        "SolidWorks is low on memory and is showing 'SOLIDWORKS Design': Your "
        "system is running critically low on committed memory."
    )
    assert "so add_line was not run" in (result.error or "")
    assert result.data["dialog"]["buttons"] == ["Yes", "No"]
    kind = ErrorClassifier().classify(result.error or "")
    assert kind.error_type == "solidworks_low_memory"
    assert "No is what SolidWorks recommends" in kind.hint
    assert not counts_toward_breaker(result.error or "")


def test_another_open_dialog_does_not_stop_the_call(adapter: PyWin32Adapter) -> None:
    _box(adapter, "Rebuild the assembly now?")

    assert adapter._refuse_while_low_on_memory("add_line") is None
    assert adapter._handle_com_operation("add_line", lambda: 1).is_success


def test_a_dialog_a_call_opened_is_classified_by_its_text() -> None:
    message = (
        f"SolidWorks showed a dialog during open_model, 'SOLIDWORKS Design': {TEXT}; "
        "the server could not cancel it, so SolidWorks was brought up to answer it."
    )

    assert ErrorClassifier().classify(message).error_type == "solidworks_low_memory"
