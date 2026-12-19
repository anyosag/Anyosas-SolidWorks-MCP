"""A cross-section of the active part or assembly at a plane, for ``cross_section``.

The GlauCO session (an airless pump, 2026-12) sliced STL files in Python to
get sections, and a shortcut it took first gave a wrong reading. This reads
the section from SolidWorks' own geometry, on temporary bodies only:

* the plane: a reference plane by name (``plane_volume.named_plane``), or a
  point and a normal;
* the solid bodies: a part's (``GetBodies2``, or those named), or each part
  component's in an assembly, copied into the assembly's coordinates by its
  ``Transform2`` (``interference``'s reading; a hidden component counts, a
  suppressed one doesn't);
* a temporary cube on the side the normal points to, one face on the plane
  (``plane_volume.half_space``: ``IModeler.CreateBodyFromBox3``, then moved
  by its centre of mass), and a copy of each body whose box crosses the
  plane intersected with a copy of it (``IBody2.Operations2``,
  ``SWBODYINTERSECT``), so the bodies of the document are never touched;
* the faces of what that leaves which lie on the plane are the section:
  ``IFace2.Normal`` along the plane's normal and ``GetClosestPointOn`` (from
  the plane's point) on the plane. A shoulder facing the plane from further
  up is parallel but not on it. Each face's area (``IFace2.GetArea``) and
  loops (``GetLoops``, ``ILoop2.IsOuter``, ``ILoop2.GetEdges``);
* each edge: ``IEdge.GetCurve`` and ``GetCurveParams2`` (its ends, then its
  parameter range). A line (``ICurve.IsLine``) by its ends. A circle
  (``IsCircle``, ``CircleParams``: centre, axis, radius) by its centre,
  radius and ends, the way round being the one whose angle is the parameter
  range (a circle's parameter is its angle: the live probe's 120 degree arc
  came out exact). Both ways of a half circle are; there the way whose
  middle ``IEdge.GetClosestPointOn`` finds on the edge. Any other edge by
  points along it (``Evaluate2``), from the first way of reading them whose
  ends are the edge's and whose middle is on it (``_reader``): the live
  probe's slot had a half circle that read as a curve, and
  ``ICurve.Evaluate2`` at ``GetCurveParams2``'s parameters gave points off
  it (the rerun found that true of every edge; ``IEdge.Evaluate2`` at the
  same range followed each, so it is tried first). Points that all lie on
  one circle make that circle, exactly
  (``section_geometry.as_arc``).

``section_geometry`` measures the loops; the reply compares their areas with
SolidWorks' face areas (``check_mm2``). Those are exact for faces bounded by
lines and arcs; for the ellipses of an oblique cut through a tube SolidWorks'
area was 3.4e-4 off and the loops' 2e-7, so loops read from points need only
agree to 0.1% (``check_ok``). A body that touches the plane from
the normal's side counts with the face it rests on; one that touches it
from the other side doesn't. Bodies that overlap each count their own
section, so their shared area counts twice in ``net_area_mm2``.

The calls on faces, loops, edges and curves go through ``raw_dispatch.call``.
Nothing is added to the document and nothing is selected.
``tests/scripts/probe_glauco_sections.py`` checks these calls live on
scratch parts with known sections.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from . import limits
from .bodies import (
    BODY_INTERSECT,
    _box_m,
    _math_utility,
    boolean,
    find_bodies,
    solid_bodies,
    temp_copy,
)
from .clearance import InvalidRequest
from .com_utils import as_list
from .com_utils import attempt as _attempt
from .placement import unit_vector
from .plane_volume import _modeler, check_plane, cube_size_m, half_space, named_plane
from .raw_dispatch import call
from .section_geometry import (
    Axis,
    LoopFacts,
    Piece,
    Plane,
    Vec,
    arc,
    arc_sweep,
    as_arc,
    circle,
    crosses,
    curve,
    line,
    measure_loop,
    middles,
    nest,
)

#: Points read along an edge that is neither a line nor a circle (even, so
#: every other one gives the Richardson estimate).
CURVE_SAMPLES = 128
#: The most regions, and the most loops, a reply lists (largest first).
MAX_LISTED = 100
#: |cos| between a face's normal and the plane's above which they are parallel.
_PARALLEL = 1.0 - 1e-7
#: How far (m) from the plane a section face's nearest point may lie.
_ON_PLANE_M = 1e-7
#: Ends closer than this (mm) make an edge closed (a whole circle).
_CLOSED_MM = 1e-6
#: How far (mm) a point read off an edge may lie from where it belongs (on
#: the edge, at its ends) and still be trusted.
_ON_EDGE_MM = 1e-4
#: How far apart (a share of the net area) the loops and SolidWorks' face
#: areas may be: exact loops; loops with edges read from points. SolidWorks'
#: own area of a face bounded by ellipses was 3.4e-4 off (the oblique tube
#: of the live probe, 2026-12-19), the loops 2e-7.
_AGREE_EXACT = 1e-7
_AGREE_FROM_POINTS = 1e-3
#: ``swBodyOperationError_e`` codes of an intersection that leaves nothing:
#: no error, no intersection, disjoint bodies, an empty result.
_NOTHING_LEFT = frozenset({0, 1067, 5, 6})


def _r(value: float) -> float:
    return round(float(value), 6) + 0.0


def _mm(values: Sequence[Any]) -> tuple[float, float, float]:
    return (
        float(values[0]) * 1000.0,
        float(values[1]) * 1000.0,
        float(values[2]) * 1000.0,
    )


def _numbers(value: Any, size: int) -> list[float] | None:
    """``value`` as at least ``size`` floats, or None."""
    items = as_list(value)
    if len(items) < size:
        return None
    try:
        return [float(v) for v in items]
    except (TypeError, ValueError):
        return None


# ---- the reply ------------------------------------------------------------------------


@dataclass
class Outline:
    """One loop of a section face, as read.

    Attributes:
        outer: ``ILoop2.IsOuter``; None when it didn't read.
        pieces: Its edges.
        exact: False when an edge was read less than exactly.
    """

    outer: bool | None
    pieces: list[Piece]
    exact: bool = True


@dataclass
class Region:
    """One face of the section.

    Attributes:
        body: The body (part) or component (assembly) it is a section of.
        area_mm2: SolidWorks' area of the face; None: from its loops.
        outlines: Its loops.
    """

    body: str
    area_mm2: float | None
    outlines: list[Outline]


def _outer_first(
    loops: list[tuple[Outline, LoopFacts]],
) -> list[tuple[Outline, LoopFacts]]:
    """The loop SolidWorks calls outer (the largest one so marked, or of all) first, then the holes by size."""
    marked = [k for k, (outline, _f) in enumerate(loops) if outline.outer]
    pool = marked or list(range(len(loops)))
    outer = max(pool, key=lambda k: loops[k][1].area)
    holes = sorted(
        (k for k in range(len(loops)) if k != outer), key=lambda k: -loops[k][1].area
    )
    return [loops[outer]] + [loops[k] for k in holes]


def _from_loops(loops: list[tuple[Outline, LoopFacts]]) -> float:
    """A region's area from its loops: the outer one less the holes."""
    return loops[0][1].area - sum(facts.area for _o, facts in loops[1:])


def section_reply(
    plane_info: dict[str, Any],
    plane: Plane,
    axis: Axis | None,
    regions: list[Region],
    frame: str,
    checked: int,
) -> dict[str, Any]:
    """The ``cross_section`` reply from the faces read (or the mock's polygons).

    Args:
        plane_info: ``name``, ``origin_mm`` and ``normal``, as given back.
        plane: The section plane.
        axis: The axis for the radii, or None.
        regions: The section's faces.
        frame: ``part`` or ``assembly``: whose coordinates.
        checked: How many bodies were considered.

    Returns:
        dict[str, Any]: See ``cross_section``.
    """
    measured: list[tuple[Region, list[tuple[Outline, LoopFacts]]]] = []
    for region in regions:
        limits.check("measuring the section's loops")
        loops = [
            (outline, measure_loop(outline.pieces, plane, axis, outline.exact))
            for outline in region.outlines
            if outline.pieces
        ]
        if loops:
            measured.append((region, _outer_first(loops)))

    def size(item: tuple[Region, list[tuple[Outline, LoopFacts]]]) -> float:
        region, loops = item
        return region.area_mm2 if region.area_mm2 is not None else _from_loops(loops)

    measured.sort(key=lambda item: -size(item))
    facts = [f for _region, loops in measured for _o, f in loops]
    parents = nest(facts)
    ids = [f"L{k}" for k in range(1, len(facts) + 1)]
    regions_out: list[dict[str, Any]] = []
    loops_out: list[dict[str, Any]] = []
    net = from_loops = 0.0
    for number, (region, loops) in enumerate(measured, start=1):
        rid, first = f"R{number}", len(loops_out)
        area = size((region, loops))
        net += area
        from_loops += _from_loops(loops)
        for position, (_outline, loop) in enumerate(loops):
            k = len(loops_out)
            entry: dict[str, Any] = {
                "id": ids[k],
                "region": rid,
                "hole": position > 0,
                "inside": None if parents[k] is None else ids[parents[k]],
                "area_mm2": _r(loop.area),
                "perimeter_mm": _r(loop.perimeter),
                "box_mm": [_r(v) for v in loop.box],
            }
            if loop.radii is not None:
                entry["min_radius_mm"] = _r(loop.radii[0])
                entry["max_radius_mm"] = _r(loop.radii[1])
            entry["edges"] = dict(loop.kinds)
            entry["exact"] = loop.exact
            loops_out.append(entry)
        regions_out.append(
            {
                "id": rid,
                "body": region.body,
                "area_mm2": _r(area),
                "outer": ids[first],
                "holes": ids[first + 1 : len(loops_out)],
            }
        )
    exact = all(f.exact for f in facts)
    check = from_loops - net
    tolerance = max(1e-6, (_AGREE_EXACT if exact else _AGREE_FROM_POINTS) * abs(net))
    data: dict[str, Any] = {
        "plane": plane_info,
        "axis": None
        if axis is None
        else {
            "point_mm": [_r(v) for v in axis.point],
            "direction": [_r(v) for v in axis.direction],
        },
        "frame": frame,
        "net_area_mm2": _r(net),
        "region_count": len(regions_out),
        "loop_count": len(loops_out),
        "hole_count": sum(len(region["holes"]) for region in regions_out),
        "regions": regions_out[:MAX_LISTED],
        "loops": loops_out[:MAX_LISTED],
        "loops_net_mm2": _r(from_loops),
        "check_mm2": _r(check),
        "check_ok": abs(check) <= tolerance,
        "exact": exact,
        "bodies_checked": checked,
        "bodies_cut": list(dict.fromkeys(region.body for region, _l in measured)),
    }
    radii = [f.radii for f in facts if f.radii is not None]
    if radii:
        data["min_radius_mm"] = _r(min(r[0] for r in radii))
        data["max_radius_mm"] = _r(max(r[1] for r in radii))
    return data


# ---- COM: edges, loops, faces -----------------------------------------------------------


def _is(adapter: Any, curve_handle: Any, name: str) -> bool:
    return bool(_attempt(adapter, lambda: call(curve_handle, "ICurve", name), False))


def _point(adapter: Any, handle: Any, interface: str, t: float) -> Vec | None:
    """``Evaluate2(t, 0)`` of an ``ICurve`` or an ``IEdge``: its point at ``t``, mm."""
    values = _numbers(
        _attempt(adapter, lambda: call(handle, interface, "Evaluate2", float(t), 0)),
        3,
    )
    return None if values is None else _mm(values[:3])


def _on_edge(adapter: Any, edge: Any, point: Vec) -> bool | None:
    """Whether ``point`` (mm) lies on the edge (``IEdge.GetClosestPointOn``); None when unread."""
    x, y, z = (c / 1000.0 for c in point)
    near = _numbers(
        _attempt(adapter, lambda: call(edge, "IEdge", "GetClosestPointOn", x, y, z)), 3
    )
    if near is None:
        return None
    return math.dist(_mm(near[:3]), point) <= _ON_EDGE_MM


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _end_params(adapter: Any, curve_handle: Any) -> tuple[float, float] | None:
    """``ICurve.GetEndParams``: the curve's own parameters at its ends, or None."""
    from .io import _byref_bool, _byref_double

    start, end = _byref_double(), _byref_double()
    found = _attempt(
        adapter,
        lambda: call(
            curve_handle,
            "ICurve",
            "GetEndParams",
            start,
            end,
            _byref_bool(),
            _byref_bool(),
        ),
    )
    values = [getattr(v, "value", None) for v in (start, end)]
    if not found or not all(_number(v) for v in values) or values[0] == values[1]:
        return None
    return float(values[0]), float(values[1])


def _reverse_params(
    adapter: Any, curve_handle: Any, ends: tuple[Vec, Vec]
) -> tuple[float, float] | None:
    """``ICurve.ReverseEvaluate`` at the edge's ends: the curve's parameters there, or None."""
    found = []
    for point in ends:
        at = [c / 1000.0 for c in point]
        t = _attempt(
            adapter,
            lambda at=at: call(curve_handle, "ICurve", "ReverseEvaluate", *at),
        )
        if not _number(t):
            return None
        found.append(float(t))
    return (found[0], found[1]) if found[0] != found[1] else None


#: A way to read a point a share (0 to 1) of the way along an edge, mm.
Reader = Callable[[float], Vec | None]


def _readers(
    adapter: Any,
    edge: Any,
    curve_handle: Any,
    t0: float,
    t1: float,
    ends: tuple[Vec, Vec],
) -> Iterator[Reader]:
    """Ways to read points along the edge, the likeliest first.

    ``GetCurveParams2``'s range on the edge (``IEdge.Evaluate2``) and on the
    curve (``ICurve.Evaluate2``); the curve's own range
    (``ICurve.GetEndParams``), and the curve's parameters at the edge's ends
    (``ICurve.ReverseEvaluate``), each on the curve. Live on SOLIDWORKS 2026
    SP4.1 the edge's way followed every section edge and the curve's way at
    the same range missed every one, lines included, so the edge's comes
    first.
    """

    def along(handle: Any, interface: str, a: float, b: float) -> Reader:
        return lambda share: _point(adapter, handle, interface, a + (b - a) * share)

    yield along(edge, "IEdge", t0, t1)
    yield along(curve_handle, "ICurve", t0, t1)
    for span in (
        lambda: _end_params(adapter, curve_handle),
        lambda: _reverse_params(adapter, curve_handle, ends),
    ):
        found = span()
        if found is not None:
            yield along(curve_handle, "ICurve", *found)


def _reader(
    adapter: Any,
    edge: Any,
    curve_handle: Any,
    t0: float,
    t1: float,
    ends: tuple[Vec, Vec],
) -> Reader | None:
    """The first way whose two ends are the edge's ends and whose middle lies on the edge.

    On SOLIDWORKS 2026 SP4.1 a half circle of a slot's section read as a curve,
    and ``ICurve.Evaluate2`` at ``GetCurveParams2``'s parameters gave points
    off it (0.5 to 7.25 mm from the slot's axis, where its edges run 3 to 7):
    a parameter range is checked before it is trusted.
    """
    start, end = ends
    for at in _readers(adapter, edge, curve_handle, t0, t1, ends):
        limits.check("finding how to read a curved edge")
        first, middle, last = at(0.0), at(0.5), at(1.0)
        if first is None or middle is None or last is None:
            continue
        apart = min(
            max(math.dist(first, start), math.dist(last, end)),
            max(math.dist(first, end), math.dist(last, start)),
        )
        if apart > _ON_EDGE_MM or _on_edge(adapter, edge, middle) is False:
            continue
        return at
    return None


def _side(
    adapter: Any,
    edge: Any,
    plane: Plane,
    center: tuple[float, float],
    radius: float,
    ends: tuple[tuple[float, float], tuple[float, float]],
) -> float | None:
    """An arc's sweep from which of the two arcs' middles lies on the edge, or None.

    ``IEdge.GetClosestPointOn`` from each middle: the edge's own middle is on
    it; the other arc's is not (its nearest point is an end). Only one may
    be.
    """
    start, end = ends
    candidates = middles(center, radius, start, end)
    found = [_on_edge(adapter, edge, plane.solid(m)) for m in candidates]
    if found.count(True) != 1 or None in found:
        return None
    return arc_sweep(center, start, end, None, candidates[found.index(True)])


def _sampled(
    adapter: Any,
    edge: Any,
    curve_handle: Any,
    plane: Plane,
    ends: tuple[Vec, Vec],
    t0: float,
    t1: float,
) -> tuple[Piece, bool]:
    """An edge by points along it, SolidWorks' ends kept; an arc when they lie on one circle.

    Raises:
        RuntimeError: No way of reading points follows the edge.
    """
    at = _reader(adapter, edge, curve_handle, t0, t1, ends)
    if at is None:
        raise RuntimeError(
            "Points along a curved edge of the section could not be read: neither "
            "ICurve.Evaluate2 nor IEdge.Evaluate2 at its parameters, nor the "
            "curve's own (GetEndParams, ReverseEvaluate), reached its ends."
        )
    points = []
    for i in range(CURVE_SAMPLES + 1):
        limits.check("reading points along a curved edge")
        point = at(i / CURVE_SAMPLES)
        if point is None:
            raise RuntimeError(
                "Points along a curved edge of the section could not be read "
                "(Evaluate2)."
            )
        points.append(plane.flat(point))
    start, end = plane.flat(ends[0]), plane.flat(ends[1])
    if math.dist(points[0], start) + math.dist(points[-1], end) > math.dist(
        points[0], end
    ) + math.dist(points[-1], start):
        start, end = end, start
    points[0], points[-1] = start, end
    round_piece = as_arc(points)
    if round_piece is not None:
        return round_piece, True
    return curve(points), False


def read_edge(adapter: Any, edge: Any, plane: Plane) -> tuple[Piece, bool]:
    """One edge of a section loop as a :class:`Piece`, and whether it was read exactly.

    A circle's way round from its start to its end: the one whose angle is
    the parameter range; for a half circle (both are), the one whose middle
    lies on the edge (:func:`_side`); failing that, the one through a
    point read at the middle of the edge (:func:`_reader`). Anything else,
    or a circle none of those settles, is read by points
    (:func:`_sampled`).

    Raises:
        RuntimeError: Its curve or parameters could not be read, or no
            points along it could.
    """
    curve_handle = _attempt(adapter, lambda: call(edge, "IEdge", "GetCurve"))
    params = _numbers(
        _attempt(adapter, lambda: call(edge, "IEdge", "GetCurveParams2")), 8
    )
    if curve_handle is None or params is None:
        raise RuntimeError(
            "An edge of the section could not be read (IEdge.GetCurve, "
            "GetCurveParams2)."
        )
    ends = (_mm(params[0:3]), _mm(params[3:6]))
    start, end = plane.flat(ends[0]), plane.flat(ends[1])
    t0, t1 = params[6], params[7]
    if _is(adapter, curve_handle, "IsLine"):
        return line(start, end), True
    if _is(adapter, curve_handle, "IsCircle"):
        held = _numbers(
            _attempt(adapter, lambda: call(curve_handle, "ICurve", "CircleParams")), 7
        )
        if held is not None:
            center, radius = plane.flat(_mm(held[0:3])), abs(held[6]) * 1000.0
            if math.dist(start, end) <= _CLOSED_MM:
                return circle(center, radius, start), True
            span = abs(t1 - t0)
            sweep = arc_sweep(
                center, start, end, span if 0.0 < span <= 2 * math.pi + 1e-9 else None
            )
            if sweep is None:
                sweep = _side(adapter, edge, plane, center, radius, (start, end))
            if sweep is None:
                at = _reader(adapter, edge, curve_handle, t0, t1, ends)
                middle = at(0.5) if at is not None else None
                if middle is not None:
                    flat = plane.flat(middle)
                    if abs(math.dist(flat, center) - radius) <= _ON_EDGE_MM:
                        sweep = arc_sweep(center, start, end, None, flat)
            if sweep is not None:
                return arc(center, radius, start, end, sweep), True
    return _sampled(adapter, edge, curve_handle, plane, ends, t0, t1)


def read_region(adapter: Any, body: str, face: Any, plane: Plane) -> Region:
    """A section face: its area and its loops.

    Raises:
        RuntimeError: It has no loops, or a loop no edges.
    """
    area = _attempt(adapter, lambda: call(face, "IFace2", "GetArea"))
    loops = as_list(_attempt(adapter, lambda: call(face, "IFace2", "GetLoops")))
    if not loops:
        raise RuntimeError(f"A section face of {body} gave no loops (IFace2.GetLoops).")
    outlines = []
    for loop in loops:
        limits.check(f"reading the section of {body}")
        outer = _attempt(adapter, lambda lp=loop: call(lp, "ILoop2", "IsOuter"))
        edges = as_list(
            _attempt(adapter, lambda lp=loop: call(lp, "ILoop2", "GetEdges"))
        )
        if not edges:
            raise RuntimeError(
                f"A loop of the section of {body} gave no edges (ILoop2.GetEdges)."
            )
        read = [read_edge(adapter, edge, plane) for edge in edges]
        outlines.append(
            Outline(
                outer if isinstance(outer, bool) else None,
                [piece for piece, _sure in read],
                all(sure for _piece, sure in read),
            )
        )
    known = (
        float(area) * 1e6
        if isinstance(area, int | float) and not isinstance(area, bool)
        else None
    )
    return Region(body, known, outlines)


def section_faces(
    adapter: Any, piece: Any, origin_m: Sequence[float], normal: Sequence[float]
) -> list[Any]:
    """The faces of ``piece`` that lie on the plane.

    Raises:
        RuntimeError: The piece's faces could not be read.
    """
    faces = as_list(_attempt(adapter, lambda: call(piece, "IBody2", "GetFaces")))
    if not faces:
        raise RuntimeError("The section's faces could not be read (IBody2.GetFaces).")
    found = []
    for face in faces:
        limits.check("finding the section's faces")
        facing = _numbers(
            _attempt(adapter, lambda f=face: call(f, "IFace2", "Normal")), 3
        )
        if facing is None:
            continue
        length = math.sqrt(sum(c * c for c in facing[:3]))
        if length < 1e-12:
            continue  # not planar: IFace2.Normal is [0, 0, 0]
        cos = sum(a * b for a, b in zip(facing[:3], normal, strict=True)) / length
        if abs(cos) < _PARALLEL:
            continue
        near = _numbers(
            _attempt(
                adapter,
                lambda f=face: call(
                    f, "IFace2", "GetClosestPointOn", *(float(c) for c in origin_m)
                ),
            ),
            3,
        )
        if near is None:
            continue
        height = sum((near[k] - float(origin_m[k])) * normal[k] for k in range(3))
        if abs(height) <= _ON_PLANE_M:
            found.append(face)
    return found


# ---- COM: the bodies ---------------------------------------------------------------------


@dataclass
class Solid:
    """A body to cut: its name, its box (m) in the frame, and how to copy it there."""

    name: str
    box_m: list[float] | None
    copy: Callable[[], Any]


def part_solids(adapter: Any, model: Any, include: Sequence[str] | None) -> list[Solid]:
    """The part's solid bodies, or those named.

    Raises:
        LookupError: A body isn't in the part.
    """
    if include:
        found = find_bodies(adapter, model, list(include))
        chosen = [(name, found[name]) for name in include]
    else:
        chosen = solid_bodies(adapter, model)
    return [
        Solid(name, _box_m(adapter, body), lambda b=body: temp_copy(adapter, b))
        for name, body in chosen
    ]


def _named(asked: str, name: str) -> bool:
    """Whether ``asked`` names the component ``name`` (``sub-1/part-1`` or ``part-1``)."""
    return name == asked or name.endswith(f"/{asked}")


def assembly_solids(
    adapter: Any, model: Any, include: Sequence[str] | None
) -> list[Solid]:
    """Every part component's solid bodies, in the assembly's coordinates; or those named.

    Raises:
        LookupError: A component asked for isn't in the assembly.
        RuntimeError: The components or a component's bodies can't be read
            (a lightweight component's aren't loaded).
    """
    from .. import sw_type_info
    from . import interference

    assembly = sw_type_info.flagged(model, "IAssemblyDoc")
    try:
        found = interference._part_components(adapter, assembly, False)
    except interference.Unreadable as exc:
        raise RuntimeError(f"The section could not be read: {exc}.") from exc
    if include:
        names = [name for name, _c, _s in found]
        missing = [w for w in include if not any(_named(w, n) for n in names)]
        if missing:
            raise LookupError(
                f"Component(s) not found: {', '.join(missing)}. The assembly's "
                f"part components: {', '.join(names) or 'none'}."
            )
        found = [f for f in found if any(_named(w, f[0]) for w in include)]
    utility = interference._Utility(adapter)

    def placed(body: Any) -> Any:
        """The body's copy in the assembly (made once), copied again."""
        try:
            return temp_copy(adapter, body.placed(adapter, utility))
        except interference.Unreadable as exc:
            raise RuntimeError(f"The section could not be read: {exc}.") from exc

    solids = []
    for name, component, state in found:
        limits.check("reading the assembly's bodies")
        try:
            part = interference._read_part(adapter, name, component, state, False)
        except interference.Unreadable as exc:
            raise RuntimeError(
                f"The section could not be read: {exc}. Resolve it "
                "(set_component_state) and try again."
            ) from exc
        for body in part.bodies:
            box = body.box
            if box is None:
                box = _box_m(adapter, placed(body))
            solids.append(Solid(name, box, lambda b=body: placed(b)))
    return solids


def cut_regions(
    adapter: Any,
    solids: Sequence[Solid],
    origin_m: Sequence[float],
    normal: Sequence[float],
    plane: Plane,
) -> list[Region]:
    """The section faces of ``solids``, from copies intersected with the cube above the plane.

    Raises:
        RuntimeError: The cube or a copy couldn't be made, or an
            intersection failed.
    """
    boxes = [s.box_m for s in solids]
    union = [min(b[k] for b in boxes if b) for k in range(3)] + [
        max(b[k + 3] for b in boxes if b) for k in range(3)
    ]
    size, foot = cube_size_m(union, origin_m, normal)
    cube = half_space(
        adapter, _modeler(adapter), _math_utility(adapter), foot, normal, 1.0, size
    )
    regions: list[Region] = []
    for solid in solids:
        limits.check(f"cutting {solid.name} at the plane")
        target, tool = solid.copy(), temp_copy(adapter, cube)
        if target is None or tool is None:
            raise RuntimeError(f"IBody2.Copy gave nothing for {solid.name}.")
        pieces, code, error = boolean(adapter, target, tool, BODY_INTERSECT)
        if error is not None:
            raise RuntimeError(
                f"IBody2.Operations2 (common) failed on {solid.name}: {error}"
            )
        if not pieces and code is not None and code not in _NOTHING_LEFT:
            raise RuntimeError(
                f"Cutting {solid.name} at the plane gave error code {code} "
                "(IBody2.Operations2)."
            )
        for piece in pieces:
            for face in section_faces(adapter, piece, origin_m, normal):
                regions.append(read_region(adapter, solid.name, face, plane))
    return regions


def cross_section(
    adapter: Any,
    plane: str | None = None,
    point_mm: Sequence[float] | None = None,
    normal: Sequence[float] | None = None,
    axis: Sequence[float] | None = None,
    axis_point_mm: Sequence[float] | None = None,
    include: Sequence[str] | None = None,
    assembly: bool = False,
) -> dict[str, Any]:
    """The section of the active part (or assembly) by a plane.

    Args:
        adapter: A connected adapter with the document as ``currentModel``.
        plane: A reference plane's name, or None with ``point_mm`` and ``normal``.
        point_mm: A point on the plane, mm.
        normal: The plane's normal.
        axis: The direction of the axis for the radii, or None.
        axis_point_mm: A point on that axis, mm (the origin by default).
        include: Only these bodies (part) or components (assembly).
        assembly: The active document is an assembly.

    Returns:
        dict[str, Any]: ``plane``, ``axis``, ``frame``, ``net_area_mm2``,
        ``regions`` (``id``, ``body``, ``area_mm2``, ``outer``, ``holes``),
        ``loops`` (``id``, ``region``, ``hole``, ``inside``, ``area_mm2``,
        ``perimeter_mm``, ``box_mm``, ``min_radius_mm`` and ``max_radius_mm``
        with an axis, ``edges``, ``exact``), ``region_count``, ``loop_count``,
        ``loops_net_mm2``, ``check_mm2``, ``check_ok``, ``exact``,
        ``bodies_checked``, ``bodies_cut``, and with an axis
        ``min_radius_mm`` and ``max_radius_mm`` over every loop.

    Raises:
        InvalidRequest: Not exactly one plane, or a name given twice.
        LookupError: The plane, a body or a component isn't there.
        RuntimeError: There is no solid body, or a temporary body or a read
            failed.
    """
    check_plane(plane, point_mm, normal)
    if include and len(set(include)) != len(include):
        raise InvalidRequest("include names one twice.")
    model = adapter.currentModel
    if plane:
        origin_m, n, name = named_plane(adapter, model, plane)
    else:
        origin_m = [float(c) / 1000.0 for c in point_mm or ()]
        n, name = unit_vector(normal or ()), None
    flat = Plane.through([c * 1000.0 for c in origin_m], n)
    line_of = (
        None
        if axis is None
        else Axis.through(list(axis_point_mm or (0.0, 0.0, 0.0)), axis)
    )
    if assembly:
        solids = assembly_solids(adapter, model, include)
    else:
        solids = part_solids(adapter, model, include)
    if not solids:
        raise RuntimeError(
            "The assembly has no part component with a solid body to cut."
            if assembly
            else "The part has no solid body to cut."
        )
    if any(s.box_m is None for s in solids):
        raise RuntimeError("A body's box could not be read (GetBodyBox).")
    crossing = [s for s in solids if crosses([v * 1000.0 for v in s.box_m or ()], flat)]
    regions = cut_regions(adapter, crossing, origin_m, n, flat) if crossing else []
    info = {
        "name": name,
        "origin_mm": [_r(v * 1000.0) for v in origin_m],
        "normal": [round(v, 9) + 0.0 for v in n],
    }
    frame = "assembly" if assembly else "part"
    return section_reply(info, flat, line_of, regions, frame, len(solids))
