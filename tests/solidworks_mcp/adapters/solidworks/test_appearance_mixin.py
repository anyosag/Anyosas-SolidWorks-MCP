"""``get_appearance`` and ``set_appearance`` on the PyWin32 adapter's appearance mixin."""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import component_visibility as cv
from solidworks_mcp.adapters.solidworks.appearance import SolidWorksAppearanceMixin

from .test_appearance import BLUE, GREY, _Assembly, _Component, _Part


class _Harness(SolidWorksAppearanceMixin):
    def __init__(self, model: Any) -> None:
        self.currentModel = model
        self.swApp = None
        self.operations: list[str] = []

    def _handle_com_operation(self, name: str, operation: Any) -> Any:
        self.operations.append(name)
        try:
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=operation())
        except Exception as exc:  # noqa: BLE001 - mirror the real adapter
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error=f"Error in {name}: {exc}"
            )

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:  # noqa: BLE001
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value


class _Drawing:
    def GetType(self) -> int:  # noqa: N802 - COM name
        return 3


@pytest.fixture(autouse=True)
def _plain_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cv, "_as_com", lambda _adapter, obj, _iface: obj)


async def test_a_part_is_coloured_and_read() -> None:
    harness = _Harness(_Part())

    set_ = await harness.set_appearance(preset="blue")
    got = await harness.get_appearance()

    assert set_.is_success, set_.error
    assert set_.data["rgb"] == [30, 90, 200]
    assert got.data["rgb"] == [30, 90, 200]
    assert harness.operations == ["set_appearance", "get_appearance"]


async def test_a_component_is_coloured_and_the_others_listed() -> None:
    harness = _Harness(
        _Assembly(
            [_Component("valve-1", model_values=GREY), _Component("spring-1", own=BLUE)]
        )
    )

    set_ = await harness.set_appearance(rgb=[30, 90, 200], component="valve-1")
    listed = await harness.get_appearance()

    assert set_.data["component"] == "valve-1"
    assert [row["source"] for row in listed.data["components"]] == ["own", "own"]


async def test_errors_read_as_plain_sentences() -> None:
    harness = _Harness(_Assembly([_Component("base-1")]))

    result = await harness.set_appearance(rgb=[1, 2, 3], component="lid-1")

    assert result.error.startswith("Component(s) not found: lid-1")


@pytest.mark.parametrize(
    ("model", "kwargs", "words"),
    [
        (None, {"rgb": [1, 2, 3]}, "No active model"),
        (_Drawing(), {"rgb": [1, 2, 3]}, "needs an active part or assembly document"),
        (_Part(), {}, "give a color, a transparency or a preset"),
        (_Part(), {"rgb": [1, 2, 3], "component": "a-1"}, "active document is a part"),
        (_Assembly([]), {"rgb": [1, 2, 3]}, "in an assembly, give component"),
    ],
    ids=[
        "no model",
        "a drawing",
        "nothing to set",
        "component in a part",
        "no component",
    ],
)
async def test_refusals_never_reach_solidworks(
    model: Any, kwargs: dict[str, Any], words: str
) -> None:
    harness = _Harness(model)

    result = await harness.set_appearance(**kwargs)

    assert words in (result.error or "")
    assert harness.operations == []


async def test_a_body_in_an_assembly_is_refused_on_read() -> None:
    harness = _Harness(_Assembly([]))

    result = await harness.get_appearance(body="Boss-Extrude1")

    assert "body names a body of a part" in result.error
    assert harness.operations == []
