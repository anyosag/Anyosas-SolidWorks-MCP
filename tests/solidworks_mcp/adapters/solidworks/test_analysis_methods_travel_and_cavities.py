"""The analysis mixin's linear_travel and enclosed_volume: the right work per document."""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.base import AdapterResultStatus
from solidworks_mcp.adapters.solidworks import enclosed_volume as ev
from solidworks_mcp.adapters.solidworks import linear_travel as lt

from .test_analysis_methods import _Harness


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    def record(name: str) -> Any:
        def work(adapter: Any, *args: Any) -> dict[str, Any]:
            seen.append((name, args))
            return {"ran": name}

        return work

    monkeypatch.setattr(lt, "body_linear_travel", record("slide bodies"))
    monkeypatch.setattr(lt, "component_linear_travel", record("slide components"))
    monkeypatch.setattr(ev, "body_enclosed_volume", record("cavities of bodies"))
    monkeypatch.setattr(ev, "component_enclosed_volume", record("cavities"))
    return seen


async def test_a_part_slides_a_body_with_the_defaults(calls: list[Any]) -> None:
    harness = _Harness(1)

    result = await harness.linear_travel("Plunger", [0.0, 0.0, 1.0])

    assert result.data == {"ran": "slide bodies"}
    assert calls == [
        (
            "slide bodies",
            ("Plunger", None, [0.0, 0.0, 1.0], [-50.0, 50.0], 1.0, 0.01),
        )
    ]
    assert harness.operations == ["linear_travel"]


async def test_an_assembly_slides_a_component(calls: list[Any]) -> None:
    result = await _Harness(2).linear_travel(
        "plunger-1", [1, 0, 0], ["cap-1"], "moving", [0, 30], 0.5, 0.005
    )

    assert result.data == {"ran": "slide components"}
    assert calls[0][1] == (
        "plunger-1",
        ["cap-1"],
        [1, 0, 0],
        "moving",
        [0, 30],
        0.5,
        0.005,
    )


async def test_the_cavities_of_a_part_and_of_an_assembly(calls: list[Any]) -> None:
    part = await _Harness(1).enclosed_volume()
    assembly = await _Harness(2).enclosed_volume(["cup-1"], [0, 0, 0, 1, 1, 1], 1.0)

    assert part.data == {"ran": "cavities of bodies"}
    assert assembly.data == {"ran": "cavities"}
    assert calls == [
        ("cavities of bodies", (None, None, 0.01)),
        ("cavities", (["cup-1"], [0, 0, 0, 1, 1, 1], 1.0)),
    ]


@pytest.mark.parametrize("method", ["linear_travel", "enclosed_volume"])
async def test_a_drawing_is_refused(calls: list[Any], method: str) -> None:
    args = {"linear_travel": ("a", [0, 0, 1]), "enclosed_volume": ()}

    result = await getattr(_Harness(3), method)(*args[method])

    assert result.status == AdapterResultStatus.ERROR
    assert "needs an active part or assembly document" in (result.error or "")
    assert calls == []
