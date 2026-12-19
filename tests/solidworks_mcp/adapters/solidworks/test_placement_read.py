"""``placement.read``: a component's placement read without changing it."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from solidworks_mcp.adapters.solidworks import placement


class _Adapter:
    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default


def _component(data: Any, fixed: bool) -> Any:
    return SimpleNamespace(
        Transform2=SimpleNamespace(ArrayData=data), IsFixed=lambda: fixed
    )


def test_the_origin_rotation_and_fixed_state_are_read() -> None:
    data = (0, 0, -1, 0, 1, 0, 1, 0, 0, 0.05, 0.0, 0.01, 1, 0, 0, 0)

    read = placement.read(_Adapter(), _component(data, True))

    assert read == {
        "origin_mm": [50.0, 0.0, 10.0],
        "rotation": [[0.0, 0.0, -1.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0]],
        "fixed": True,
    }


def test_a_transform_that_doesnt_read_is_none() -> None:
    assert placement.read(_Adapter(), _component((1, 2, 3), False)) is None
