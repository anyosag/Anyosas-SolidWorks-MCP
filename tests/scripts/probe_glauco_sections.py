"""Check ``cross_section`` live: sections of scratch parts whose answers are known.

The GlauCO session (an airless pump, 2026-12) sliced STL files in Python for
its sections, and a shortcut it took first gave a wrong reading.
``cross_section`` reads them from SolidWorks instead, on temporary bodies
(``adapters/solidworks/cross_section.py``). What only SolidWorks can confirm:
the cube on one side of the plane (``CreateBodyFromBox3``) and its
intersection with copies of the bodies (``Operations2``), which faces of
what is left lie on the plane (``IFace2.Normal``, ``GetClosestPointOn``),
``IFace2.GetArea`` and ``GetLoops``, ``ILoop2.IsOuter`` and ``GetEdges``,
``IEdge.GetCurveParams2`` (an arc's parameter range is its angle),
``ICurve.CircleParams``, ``IEdge.GetClosestPointOn`` (which way a half
circle runs) and ``Evaluate2`` (points along an ellipse).

Checks, in order (``--only`` takes these names, comma-separated):

``tube``
    A tube revolved about Y: radii 10 and 6, Y 0 to 40. Cut square at Y 20:
    an annulus of pi (100 - 36) = 201.062 mm2, the bore a hole inside the
    outer circle, radii 10 and 6 from the Y axis, ``exact``. The same with
    the normal -Y, and by Top Plane, which the tube rests on (its base).
    A plane at Y 40 with the normal +Y touches it from the other side:
    nothing. A plane through (0, 20, 0) square to [0, 1, 1] cuts two
    ellipses, 201.062 x sqrt 2 = 284.345 mm2: the loops, read from points
    (``exact: false``), within 1e-5 of it; SolidWorks' own area within 0.1%
    (it was 3.4e-4 off on the first run). The part's features and volume
    are the same afterwards.
``shaft``
    A stepped shaft revolved about Y: radius 10 for Y 0 to 20, 5 for 20 to
    50. At Y 10 one circle of 100 pi mm2, radii 10; at Y 35 one of 25 pi;
    Front Plane, through its axis: the stepped outline, lines only,
    700 mm2, 0 to 10 from the Y axis.
``arcs``
    On Front, each extruded 5 mm both ways: a slot (half circles r 3 with
    8 mm between their centres: 48 + 9 pi = 76.274 mm2) and, apart from it,
    a circular segment (an arc of 120 degrees r 10 about (20, 0) and its
    chord: 61.418 mm2). Front Plane cuts two regions: a half circle's way
    round is the one whose middle ``IEdge.GetClosestPointOn`` finds on it,
    the 120 degree arc's its parameter range; 3 to 7 and 25 to 30 mm from
    the Z axis. On the first run (2026-12-19) one half circle read as a
    curve and ``ICurve.Evaluate2`` at ``GetCurveParams2``'s parameters gave
    points off it (area 47.85, 0.51 to 7.25 mm from the axis). Live, the
    check also records each section edge's raw reads (``edge_reads``): its
    kind, its parameters, which middle is on it, and whether each way of
    reading points along it (``ICurve.Evaluate2`` and ``IEdge.Evaluate2``
    at ``GetCurveParams2``'s range, the curve's ``GetEndParams`` and
    ``ReverseEvaluate``) follows it.
``assembly``
    The tube and a pin of radius 5.9 (Y -5 to 45) inserted at (100, 0, 0).
    Cut at Y 20, the axis Y through (100, 0, 0): the annulus and the pin's
    disc (34.81 pi mm2) in assembly coordinates, the pin's circle inside the
    bore with 0.1 mm between them; with ``include`` the pin alone. The
    assembly's features are the same afterwards.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes is under the run folder with the
``GlaucoSectionsProbe_`` prefix, and only those are closed (nothing saved
that isn't the probe's) and deleted. It drives SolidWorks only with
``--live``; ``--dry-run`` runs the checks on ``MockSolidWorksAdapter``, whose
bodies are boxes, so its expectations fail by design: only ``error`` there is
a fault of the probe.

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_sections.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_sections.py --live --only tube,arcs
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_sections.py --dry-run
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import cross_section, section_geometry


def _load_speed_probe() -> Any:
    """``probe_speed_plan.py``, loaded from its file beside this one."""
    name = "probe_speed_plan"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().with_name("probe_speed_plan.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Can't load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


speed = _load_speed_probe()
Check = speed.Check
CheckFailed = speed.CheckFailed

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_sections_probe"
PREFIX = "GlaucoSectionsProbe_"
TAG = "glauco-sections-probe"

#: The tube: radii 10 and 6, Y 0 to 40 (its profile on Front, about Y).
TUBE_PROFILE = [(6.0, 0.0), (10.0, 0.0), (10.0, 40.0), (6.0, 40.0)]
TUBE_MM2 = math.pi * (100.0 - 36.0)
#: The stepped shaft: radius 10 for Y 0 to 20, 5 for Y 20 to 50.
SHAFT_PROFILE = [
    (0.0, 0.0),
    (10.0, 0.0),
    (10.0, 20.0),
    (5.0, 20.0),
    (5.0, 50.0),
    (0.0, 50.0),
]
SHAFT_OUTLINE_MM2 = 2 * (10.0 * 20.0 + 5.0 * 30.0)
#: The pin: radius 5.9, Y -5 to 45.
PIN_PROFILE = [(0.0, -5.0), (5.9, -5.0), (5.9, 45.0), (0.0, 45.0)]
PIN_MM2 = math.pi * 5.9**2
#: The slot: half circles r 3 about (-4, 0) and (4, 0).
SLOT_MM2 = 48.0 + 9.0 * math.pi
#: The segment: an arc r 10 about (20, 0) from -60 to 60 degrees, and its chord.
SEGMENT_HALF_CHORD = 10.0 * math.sin(math.radians(60.0))
SEGMENT_MM2 = 50.0 * (2.0 * math.pi / 3.0 - math.sin(2.0 * math.pi / 3.0))
#: How close (share) an exact answer must come; one read from points (the
#: first live run's ellipses came within 2e-7); and SolidWorks' own area of
#: a face bounded by ellipses (3.4e-4 off on that run).
EXACT = 1e-6
FROM_POINTS = 1e-5
AGREE = 1e-3


def _relative(a: Any, b: float, share: float = EXACT) -> bool:
    return speed._relative(a, b, share)


def _close(a: Any, b: float, tolerance: float = 1e-4) -> bool:
    return speed._close(a, b, tolerance)


def _brief(data: dict[str, Any]) -> dict[str, Any]:
    """What a section's measurements keep: the totals and each loop."""
    keys = ("area_mm2", "hole", "inside", "min_radius_mm", "max_radius_mm", "edges")
    return {
        "net_area_mm2": data.get("net_area_mm2"),
        "check_mm2": data.get("check_mm2"),
        "exact": data.get("exact"),
        "loops": [
            {k: loop.get(k) for k in ("id", *keys) if k in loop}
            for loop in data.get("loops") or []
        ],
    }


async def section(p: Any, r: Any, label: str, args: dict[str, Any]) -> dict[str, Any]:
    """``cross_section`` with ``args``, which must succeed; its ``data``, measured."""
    reply = await p.ok("cross_section", args)
    data = reply.get("data") or {}
    r.measure(label, _brief(data))
    r.time(f"{label}_server_s", reply.get("server_time_s"))
    if reply.get("warning"):
        r.note(f"{label}: {reply['warning']}")
    return data


def _loops(data: dict[str, Any]) -> list[dict[str, Any]]:
    return list(data.get("loops") or [])


def _radii(loop: dict[str, Any]) -> tuple[Any, Any]:
    return loop.get("min_radius_mm"), loop.get("max_radius_mm")


async def revolved(
    p: Any, label: str, profile: list[tuple[float, float]], top: float
) -> Path:
    """A new part: ``profile`` (a closed polygon on Front) revolved about the Y axis."""
    path = await p.new_part(label)
    await p.ok("create_sketch", {"plane": "Front"})
    for a, b in zip(profile, profile[1:] + profile[:1], strict=True):
        await p.ok("add_line", {"x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1]})
    await p.ok("add_centerline", {"x1": 0.0, "y1": -10.0, "x2": 0.0, "y2": top})
    await p.ok("exit_sketch")
    await p.ok("create_revolve", {"angle": 360.0})
    await p.save_in_place()
    return path


async def state(p: Any) -> dict[str, Any]:
    """What the section must leave as it was: the features and the volume."""
    return {"features": await p.feature_names(), "volume_mm3": await p.volume()}


# ---- tube --------------------------------------------------------------------------


async def check_tube(p: Any, r: Any) -> None:
    await revolved(p, "tube", TUBE_PROFILE, 50.0)
    before = await state(p)

    square = await section(
        p, r, "square", {"point_mm": [0, 20, 0], "normal": "y", "axis": "y"}
    )
    r.expect(
        "cut square at Y 20: an annulus of pi (100 - 36) mm2",
        _relative(square.get("net_area_mm2"), TUBE_MM2),
        square.get("net_area_mm2"),
        round(TUBE_MM2, 6),
    )
    loops = _loops(square)
    outer = next((loop for loop in loops if not loop.get("hole")), {})
    bore = next((loop for loop in loops if loop.get("hole")), {})
    r.expect(
        "two circles: the outer one and the bore, a hole inside it",
        len(loops) == 2
        and bore.get("inside") == outer.get("id")
        and outer.get("edges") == {"arc": 1}
        and bore.get("edges") == {"arc": 1},
        [
            (loop.get("id"), loop.get("hole"), loop.get("inside"), loop.get("edges"))
            for loop in loops
        ],
    )
    r.expect(
        "the circles' areas: 100 pi and 36 pi",
        _relative(outer.get("area_mm2"), 100 * math.pi)
        and _relative(bore.get("area_mm2"), 36 * math.pi),
        (outer.get("area_mm2"), bore.get("area_mm2")),
    )
    r.expect(
        "radii from the Y axis: 10 and 10, 6 and 6",
        all(_close(v, 10.0) for v in _radii(outer))
        and all(_close(v, 6.0) for v in _radii(bore)),
        (_radii(outer), _radii(bore)),
    )
    r.expect(
        "exact, and the loops agree with SolidWorks' face area",
        square.get("exact") is True and square.get("check_ok") is True,
        (square.get("exact"), square.get("check_mm2")),
    )

    flipped = await section(p, r, "flipped", {"point_mm": [0, 20, 0], "normal": "-y"})
    r.expect(
        "the normal -Y gives the same annulus",
        _relative(flipped.get("net_area_mm2"), TUBE_MM2),
        flipped.get("net_area_mm2"),
    )
    resting = await section(p, r, "resting", {"plane": "Top Plane"})
    r.expect(
        "Top Plane, which the tube rests on: its base, the same annulus",
        _relative(resting.get("net_area_mm2"), TUBE_MM2)
        and (resting.get("plane") or {}).get("name") == "Top Plane",
        (resting.get("net_area_mm2"), resting.get("plane")),
    )
    touching = await section(p, r, "touching", {"point_mm": [0, 40, 0], "normal": "y"})
    r.expect(
        "a plane at Y 40 touching it from the other side cuts nothing",
        touching.get("region_count") == 0,
        touching.get("region_count"),
    )

    oblique = await section(
        p, r, "oblique", {"point_mm": [0, 20, 0], "normal": [0, 1, 1]}
    )
    slanted = TUBE_MM2 * math.sqrt(2.0)
    r.expect(
        "a plane square to [0, 1, 1]: the loops give the annulus times sqrt 2",
        _relative(oblique.get("loops_net_mm2"), slanted, FROM_POINTS),
        oblique.get("loops_net_mm2"),
        round(slanted, 6),
    )
    # SolidWorks' own area of a face bounded by ellipses was 3.4e-4 off on
    # the first live run (284.246429 for 284.344508): only within 0.1%.
    r.expect(
        "SolidWorks' area of it (net_area_mm2) within 0.1% of the annulus times sqrt 2",
        _relative(oblique.get("net_area_mm2"), slanted, AGREE),
        oblique.get("net_area_mm2"),
        round(slanted, 6),
    )
    ellipses = _loops(oblique)
    r.expect(
        "two ellipses read from points, pi a b each",
        len(ellipses) == 2
        and oblique.get("exact") is False
        and _relative(
            ellipses[0].get("area_mm2"), 100 * math.pi * math.sqrt(2.0), FROM_POINTS
        )
        and _relative(
            ellipses[1].get("area_mm2"), 36 * math.pi * math.sqrt(2.0), FROM_POINTS
        ),
        [(loop.get("area_mm2"), loop.get("edges")) for loop in ellipses],
    )
    r.expect(
        "the loops and SolidWorks' area within 0.1% (check_ok)",
        oblique.get("check_ok") is True,
        oblique.get("check_mm2"),
    )

    after = await state(p)
    r.expect(
        "the part's features and volume are as they were",
        after == before,
        {"before": before, "after": after},
    )


# ---- shaft -------------------------------------------------------------------------


async def check_shaft(p: Any, r: Any) -> None:
    await revolved(p, "shaft", SHAFT_PROFILE, 60.0)
    for label, y, radius in (("thick", 10.0, 10.0), ("thin", 35.0, 5.0)):
        data = await section(
            p, r, label, {"point_mm": [0, y, 0], "normal": "y", "axis": "y"}
        )
        loops = _loops(data)
        r.expect(
            f"at Y {y:g}: one circle of radius {radius:g}, its area pi r^2",
            len(loops) == 1
            and _relative(data.get("net_area_mm2"), math.pi * radius**2)
            and all(_close(v, radius) for v in _radii(loops[0])),
            (data.get("net_area_mm2"), [_radii(loop) for loop in loops]),
        )
    outline = await section(p, r, "outline", {"plane": "Front Plane", "axis": "y"})
    loops = _loops(outline)
    first = loops[0] if loops else {}
    r.expect(
        "Front Plane through the axis: the stepped outline of 700 mm2, lines only",
        len(loops) == 1
        and _relative(outline.get("net_area_mm2"), SHAFT_OUTLINE_MM2)
        and set(first.get("edges") or {}) == {"line"},
        (outline.get("net_area_mm2"), first.get("edges")),
    )
    r.expect(
        "0 to 10 mm from the Y axis, which runs through it",
        _close(first.get("min_radius_mm"), 0.0)
        and _close(first.get("max_radius_mm"), 10.0),
        _radii(first),
    )
    r.expect(
        "its box: X -10 to 10, Y 0 to 50, on Z 0",
        all(
            _close(a, b)
            for a, b in zip(
                first.get("box_mm") or [], [-10, 0, 0, 10, 50, 0], strict=False
            )
        )
        and len(first.get("box_mm") or []) == 6,
        first.get("box_mm"),
    )


# ---- arcs --------------------------------------------------------------------------


async def check_arcs(p: Any, r: Any) -> None:
    await p.new_part("arcs")
    await p.ok("create_sketch", {"plane": "Front"})
    for line in (((-4.0, -3.0), (4.0, -3.0)), ((4.0, 3.0), (-4.0, 3.0))):
        (x1, y1), (x2, y2) = line
        await p.ok("add_line", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})
    for cx, start, end in ((4.0, -3.0, 3.0), (-4.0, 3.0, -3.0)):
        await p.ok(
            "add_arc",
            {
                "center_x": cx,
                "center_y": 0.0,
                "start_x": cx,
                "start_y": start,
                "end_x": cx,
                "end_y": end,
            },
        )
    await p.ok("exit_sketch")
    await p.ok("create_extrusion", {"depth": 10.0, "both_directions": True})
    await p.ok("create_sketch", {"plane": "Front"})
    h = SEGMENT_HALF_CHORD
    await p.ok(
        "add_arc",
        {
            "center_x": 20.0,
            "center_y": 0.0,
            "start_x": 25.0,
            "start_y": -h,
            "end_x": 25.0,
            "end_y": h,
        },
    )
    await p.ok("add_line", {"x1": 25.0, "y1": h, "x2": 25.0, "y2": -h})
    await p.ok("exit_sketch")
    await p.ok("create_extrusion", {"depth": 10.0, "both_directions": True})
    await p.save_in_place()

    data = await section(p, r, "front", {"plane": "Front Plane", "axis": "z"})
    regions = list(data.get("regions") or [])
    loops = {loop.get("id"): loop for loop in _loops(data)}
    areas = sorted(float(reg.get("area_mm2") or 0.0) for reg in regions)
    r.expect(
        "two regions: the slot and the segment",
        len(regions) == 2
        and _relative(areas[1] if len(areas) > 1 else None, SLOT_MM2)
        and _relative(areas[0] if areas else None, SEGMENT_MM2),
        areas,
        [round(SEGMENT_MM2, 6), round(SLOT_MM2, 6)],
    )
    slot = (
        next(
            (
                loops.get(reg.get("outer"))
                for reg in regions
                if _relative(reg.get("area_mm2"), SLOT_MM2)
            ),
            None,
        )
        or {}
    )
    segment = (
        next(
            (
                loops.get(reg.get("outer"))
                for reg in regions
                if _relative(reg.get("area_mm2"), SEGMENT_MM2)
            ),
            None,
        )
        or {}
    )
    r.expect(
        "the slot: two lines, two half circles, exactly 48 + 9 pi, perimeter 16 + 6 pi",
        slot.get("edges") == {"line": 2, "arc": 2}
        and slot.get("exact") is True
        and _relative(slot.get("area_mm2"), SLOT_MM2)
        and _relative(slot.get("perimeter_mm"), 16 + 6 * math.pi),
        {k: slot.get(k) for k in ("edges", "exact", "area_mm2", "perimeter_mm")},
    )
    r.expect(
        "the segment: an arc and its chord, exactly",
        segment.get("edges") == {"arc": 1, "line": 1}
        and segment.get("exact") is True
        and _relative(segment.get("area_mm2"), SEGMENT_MM2),
        {k: segment.get(k) for k in ("edges", "exact", "area_mm2")},
    )
    r.expect(
        "radii from the Z axis: the slot 3 to 7, the segment 25 to 30",
        _close(slot.get("min_radius_mm"), 3.0)
        and _close(slot.get("max_radius_mm"), 7.0)
        and _close(segment.get("min_radius_mm"), 25.0)
        and _close(segment.get("max_radius_mm"), 30.0),
        (_radii(slot), _radii(segment)),
    )
    r.expect(
        "exact, and the loops agree with SolidWorks' face areas",
        data.get("exact") is True and data.get("check_ok") is True,
        (data.get("exact"), data.get("check_mm2")),
    )
    if p.live:
        # For the record: what each way of reading the section's edges gives
        # (the first live run's half circle read as a curve whose points at
        # GetCurveParams2's parameters missed it).
        reads = p.raw("edge_reads", lambda: edge_reads(p.adapter, "Front Plane"))
        r.measure("edge_reads", reads)
        for k, row in enumerate(reads):
            ways = ", ".join(
                f"{label} {'follows' if value.get('follows') else 'misses'}"
                for label, value in row.items()
                if isinstance(value, dict) and "follows" in value
            )
            r.note(
                f"edge {k}: IsCircle {row.get('is_circle')}, read as "
                f"{row.get('read_as')}; middles on it {row.get('middles_on_edge')}; "
                f"{ways}"
            )


# ---- what the edges read (live only) ------------------------------------------------


def edge_reads(adapter: Any, plane: str) -> list[dict[str, Any]]:
    """Every edge of the section by ``plane``: each way of reading it, raw."""
    from solidworks_mcp.adapters.solidworks import bodies, plane_volume
    from solidworks_mcp.adapters.solidworks.com_utils import as_list
    from solidworks_mcp.adapters.solidworks.raw_dispatch import call

    model = adapter.currentModel
    origin, normal, _name = plane_volume.named_plane(adapter, model, plane)
    flat = section_geometry.Plane.through([c * 1000.0 for c in origin], normal)
    solids = cross_section.part_solids(adapter, model, None)
    boxes = [s.box_m for s in solids if s.box_m]
    union = [min(b[k] for b in boxes) for k in range(3)] + [
        max(b[k + 3] for b in boxes) for k in range(3)
    ]
    size, foot = plane_volume.cube_size_m(union, origin, normal)
    cube = plane_volume.half_space(
        adapter,
        plane_volume._modeler(adapter),
        bodies._math_utility(adapter),
        foot,
        normal,
        1.0,
        size,
    )
    rows = []
    for solid in solids:
        pieces, _code, _error = bodies.boolean(
            adapter,
            solid.copy(),
            bodies.temp_copy(adapter, cube),
            bodies.BODY_INTERSECT,
        )
        for piece in pieces:
            for face in cross_section.section_faces(adapter, piece, origin, normal):
                for loop in as_list(call(face, "IFace2", "GetLoops")):
                    for edge in as_list(call(loop, "ILoop2", "GetEdges")):
                        rows.append(_edge_row(adapter, edge, flat))
    return rows


def _edge_row(adapter: Any, edge: Any, flat: Any) -> dict[str, Any]:
    """One edge's raw reads: its kind, parameters, circle, and each way of reading points."""
    from solidworks_mcp.adapters.solidworks.raw_dispatch import call

    cs = cross_section
    row: dict[str, Any] = {}

    def read(label: str, fn: Any) -> Any:
        try:
            value = fn()
        except Exception as exc:  # noqa: BLE001 - a probe records what failed
            row[label] = f"{type(exc).__name__}: {exc}"
            return None
        row[label] = list(value) if isinstance(value, tuple) else value
        return value

    curve = call(edge, "IEdge", "GetCurve")
    params = [float(v) for v in call(edge, "IEdge", "GetCurveParams2")]
    row["params"] = params
    read("is_line", lambda: call(curve, "ICurve", "IsLine"))
    read("is_circle", lambda: call(curve, "ICurve", "IsCircle"))
    held = read("circle_params", lambda: call(curve, "ICurve", "CircleParams"))
    ends = (cs._mm(params[0:3]), cs._mm(params[3:6]))
    t0, t1 = params[6], params[7]
    ways = {
        "ICurve.Evaluate2 at GetCurveParams2": ("ICurve", curve, (t0, t1)),
        "IEdge.Evaluate2 at GetCurveParams2": ("IEdge", edge, (t0, t1)),
        "ICurve.Evaluate2 at GetEndParams": (
            "ICurve",
            curve,
            read("GetEndParams", lambda: cs._end_params(adapter, curve)),
        ),
        "ICurve.Evaluate2 at ReverseEvaluate": (
            "ICurve",
            curve,
            read("ReverseEvaluate", lambda: cs._reverse_params(adapter, curve, ends)),
        ),
    }
    for label, (interface, handle, span) in ways.items():
        if not span:
            continue
        a, b = span
        points = [
            cs._point(adapter, handle, interface, a + (b - a) * share)
            for share in (0.0, 0.5, 1.0)
        ]
        follows = None not in points and (
            min(
                max(math.dist(points[0], ends[0]), math.dist(points[2], ends[1])),
                max(math.dist(points[0], ends[1]), math.dist(points[2], ends[0])),
            )
            <= cs._ON_EDGE_MM
            and cs._on_edge(adapter, edge, points[1]) is not False
        )
        row[label] = {"points_mm": points, "follows": follows}
    if isinstance(held, tuple | list) and len(held) >= 7:
        center = flat.flat(cs._mm(held[0:3]))
        candidates = section_geometry.middles(
            center, abs(float(held[6])) * 1000.0, flat.flat(ends[0]), flat.flat(ends[1])
        )
        row["middles_on_edge"] = [
            cs._on_edge(adapter, edge, flat.solid(m)) for m in candidates
        ]
    piece, exact = cs.read_edge(adapter, edge, flat)
    row["read_as"] = f"{piece.kind} (exact {exact})"
    return row


# ---- assembly ----------------------------------------------------------------------


async def check_assembly(p: Any, r: Any) -> None:
    parts = {}
    for label, profile, top in (
        ("tube_part", TUBE_PROFILE, 50.0),
        ("pin", PIN_PROFILE, 55.0),
    ):
        parts[label] = await revolved(p, label, profile, top)
        await p.ok("close_model", {})
    await p.new_assembly("assembly")
    names = {}
    for label, path in parts.items():
        placed = await p.ok(
            "insert_component", {"file_path": str(path), "x": 100.0, "y": 0.0, "z": 0.0}
        )
        names[label] = (placed.get("component") or {}).get("component")
    await p.save_in_place()
    r.measure("components", names)
    before = await p.feature_names()

    cut = {
        "point_mm": [0, 20, 0],
        "normal": "y",
        "axis": "y",
        "axis_point_mm": [100, 0, 0],
    }
    data = await section(p, r, "both", cut)
    regions = {str(reg.get("body")): reg for reg in data.get("regions") or []}
    loops = {loop.get("id"): loop for loop in _loops(data)}
    tube = regions.get(str(names.get("tube_part")), {})
    pin = regions.get(str(names.get("pin")), {})
    r.expect(
        "the tube's annulus and the pin's disc, in assembly coordinates",
        data.get("frame") == "assembly"
        and _relative(tube.get("area_mm2"), TUBE_MM2)
        and _relative(pin.get("area_mm2"), PIN_MM2),
        {name: reg.get("area_mm2") for name, reg in regions.items()},
    )
    bore = loops.get((tube.get("holes") or [None])[0]) or {}
    disc = loops.get(pin.get("outer")) or {}
    r.expect(
        "the pin's circle is inside the bore, 0.1 mm from it",
        disc.get("inside") == bore.get("id")
        and _close(
            (bore.get("min_radius_mm") or 0.0) - (disc.get("max_radius_mm") or 0.0), 0.1
        ),
        (disc.get("inside"), _radii(bore), _radii(disc)),
    )
    r.expect(
        "the pin's circle is at X 94.1 to 105.9",
        _close((disc.get("box_mm") or [None])[0], 94.1)
        and _close((disc.get("box_mm") or [None] * 4)[3], 105.9),
        disc.get("box_mm"),
    )
    alone = await section(p, r, "pin_only", {**cut, "include": [names.get("pin")]})
    r.expect(
        "include: the pin alone",
        alone.get("bodies_cut") == [names.get("pin")]
        and _relative(alone.get("net_area_mm2"), PIN_MM2),
        (alone.get("bodies_cut"), alone.get("net_area_mm2")),
    )
    after = await p.feature_names()
    r.expect("the assembly's features are as they were", after == before, after)


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "tube",
            check_tube,
            "an annulus, its radii and its bore; touching planes; ellipses from points",
            (
                "create_part",
                "create_sketch",
                "add_line",
                "add_centerline",
                "exit_sketch",
                "create_revolve",
                "cross_section",
            ),
            ("GlaucoSectionsProbe_tube.SLDPRT",),
            1.0,
        ),
        Check(
            "shaft",
            check_shaft,
            "a stepped shaft: one circle each side of the step; its outline through the axis",
            (
                "create_part",
                "create_sketch",
                "add_line",
                "add_centerline",
                "exit_sketch",
                "create_revolve",
                "cross_section",
            ),
            ("GlaucoSectionsProbe_shaft.SLDPRT",),
            1.0,
        ),
        Check(
            "arcs",
            check_arcs,
            "half circles by a point at their middle, a 120 degree arc by its parameters",
            (
                "create_part",
                "create_sketch",
                "add_line",
                "add_arc",
                "exit_sketch",
                "create_extrusion",
                "cross_section",
            ),
            ("GlaucoSectionsProbe_arcs.SLDPRT",),
            1.0,
        ),
        Check(
            "assembly",
            check_assembly,
            "components cut in assembly coordinates; nesting across them; include",
            (
                "create_part",
                "create_sketch",
                "add_line",
                "add_centerline",
                "exit_sketch",
                "create_revolve",
                "close_model",
                "create_assembly",
                "insert_component",
                "cross_section",
            ),
            (
                "GlaucoSectionsProbe_tube_part.SLDPRT",
                "GlaucoSectionsProbe_pin.SLDPRT",
                "GlaucoSectionsProbe_assembly.SLDASM",
            ),
            2.0,
        ),
    )
}

MEMBERS = (
    (cross_section, "cross_section"),
    (cross_section, "CURVE_SAMPLES"),
    (cross_section, "part_solids"),
    (cross_section, "section_faces"),
    (cross_section, "read_edge"),
    (cross_section, "_point"),
    (cross_section, "_on_edge"),
    (cross_section, "_end_params"),
    (cross_section, "_reverse_params"),
    (cross_section, "_mm"),
    (cross_section, "_ON_EDGE_MM"),
    (section_geometry, "arc_sweep"),
    (section_geometry, "middles"),
    (section_geometry, "measure_loop"),
)

COM_MEMBERS = {
    "IModeler": ("CreateBodyFromBox3",),
    "IBody2": (
        "Copy",
        "ApplyTransform",
        "Operations2",
        "GetFaces",
        "GetMassProperties",
    ),
    "IFace2": ("GetArea", "GetLoops", "GetClosestPointOn"),
    "ILoop2": ("IsOuter", "GetEdges"),
    "IEdge": ("GetCurve", "GetCurveParams2", "Evaluate2", "GetClosestPointOn"),
    "ICurve": ("IsLine", "IsCircle", "Evaluate2", "GetEndParams", "ReverseEvaluate"),
}

GLAUCO_SECTIONS = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="cross_section on scratch parts with known sections",
    checks=CHECKS,
    members=MEMBERS,
    com_members=COM_MEMBERS,
)


def main(argv: list[str] | None = None) -> int:
    """Run the probe: live only with ``--live``, on the mock with ``--dry-run``."""
    args = list(sys.argv[1:] if argv is None else argv)
    live = "--live" in args
    args = [arg for arg in args if arg != "--live"]
    if not live and "--dry-run" not in args and not {"-h", "--help"} & set(args):
        print(
            f"[{TAG}] this drives the running SolidWorks: pass --live (with the "
            "user's OK and nothing else driving it), or --dry-run for the mock"
        )
        return 2
    return speed.main(args, GLAUCO_SECTIONS)


if __name__ == "__main__":
    raise SystemExit(main())
