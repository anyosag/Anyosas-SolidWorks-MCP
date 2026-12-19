"""The section by a plane, read through the COM calls, on fake prisms with known answers.

* a tube along Y, outer radius 10 and bore 6, 40 long: an annulus of
  pi (100 - 36) mm2, its radii 10 and 6 from the Y axis;
* a stepped shaft along Y, radius 10 below Y 20 and 5 above: one circle of
  each radius, the step's face never taken for the section;
* a slot along Z (two half circles r 3 joined by 8 mm lines): 48 + 9 pi;
* a rounded square (quarter arcs r 2 on a 20 x 20 square): 400 - (4 - pi) 4;
* an ellipse 6 x 2: 12 pi, from points (exact: false);
* an assembly of the tube and a shaft r 5.9 in its bore, and a block turned a
  quarter about Z.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import bodies as bd
from solidworks_mcp.adapters.solidworks import cross_section as cs
from solidworks_mcp.adapters.solidworks.clearance import InvalidRequest

from . import fake_sections as fs
from .fake_bodies import Harness
from .fake_interference import QUARTER_TURN_Z, Component

ANNULUS = math.pi * (100.0 - 36.0)
SLOT = 48.0 + 9.0 * math.pi


@pytest.fixture(autouse=True)
def _plain_com(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "solidworks_mcp.adapters.solidworks.io._dynamic",
        SimpleNamespace(Dispatch=lambda obj: obj),
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.sw_type_info.flagged", lambda obj, *_names: obj
    )


def _tube_lump(**kw: Any) -> fs.Lump:
    rings = (fs.round_ring(10.0), fs.round_ring(6.0, outer=False))
    return fs.Lump(rings, low=0.0, high=40.0, **kw)


def _tube() -> fs.World:
    world = fs.World()
    world.body("Tube", _tube_lump())
    world.add_plane("Section A", [0.0, 5.0, 0.0], [0.0, 1.0, 0.0])
    return world


def _cut(world: fs.World, **kw: Any) -> dict[str, Any]:
    return cs.cross_section(Harness(world), **kw)


def _loops(found: dict[str, Any]) -> list[dict[str, Any]]:
    return list(found["loops"])


# ---- parts ------------------------------------------------------------------------------


def test_a_tube_cut_square_is_an_annulus_with_two_radii() -> None:
    world = _tube()

    found = _cut(world, plane="Section A", axis=[0.0, 1.0, 0.0])

    assert found["net_area_mm2"] == pytest.approx(ANNULUS, abs=1e-6)
    assert found["check_ok"] is True and found["exact"] is True
    outer, bore = _loops(found)
    assert outer["area_mm2"] == pytest.approx(100.0 * math.pi, abs=1e-6)
    assert bore["area_mm2"] == pytest.approx(36.0 * math.pi, abs=1e-6)
    assert (outer["min_radius_mm"], outer["max_radius_mm"]) == pytest.approx((10, 10))
    assert (bore["min_radius_mm"], bore["max_radius_mm"]) == pytest.approx((6, 6))
    assert bore["hole"] is True and bore["inside"] == outer["id"] == "L1"
    assert outer["perimeter_mm"] == pytest.approx(20.0 * math.pi, abs=1e-6)
    assert outer["box_mm"] == pytest.approx([-10, 5, -10, 10, 5, 10], abs=1e-6)
    assert outer["edges"] == {"arc": 1}
    assert found["regions"] == [
        {
            "id": "R1",
            "body": "Tube",
            "area_mm2": pytest.approx(ANNULUS, abs=1e-6),
            "outer": "L1",
            "holes": ["L2"],
        }
    ]
    assert found["plane"] == {
        "name": "Section A",
        "origin_mm": [0.0, 5.0, 0.0],
        "normal": [0.0, 1.0, 0.0],
    }
    assert found["axis"] == {"point_mm": [0.0, 0.0, 0.0], "direction": [0.0, 1.0, 0.0]}
    assert (found["min_radius_mm"], found["max_radius_mm"]) == (6.0, 10.0)
    assert found["frame"] == "part" and found["bodies_cut"] == ["Tube"]
    assert (found["region_count"], found["loop_count"], found["hole_count"]) == (
        1,
        2,
        1,
    )
    # One cube; every boolean on copies (the fake refuses the part's own body).
    assert world.cubes == 1 and world.booleans == 1
    assert "CreateBodyFromBox3" in world.app.modeler.flagged


def test_the_normal_pointing_the_other_way_gives_the_same_section() -> None:
    found = _cut(_tube(), point_mm=[0.0, 30.0, 0.0], normal=[0.0, -1.0, 0.0])

    assert found["net_area_mm2"] == pytest.approx(ANNULUS, abs=1e-6)
    assert found["plane"]["name"] is None and found["check_ok"]


def test_the_outer_loop_by_size_when_solidworks_doesn_t_say() -> None:
    world = _tube()
    world.outer_unread = True

    found = _cut(world, plane="Section A")

    assert [loop["hole"] for loop in _loops(found)] == [False, True]
    assert _loops(found)[0]["area_mm2"] == pytest.approx(100 * math.pi, abs=1e-6)
    assert "min_radius_mm" not in found and found["axis"] is None


def test_a_stepped_shaft_and_the_face_of_its_step() -> None:
    world = fs.World()
    world.body(
        "Shaft",
        fs.Lump((fs.round_ring(10.0),), low=0.0, high=20.0),
        fs.Lump((fs.round_ring(5.0),), low=20.0, high=50.0),
    )

    thick = _cut(world, point_mm=[0, 10, 0], normal=[0, 1, 0], axis=[0, 1, 0])
    thin = _cut(world, point_mm=[0, 30, 0], normal=[0, 1, 0], axis=[0, 1, 0])

    # Above Y 10 the thin lump's bottom face (normal -Y, at Y 20) is parallel
    # to the plane but not on it.
    assert thick["loop_count"] == 1
    assert thick["net_area_mm2"] == pytest.approx(100.0 * math.pi, abs=1e-6)
    assert thick["max_radius_mm"] == pytest.approx(10.0)
    assert thin["net_area_mm2"] == pytest.approx(25.0 * math.pi, abs=1e-6)
    assert (thin["min_radius_mm"], thin["max_radius_mm"]) == pytest.approx((5, 5))


def _slot(world: fs.World) -> fs.World:
    world.body("Slot", fs.Lump((fs.obround(8.0, 3.0),), d=(0, 0, 1), high=5.0))
    return world


def _slot_cut(world: fs.World) -> dict[str, Any]:
    return _cut(world, point_mm=[0, 0, 2], normal=[0, 0, 1], axis=[0, 0, 1])


def _exact_slot(found: dict[str, Any]) -> None:
    """The slot came out exact: two lines, two half circles, 48 + 9 pi, 3 to 7 mm."""
    (loop,) = _loops(found)
    assert loop["edges"] == {"line": 2, "arc": 2} and loop["exact"] is True
    assert loop["area_mm2"] == pytest.approx(SLOT, abs=1e-6)
    assert loop["perimeter_mm"] == pytest.approx(16 + 6 * math.pi, abs=1e-6)
    assert (loop["min_radius_mm"], loop["max_radius_mm"]) == pytest.approx(
        (3.0, 7.0), abs=1e-9
    )
    assert found["check_ok"] is True and found["exact"] is True


def test_a_slot_s_half_circles_by_the_middle_on_the_edge() -> None:
    # Both ways round a half circle have its parameter range's angle: the
    # one whose middle IEdge.GetClosestPointOn finds on the edge is it.
    world = _slot(fs.World())

    _exact_slot(_slot_cut(world))
    assert world.evaluations == 0 and world.closest == 4


def test_the_live_slot_s_half_circle_that_read_as_a_curve() -> None:
    # SOLIDWORKS 2026 SP4.1 (the live probe, 2026-12-19): a half circle read
    # as a curve, and ICurve.Evaluate2 at GetCurveParams2's parameters gave
    # points off it. The fake does the same: its points there miss the edge.
    world = _slot(fs.World(curve_params="unit", circles_as_splines=True))
    half = fs.obround(8.0, 3.0).segs[3]
    edge = fs.Edge(world, half, world.bodies[0].lumps[0], 2.0, True)
    t0, t1 = edge.GetCurveParams2()[6:8]
    off = cs._point(Harness(world), edge.GetCurve(), "ICurve", (t0 + t1) / 2)
    assert off is not None and abs(math.dist(off[:2], (-4.0, 0.0)) - 3.0) > 1.0
    world.evaluations = 0

    _exact_slot(_slot_cut(world))


@pytest.mark.parametrize(
    ("switches", "read_by"),
    [
        ({"closest_untrimmed": True}, "edge"),
        ({"closest_fails": True, "edge_evaluate_fails": True}, "curve"),
        ({"circles_as_splines": True, "edge_evaluate_fails": True}, "end_params"),
        (
            {
                "circles_as_splines": True,
                "edge_evaluate_fails": True,
                "end_params_fail": True,
            },
            "reverse",
        ),
    ],
)
def test_a_half_circle_by_the_first_way_of_reading_it_that_follows_it(
    switches: dict[str, Any], read_by: str
) -> None:
    curve_params = "edge" if read_by == "curve" else "unit"
    world = _slot(fs.World(curve_params=curve_params, **switches))

    _exact_slot(_slot_cut(world))
    assert (world.edge_evaluations > 0) is (read_by == "edge")


def test_a_curved_edge_no_way_of_reading_follows_is_an_error() -> None:
    world = _slot(
        fs.World(
            curve_params="unit",
            circles_as_splines=True,
            edge_evaluate_fails=True,
            end_params_fail=True,
            reverse_fails=True,
        )
    )

    with pytest.raises(RuntimeError, match="neither ICurve.Evaluate2 nor"):
        _slot_cut(world)


def test_a_curve_whose_points_stop_coming_is_an_error() -> None:
    # IEdge.Evaluate2 fails, so the curve's own way is used, and its points stop.
    world = fs.World(evaluations_left=10, edge_evaluate_fails=True)
    world.body("Oval", fs.Lump((fs.Ring((fs.ellipse((0, 0), 6, 2),)),), high=10.0))

    with pytest.raises(RuntimeError, match="could not be read \\(Evaluate2\\)"):
        _cut(world, point_mm=[0, 5, 0], normal=[0, 1, 0])


def test_quarter_arcs_need_no_point() -> None:
    r, s = 2.0, 20.0
    ring = fs.Ring(
        (
            fs.line((r, 0), (s - r, 0)),
            fs.arc((s - r, r), r, -math.pi / 2, 0.0),
            fs.line((s, r), (s, s - r)),
            fs.arc((s - r, s - r), r, 0.0, math.pi / 2),
            fs.line((s - r, s), (r, s)),
            fs.arc((r, s - r), r, math.pi / 2, math.pi),
            fs.line((0, s - r), (0, r)),
            fs.arc((r, r), r, math.pi, 3 * math.pi / 2),
        )
    )
    world = fs.World()
    world.body("Plate", fs.Lump((ring,), d=(1, 0, 0), u=(0, 1, 0), high=3.0))

    found = _cut(world, point_mm=[1, 0, 0], normal=[1, 0, 0])

    assert found["net_area_mm2"] == pytest.approx(s * s - (4 - math.pi) * r * r)
    assert found["check_ok"] and found["exact"]
    assert world.evaluations == 0 and world.closest == 0


def test_arc_parameters_that_aren_t_angles() -> None:
    world = _slot(fs.World(spans_not_angles=True))

    _exact_slot(_slot_cut(world))


def test_an_ellipse_comes_from_points_and_says_so() -> None:
    world = fs.World()
    world.body("Oval", fs.Lump((fs.Ring((fs.ellipse((0, 0), 6, 2),)),), high=10.0))

    found = _cut(world, point_mm=[0, 5, 0], normal=[0, 1, 0], axis=[0, 1, 0])

    (loop,) = _loops(found)
    assert found["exact"] is False and loop["exact"] is False
    assert loop["edges"] == {"curve": 1}
    assert loop["area_mm2"] == pytest.approx(12 * math.pi, rel=1e-6)
    assert found["net_area_mm2"] == pytest.approx(12 * math.pi, abs=1e-6)
    assert found["check_ok"] is True
    assert (loop["min_radius_mm"], loop["max_radius_mm"]) == pytest.approx(
        (2.0, 6.0), rel=1e-6
    )
    # Ramanujan's second approximation, good to about 1e-9 here.
    h = ((6.0 - 2.0) / (6.0 + 2.0)) ** 2
    perimeter = math.pi * 8.0 * (1 + 3 * h / (10 + math.sqrt(4 - 3 * h)))
    assert loop["perimeter_mm"] == pytest.approx(perimeter, rel=1e-6)
    # Three to check the way of reading it (the edge's, tried first), then
    # every point; none taken off the curve.
    assert world.edge_evaluations == cs.CURVE_SAMPLES + 4
    assert world.evaluations == 0


def test_loops_from_points_and_solidworks_area_need_only_agree_to_a_thousandth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = fs.World()
    world.body("Oval", fs.Lump((fs.Ring((fs.ellipse((0, 0), 6, 2),)),), high=10.0))
    exact = 12 * math.pi / 1e6

    def area(close: float) -> Any:
        return lambda self: exact * close

    monkeypatch.setattr(fs.Face, "GetArea", area(1 - 3.4e-4))
    near = _cut(world, point_mm=[0, 5, 0], normal=[0, 1, 0])
    monkeypatch.setattr(fs.Face, "GetArea", area(1 - 2e-3))
    far = _cut(world, point_mm=[0, 5, 0], normal=[0, 1, 0])

    # The live oblique tube: SolidWorks' area 3.4e-4 off, the loops 2e-7.
    assert near["check_ok"] is True and far["check_ok"] is False
    assert near["loops_net_mm2"] == pytest.approx(12 * math.pi, rel=1e-6)


@pytest.mark.parametrize("shuffle", [True, False])
def test_without_a_circle_s_params_its_points_make_the_circle(shuffle: bool) -> None:
    world = _tube()
    world.circle_params_fail = True
    world.shuffle = shuffle

    found = _cut(world, plane="Section A", axis=[0, 1, 0])

    assert found["net_area_mm2"] == pytest.approx(ANNULUS, abs=1e-6)
    outer, bore = _loops(found)
    assert outer["edges"] == {"arc": 1} and found["exact"] is True
    assert outer["area_mm2"] == pytest.approx(100 * math.pi, abs=1e-6)
    assert (bore["min_radius_mm"], bore["max_radius_mm"]) == pytest.approx((6, 6))
    assert found["check_ok"] is True


def test_half_circles_read_backwards_as_points_make_the_slot() -> None:
    # Without CircleParams each half circle is read as points from its
    # parameters' start; the edge runs the other way, so they are turned,
    # then found to lie on one circle each.
    world = _slot(fs.World(circle_params_fail=True, shuffle=False))

    _exact_slot(_slot_cut(world))


def test_numbers_that_aren_t_are_none() -> None:
    assert cs._numbers(("a", "b", "c"), 3) is None
    assert cs._numbers((1, 2), 3) is None
    assert cs._numbers((1, 2, 3), 3) == [1.0, 2.0, 3.0]


def test_without_solidworks_area_the_loops_give_it() -> None:
    world = _tube()
    world.area_fails = True

    found = _cut(world, plane="Section A")

    assert found["net_area_mm2"] == pytest.approx(ANNULUS, abs=1e-6)
    assert found["check_mm2"] == 0.0


def test_bodies_the_plane_misses_are_not_cut() -> None:
    world = _tube()
    world.body("Far", fs.Lump((fs.rectangle(0, 0, 5, 5),), low=100.0, high=110.0))

    found = _cut(world, plane="Section A")

    assert found["bodies_checked"] == 2 and found["bodies_cut"] == ["Tube"]
    assert world.booleans == 1


def test_a_plane_that_cuts_nothing() -> None:
    world = _tube()

    found = _cut(world, point_mm=[0, 100, 0], normal=[0, 1, 0])

    assert found["regions"] == [] and found["net_area_mm2"] == 0.0
    assert found["check_ok"] and world.cubes == 0


def test_named_bodies_only() -> None:
    world = _tube()
    world.body("Plug", fs.Lump((fs.round_ring(3.0),), low=0.0, high=40.0))

    both = _cut(world, plane="Section A")
    one = _cut(world, plane="Section A", include=["Plug"])

    assert both["bodies_cut"] == ["Tube", "Plug"]
    assert one["bodies_cut"] == ["Plug"]
    assert one["net_area_mm2"] == pytest.approx(9 * math.pi, abs=1e-6)
    # The plug lies in the bore: its circle is inside the bore's.
    plug = next(loop for loop in _loops(both) if loop["region"] == "R2")
    assert plug["inside"] == "L2"


@pytest.mark.parametrize(
    ("kw", "error", "fragment"),
    [
        ({"plane": "Nowhere"}, LookupError, "Plane not found: Nowhere"),
        (
            {"plane": "Section A", "include": ["Lid"]},
            LookupError,
            "Body\\(ies\\) not found: Lid",
        ),
        (
            {"plane": "Section A", "include": ["Tube", "Tube"]},
            InvalidRequest,
            "names one twice",
        ),
        ({"plane": "Section A", "normal": [0, 1, 0]}, InvalidRequest, "not both"),
    ],
)
def test_a_request_that_can_t_be_met(
    kw: dict[str, Any], error: type, fragment: str
) -> None:
    with pytest.raises(error, match=fragment):
        _cut(_tube(), **kw)


def _boolean_raises(world: fs.World) -> None:
    world.boolean_error = RuntimeError("kernel")


def _code(world: fs.World) -> None:
    world.code = 530


def _no_body(world: fs.World) -> None:
    world.bodies.clear()


@pytest.mark.parametrize(
    ("setup", "fragment"),
    [
        (lambda w: setattr(w, "copy_fails", True), "Copy gave nothing for Tube"),
        (_boolean_raises, "Operations2 \\(common\\) failed on Tube: kernel"),
        (_code, "gave error code 530"),
        (lambda w: setattr(w, "faces_fail", True), "faces could not be read"),
        (lambda w: setattr(w, "loops_fail", True), "gave no loops"),
        (lambda w: setattr(w, "curve_fails", True), "edge of the section could not"),
        (lambda w: setattr(w, "box_fails", True), "box could not be read"),
        (_no_body, "part has no solid body"),
    ],
)
def test_a_read_that_fails_is_an_error(setup: Any, fragment: str) -> None:
    world = _tube()
    setup(world)

    with pytest.raises(RuntimeError, match=fragment):
        _cut(world, plane="Section A")


def test_a_half_circle_needs_no_point_read_off_it() -> None:
    world = _slot(fs.World(evaluate_fails=True, edge_evaluate_fails=True))

    _exact_slot(_slot_cut(world))


def test_a_loop_with_no_edges_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs.Loop, "GetEdges", lambda self: ())

    with pytest.raises(RuntimeError, match="gave no edges"):
        _cut(_tube(), plane="Section A")


def test_a_face_whose_normal_or_nearest_point_doesn_t_read_is_passed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_point(self: fs.Face, *_xyz: float) -> Any:
        return None

    monkeypatch.setattr(fs.Face, "GetClosestPointOn", no_point)

    assert _cut(_tube(), plane="Section A")["regions"] == []


def test_a_face_without_a_normal_is_passed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = fs.World.faces

    def faces(self: fs.World, lump: fs.Lump, low: float, high: float) -> Any:
        made = original(self, lump, low, high)
        for face in made:
            face.Normal = None
        return made

    monkeypatch.setattr(fs.World, "faces", faces)

    assert _cut(_tube(), plane="Section A")["regions"] == []


# ---- the reply ---------------------------------------------------------------------------


def _square_region(name: str, size: float, area: float | None = None) -> cs.Region:
    from solidworks_mcp.adapters.solidworks import section_geometry as sg

    c = [(0.0, 0.0), (size, 0.0), (size, size), (0.0, size)]
    pieces = [sg.line(a, b) for a, b in zip(c, c[1:] + c[:1], strict=True)]
    return cs.Region(name, area, [cs.Outline(True, pieces)])


def test_a_reply_lists_the_largest_regions_first_and_flags_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solidworks_mcp.adapters.solidworks import section_geometry as sg

    monkeypatch.setattr(cs, "MAX_LISTED", 2)
    plane = sg.Plane.through((0, 0, 0), (0, 0, 1))
    regions = [
        _square_region("small", 1.0),
        _square_region("big", 10.0, area=90.0),
        _square_region("middle", 5.0),
        cs.Region("empty", None, [cs.Outline(True, [])]),
    ]

    found = cs.section_reply({"name": None}, plane, None, regions, "part", 4)

    assert [r["body"] for r in found["regions"]] == ["big", "middle"]
    assert (found["region_count"], found["loop_count"]) == (3, 3)
    assert found["net_area_mm2"] == pytest.approx(116.0)
    assert found["check_mm2"] == pytest.approx(10.0)
    assert found["check_ok"] is False


def test_the_operation_never_touches_the_document_s_bodies() -> None:
    world = _tube()

    _cut(world, plane="Section A")

    assert all(not body.temp and not body.consumed for body in world.bodies)
    assert world.booleans == 1 and world.copies >= 2


# ---- assemblies ----------------------------------------------------------------------------


def _assembly() -> fs.World:
    world = fs.World(doc_type=2)
    tube = fs.Body(world, "", [_tube_lump()])
    shaft = fs.Body(world, "", [fs.Lump((fs.round_ring(5.9),), low=-10.0, high=60.0)])
    block = fs.Body(
        world, "", [fs.Lump((fs.rectangle(0, 0, 20, 4),), low=0.0, high=30.0)]
    )
    world.top = [
        Component(world, "Tube-1", [tube], origin_mm=(100.0, 0.0, 0.0)),
        Component(world, "Shaft-1", [shaft], origin_mm=(100.0, 0.0, 0.0)),
        Component(
            world,
            "Holder-1",
            children=[
                Component(
                    world,
                    "Holder-1/Block-1",
                    [block],
                    origin_mm=(0.0, 0.0, 50.0),
                    rows=QUARTER_TURN_Z,
                )
            ],
        ),
    ]
    return world


def test_an_assembly_s_section_is_in_its_coordinates() -> None:
    world = _assembly()

    found = _cut(
        world,
        point_mm=[0, 30, 0],
        normal=[0, 1, 0],
        axis=[0, 1, 0],
        axis_point_mm=[100, 0, 0],
        assembly=True,
    )

    assert found["frame"] == "assembly"
    regions = {r["body"]: r for r in found["regions"]}
    assert set(regions) == {"Tube-1", "Shaft-1"}
    assert regions["Tube-1"]["area_mm2"] == pytest.approx(ANNULUS, abs=1e-6)
    assert regions["Shaft-1"]["area_mm2"] == pytest.approx(5.9**2 * math.pi, abs=1e-6)
    loops = {loop["id"]: loop for loop in found["loops"]}
    bore = loops[regions["Tube-1"]["holes"][0]]
    shaft = loops[regions["Shaft-1"]["outer"]]
    assert shaft["inside"] == bore["id"]
    assert bore["min_radius_mm"] - shaft["max_radius_mm"] == pytest.approx(0.1)
    assert shaft["box_mm"][0] == pytest.approx(94.1)
    assert found["bodies_checked"] == 3


def test_a_turned_component_is_cut_where_it_is() -> None:
    # The block's Y (its sweep) runs along the assembly's -X after a quarter
    # turn about Z, so a plane square to X cuts its 20 x 4 profile.
    world = _assembly()

    found = _cut(
        world,
        point_mm=[-10, 0, 0],
        normal=[-1, 0, 0],
        include=["Block-1"],
        assembly=True,
    )

    assert found["bodies_cut"] == ["Holder-1/Block-1"]
    assert found["net_area_mm2"] == pytest.approx(80.0)
    (loop,) = found["loops"]
    assert loop["box_mm"][2] == pytest.approx(46.0) and loop["box_mm"][5] == 50.0


@pytest.mark.parametrize(
    ("change", "error", "fragment"),
    [
        (
            lambda w: None,
            LookupError,
            "Component\\(s\\) not found: Pump-1. The assembly's part components: "
            "Tube-1, Shaft-1, Holder-1/Block-1",
        ),
        (
            lambda w: setattr(w.top[0], "bodies_error", RuntimeError("x")),
            RuntimeError,
            "the bodies of Tube-1 could not be read. Resolve it",
        ),
        (
            lambda w: setattr(w.model, "GetComponents", lambda top: None),
            RuntimeError,
            "the assembly's components could not be read",
        ),
    ],
)
def test_an_assembly_that_can_t_be_read(
    change: Any, error: type, fragment: str
) -> None:
    world = _assembly()
    change(world)
    include = ["Pump-1"] if error is LookupError else None

    with pytest.raises(error, match=fragment):
        _cut(
            world, point_mm=[0, 5, 0], normal=[0, 1, 0], include=include, assembly=True
        )


def test_an_assembly_without_bodies() -> None:
    world = fs.World(doc_type=2)
    world.top = [Component(world, "Empty-1", [], state=2)]

    with pytest.raises(RuntimeError, match="assembly has no part component with"):
        _cut(world, point_mm=[0, 5, 0], normal=[0, 1, 0], assembly=True)


def test_a_placed_copy_that_fails_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs.Body, "ApplyTransform", lambda self, xform: False)

    with pytest.raises(RuntimeError, match="could not be copied into place"):
        _cut(_assembly(), point_mm=[0, 30, 0], normal=[0, 1, 0], assembly=True)


def test_a_body_whose_placed_box_doesn_t_read_is_boxed_after_placing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solidworks_mcp.adapters.solidworks import interference

    original = interference._read_part

    def unboxed(*args: Any) -> Any:
        part = original(*args)
        for body in part.bodies:
            body.box = None
        return part

    monkeypatch.setattr(interference, "_read_part", unboxed)

    found = _cut(_assembly(), point_mm=[0, 30, 0], normal=[0, 1, 0], assembly=True)

    assert found["net_area_mm2"] == pytest.approx(ANNULUS + 5.9**2 * math.pi)


def test_an_operation_error_code_with_no_piece_is_nothing_left() -> None:
    world = _tube()
    world.code = bd.NO_INTERSECT

    assert _cut(world, plane="Section A")["regions"] == []
