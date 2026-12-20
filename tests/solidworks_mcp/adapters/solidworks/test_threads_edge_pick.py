"""The thread's edge found by SolidWorks' own pick (``threads._picked_circle``).

The search by boxes reads every face's box first, again for each thread: tens
of seconds a thread on MMPLA_Base_v38 (8,800 faces). The pick is trusted only
where no other circular edge can pass as close to the point: one solid body,
and the point away from the edge's ends. Everywhere else the boxes are read
as before, and they name every edge that close.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import threads

from . import fake_threads as ft

Pick = Callable[[str, tuple[float, float, float]], Any]


class _Selection(ft.FakeSelectionManager):
    def GetSelectedObject6(self, index: int, _mark: int) -> Any:  # noqa: N802
        return self.part.selected[index - 1]

    def DeSelect2(self, index: int, _mark: int) -> bool:  # noqa: N802
        del self.part.selected[index - 1]
        return True


class _Extension(ft.FakeExtension):
    """``SelectByID2`` through a pick function of the kind and the point."""

    def __init__(self, part: ft.FakePart, pick: Pick) -> None:
        super().__init__(part)
        self.pick = pick
        self.picks: list[str] = []

    def SelectByID2(self, *args: Any) -> bool:  # noqa: N802
        self.picks.append(args[1])
        found = self.pick(args[1], tuple(args[2:5]))
        if found is None:
            return False
        self.part.selected.append(found)
        return True


class _Vertex:
    def __init__(self, point_mm: list[float]) -> None:
        self.point = [c * ft.MM for c in point_mm]

    def GetPoint(self) -> list[float]:  # noqa: N802
        return list(self.point)


class _Arc(ft.FakeEdge):
    """A quarter of the rod's end circle, from (5, 0) round to (0, 5)."""

    def GetStartVertex(self) -> _Vertex:  # noqa: N802
        return _Vertex([5.0, 0.0, 40.0])

    def GetEndVertex(self) -> _Vertex:  # noqa: N802
        return _Vertex([0.0, 5.0, 40.0])


def _picking(part: ft.FakePart, pick: Pick) -> ft.FakePart:
    part.SelectionManager = _Selection(part)
    part.Extension = _Extension(part, pick)
    return part


@pytest.fixture
def boxes(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The faces whose ``GetBox`` was read."""
    read: list[Any] = []
    original = ft.FakeFace.GetBox

    def counted(face: ft.FakeFace) -> list[float]:
        read.append(face)
        return original(face)

    monkeypatch.setattr(ft.FakeFace, "GetBox", counted)
    return read


def _end(part: ft.FakePart) -> Any:
    return part.body.faces[0].edges[0]


def test_the_rods_end_edge_takes_one_pick_and_no_face_box(boxes: list[Any]) -> None:
    part = ft.rod_part()
    end = _end(part)
    _picking(part, lambda kind, _point: end if kind == "EDGE" else None)

    edge, info = threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert edge is end and info["radius_mm"] == pytest.approx(5.0)
    assert boxes == [] and part.Extension.picks == ["EDGE"]


def test_the_trial_pick_is_taken_back() -> None:
    part = ft.rod_part()
    end = _end(part)
    _picking(part, lambda _kind, _point: end)
    part.selected = ["held"]

    threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert part.selected == ["held"]


def test_a_pick_through_the_view_is_searched_by_boxes(boxes: list[Any]) -> None:
    """From below, the rod's base hides its end: 40 mm off, not kept."""
    part = ft.rod_part()
    base = part.body.faces[2].edges[0]
    _picking(part, lambda _kind, _point: base)

    edge, _info = threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert edge is _end(part) and boxes


def test_a_part_with_two_bodies_is_searched_by_boxes(boxes: list[Any]) -> None:
    part = ft.rod_part()
    end = _end(part)
    _picking(part, lambda _kind, _point: end)
    other = ft.FakeBody([ft.FakeFace([90, 90, 0, 99, 99, 0], [0, 0, 1])])
    part.GetBodies2 = lambda _kind, _visible: [part.body, other]  # type: ignore[method-assign]

    edge, _info = threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert edge is end and boxes and part.Extension.picks == []


def test_a_point_at_an_arcs_end_is_searched_by_boxes(boxes: list[Any]) -> None:
    """Edges meet at an arc's ends, so two of them may pass that close there."""
    arc = _Arc([0.0, 0.0, 40.0], 10.0)
    part = ft.FakePart(
        [
            ft.FakeFace([0, 0, 40, 5, 5, 40], [0, 0, 1], [arc]),
            ft.FakeFace([0, 0, 0, 5, 5, 40], None, [arc], "cylinder"),
        ]
    )
    _picking(part, lambda _kind, _point: arc)

    edge, info = threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert edge is arc and info["start_mm"] == pytest.approx([5.0, 0.0, 40.0])
    assert boxes and part.Extension.picks == ["EDGE"]


def test_a_point_inside_an_arc_takes_the_pick(boxes: list[Any]) -> None:
    arc = _Arc([0.0, 0.0, 40.0], 10.0)
    part = ft.FakePart([ft.FakeFace([0, 0, 40, 5, 5, 40], [0, 0, 1], [arc])])
    _picking(part, lambda _kind, _point: arc)
    half = 5.0 * 2**-0.5

    edge, _info = threads.find_circular_edge(ft.Adapter(part), [half, half, 40.0])

    assert edge is arc and boxes == []


def test_a_picked_edge_that_is_not_circular_is_searched_by_boxes(
    boxes: list[Any],
) -> None:
    part = ft.rod_part()
    straight = ft.FakeEdge([0.0, 0.0, 40.0], 10.0)
    straight.GetCurve = lambda: None  # type: ignore[method-assign]
    _picking(part, lambda _kind, _point: straight)

    edge, _info = threads.find_circular_edge(ft.Adapter(part), [5.0, 0.0, 40.0])

    assert edge is _end(part) and boxes
