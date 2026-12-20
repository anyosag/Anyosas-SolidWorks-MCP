"""The outlines of a cross-section, measured: area, perimeter, box, radii, nesting.

A plane cuts a solid into regions, each an outer outline (a loop) less its
holes. ``cross_section`` reads each loop's edges from SolidWorks and hands
them here as :class:`Piece` objects in the plane's own 2D coordinates (mm):

* a **line**, by its two ends;
* a circular **arc** or a whole circle, by its centre, radius, ends and
  signed sweep about the plane's normal;
* any other **curve** (an ellipse from an oblique cut through a cylinder, a
  spline), by points along it.

Lines and arcs are measured exactly:

* the area a loop encloses is Green's theorem around it, the pieces joined
  end to end (:func:`chain`): a line adds ``(p x q) / 2``, an arc
  ``(c x (q - p) + r^2 sweep) / 2``;
* the box: a line's ends, and an arc's ends and the points where each
  coordinate of its circle peaks, when they lie on the arc;
* the distance from an axis (the radii): a line's nearest point in closed
  form; an arc's from points every 2 degrees, the best refined by
  golden-section search to about 1e-12 of the angle.

A curve is the polygon through its points: its area and length are
Richardson-extrapolated from every point and every other point (an error of
order ``h^4`` on a smooth curve), its extremes fitted by a parabola through
the best point and its neighbours, and its loop is ``exact: false``; unless
every point lies on one circle (:func:`as_arc`), when it is that arc.

:func:`box_section` is the exact polygon a plane cuts from a box: the mock
adapter's bodies are boxes.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

Vec = tuple[float, float, float]
Point = tuple[float, float]

#: How far (mm) a point may lie from the plane and still be on it.
ON_PLANE_MM = 1e-4
#: The largest gap (mm) between two pieces of a loop that still joins them.
JOIN_MM = 1e-3
#: How close (radians) a circle's sweep must come to SolidWorks' parameter
#: range, and how far apart the two ways round must be, to pick one.
SPAN_RAD = 1e-6
#: How far from a circle (a share of its radius) points may lie and still be on it.
ON_CIRCLE = 1e-7
#: Two loops' areas closer than this share (or 1e-9 mm2) can't nest.
_SAME_AREA = 1e-9
#: An arc's points for its radii: one every this many radians.
_RADIUS_STEP = math.radians(2.0)
#: An arc's points for nesting tests: one every this many radians.
_POLYGON_STEP = math.radians(2.0)
#: Golden-section steps: the bracket shrinks to 0.618**90, about 1e-19 of it.
_GOLDEN_STEPS = 90
_GOLDEN = (math.sqrt(5.0) - 1.0) / 2.0
_TAU = 2.0 * math.pi


# ---- vectors -----------------------------------------------------------------------


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Sequence[float], k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def unit(vector: Sequence[float]) -> Vec:
    """``vector`` scaled to length 1.

    Raises:
        ValueError: It isn't three numbers, or it is the zero vector.
    """
    values = [float(v) for v in vector]
    if len(values) != 3:
        raise ValueError("a direction is three numbers [x, y, z]")
    length = math.sqrt(sum(v * v for v in values))
    if length < 1e-12:
        raise ValueError("a direction must not be the zero vector")
    return (values[0] / length, values[1] / length, values[2] / length)


def _cross2(a: Point, b: Point) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _wrap(angle: float) -> float:
    """``angle`` brought into (-pi, pi]."""
    wrapped = math.remainder(angle, _TAU)
    return math.pi if wrapped == -math.pi else wrapped


# ---- the plane and the axis --------------------------------------------------------


@dataclass(frozen=True)
class Plane:
    """The section plane: a point on it, its normal, and two axes in it (mm).

    ``u x v`` is the normal, so a turn from ``u`` toward ``v`` (counter-
    clockwise in the plane's 2D coordinates) is a positive turn about it.
    """

    origin: Vec
    normal: Vec
    u: Vec
    v: Vec

    @classmethod
    def through(cls, origin: Sequence[float], normal: Sequence[float]) -> Plane:
        """The plane through ``origin`` (mm) with ``normal``; ``u`` from the model axis least along it."""
        n = unit(normal)
        helper = min(
            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
            key=lambda a: abs(_dot(a, n)),
        )
        u = unit(_sub(helper, _scale(n, _dot(helper, n))))
        point = (float(origin[0]), float(origin[1]), float(origin[2]))
        return cls(point, n, u, _cross(n, u))

    def flat(self, point: Sequence[float]) -> Point:
        """A model point (mm) in the plane's 2D coordinates (its height dropped)."""
        d = _sub(point, self.origin)
        return (_dot(d, self.u), _dot(d, self.v))

    def solid(self, point: Point) -> Vec:
        """A point of the plane (2D) in model coordinates (mm)."""
        return _add(
            self.origin, _add(_scale(self.u, point[0]), _scale(self.v, point[1]))
        )

    def height(self, point: Sequence[float]) -> float:
        """How far ``point`` (mm) lies along the normal from the plane."""
        return _dot(_sub(point, self.origin), self.normal)


@dataclass(frozen=True)
class Axis:
    """A line: a point on it (mm) and its direction."""

    point: Vec
    direction: Vec

    @classmethod
    def through(cls, point: Sequence[float], direction: Sequence[float]) -> Axis:
        return cls((float(point[0]), float(point[1]), float(point[2])), unit(direction))

    def offset(self, point: Sequence[float]) -> Vec:
        """The part of ``point - point_on_axis`` square to the axis."""
        d = _sub(point, self.point)
        return _sub(d, _scale(self.direction, _dot(d, self.direction)))

    def distance(self, point: Sequence[float]) -> float:
        """How far ``point`` (mm) is from the axis."""
        w = self.offset(point)
        return math.sqrt(_dot(w, w))


# ---- pieces ------------------------------------------------------------------------


@dataclass(frozen=True)
class Piece:
    """One edge of an outline, in the plane's 2D coordinates (mm).

    Attributes:
        kind: ``line``, ``arc`` (a whole circle too) or ``curve``.
        points: A line's or an arc's two ends; a curve's points, end to end.
        center: An arc's centre.
        radius: An arc's radius.
        sweep: An arc's signed angle from its start to its end (radians,
            positive counter-clockwise); ``2 pi`` for a whole circle.
        length: A curve's length when SolidWorks gave it.
    """

    kind: str
    points: tuple[Point, ...]
    center: Point | None = None
    radius: float | None = None
    sweep: float | None = None
    length: float | None = None

    @property
    def start(self) -> Point:
        return self.points[0]

    @property
    def end(self) -> Point:
        return self.points[-1]

    @property
    def start_angle(self) -> float:
        """An arc's angle at its start, about its centre."""
        c = self.center or (0.0, 0.0)
        return math.atan2(self.start[1] - c[1], self.start[0] - c[0])

    def reversed(self) -> Piece:
        """The same piece run the other way."""
        sweep = -self.sweep if self.sweep is not None else None
        return Piece(
            self.kind,
            tuple(reversed(self.points)),
            self.center,
            self.radius,
            sweep,
            self.length,
        )

    def arc_point(self, angle: float) -> Point:
        """The point of an arc's circle at ``angle``."""
        c, r = self.center or (0.0, 0.0), self.radius or 0.0
        return (c[0] + r * math.cos(angle), c[1] + r * math.sin(angle))

    def middle(self) -> Point:
        """A point half way along the piece."""
        if self.kind == "arc":
            return self.arc_point(self.start_angle + (self.sweep or 0.0) / 2.0)
        if self.kind == "line":
            return (
                (self.start[0] + self.end[0]) / 2.0,
                (self.start[1] + self.end[1]) / 2.0,
            )
        return self.points[len(self.points) // 2]


def line(start: Point, end: Point) -> Piece:
    """A straight piece."""
    return Piece("line", (start, end))


def arc(center: Point, radius: float, start: Point, end: Point, sweep: float) -> Piece:
    """A circular piece from ``start`` to ``end``, turning ``sweep`` about ``center``."""
    return Piece("arc", (start, end), center, float(radius), float(sweep))


def circle(center: Point, radius: float, seam: Point) -> Piece:
    """A whole circle, starting and ending at ``seam``."""
    return Piece("arc", (seam, seam), center, float(radius), _TAU)


def curve(points: Sequence[Point], length: float | None = None) -> Piece:
    """A piece known by points along it."""
    return Piece("curve", tuple(points), length=length)


def arc_sweep(
    center: Point,
    start: Point,
    end: Point,
    span: float | None,
    middle: Point | None = None,
) -> float | None:
    """The signed sweep (radians) of the arc from ``start`` to ``end``.

    Two arcs of a circle join two points, one each way round. ``span`` (the
    arc's angle: SolidWorks' parameter range on a circle) picks the one of
    that size; a half circle, or a span that fits neither, needs ``middle``,
    a point on the arc: the way round from ``start`` that meets it before
    ``end``.

    Returns:
        float | None: Positive counter-clockwise; None when neither tells.
    """
    a0 = math.atan2(start[1] - center[1], start[0] - center[0])
    a1 = math.atan2(end[1] - center[1], end[0] - center[0])
    short = _wrap(a1 - a0)
    long = short - math.copysign(_TAU, short) if short else _TAU
    if span is not None and abs(abs(long) - abs(short)) > SPAN_RAD:
        best = min((short, long), key=lambda s: abs(abs(s) - span))
        if abs(abs(best) - span) <= max(SPAN_RAD, 1e-9 * span):
            return best
    if middle is None:
        return None
    am = math.atan2(middle[1] - center[1], middle[0] - center[0])
    for way in (1.0, -1.0):
        to_middle = (way * (am - a0)) % _TAU
        to_end = (way * (a1 - a0)) % _TAU or _TAU
        if 0.0 < to_middle < to_end:
            return way * to_end
    return None


def middles(
    center: Point, radius: float, start: Point, end: Point
) -> tuple[Point, Point]:
    """The middles of the two arcs of a circle between ``start`` and ``end``.

    The short way's first; for a half circle, the one to the left of the
    chord from ``start`` to ``end`` first.
    """
    mx = (start[0] + end[0]) / 2.0 - center[0]
    my = (start[1] + end[1]) / 2.0 - center[1]
    length = math.hypot(mx, my)
    if length <= 1e-9 * max(radius, 1.0):
        mx, my = start[1] - end[1], end[0] - start[0]
        length = math.hypot(mx, my) or 1.0
    wx, wy = mx / length, my / length
    return (
        (center[0] + radius * wx, center[1] + radius * wy),
        (center[0] - radius * wx, center[1] - radius * wy),
    )


def _circumcentre(a: Point, b: Point, c: Point) -> Point | None:
    """The centre of the circle through three points, or None when they are in a line."""
    bx, by = b[0] - a[0], b[1] - a[1]
    cx, cy = c[0] - a[0], c[1] - a[1]
    d = 2.0 * (bx * cy - by * cx)
    if abs(d) <= 1e-12 * max(bx * bx + by * by, cx * cx + cy * cy, 1e-300):
        return None
    b2, c2 = bx * bx + by * by, cx * cx + cy * cy
    return (a[0] + (cy * b2 - by * c2) / d, a[1] + (bx * c2 - cx * b2) / d)


def as_arc(points: Sequence[Point]) -> Piece | None:
    """The arc, or whole circle, that points read along an edge lie on; None if none.

    An edge SolidWorks gives as a spline (or whose ``IsCircle`` doesn't say)
    can still be a circle: when every point lies within :data:`ON_CIRCLE`
    of the radius from the circle through three of them, it is measured as
    that circle, exactly.
    """
    n = len(points)
    centre = _circumcentre(points[0], points[n // 3], points[(2 * n) // 3])
    if centre is None:
        return None
    radius = math.dist(centre, points[0])
    if any(abs(math.dist(centre, p) - radius) > ON_CIRCLE * radius for p in points):
        return None
    if math.dist(points[0], points[-1]) <= ON_CIRCLE * radius:
        return circle(centre, radius, points[0])
    sweep = arc_sweep(centre, points[0], points[-1], None, points[n // 2])
    return None if sweep is None else arc(centre, radius, points[0], points[-1], sweep)


# ---- a loop ------------------------------------------------------------------------


def chain(pieces: Sequence[Piece]) -> tuple[list[Piece], float]:
    """The pieces end to end, each turned to start where the last one ended.

    Returns:
        tuple[list[Piece], float]: The pieces in order, and the largest gap
        (mm) between one's end and the next one's start, the loop's own
        closing gap included.
    """
    left = list(pieces)
    if not left:
        return [], 0.0
    ordered = [left.pop(0)]
    gap = 0.0
    while left:
        end = ordered[-1].end
        best = min(
            range(len(left)),
            key=lambda i: min(
                math.dist(left[i].start, end), math.dist(left[i].end, end)
            ),
        )
        piece = left.pop(best)
        if math.dist(piece.end, end) < math.dist(piece.start, end):
            piece = piece.reversed()
        gap = max(gap, math.dist(piece.start, end))
        ordered.append(piece)
    gap = max(gap, math.dist(ordered[-1].end, ordered[0].start))
    return ordered, gap


def _polyline_area(points: Sequence[Point]) -> float:
    return 0.5 * sum(_cross2(a, b) for a, b in itertools.pairwise(points))


def _polyline_length(points: Sequence[Point]) -> float:
    return sum(math.dist(a, b) for a, b in itertools.pairwise(points))


def _richardson(points: Sequence[Point], measure: Callable[..., float]) -> float:
    """``measure`` of the polygon, extrapolated from every point and every other one."""
    full = measure(points)
    if len(points) < 5 or len(points) % 2 == 0:
        return full
    half = measure(points[::2])
    return full + (full - half) / 3.0


def piece_area(piece: Piece) -> float:
    """What the piece adds to its loop's signed area (Green's theorem), mm2."""
    if piece.kind == "arc":
        c, r = piece.center or (0.0, 0.0), piece.radius or 0.0
        p, q = piece.start, piece.end
        moved = (q[0] - p[0], q[1] - p[1])
        return 0.5 * (_cross2(c, moved) + r * r * (piece.sweep or 0.0))
    if piece.kind == "line":
        return 0.5 * _cross2(piece.start, piece.end)
    return _richardson(piece.points, _polyline_area)


def piece_length(piece: Piece) -> float:
    """The piece's length, mm."""
    if piece.kind == "arc":
        return (piece.radius or 0.0) * abs(piece.sweep or 0.0)
    if piece.kind == "line":
        return math.dist(piece.start, piece.end)
    if piece.length is not None:
        return piece.length
    return _richardson(piece.points, _polyline_length)


def _on_arc(angle: float, piece: Piece) -> bool:
    """Whether the arc's circle at ``angle`` is on the arc."""
    sweep = piece.sweep or 0.0
    if abs(sweep) >= _TAU - 1e-12:
        return True
    turned = (math.copysign(1.0, sweep) * (angle - piece.start_angle)) % _TAU
    return turned <= abs(sweep)


def coordinate_range(piece: Piece, plane: Plane, k: int) -> tuple[float, float]:
    """The least and greatest model coordinate ``k`` (0 x, 1 y, 2 z) on the piece, mm."""
    ends = [plane.solid(p)[k] for p in (piece.start, piece.end)]
    if piece.kind == "curve":
        values = [plane.solid(p)[k] for p in piece.points]
        return _fitted(values, min), _fitted(values, max)
    if piece.kind != "arc":
        return min(ends), max(ends)
    peak = math.atan2(plane.v[k], plane.u[k])
    for angle in (peak, peak + math.pi):
        if _on_arc(angle, piece):
            ends.append(plane.solid(piece.arc_point(angle))[k])
    return min(ends), max(ends)


def _golden(fn: Callable[[float], float], low: float, high: float) -> float:
    """The least value of ``fn`` on ``[low, high]`` (one dip), its ends included."""
    a, b = low, high
    c, d = b - _GOLDEN * (b - a), a + _GOLDEN * (b - a)
    fc, fd = fn(c), fn(d)
    for _ in range(_GOLDEN_STEPS):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - _GOLDEN * (b - a)
            fc = fn(c)
        else:
            a, c, fc = c, d, fd
            d = a + _GOLDEN * (b - a)
            fd = fn(d)
    return min(fc, fd, fn(low), fn(high))


def _fitted(values: Sequence[float], pick: Callable[..., float]) -> float:
    """The least (``min``) or greatest (``max``) of samples, a parabola fitted at an inside one.

    At the first inside sample that is least, the one before is greater and
    the one after no less, so the parabola through the three opens upward
    (downward for the greatest); ``pick`` keeps the sample should rounding
    say otherwise.
    """
    i = values.index(pick(values))
    if not 0 < i < len(values) - 1:
        return values[i]
    y0, y1, y2 = values[i - 1], values[i], values[i + 1]
    bend = y0 - 2.0 * y1 + y2
    shift = max(-1.0, min(1.0, 0.5 * (y0 - y2) / bend))
    return pick(y1, y1 - 0.25 * (y0 - y2) * shift)


def radius_range(piece: Piece, plane: Plane, axis: Axis) -> tuple[float, float]:
    """The least and greatest distance (mm) of the piece's points from ``axis``."""
    if piece.kind == "line":
        p0, p1 = plane.solid(piece.start), plane.solid(piece.end)
        w0 = axis.offset(p0)
        w1 = _sub(axis.offset(p1), w0)
        reach = _dot(w1, w1)
        s = 0.0 if reach == 0.0 else max(0.0, min(1.0, -_dot(w0, w1) / reach))
        nearest = _add(w0, _scale(w1, s))
        ends = (axis.distance(p0), axis.distance(p1))
        return math.sqrt(_dot(nearest, nearest)), max(ends)
    if piece.kind == "curve":
        values = [axis.distance(plane.solid(p)) for p in piece.points]
        return _fitted(values, min), _fitted(values, max)
    start, sweep = piece.start_angle, piece.sweep or 0.0

    def at(s: float) -> float:
        return axis.distance(plane.solid(piece.arc_point(start + s * sweep)))

    steps = max(8, math.ceil(abs(sweep) / _RADIUS_STEP))
    values = [at(i / steps) for i in range(steps + 1)]
    low = values.index(min(values))
    high = values.index(max(values))

    def bracket(i: int) -> tuple[float, float]:
        return max(0, i - 1) / steps, min(steps, i + 1) / steps

    least = _golden(at, *bracket(low))
    most = -_golden(lambda s: -at(s), *bracket(high))
    return min(least, values[low]), max(most, values[high])


def polygon(pieces: Sequence[Piece]) -> list[Point]:
    """The loop as a polygon, arcs every 2 degrees (for nesting tests)."""
    out: list[Point] = []
    for piece in pieces:
        if piece.kind == "arc":
            sweep = piece.sweep or 0.0
            steps = max(2, math.ceil(abs(sweep) / _POLYGON_STEP))
            start = piece.start_angle
            out += [piece.arc_point(start + sweep * i / steps) for i in range(steps)]
        else:
            out += list(piece.points[:-1])
    return out


def inside(point: Point, ring: Sequence[Point]) -> bool:
    """Whether ``point`` lies inside the polygon ``ring`` (crossing count)."""
    x, y = point
    crossed = False
    for (x0, y0), (x1, y1) in zip(ring, [*ring[1:], *ring[:1]], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            crossed = not crossed
    return crossed


@dataclass
class LoopFacts:
    """One loop, measured.

    Attributes:
        area: The area it encloses, mm2.
        perimeter: Its length, mm.
        box: ``[x1, y1, z1, x2, y2, z2]`` in model mm.
        radii: Its least and greatest distance from the axis, mm (None
            without one).
        exact: Every piece a line or an arc, joined end to end.
        kinds: How many pieces of each kind.
        ring: Its polygon, for nesting.
        probe: A point on it, for nesting.
    """

    area: float
    perimeter: float
    box: list[float]
    radii: tuple[float, float] | None
    exact: bool
    kinds: dict[str, int]
    ring: list[Point] = field(repr=False)
    probe: Point = (0.0, 0.0)

    @property
    def flat_box(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.ring] or [self.probe[0]]
        ys = [p[1] for p in self.ring] or [self.probe[1]]
        return min(xs), min(ys), max(xs), max(ys)


def measure_loop(
    pieces: Sequence[Piece], plane: Plane, axis: Axis | None, exact: bool = True
) -> LoopFacts:
    """Measure one loop: its pieces joined, then summed and searched.

    Args:
        pieces: The loop's edges, in any order and either way round.
        plane: The section plane.
        axis: The axis for the radii, or None.
        exact: False when a piece was read less than exactly.

    Returns:
        LoopFacts: The loop measured.
    """
    ordered, gap = chain(pieces)
    area = abs(sum(piece_area(p) for p in ordered))
    perimeter = sum(piece_length(p) for p in ordered)
    low, high = [math.inf] * 3, [-math.inf] * 3
    for piece in ordered:
        for k in range(3):
            least, most = coordinate_range(piece, plane, k)
            low[k], high[k] = min(low[k], least), max(high[k], most)
    radii = None
    if axis is not None:
        ranges = [radius_range(p, plane, axis) for p in ordered]
        radii = (min(r[0] for r in ranges), max(r[1] for r in ranges))
    kinds: dict[str, int] = {}
    for piece in ordered:
        kinds[piece.kind] = kinds.get(piece.kind, 0) + 1
    return LoopFacts(
        area=area,
        perimeter=perimeter,
        box=low + high,
        radii=radii,
        exact=exact and gap <= JOIN_MM and "curve" not in kinds,
        kinds=kinds,
        ring=polygon(ordered),
        probe=ordered[0].middle() if ordered else (0.0, 0.0),
    )


def nest(loops: Sequence[LoopFacts]) -> list[int | None]:
    """Each loop's nearest enclosing loop (an index), or None.

    A loop lies inside another bigger one when a point on it is inside that
    one's polygon; of those, the smallest is its parent. Loops of the same
    area (a shaft filling a bore) don't nest.
    """
    boxes = [facts.flat_box for facts in loops]
    parents: list[int | None] = []
    for i, child in enumerate(loops):
        x, y = child.probe
        best: int | None = None
        for j, other in enumerate(loops):
            if j == i or other.area <= child.area * (1 + _SAME_AREA) + _SAME_AREA:
                continue
            x0, y0, x1, y1 = boxes[j]
            if not (x0 <= x <= x1 and y0 <= y <= y1):
                continue
            if best is not None and other.area >= loops[best].area:
                continue
            if inside(child.probe, other.ring):
                best = j
        parents.append(best)
    return parents


# ---- a box, cut ----------------------------------------------------------------------


def corners(box: Sequence[float]) -> list[Vec]:
    """A box's eight corners."""
    return [
        (
            float(box[3]) if i & 1 else float(box[0]),
            float(box[4]) if i & 2 else float(box[1]),
            float(box[5]) if i & 4 else float(box[2]),
        )
        for i in range(8)
    ]


def crosses(box: Sequence[float], plane: Plane) -> bool:
    """Whether a box reaches past the plane on the normal's side and to it on the other.

    A box wholly on the normal's side but touching the plane counts (its face
    on the plane is the section); one touching it from the other side doesn't.
    """
    heights = [plane.height(c) for c in corners(box)]
    return max(heights) > ON_PLANE_MM and min(heights) <= ON_PLANE_MM


def box_section(box: Sequence[float], plane: Plane) -> list[Piece] | None:
    """The polygon a plane cuts from a box (mm), as lines; None when it misses."""
    if not crosses(box, plane):
        return None
    points: list[Point] = []
    ends = corners(box)
    for i, j in itertools.combinations(range(8), 2):
        if bin(i ^ j).count("1") != 1:
            continue
        a, b = ends[i], ends[j]
        ha, hb = plane.height(a), plane.height(b)
        found = []
        if abs(ha) <= ON_PLANE_MM:
            found.append(a)
        if abs(hb) <= ON_PLANE_MM:
            found.append(b)
        if not found and ha * hb < 0.0:
            found.append(_add(a, _scale(_sub(b, a), ha / (ha - hb))))
        for point in found:
            flat = plane.flat(point)
            if all(math.dist(flat, seen) > 1e-9 for seen in points):
                points.append(flat)
    if len(points) < 3:
        return None
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    points.sort(key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    return [line(a, b) for a, b in zip(points, [*points[1:], points[0]], strict=True)]
