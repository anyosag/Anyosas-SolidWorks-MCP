"""A fake SolidWorks for ``cross_section``: bodies of prisms with real outlines.

Every lump of a body is a prism: a profile of loops (lines, circular arcs,
whole circles and ellipses, in its own 2D frame, mm) swept along a unit
direction ``d`` from height ``low`` to ``high``. A tube is one lump (two
circles), a stepped shaft two lumps of one body.

* ``IModeler.CreateBodyFromBox3`` makes a cube whose centre argument is its
  base's centre (``base_centre``) or its own, as ``fake_volume``'s; its
  ``GetMassProperties`` gives where it really is and ``ApplyTransform``
  moves it.
* ``Operations2`` (intersect, temporary bodies only, consuming both) keeps of
  each lump what lies on the side of the cube's lower face its axis points
  to: a piece with two cap faces (normal ``-d`` and ``+d`` as they face out)
  and a side face per profile edge. The fake only cuts square to a lump.
* A cap face: ``Normal``, ``GetArea`` (the profile's, exact), and
  ``GetClosestPointOn`` (the point dropped onto the cap's plane), and its
  loops; a side face's ``Normal`` is square to ``d``, or ``[0, 0, 0]`` when
  curved.
* A loop gives ``IsOuter`` and its edges in another order than the profile's,
  every other one run backwards.
* An edge gives ``GetCurve`` and ``GetCurveParams2`` (start, end, the
  parameter range: an angle on a circle or an ellipse, a length on a line),
  ``Evaluate2`` at those parameters, and ``GetClosestPointOn`` (trimmed to
  an arc's ends unless ``closest_untrimmed``).
* A curve gives ``IsLine``, ``IsCircle``, ``CircleParams``, ``Evaluate2``,
  ``GetEndParams`` and ``ReverseEvaluate``. With ``curve_params`` ``unit``
  its own parameter runs 0 to 1 over the edge and ``Evaluate2`` at the
  edge's parameters lands off it; with ``circles_as_splines`` ``IsCircle``
  says no to a circle. Together they reproduce the live probe's slot
  (SOLIDWORKS 2026 SP4.1, 2026-12-19), whose half circle read as a curve
  with points 0.5 to 7.25 mm from an axis its edges run 3 to 7 mm from.

The world counts copies and booleans and has a switch for each failure.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from solidworks_mcp.adapters.solidworks import bodies as bd

from . import fake_bodies as fb
from .fake_volume import PlaneFeature, RefPlane

M = 1000.0
TAU = 2.0 * math.pi

Vec = tuple[float, float, float]


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _scale(a: Vec, k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _unit(a: Vec) -> Vec:
    length = math.sqrt(_dot(a, a))
    return (a[0] / length, a[1] / length, a[2] / length)


def _m(point: Vec) -> tuple[float, float, float]:
    return (point[0] / M, point[1] / M, point[2] / M)


# ---- profiles ----------------------------------------------------------------------


@dataclass(frozen=True)
class Seg:
    """One edge of a profile, in the profile's frame (mm), counter-clockwise.

    ``line``: from ``a`` to ``b``. ``arc``: about ``a``, radius ``r``, angles
    ``t0`` to ``t1``. ``circle``: about ``a``, radius ``r``. ``ellipse``:
    about ``a``, half axes ``r`` (along the frame's x) and ``r2``.
    """

    kind: str
    a: tuple[float, float]
    b: tuple[float, float] = (0.0, 0.0)
    r: float = 0.0
    r2: float = 0.0
    t0: float = 0.0
    t1: float = TAU

    def at(self, t: float) -> tuple[float, float]:
        if self.kind == "line":
            length = math.dist(self.a, self.b)
            s = t / length
            return (
                self.a[0] + s * (self.b[0] - self.a[0]),
                self.a[1] + s * (self.b[1] - self.a[1]),
            )
        r2 = self.r2 if self.kind == "ellipse" else self.r
        return (self.a[0] + self.r * math.cos(t), self.a[1] + r2 * math.sin(t))

    @property
    def span(self) -> tuple[float, float]:
        if self.kind == "line":
            return 0.0, math.dist(self.a, self.b)
        if self.kind in ("circle", "ellipse"):
            return 0.0, TAU
        return self.t0, self.t1

    def area(self) -> float:
        """What it adds to its ring's area run counter-clockwise (exact)."""
        if self.kind == "line":
            return 0.5 * (self.a[0] * self.b[1] - self.b[0] * self.a[1])
        if self.kind == "circle":
            return math.pi * self.r * self.r
        if self.kind == "ellipse":
            return math.pi * self.r * self.r2
        p, q = self.at(self.t0), self.at(self.t1)
        c = self.a
        moved = (q[0] - p[0], q[1] - p[1])
        return 0.5 * (
            c[0] * moved[1] - c[1] * moved[0] + self.r * self.r * (self.t1 - self.t0)
        )


def line(a: tuple[float, float], b: tuple[float, float]) -> Seg:
    return Seg("line", a, b)


def arc(c: tuple[float, float], r: float, t0: float, t1: float) -> Seg:
    return Seg("arc", c, r=r, t0=t0, t1=t1)


def circle(c: tuple[float, float], r: float) -> Seg:
    return Seg("circle", c, r=r)


def ellipse(c: tuple[float, float], a: float, b: float) -> Seg:
    return Seg("ellipse", c, r=a, r2=b)


@dataclass(frozen=True)
class Ring:
    """A loop of a profile: its edges in order, counter-clockwise."""

    segs: tuple[Seg, ...]
    outer: bool = True

    @property
    def area(self) -> float:
        return abs(sum(s.area() for s in self.segs))


def rectangle(x0: float, y0: float, x1: float, y1: float, outer: bool = True) -> Ring:
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return Ring(
        tuple(
            line(a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)
        ),
        outer,
    )


def round_ring(
    r: float, c: tuple[float, float] = (0.0, 0.0), outer: bool = True
) -> Ring:
    return Ring((circle(c, r),), outer)


def obround(length: float, r: float) -> Ring:
    """A slot: two half circles of radius ``r`` joined by lines ``length`` long."""
    h = length / 2.0
    return Ring(
        (
            line((-h, -r), (h, -r)),
            arc((h, 0.0), r, -math.pi / 2, math.pi / 2),
            line((h, r), (-h, r)),
            arc((-h, 0.0), r, math.pi / 2, 3 * math.pi / 2),
        )
    )


# ---- COM objects ------------------------------------------------------------------


@dataclass
class Lump:
    """A prism: ``origin + x u + y v + h d`` (mm), ``v = d x u``."""

    rings: tuple[Ring, ...]
    origin: Vec = (0.0, 0.0, 0.0)
    d: Vec = (0.0, 1.0, 0.0)
    u: Vec = (1.0, 0.0, 0.0)
    low: float = 0.0
    high: float = 10.0

    @property
    def v(self) -> Vec:
        return _cross(self.d, self.u)

    def point(self, xy: tuple[float, float], h: float) -> Vec:
        return _add(
            self.origin,
            _add(_add(_scale(self.u, xy[0]), _scale(self.v, xy[1])), _scale(self.d, h)),
        )

    def flat(self, point: Vec) -> tuple[float, float]:
        """A point's place in the profile (its height dropped)."""
        d = _sub(point, self.origin)
        return _dot(d, self.u), _dot(d, self.v)

    def placed(self, rows: list[list[float]], shift_mm: Vec) -> Lump:
        def turn(p: Vec) -> Vec:
            return tuple(sum(p[i] * rows[i][k] for i in range(3)) for k in range(3))  # type: ignore[return-value]

        return Lump(
            self.rings,
            _add(turn(self.origin), shift_mm),
            turn(self.d),
            turn(self.u),
            self.low,
            self.high,
        )

    def box(self) -> list[float]:
        points = [
            self.point(seg.at(seg.span[0] + (seg.span[1] - seg.span[0]) * i / 64), h)
            for ring in self.rings
            for seg in ring.segs
            for i in range(65)
            for h in (self.low, self.high)
        ]
        return [min(p[k] for p in points) for k in range(3)] + [
            max(p[k] for p in points) for k in range(3)
        ]


class Curve(fb.Com):
    """``ICurve``. Its parameter is the edge's (``curve_params`` ``edge``), or runs
    0 to 1 over the edge (``unit``: a curve trimmed to the edge, as the live
    probe's slot behaved), when it goes off the curve outside that range."""

    def __init__(self, world: World, seg: Seg, lump: Lump, h: float) -> None:
        super().__init__()
        self.world, self.seg, self.lump, self.h = world, seg, lump, h

    def IsLine(self) -> bool:  # noqa: N802 - COM name
        return self.seg.kind == "line"

    def IsCircle(self) -> bool:  # noqa: N802
        return self.seg.kind in ("arc", "circle") and not self.world.circles_as_splines

    @property
    def CircleParams(self) -> tuple[float, ...]:  # noqa: N802
        if self.world.circle_params_fail:
            raise RuntimeError("CircleParams")
        centre = _m(self.lump.point(self.seg.a, self.h))
        return (*centre, *self.lump.d, self.seg.r / M)

    def _at(self, t: float) -> Vec:
        return self.lump.point(self.seg.at(t), self.h)

    def Evaluate2(self, s: float, derivatives: int) -> tuple[float, ...]:  # noqa: N802
        world = self.world
        world.evaluations += 1
        if world.evaluate_fails or world.evaluations > world.evaluations_left:
            raise RuntimeError("Evaluate2")
        if world.spans_not_angles and self.seg.kind == "arc":
            s /= 2.0
        if world.curve_params != "unit":
            return (*_m(self._at(s)), 0.0, 0.0, 0.0)
        t0, t1 = self.seg.span
        held = min(1.0, max(0.0, s))
        point = self._at(t0 + held * (t1 - t0))
        ahead = self._at(t0 + (held + (1e-6 if held < 1.0 else -1e-6)) * (t1 - t0))
        step = _scale(_sub(ahead, point), (1 if held < 1.0 else -1) * 1e6)
        return (*_m(_add(point, _scale(step, s - held))), 0.0, 0.0, 0.0)

    def GetEndParams(self, start: Any, end: Any, closed: Any, periodic: Any) -> bool:  # noqa: N802
        if self.world.end_params_fail:
            return False
        low, high = (0.0, 1.0) if self.world.curve_params == "unit" else self.seg.span
        start.value, end.value = low, high
        return True

    def ReverseEvaluate(self, x: float, y: float, z: float) -> float:  # noqa: N802
        if self.world.reverse_fails:
            raise RuntimeError("ReverseEvaluate")
        xy = self.lump.flat((x * M, y * M, z * M))
        seg, (t0, t1) = self.seg, self.seg.span
        if seg.kind == "line":
            t = math.dist(seg.a, xy)
        else:
            t = math.atan2(
                (xy[1] - seg.a[1]) / (seg.r2 or seg.r), (xy[0] - seg.a[0]) / seg.r
            )
            t = t0 + (t - t0) % TAU
        return (t - t0) / (t1 - t0) if self.world.curve_params == "unit" else t


class Edge(fb.Com):
    """``IEdge``: its parameter is the profile's (an angle on a circle, a length on a line)."""

    def __init__(
        self, world: World, seg: Seg, lump: Lump, h: float, forward: bool
    ) -> None:
        super().__init__()
        self.world, self.seg, self.lump, self.h = world, seg, lump, h
        self.forward = forward

    def GetCurve(self) -> Curve | None:  # noqa: N802
        if self.world.curve_fails:
            return None
        return Curve(self.world, self.seg, self.lump, self.h)

    def GetCurveParams2(self) -> tuple[float, ...]:  # noqa: N802
        t0, t1 = self.seg.span
        start = _m(self.lump.point(self.seg.at(t0), self.h))
        end = _m(self.lump.point(self.seg.at(t1), self.h))
        if not self.forward:
            start, end = end, start
        if self.world.spans_not_angles and self.seg.kind == "arc":
            t0, t1 = 2.0 * t0, 2.0 * t1
        return (*start, *end, t0, t1, 0.0, 0.0, 0.0)

    def Evaluate2(self, t: float, derivatives: int) -> tuple[float, ...]:  # noqa: N802
        if self.world.edge_evaluate_fails:
            raise RuntimeError("IEdge.Evaluate2")
        self.world.edge_evaluations += 1
        return (*_m(self.lump.point(self.seg.at(t), self.h)), 0.0, 0.0, 0.0)

    def GetClosestPointOn(self, x: float, y: float, z: float) -> tuple[float, ...]:  # noqa: N802
        world = self.world
        world.closest += 1
        if world.closest_fails:
            raise RuntimeError("IEdge.GetClosestPointOn")
        xy = self.lump.flat((x * M, y * M, z * M))
        return (*_m(self.lump.point(self._nearest(xy), self.h)), 0.0, 0.0)

    def _nearest(self, xy: tuple[float, float]) -> tuple[float, float]:
        """The edge's point nearest ``xy`` in the profile (trimmed unless the world says not)."""
        seg = self.seg
        if seg.kind == "line":
            dx, dy = seg.b[0] - seg.a[0], seg.b[1] - seg.a[1]
            s = ((xy[0] - seg.a[0]) * dx + (xy[1] - seg.a[1]) * dy) / (
                dx * dx + dy * dy
            )
            return seg.a[0] + max(0.0, min(1.0, s)) * dx, seg.a[1] + max(
                0.0, min(1.0, s)
            ) * dy
        if seg.kind == "ellipse":
            u, v = (xy[0] - seg.a[0]) / seg.r, (xy[1] - seg.a[1]) / seg.r2
            if abs(u * u + v * v - 1.0) <= 1e-12:
                return xy
            ts = [TAU * i / 3600 for i in range(3600)]
            return min((seg.at(t) for t in ts), key=lambda p: math.dist(p, xy))
        angle = math.atan2(xy[1] - seg.a[1], xy[0] - seg.a[0])
        t0, t1 = seg.span
        if seg.kind == "arc" and not self.world.closest_untrimmed:
            if (angle - t0) % TAU > t1 - t0:
                return min((seg.at(t0), seg.at(t1)), key=lambda p: math.dist(p, xy))
        return seg.at(angle)


class Loop(fb.Com):
    def __init__(self, world: World, ring: Ring, lump: Lump, h: float) -> None:
        super().__init__()
        self.world, self.ring, self.lump, self.h = world, ring, lump, h

    def IsOuter(self) -> Any:  # noqa: N802
        if self.world.outer_unread:
            raise RuntimeError("IsOuter")
        return self.ring.outer

    def GetEdges(self) -> tuple[Edge, ...]:  # noqa: N802
        segs = list(self.ring.segs)
        order = segs[1:] + segs[:1] if self.world.shuffle else segs
        return tuple(
            Edge(self.world, seg, self.lump, self.h, forward=k % 2 == 0)
            for k, seg in enumerate(order)
        )


class Face(fb.Com):
    """A cap (``kind`` ``cap``) or a side face of a piece."""

    def __init__(
        self,
        world: World,
        lump: Lump,
        kind: str,
        h: float = 0.0,
        normal: Vec = (0.0, 0.0, 0.0),
    ) -> None:
        super().__init__()
        self.world, self.lump, self.kind, self.h = world, lump, kind, h
        self.Normal = normal

    def GetArea(self) -> float:  # noqa: N802
        if self.world.area_fails:
            raise RuntimeError("GetArea")
        rings = self.lump.rings
        outer = [r.area for r in rings if r.outer]
        holes = [r.area for r in rings if not r.outer]
        return (sum(outer) - sum(holes)) / (M * M)

    def GetClosestPointOn(self, x: float, y: float, z: float) -> tuple[float, ...]:  # noqa: N802
        point = (x * M, y * M, z * M)
        on = self.lump.point((0.0, 0.0), self.h)
        height = _dot(_sub(point, on), self.lump.d)
        return (*_m(_sub(point, _scale(self.lump.d, height))), 0.0, 0.0)

    def GetLoops(self) -> tuple[Loop, ...]:  # noqa: N802
        if self.world.loops_fail:
            return ()
        rings = list(self.lump.rings)
        if self.world.shuffle:
            rings.reverse()
        return tuple(Loop(self.world, ring, self.lump, self.h) for ring in rings)


class Piece(fb.Com):
    def __init__(self, world: World, faces: list[Face]) -> None:
        super().__init__()
        self.world, self.faces = world, faces

    def GetFaces(self) -> tuple[Face, ...]:  # noqa: N802
        return () if self.world.faces_fail else tuple(self.faces)


class Cube(fb.Com):
    """A temporary box from ``CreateBodyFromBox3``: its true centre, axis and side (mm)."""

    def __init__(self, world: World, centre: Vec, axis: Vec, side: float) -> None:
        super().__init__()
        self.world, self.centre, self.axis, self.side = world, centre, axis, side
        self.temp, self.consumed = True, False

    def GetMassProperties(self, density: float) -> tuple[float, ...]:  # noqa: N802
        return (*_m(self.centre), (self.side / M) ** 3, 0.0, 0.0)

    def ApplyTransform(self, xform: Any) -> bool:  # noqa: N802
        shift = tuple(v * M for v in xform.ArrayData[9:12])
        self.centre = _add(self.centre, shift)  # type: ignore[arg-type]
        return True

    def Copy(self) -> Cube:  # noqa: N802
        self.need("Copy")
        self.world.copies += 1
        return Cube(self.world, self.centre, self.axis, self.side)

    def lower_face(self) -> tuple[Vec, Vec]:
        return _sub(self.centre, _scale(self.axis, self.side / 2.0)), self.axis


class Body(fb.Com):
    """A solid body of prisms."""

    def __init__(
        self, world: World, name: str, lumps: list[Lump], temp: bool = False
    ) -> None:
        super().__init__()
        self.world, self.Name, self.lumps = world, name, list(lumps)
        self.temp, self.consumed = temp, False
        self.Visible = True

    def GetBodyBox(self) -> tuple[float, ...] | None:  # noqa: N802
        self.need("GetBodyBox")
        if self.world.box_fails:
            return None
        boxes = [lump.box() for lump in self.lumps]
        around = [min(b[k] for b in boxes) for k in range(3)] + [
            max(b[k + 3] for b in boxes) for k in range(3)
        ]
        return tuple(v / M for v in around)

    def Copy(self) -> Body | None:  # noqa: N802
        self.need("Copy")
        if self.world.copy_fails:
            return None
        self.world.copies += 1
        return Body(self.world, self.Name, self.lumps, temp=True)

    def ApplyTransform(self, xform: Any) -> bool:  # noqa: N802
        assert self.temp, "ApplyTransform on a document's own body"
        values = [float(v) for v in xform.ArrayData]
        rows = [values[0:3], values[3:6], values[6:9]]
        shift = (values[9] * M, values[10] * M, values[11] * M)
        self.lumps = [lump.placed(rows, shift) for lump in self.lumps]
        return True

    def Operations2(self, operation: int, tool: Any, code: Any) -> Any:  # noqa: N802
        assert self.temp and tool.temp, "Operations2 on a document's own body"
        assert not self.consumed and not tool.consumed, "a consumed body reused"
        assert operation == bd.BODY_INTERSECT and isinstance(tool, Cube)
        self.consumed = tool.consumed = True
        world = self.world
        world.booleans += 1
        if world.boolean_error is not None:
            raise world.boolean_error
        if world.code is not None:
            code.value = world.code
            return None
        on, n = tool.lower_face()
        pieces = []
        for lump in self.lumps:
            along = _dot(lump.d, n)
            if abs(abs(along) - 1.0) > 1e-9:
                raise RuntimeError("the fake cuts lumps square only")
            at = _dot(_sub(on, lump.origin), lump.d)
            if along > 0:
                low, high = max(lump.low, at), lump.high
            else:
                low, high = lump.low, min(lump.high, at)
            if high - low <= 1e-9:
                continue
            pieces.append(Piece(world, world.faces(lump, low, high)))
        code.value = bd.NO_ERROR if pieces else bd.NO_INTERSECT
        return tuple(pieces) or None


class Modeler(fb.Com):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

    def CreateBodyFromBox3(self, data: Any) -> Cube:  # noqa: N802
        self.need("CreateBodyFromBox3")
        values = [float(v) for v in fb.unwrap(data)]
        centre = (values[0] * M, values[1] * M, values[2] * M)
        axis = (values[3], values[4], values[5])
        side = values[6] * M
        # The centre given is the base's: the cube sits a half side further on.
        self.world.cubes += 1
        return Cube(self.world, _add(centre, _scale(axis, side / 2.0)), axis, side)


class App(fb.App):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.modeler = Modeler(world)

    def GetModeler(self) -> Modeler:  # noqa: N802
        self.need("GetModeler")
        return self.modeler


class Model(fb.Com):
    """The part (doc type 1) or assembly (2) document."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

    def GetType(self) -> int:  # noqa: N802
        return self.world.doc_type

    def GetBodies2(self, kind: int, visible_only: bool) -> Any:  # noqa: N802
        assert kind == bd.SOLID_BODY
        return tuple(self.world.bodies) or None

    def FeatureByName(self, name: str) -> Any:  # noqa: N802
        return self.world.named.get(name)

    def GetComponents(self, top_level: bool) -> Any:  # noqa: N802
        return tuple(self.world.top)


@dataclass
class World:
    """The fake document, what was done to its bodies, and its failure switches."""

    bodies: list[Body] = field(default_factory=list)
    top: list[Any] = field(default_factory=list)
    named: dict[str, Any] = field(default_factory=dict)
    doc_type: int = 1
    copies: int = 0
    booleans: int = 0
    cubes: int = 0
    evaluations: int = 0
    #: Loops come with their edges reordered and every other one reversed.
    shuffle: bool = True
    #: A circle's parameters aren't its angles (the sweep needs a point).
    spans_not_angles: bool = False
    evaluate_fails: bool = False
    #: ICurve.Evaluate2 calls that may still succeed.
    evaluations_left: int = 10**9
    circle_params_fail: bool = False
    #: ICurve's own parameter: the edge's (edge), or 0 to 1 over it (unit).
    curve_params: str = "edge"
    #: Circles and arcs that IsCircle doesn't call circles.
    circles_as_splines: bool = False
    edge_evaluations: int = 0
    edge_evaluate_fails: bool = False
    #: IEdge.GetClosestPointOn calls; failing; not trimmed to an arc's ends.
    closest: int = 0
    closest_fails: bool = False
    closest_untrimmed: bool = False
    end_params_fail: bool = False
    reverse_fails: bool = False
    curve_fails: bool = False
    outer_unread: bool = False
    area_fails: bool = False
    loops_fail: bool = False
    faces_fail: bool = False
    copy_fails: bool = False
    box_fails: bool = False
    boolean_error: Exception | None = None
    code: Any = None

    def __post_init__(self) -> None:
        self.model = Model(self)
        self.app = App(self)

    def body(self, name: str, *lumps: Lump) -> Body:
        made = Body(self, name, list(lumps))
        self.bodies.append(made)
        return made

    def add_plane(self, name: str, origin_mm: list[float], normal: list[float]) -> None:
        self.named[name] = PlaneFeature(
            "RefPlane", RefPlane([v / M for v in origin_mm], normal)
        )

    def faces(self, lump: Lump, low: float, high: float) -> list[Face]:
        """A piece of ``lump`` from ``low`` to ``high``: two caps and its sides."""
        d = lump.d
        sides = [
            Face(
                self,
                lump,
                "side",
                normal=lump.v if seg.kind == "line" else (0.0, 0.0, 0.0),
            )
            for ring in lump.rings
            for seg in ring.segs
        ]
        return [
            *sides[:1],
            Face(self, lump, "cap", low, _scale(d, -1.0)),
            *sides[1:],
            Face(self, lump, "cap", high, d),
        ]


__all__ = [
    "Body",
    "Lump",
    "Ring",
    "Seg",
    "World",
    "arc",
    "circle",
    "ellipse",
    "line",
    "obround",
    "rectangle",
    "round_ring",
]
