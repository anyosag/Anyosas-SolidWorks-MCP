"""Finding a face or an edge at a point with SolidWorks' own pick.

``PartIndex.pick_face`` and ``pick_edge``. Finding a face by box reads every
face's box first: about 78 s for each ``between_faces`` query on
MMPLA_Base_v38 (8,800 faces). ``SelectByID2`` picks along the view, so the
fakes here pick either the face through the point or, like a view from +z,
the top-most face over it. Every pick is taken back, so the selection the
user had is kept.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import edge_index as ei
from solidworks_mcp.adapters.solidworks import edge_rules as er

from . import fake_pocket_plate as fp
from .test_edge_index import _Adapter

Pick = Callable[[tuple[float, float, float]], Any]


class _Selection(fp.SelectionManager):
    """A selection list: ``SelectByID2`` appends, ``DeSelect2`` removes."""

    def __init__(self, log: fp.Log, held: list[Any]) -> None:
        super().__init__(log)
        self.items = list(held)
        self.stuck = False  # DeSelect2 does nothing

    def GetSelectedObjectCount2(self, _mark: int) -> int:  # noqa: N802
        self.count("GetSelectedObjectCount2")
        return len(self.items)

    def GetSelectedObject6(self, index: int, _mark: int) -> Any:  # noqa: N802
        self.count("GetSelectedObject6")
        return self.items[index - 1]

    def DeSelect2(self, index: int, _mark: int) -> bool:  # noqa: N802
        self.count("DeSelect2")
        if self.stuck:
            return False
        del self.items[index - 1]
        return True


class _Extension(fp.Extension):
    """``SelectByID2`` and ``SelectByRay`` through pick functions.

    ``pick``/``edge_pick`` answer ``SelectByID2`` (the view's pick) at the
    point; ``ray`` answers ``SelectByRay`` for faces at the point the ray
    starts :data:`ei.RAY_BACK_M` before (edges' rays find nothing).
    """

    def __init__(self, model: fp.Model, pick: Pick, ray: Pick | None) -> None:
        super().__init__(model._log, model.Extension.edges)
        self.model, self.pick, self.ray = model, pick, ray
        self.edge_pick: Pick = lambda _point: None
        self.asked: list[tuple[Any, ...]] = []
        self.rays: list[tuple[Any, ...]] = []

    def _select(self, found: Any) -> bool:
        if found is None:
            return False
        self.model.SelectionManager.items.append(found)
        return True

    def SelectByID2(self, *args: Any) -> bool:  # noqa: N802
        self.count("SelectByID2")
        self.asked.append(args)
        return self._select(
            (self.edge_pick if args[1] == "EDGE" else self.pick)(args[2:5])
        )

    def SelectByRay(self, *args: Any) -> bool:  # noqa: N802
        self.count("SelectByRay")
        self.rays.append(args)
        if args[7] != ei.SEL_TYPES["FACE"] or self.ray is None:
            return False
        start, direction = args[0:3], args[3:6]
        point = tuple(
            s + ei.RAY_BACK_M * d for s, d in zip(start, direction, strict=True)
        )
        return self._select(self.ray(point))


def _faces(model: fp.Model) -> list[fp.Face]:
    return [face for body in model.bodies for face in body.faces]


def _inside(face: fp.Face, point: tuple[float, float, float]) -> bool:
    lo, hi = face.box
    return all(lo[i] - 1e-12 <= point[i] <= hi[i] + 1e-12 for i in range(3))


def through(model: fp.Model) -> Pick:
    """A pick that finds the face through the point."""
    return lambda point: next((f for f in _faces(model) if _inside(f, point)), None)


def from_above(model: fp.Model) -> Pick:
    """A pick through a view from +z: the top-most face over the point."""

    def pick(point: tuple[float, float, float]) -> Any:
        over = [
            f
            for f in _faces(model)
            if all(f.box[0][i] <= point[i] <= f.box[1][i] for i in (0, 1))
        ]
        return max(over, key=lambda f: f.box[1][2], default=None)

    return pick


def _plate(
    pick: Callable[[fp.Model], Pick],
    held: list[Any] | None = None,
    ray: Callable[[fp.Model], Pick] | None = None,
) -> tuple[fp.Model, fp.Log]:
    """The pocket plate with a selection list, ``pick`` for the view and ``ray``."""
    model, log = fp.pocket_plate()
    model.SelectionManager = _Selection(log, held or [])
    model.Extension = _Extension(
        model, pick(model), None if ray is None else ray(model)
    )
    return model, log


def test_a_point_on_a_face_takes_one_pick_and_no_face_box() -> None:
    model, log = _plate(through)
    index = ei.PartIndex(_Adapter(model), model, 7)
    top = model.bodies[0].faces[0]

    face = index.face_at(fp.point_on(top))

    assert face.handle is top
    assert log.calls["GetBox"] == 0 and log.calls["SelectByID2"] == 1
    assert log.calls["SelectByRay"] == 0
    assert (index.counts["face_picks"], index.counts["faces_picked"]) == (1, 1)
    name, kind, *_xyz, append, mark, _callout, option = model.Extension.asked[0]
    assert (name, kind, append, mark, option) == ("", "FACE", True, 0, 0)


def test_the_selection_the_user_had_is_kept() -> None:
    held = ["an edge", "a face"]
    model, _log = _plate(through, held)
    index = ei.PartIndex(_Adapter(model), model, 7)

    index.face_at(fp.point_on(model.bodies[0].faces[0]))

    assert model.SelectionManager.items == held


def test_a_face_picked_twice_is_one_indexed_face() -> None:
    model, _log = _plate(through)
    index = ei.PartIndex(_Adapter(model), model, 7)
    top = model.bodies[0].faces[0]

    first = index.face_at(fp.point_on(top))
    x, y, _z = fp.point_on(top)

    assert index.face_at([x + 1, y, 10.0]) is first


def test_between_faces_reads_no_face_box_when_both_picks_hold() -> None:
    model, log = _plate(through)
    wall, *_others, floor = fp.pocket_faces(model, 3, 4)

    found = er.EdgeRuleSelector(_Adapter(model)).candidates(
        {"between_faces": [fp.point_on(wall), fp.point_on(floor)]}
    )

    x0, y0 = fp.pocket_corner(3, 4)
    assert [info["start_mm"] for _edge, info in found] == [pytest.approx([x0, y0, 7.0])]
    assert log.calls["GetBox"] == 0


def test_a_ray_finds_the_face_the_view_hides() -> None:
    model, log = _plate(from_above, ["held"], ray=through)
    index = ei.PartIndex(_Adapter(model), model, 7)
    floor = fp.pocket_faces(model, 2, 2)[4]
    point = fp.point_on(floor)

    face = index.face_at(point)

    # From above the plate's top face hides the pocket's floor (3 mm away);
    # the first ray, along +X from just behind the point, meets the floor.
    assert face.handle is floor and log.calls["GetBox"] == 0
    assert (index.counts["face_picks"], index.counts["faces_picked"]) == (2, 1)
    assert model.SelectionManager.items == ["held"]
    start = [c / 1000.0 for c in point]
    start[0] -= ei.RAY_BACK_M
    *ray_start, dx, dy, dz, radius, kind, append, mark, option = model.Extension.rays[0]
    assert ray_start == pytest.approx(start, abs=1e-12)
    assert (dx, dy, dz, radius) == (1.0, 0.0, 0.0, ei.RAY_RADIUS_M)
    assert (kind, append, mark, option) == (ei.SEL_TYPES["FACE"], True, 0, 0)


def test_each_axis_is_tried_until_a_ray_meets_the_face() -> None:
    model, _log = _plate(from_above, ray=through)
    floor = fp.pocket_faces(model, 2, 2)[4]
    fired: list[Any] = []

    def ray(point: tuple[float, float, float]) -> Any:
        fired.append(point)
        return None if len(fired) <= 3 else through(model)(point)  # +X, -X, +Y miss

    model.Extension.ray = ray
    index = ei.PartIndex(_Adapter(model), model, 7)

    assert index.face_at(fp.point_on(floor)).handle is floor
    assert [args[3:6] for args in model.Extension.rays] == list(ei.RAY_DIRECTIONS[:4])
    assert index.counts["face_picks"] == 5


def test_a_pick_through_the_view_with_no_ray_hit_leaves_it_to_the_boxes() -> None:
    model, log = _plate(from_above, ["held"])
    index = ei.PartIndex(_Adapter(model), model, 7)
    floor = fp.pocket_faces(model, 2, 2)[4]

    face = index.face_at(fp.point_on(floor))

    assert face.handle is floor
    assert model.SelectionManager.items == ["held"]
    # The view's pick and six rays, none kept.
    assert (index.counts["face_picks"], index.counts["faces_picked"]) == (7, 0)
    assert log.calls["GetBox"] > 0


def test_a_pick_that_finds_nothing_falls_back_to_the_boxes() -> None:
    model, _log = _plate(lambda _model: lambda _point: None)
    index = ei.PartIndex(_Adapter(model), model, 7)
    top = model.bodies[0].faces[0]

    assert index.face_at(fp.point_on(top)).handle is top
    assert index.counts["faces_picked"] == 0


def test_a_face_on_another_body_is_not_kept_for_a_body_rule() -> None:
    model, _log = _plate(through)
    index = ei.PartIndex(_Adapter(model), model, 7)
    plate = index.bodies()[0]
    block_top = model.bodies[1].faces[0]

    with pytest.raises(LookupError, match="No face found at point"):
        index.face_at(fp.point_on(block_top), [plate])
    assert index.counts["face_picks"] == 7 and index.counts["faces_picked"] == 0


def test_a_pick_that_cannot_be_taken_back_is_an_error() -> None:
    model, _log = _plate(through, ["held"])
    model.SelectionManager.stuck = True
    index = ei.PartIndex(_Adapter(model), model, 7)

    with pytest.raises(RuntimeError, match="could not be taken back"):
        index.face_at(fp.point_on(model.bodies[0].faces[0]))


def test_a_pick_that_selects_more_than_one_object_is_not_used() -> None:
    model, _log = _plate(through)
    top = model.bodies[0].faces[0]

    def two(point: tuple[float, float, float]) -> Any:
        model.SelectionManager.items.append(top)
        return top

    model.Extension.pick = two
    index = ei.PartIndex(_Adapter(model), model, 7)

    assert index.face_at(fp.point_on(top)).handle is top
    assert index.counts["faces_picked"] == 0
    assert model.SelectionManager.items == []


def test_without_a_selection_manager_the_boxes_find_the_face() -> None:
    model, _log = fp.pocket_plate()
    model.SelectionManager = None  # type: ignore[assignment]
    index = ei.PartIndex(_Adapter(model), model, 7)
    top = model.bodies[0].faces[0]

    assert index.face_at(fp.point_on(top)).handle is top
    assert index.counts["face_picks"] == 0


def test_one_face_found_by_its_pick_and_by_its_box_is_refused() -> None:
    model, _log = _plate(through)
    top = model.bodies[0].faces[0]
    picks = iter([top, None])  # the second point's pick misses
    model.Extension.pick = lambda _point: next(picks)
    x, y, _z = fp.point_on(top)

    with pytest.raises(LookupError, match="Both points of between_faces are on one"):
        er.EdgeRuleSelector(_Adapter(model)).candidates(
            {"between_faces": [[x, y, 10.0], [x + 1, y, 10.0]]}
        )


def test_an_edge_is_kept_only_as_near_as_asked() -> None:
    model, _log = _plate(through)
    rim = fp.pocket_faces(model, 1, 1)[0].edges[0]
    model.Extension.edge_pick = lambda _point: rim
    index = ei.PartIndex(_Adapter(model), model, 7)
    middle = [(a + b) / 2 / fp.MM for a, b in zip(rim.a, rim.b, strict=True)]

    assert index.pick_edge(middle, 1e-5) is rim
    off = [middle[0], middle[1] + 0.5, middle[2]]  # half a millimetre away
    assert index.pick_edge(off, 1e-5) is None
    assert index.pick_edge(off, 1e-3) is rim
    # The miss tried the view's pick and six rays (an edge's rays find nothing here).
    assert (index.counts["edge_picks"], index.counts["edges_picked"]) == (9, 2)
    assert {args[7] for args in model.Extension.rays} == {ei.SEL_TYPES["EDGE"]}
    assert model.SelectionManager.items == []
    assert {args[1] for args in model.Extension.asked} == {"EDGE"}


def test_an_edge_pick_that_finds_nothing_is_none() -> None:
    model, _log = _plate(through)
    index = ei.PartIndex(_Adapter(model), model, 7)

    assert index.pick_edge([1.0, 1.0, 10.0], 1e-5) is None
    assert index.counts["edges_picked"] == 0


def test_picking_stops_when_the_client_has_gone() -> None:
    from solidworks_mcp.adapters.solidworks import limits

    model, _log = _plate(through)
    index = ei.PartIndex(_Adapter(model), model, 7)
    limits.mark_client_gone("test")

    with pytest.raises(limits.OperationStopped, match="Stopped picking faces"):
        index.face_at(fp.point_on(model.bodies[0].faces[0]))
