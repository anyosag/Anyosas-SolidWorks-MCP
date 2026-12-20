"""Travel along a line: slide a body or component and find where it hits.

The straight-line counterpart of ``rotation_clearance``. The GlauCO airless
pump session (2026-12-19) needed a plunger's stroke, an eye-cup's press
travel and a bottle's screw-in depth. ``linear_travel`` slides one body of a
part, or one component of an assembly, along a direction and reports, each
way (or only the way asked): the first contact, what it hit, and the free
travel up to the end of the range.

The search (:class:`Travel`, pure, tested on boxes and balls):

* steps from the start (0) out to each end of the range. A step where the
  moved part overlaps another is a contact; the last clear position and it
  are bisected down to ``tolerance_mm``, on the overlap only;
* where the gap to the nearest other was measured, the next step is that gap
  when it is longer than ``step_mm``: a part moved in a straight line by
  less than its gap can't meet anything, as every point moves exactly that
  far. So free space is crossed in one step. ``reach_mm`` is that gap, or a
  box distance where a distance didn't read (the boxes' distance is a lower
  bound). A wall thinner than ``step_mm`` within the step can still be
  passed unseen, as in ``rotation_clearance``;
* another part it already overlaps where it is (a press fit, a seal modelled
  compressed) is left out (``left_out``), and the rest are checked.

A contact is an *overlap* over :data:`bodies.OVERLAP_MM3`, as in
``rotation_clearance``, so faces resting on each other at the start, or a pin
line to line in its bore, don't stop it.

The COM, per position, as ``check_interference`` and ``rotation_clearance``
already do it:

* **bodies** (a part): ``IBody2.Copy`` of the moving body, moved by
  ``ApplyTransform`` (``IMathUtility.CreateTransform`` of a shift), so the
  part is not changed. The overlap is ``Operations2(SWBODYINTERSECT)`` on
  fresh copies; its pieces' ``GetMassProperties`` give its volume and where
  it is. The gap is ``IModelDoc2.ClosestDistance`` between the copy's faces
  and the others', nearest face boxes first;
* **components** (an assembly): ``IComponent2.Transform2`` set to the slid
  placement and read back, as ``rotation_clearance`` turns one (a fixed
  component is floated for it). The overlap is on copies of each component's
  bodies (they come in its part's coordinates) placed by its ``Transform2``,
  as ``check_interference`` places them. The gap is ``ClosestDistance`` on
  the two components whole, ``measure_clearance``'s one-call answer, nearest
  boxes first. The original placement and fixed state are put back at the
  end, whatever happened.

What it hit first: the other, where the overlap is at the contact, and, when
the other's faces read, its face nearest that point: ``IFace2.GetBox`` picks
the faces near it and ``IFace2.GetClosestPointOn`` measures them, in the
other's part coordinates (``raw_dispatch.call``). ``face`` gives its kind
and box.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .. import sw_type_info as _sw_type_info
from . import limits, raw_dispatch
from .bodies import (
    BODY_INTERSECT,
    OVERLAP_MM3,
    SAME_TOOL_AND_TARGET,
    _box_m,
    _faces,
    _mass_m,
    _math_utility,
    _wrapped,
    boolean,
    box_center,
    box_overlap,
    box_volume,
    find_bodies,
    missing_bodies_message,
    nearest_points,
    solid_bodies,
    temp_copy,
    translate_box,
    translation_data,
)
from .clearance import (
    SUPPRESSED,
    TOUCHING_MM,
    InvalidRequest,
    _closest,
    _solid_bodies,
    box_distance,
    face_kind,
    nearest_pair,
    transform_box,
)
from .com_utils import as_list
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .component_visibility import is_visible
from .placement import _transform_data, unit_vector
from .rotation_clearance import (
    _component_bodies,
    _ComponentTurn,
    _mate_count,
    _placed_copy,
    _union,
)

#: The longest range (mm) one call slides through.
MAX_RANGE_MM = 2000.0
#: The most coarse steps a range may hold.
MAX_STEPS = 5000
#: The finest tolerance (mm): positions are kept to 1e-9 mm.
MIN_TOLERANCE_MM = 1e-4
#: The most samples the reply lists (``samples_total`` counts them all).
MAX_SAMPLES_LISTED = 100
#: How far (mm) from the contact point a face's box may be and still be measured.
_FACE_PAD_MM = 0.5
#: A placement that moves nothing: the rotation, translation and scale.
_IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

Box = list[float]


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(float(value), digits) + 0.0


def _mm(values: Sequence[float], digits: int = 4) -> list[float]:
    return [round(float(v) * 1000.0, digits) + 0.0 for v in values]


@dataclass
class Sample:
    """What one position gave.

    Attributes:
        at_mm: How far the moving part slid from where it is.
        overlaps: The volume (mm3) it shares with each other it meets there.
        centres: Where each of those overlaps is (mm, the document's
            coordinates).
        measured: The gap was asked for and it overlaps nothing.
        clearance_mm: The gap to the nearest other, when measured.
        nearest: That other.
        point_a_mm: The nearest point on the moving part.
        point_b_mm: The nearest point on the other.
        reach_mm: How far it can slide from here without meeting anything:
            the gap, or less where a distance didn't read (the boxes'
            distance stands in). None when not known.
    """

    at_mm: float
    overlaps: dict[str, float] = field(default_factory=dict)
    centres: dict[str, list[float]] = field(default_factory=dict)
    measured: bool = False
    clearance_mm: float | None = None
    nearest: str | None = None
    point_a_mm: list[float] | None = None
    point_b_mm: list[float] | None = None
    reach_mm: float | None = None

    @property
    def hits(self) -> list[str]:
        """The others it overlaps here, the most overlapped first."""
        return sorted(
            (n for n, v in self.overlaps.items() if v > OVERLAP_MM3),
            key=lambda n: -self.overlaps[n],
        )

    @property
    def blocked(self) -> bool:
        """It overlaps something: it can't slide here."""
        return bool(self.hits)

    @property
    def gap(self) -> float:
        """The clearance, or infinity when there is none to compare."""
        return math.inf if self.clearance_mm is None else self.clearance_mm


#: ``evaluate(at_mm, measure, others)``: the sample with the moving part slid
#: ``at_mm`` along the direction, checked against ``others``; ``measure``
#: False asks for the overlaps only.
Evaluate = Callable[[float, bool, Sequence[str]], Sample]


class Travel:
    """The search over ``[low, high]`` (0, the start, inside it).

    Args:
        evaluate: Gives the sample at a position (see :data:`Evaluate`).
        others: What the moving part must not hit, by name.
        low: The range's low end, at most 0 (mm).
        high: Its high end, at least 0.
        step: The coarse step.
        tolerance: How finely contacts are narrowed.
        check: Called before each evaluation (``limits.check``).
    """

    def __init__(
        self,
        evaluate: Evaluate,
        others: Sequence[str],
        low: float,
        high: float,
        step: float,
        tolerance: float,
        check: Callable[[], None] = lambda: None,
    ) -> None:
        self.evaluate = evaluate
        self.others = list(others)
        self.low, self.high = float(low), float(high)
        self.step, self.tolerance = float(step), float(tolerance)
        self.check = check
        self.samples: dict[float, Sample] = {}
        self.left_out: dict[str, float] = {}
        self.found: dict[int, tuple[float, float] | None] = {1: None, -1: None}
        self.evaluations = 0

    def at(self, distance: float, measure: bool = True) -> Sample:
        """The sample at ``distance``, evaluated once (again only to add the gap)."""
        key = round(float(distance), 9) + 0.0
        known = self.samples.get(key)
        if known is not None and (known.measured or known.blocked or not measure):
            return known
        self.check()
        self.evaluations += 1
        sample = self.evaluate(key, measure, list(self.others))
        sample.at_mm = key
        sample.measured = measure and not sample.blocked
        self.samples[key] = sample
        return sample

    def walk(self, sign: int, end: float) -> None:
        """Steps from 0 toward ``end`` until one overlaps; free space in one step."""
        here = 0.0
        sample = self.at(here)
        while sign * (end - here) > 1e-9:
            reach = sample.reach_mm if sample.reach_mm is not None else 0.0
            here += sign * max(self.step, reach)
            if sign * (here - end) > 0:
                here = end
            sample = self.at(here)
            if sample.blocked:
                return

    def contact(self, sign: int) -> tuple[float, float] | None:
        """``(free_to, first_contact)`` toward ``sign``, bisected; None without one."""
        ordered = sorted((a for a in self.samples if sign * a > 0 or a == 0.0), key=abs)
        hit = next((a for a in ordered if self.samples[a].blocked), None)
        if hit is None or hit == 0.0:
            return None
        lo = max((a for a in ordered if abs(a) < abs(hit)), key=abs)
        hi = hit
        while abs(hi - lo) > self.tolerance:
            middle = round((lo + hi) / 2.0, 9) + 0.0  # as :meth:`at` keys it
            if self.at(middle, measure=False).blocked:
                hi = middle
            else:
                lo = middle
        return lo, hi

    def run(self) -> dict[str, Any]:
        """The search; see :meth:`report` for what it returns."""
        start = self.at(0.0)
        if start.blocked:
            self.left_out = {name: start.overlaps[name] for name in start.hits}
            self.others = [n for n in self.others if n not in self.left_out]
            self.samples.clear()
            if not self.others:
                return self.report()
            start = self.at(0.0)
            if start.blocked:  # an overlap that only shows with fewer others
                self.others = []
                return self.report()
        for sign, end in ((1, self.high), (-1, self.low)):
            if end != 0.0:
                self.walk(sign, end)
                self.found[sign] = self.contact(sign)
        return self.report()

    def _hit(self, at: float) -> dict[str, Any]:
        """What the moving part meets at ``at``: the most overlapped first."""
        sample = self.samples[at]
        names = sample.hits
        centre = sample.centres.get(names[0])
        hit: dict[str, Any] = {
            "other": names[0],
            "overlap_mm3": _round(sample.overlaps[names[0]], 6),
            "at_mm": [round(v, 4) + 0.0 for v in centre] if centre else None,
        }
        if len(names) > 1:
            hit["also"] = names[1:]
        return hit

    def report(self) -> dict[str, Any]:
        """The search's findings.

        Returns:
            dict[str, Any]: ``interfering_at_start`` (it overlaps every other
            where it is, so nothing was slid) and ``left_out`` (the others it
            overlaps at the start, with ``overlap_mm3``); ``start_clearance_mm``
            and ``start_nearest``; ``positive`` and ``negative``
            (``to_mm``, ``first_contact_mm`` (None: none), ``free_to_mm``
            and ``hit``: ``other``, ``overlap_mm3``, ``at_mm``);
            ``free_travel_mm`` (between the two ``free_to_mm``);
            ``clearance_measured`` (a gap read anywhere); ``samples`` (each
            position's ``clearance_mm``), ``samples_total`` and
            ``evaluations``. No smallest gap: a jump across free space lands
            touching the next part, so it would be 0 at every contact.
        """
        stuck = not self.others
        start = self.samples.get(0.0)
        directions: dict[str, dict[str, Any]] = {}
        for key, sign, end in (("positive", 1, self.high), ("negative", -1, self.low)):
            found = None if stuck else self.found[sign]
            directions[key] = {
                "to_mm": end,
                "first_contact_mm": _round(found[1], 4) if found else None,
                "free_to_mm": None
                if stuck
                else (_round(found[0], 4) if found else end),
                "hit": self._hit(found[1]) if found else None,
            }
        free = None
        if not stuck:
            free = _round(
                directions["positive"]["free_to_mm"]
                - directions["negative"]["free_to_mm"],
                4,
            )
        measured = any(s.clearance_mm is not None for s in self.samples.values())
        ordered = [self.samples[a] for a in sorted(self.samples)]
        return {
            "interfering_at_start": stuck,
            "left_out": [
                {"other": name, "overlap_mm3": _round(volume, 6)}
                for name, volume in self.left_out.items()
            ],
            "start_clearance_mm": (
                _round(start.clearance_mm, 6) if start and not stuck else None
            ),
            "start_nearest": start.nearest if start and not stuck else None,
            **directions,
            "free_travel_mm": free,
            "clearance_measured": measured,
            "evaluations": self.evaluations,
            "samples_total": len(ordered),
            "samples": [
                {
                    "at_mm": _round(s.at_mm, 4),
                    "clearance_mm": _round(s.clearance_mm, 6),
                    "overlap_mm3": _round(sum(s.overlaps.values()), 6),
                    "contact": s.blocked,
                }
                for s in ordered[:MAX_SAMPLES_LISTED]
            ],
        }


def range_problem(
    range_mm: Sequence[float], step_mm: float, tolerance_mm: float
) -> str | None:
    """What is wrong with a range, step or tolerance, or None.

    The range must hold the start (0), span at most :data:`MAX_RANGE_MM` in
    at most :data:`MAX_STEPS` steps; the tolerance can't exceed the step.
    """
    low, high = (float(v) for v in range_mm)
    if not low <= 0.0 <= high or low == high:
        return (
            f"range_mm [{low:g}, {high:g}] must run from at most 0 to at least 0: "
            "0 is where it is now."
        )
    if high - low > MAX_RANGE_MM:
        return f"range_mm spans at most {MAX_RANGE_MM:g} mm."
    if not MIN_TOLERANCE_MM <= tolerance_mm <= step_mm:
        return (
            f"tolerance_mm ({tolerance_mm:g}) must be at least {MIN_TOLERANCE_MM:g} "
            f"and at most step_mm ({step_mm:g})."
        )
    if (high - low) / step_mm > MAX_STEPS:
        return (
            f"range_mm holds {(high - low) / step_mm:.0f} steps of step_mm; at most "
            f"{MAX_STEPS}: raise step_mm."
        )
    return None


def check_range(range_mm: Sequence[float], step_mm: float, tolerance_mm: float) -> None:
    """Refuse what :func:`range_problem` finds.

    Raises:
        InvalidRequest: Saying what to change.
    """
    problem = range_problem(range_mm, step_mm, tolerance_mm)
    if problem:
        raise InvalidRequest(problem)


def travel(
    evaluate: Evaluate,
    others: Sequence[str],
    range_mm: Sequence[float],
    step_mm: float,
    tolerance_mm: float,
    check: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Run :class:`Travel` over ``range_mm``.

    Raises:
        InvalidRequest: A range that can't be searched, or nothing to hit.
    """
    check_range(range_mm, step_mm, tolerance_mm)
    if not others:
        raise InvalidRequest("there is nothing to slide it against.")
    return Travel(
        evaluate, others, range_mm[0], range_mm[1], step_mm, tolerance_mm, check
    ).run()


def slid(
    data: Sequence[float], direction: Sequence[float], at_mm: float
) -> list[float]:
    """A placement's 16 values moved ``at_mm`` along the unit ``direction``.

    The translation is in metres; the rotation, scale and the rest are kept.

    Raises:
        ValueError: ``data`` isn't 16 values.
    """
    values = [float(v) for v in data]
    if len(values) != 16:
        raise ValueError(f"A transform has 16 values, not {len(values)}.")
    for k in range(3):
        values[9 + k] += float(direction[k]) * float(at_mm) / 1000.0
    return values


def shift_data(direction: Sequence[float], at_mm: float) -> list[float]:
    """The 16 values of a shift of ``at_mm`` along the unit ``direction``."""
    return translation_data([float(v) * float(at_mm) / 1000.0 for v in direction])


def in_frame(
    direction: Sequence[float], rows: Sequence[Sequence[float]]
) -> list[float]:
    """A direction given in a component's own axes, in the assembly's (``d . R``).

    Raises:
        ValueError: The direction is the zero vector.
    """
    d = unit_vector(direction)
    return unit_vector(
        [sum(d[k] * float(rows[k][j]) for k in range(3)) for j in range(3)]
    )


def _facts(
    direction: Sequence[float],
    range_mm: Sequence[float],
    step_mm: float,
    tolerance_mm: float,
) -> dict[str, Any]:
    return {
        "direction": [round(float(v), 9) + 0.0 for v in direction],
        "range_mm": [float(v) for v in range_mm],
        "step_mm": float(step_mm),
        "tolerance_mm": float(tolerance_mm),
    }


# ---- boxes: the mock adapter's geometry -------------------------------------------


def box_face(
    box: Sequence[float], motion: Sequence[float], point: Sequence[float]
) -> dict[str, Any] | None:
    """The face of ``box`` a part moving along ``motion`` meets nearest ``point``."""
    faces = []
    for k in range(3):
        if abs(motion[k]) < 1e-12:
            continue
        level = float(box[k]) if motion[k] > 0 else float(box[k + 3])
        flat = [float(v) for v in box]
        flat[k] = flat[k + 3] = level
        faces.append((abs(float(point[k]) - level), flat))
    if not faces:
        return None
    distance, flat = min(faces, key=lambda f: f[0])
    return {
        "kind": "plane",
        "box_mm": [round(v, 4) + 0.0 for v in flat],
        "distance_mm": round(distance, 4) + 0.0,
    }


def box_travel(
    moving_box_mm: Sequence[float],
    others_mm: Mapping[str, Sequence[float]],
    direction: Sequence[float],
    range_mm: Sequence[float],
    step_mm: float,
    tolerance_mm: float,
) -> dict[str, Any]:
    """The search on boxes (mm): each part stands in for its box.

    Raises:
        InvalidRequest: A range that can't be searched, or no others.
    """
    u = unit_vector(direction)
    boxes = {name: [float(v) for v in box] for name, box in others_mm.items()}

    def evaluate(at: float, measure: bool, active: Sequence[str]) -> Sample:
        box = translate_box(moving_box_mm, [u[k] * at for k in range(3)])
        sample = Sample(at)
        for name in active:
            shared = box_overlap(box, boxes[name])
            if shared is not None:
                sample.overlaps[name] = round(box_volume(shared), 6) + 0.0
                sample.centres[name] = box_center(shared)
        if sample.blocked or not measure or not active:
            return sample
        nearest = min(active, key=lambda n: box_distance(box, boxes[n]))
        gap = box_distance(box, boxes[nearest])
        point_a, point_b = nearest_points(box, boxes[nearest])
        sample.clearance_mm = round(gap, 6) + 0.0
        sample.nearest = nearest
        sample.point_a_mm = [round(v, 4) + 0.0 for v in point_a]
        sample.point_b_mm = [round(v, 4) + 0.0 for v in point_b]
        sample.reach_mm = gap
        return sample

    reply = travel(evaluate, list(boxes), range_mm, step_mm, tolerance_mm)
    for key, sign in (("positive", 1.0), ("negative", -1.0)):
        hit = reply[key]["hit"]
        if hit and hit["at_mm"]:
            hit["face"] = box_face(
                boxes[hit["other"]], [sign * v for v in u], hit["at_mm"]
            )
    return {
        **_facts(u, range_mm, step_mm, tolerance_mm),
        "others": list(boxes),
        **reply,
    }


# ---- COM: what is shared --------------------------------------------------------


def overlap_at(adapter: Any, a: Any, b: Any) -> tuple[float, list[float] | None]:
    """The volume two bodies share (mm3) and its centre (metres), from copies.

    As ``bodies.intersect_mm3``, with the pieces' centres of mass weighted
    by their volumes.

    Raises:
        RuntimeError: The bodies couldn't be copied or intersected.
    """
    first, second = temp_copy(adapter, a), temp_copy(adapter, b)
    if first is None or second is None:
        raise RuntimeError("IBody2.Copy gave nothing, so the overlap can't be read.")
    pieces, code, error = boolean(adapter, first, second, BODY_INTERSECT)
    if error is not None:
        raise RuntimeError(f"IBody2.Operations2 (common) failed: {error}")
    if not pieces and code == SAME_TOOL_AND_TARGET:
        pieces = [a]
    total, weighted = 0.0, [0.0, 0.0, 0.0]
    for piece in pieces:
        props = _mass_m(adapter, piece)
        if not props:
            continue
        volume = props[3] * 1e9
        total += volume
        weighted = [weighted[k] + volume * props[k] for k in range(3)]
    centre = [w / total for w in weighted] if total > 0 else None
    return round(total, 6) + 0.0, centre


@dataclass
class _Other:
    """What the moving part must not hit: a body of a part, or a component.

    Attributes:
        name: Its name.
        bodies: Its own solid bodies (a component's, in its part's coordinates).
        pieces: Where those are, with their boxes (metres): the bodies
            themselves in a part, temporary copies placed in an assembly.
        placement: A component's ``Transform2`` values; None for a body.
        entity: The component, for ``ClosestDistance``; None for a body.
    """

    name: str
    bodies: list[Any]
    pieces: list[tuple[Any, Box | None]]
    placement: list[float] | None = None
    entity: Any = None
    _faces: list[tuple[Any, Box]] | None = None

    @property
    def box(self) -> Box | None:
        """The box around its pieces; None when one didn't read."""
        boxes = [box for _piece, box in self.pieces]
        return None if any(b is None for b in boxes) else _union(boxes)

    def faces(self, adapter: Any) -> list[tuple[Any, Box]]:
        """A body's faces and their boxes, read the first time they are needed.

        Raises:
            RuntimeError: No face could be read.
        """
        if self._faces is None:
            self._faces = [
                face
                for body in self.bodies
                for face in _faces(adapter, self.name, body)
            ]
        return self._faces


def _bound(a: Box | None, b: Box | None) -> float:
    """The boxes' distance (m): a lower bound; 0 when one didn't read."""
    return 0.0 if a is None or b is None else box_distance(a, b)


def _overlaps(
    adapter: Any,
    sample: Sample,
    pieces: Sequence[tuple[Any, Box | None]],
    others: Mapping[str, _Other],
    active: Sequence[str],
) -> Sample:
    """Fill in what the moving pieces share with each active other."""
    for name in active:
        total, weighted = 0.0, [0.0, 0.0, 0.0]
        for piece, box in pieces:
            for target, target_box in others[name].pieces:
                if _bound(box, target_box) > 0.0:
                    continue
                volume, centre = overlap_at(adapter, piece, target)
                total += volume
                if centre is not None:
                    weighted = [weighted[k] + volume * centre[k] for k in range(3)]
        if total > 0.0:
            sample.overlaps[name] = round(total, 6) + 0.0
            sample.centres[name] = _mm([w / total for w in weighted])
    return sample


def _gap(
    sample: Sample,
    boxes_a: Sequence[Box | None],
    boxes_b: Sequence[Box | None],
    owners: Sequence[str],
    measure: Callable[[int, int], Any],
    doing: str,
) -> Sample:
    """The gap to the nearest of ``boxes_b`` (``owners[j]``'s), nearest boxes first.

    ``measure(i, j)`` gives ``ClosestDistance``'s ``(m, point_a, point_b)``
    or None. ``reach_mm`` is the gap, or less where a pair didn't read: its
    boxes' distance then stands in.
    """
    order = sorted(
        (_bound(a, b), i, j)
        for i, a in enumerate(boxes_a)
        for j, b in enumerate(boxes_b)
    )
    bounds = {(i, j): bound for bound, i, j in order}
    failed = [math.inf]

    def one(i: int, j: int) -> Any:
        got = measure(i, j)
        if got is None:
            failed[0] = min(failed[0], bounds[(i, j)])
        return got

    nearest = nearest_pair(
        [],
        [],
        one,
        touching=TOUCHING_MM / 1000.0,
        check=lambda: limits.check(doing),
        order=order,
    )
    if nearest is None:
        sample.reach_mm = None if math.isinf(failed[0]) else failed[0] * 1000.0
        return sample
    gap = nearest.distance * 1000.0
    sample.clearance_mm = 0.0 if gap <= TOUCHING_MM else round(gap, 6) + 0.0
    sample.nearest = owners[nearest.pair[1]]
    sample.point_a_mm = _mm(nearest.point_a)
    sample.point_b_mm = _mm(nearest.point_b)
    sample.reach_mm = min(gap, failed[0] * 1000.0)
    return sample


#: ``measure(name, sample)``: ``sample`` with the gap to the other ``name``
#: (:func:`_gap`).
MeasureOther = Callable[[str, Sample], Sample]


def _nearest_other(
    sample: Sample,
    box: Box | None,
    active: Sequence[str],
    others: Mapping[str, _Other],
    measure: MeasureOther,
) -> Sample:
    """The gap to the nearest active other, nearest box first.

    An other whose box is no nearer than the gap found (or the reach) isn't
    measured: its boxes' distance is a lower bound. ``reach_mm`` is the
    smallest lower bound of those measured.
    """
    order = sorted((_bound(box, others[name].box), name) for name in active)
    reach = math.inf
    for bound, name in order:
        if bound * 1000.0 >= min(reach, sample.gap):
            break
        found = measure(name, Sample(sample.at_mm))
        if found.clearance_mm is not None and found.clearance_mm < sample.gap:
            sample.clearance_mm, sample.nearest = found.clearance_mm, found.nearest
            sample.point_a_mm, sample.point_b_mm = found.point_a_mm, found.point_b_mm
        reach = min(
            reach, found.reach_mm if found.reach_mm is not None else bound * 1000.0
        )
    sample.reach_mm = None if math.isinf(reach) else reach
    return sample


def _to_part(data: Sequence[float], point_m: Sequence[float]) -> list[float]:
    """An assembly point in a component's part coordinates: ``(p - t) . R^T``."""
    rows = [data[0:3], data[3:6], data[6:9]]
    shifted = [float(point_m[j]) - float(data[9 + j]) for j in range(3)]
    return [sum(shifted[j] * float(rows[k][j]) for j in range(3)) for k in range(3)]


def _within(point: Sequence[float], box: Sequence[float], pad: float) -> bool:
    return all(
        float(box[k]) - pad <= float(point[k]) <= float(box[k + 3]) + pad
        for k in range(3)
    )


def touched_face(adapter: Any, other: _Other, point_mm: Sequence[float]) -> Any:
    """The face of ``other`` nearest a contact point, or None when none reads.

    Only faces whose box (``IFace2.GetBox``, its part's coordinates) holds
    the point, padded by :data:`_FACE_PAD_MM`, are measured
    (``IFace2.GetClosestPointOn``).

    Returns:
        dict[str, Any] | None: ``kind`` (``plane``, ``cylinder`` or
        ``other``), ``box_mm`` (in the document's coordinates) and
        ``distance_mm`` from the point.
    """
    point_m = [float(v) / 1000.0 for v in point_mm]
    local = _to_part(other.placement, point_m) if other.placement else point_m
    pad = _FACE_PAD_MM / 1000.0
    best: tuple[float, Any, Box] | None = None
    for body in other.bodies:
        faces = as_list(
            _attempt(adapter, lambda b=body: raw_dispatch.call(b, "IBody2", "GetFaces"))
        )
        for face in faces:
            limits.check("finding the face it hit")
            box = as_list(
                _attempt(
                    adapter, lambda f=face: raw_dispatch.call(f, "IFace2", "GetBox")
                )
            )
            if len(box) < 6 or not _within(local, box, pad):
                continue
            near = as_list(
                _attempt(
                    adapter,
                    lambda f=face: raw_dispatch.call(
                        f, "IFace2", "GetClosestPointOn", *local
                    ),
                )
            )
            if len(near) < 3:
                continue
            distance = math.dist(local, [float(v) for v in near[:3]])
            if best is None or distance < best[0]:
                best = (distance, face, [float(v) for v in box[:6]])
    if best is None:
        return None
    distance, face, box = best
    if other.placement:
        data = other.placement
        box = transform_box(box, [data[0:3], data[3:6], data[6:9]], data[9:12])
    return {
        "kind": face_kind(adapter, raw_dispatch.wrap(face, "IFace2")),
        "box_mm": _mm(box),
        "distance_mm": round(distance * 1000.0, 4) + 0.0,
    }


def _describe_hits(
    adapter: Any, reply: dict[str, Any], others: Mapping[str, _Other]
) -> None:
    """Add the face each way's contact hit, where it reads."""
    for key in ("positive", "negative"):
        hit = (reply.get(key) or {}).get("hit")
        if hit and hit.get("at_mm") and hit["other"] in others:
            hit["face"] = touched_face(adapter, others[hit["other"]], hit["at_mm"])


# ---- COM: bodies of a part --------------------------------------------------------


def body_linear_travel(
    adapter: Any,
    moving: str,
    others: Sequence[str] | None,
    direction: Sequence[float],
    range_mm: Sequence[float],
    step_mm: float,
    tolerance_mm: float,
) -> dict[str, Any]:
    """Slide body ``moving`` of the active part and find where it meets the others.

    Every position is a temporary copy, so the part is not changed.

    Args:
        adapter: A connected adapter with a part as ``currentModel``.
        moving: The body that slides.
        others: The bodies it must not hit; every other one when None.
        direction: The direction it slides (a unit vector, the part's axes).
        range_mm: ``[from, to]``, 0 inside it.
        step_mm: The coarse step.
        tolerance_mm: How finely contacts are found.

    Raises:
        InvalidRequest: ``moving`` among the others, a range that can't be
            searched, or no other body.
        LookupError: A body isn't in the part.
        RuntimeError: A copy couldn't be made, moved or intersected.
    """
    check_range(range_mm, step_mm, tolerance_mm)
    if others is not None and moving in others:
        raise InvalidRequest(
            f"{moving!r} is the body that slides; leave it out of others."
        )
    model = adapter.currentModel
    if others:
        found = find_bodies(adapter, model, [moving, *others])
        names = list(others)
    else:
        present = solid_bodies(adapter, model)
        found = dict(present)
        if moving not in found:
            raise LookupError(missing_bodies_message([moving], list(found)))
        names = [name for name, _body in present if name != moving]
    if not names:
        raise InvalidRequest(
            f"the part has no body but {moving!r} to slide it against."
        )
    u = unit_vector(direction)
    utility = _math_utility(adapter)
    table = {
        name: _Other(name, [found[name]], [(found[name], _box_m(adapter, found[name]))])
        for name in names
    }
    _flag(adapter, model, "ClosestDistance")

    def evaluate(at: float, measure: bool, active: Sequence[str]) -> Sample:
        values = shift_data(u, at) if at else None
        piece = _placed_copy(adapter, utility, found[moving], values, moving)
        box = _box_m(adapter, piece)
        sample = _overlaps(adapter, Sample(at), [(piece, box)], table, active)
        if sample.blocked or not measure:
            return sample
        read: list[list[tuple[Any, Box]]] = []

        def faces_to(name: str, into: Sample) -> Sample:
            if not read:
                read.append(_faces(adapter, moving, piece))
            faces_a, faces_b = read[0], table[name].faces(adapter)
            return _gap(
                into,
                [box for _f, box in faces_a],
                [box for _f, box in faces_b],
                [name] * len(faces_b),
                lambda i, j: _closest(adapter, model, faces_a[i][0], faces_b[j][0]),
                "measuring the gap while sliding",
            )

        return _nearest_other(sample, box, active, table, faces_to)

    reply = travel(
        evaluate,
        names,
        range_mm,
        step_mm,
        tolerance_mm,
        check=lambda: limits.check(f"sliding {moving} through the range"),
    )
    _describe_hits(adapter, reply, table)
    return {
        "kind": "bodies",
        "moving": moving,
        **_facts(u, range_mm, step_mm, tolerance_mm),
        "others": names,
        **reply,
    }


# ---- COM: components of an assembly -----------------------------------------------


class _ComponentSlide(_ComponentTurn):
    """Sliding one component and putting it back (``IComponent2.Transform2``)."""

    operation = "linear_travel"

    def held(self, mates: int) -> str:
        """Why the placement didn't take: ``mates`` mates, or something else."""
        return f"SolidWorks kept {self.label} where it was when it was slid" + (
            f": its {mates} mate(s) likely hold it. Suppress the mate that fixes "
            "where it sits along the direction (keep the concentric one) and try "
            "again."
            if mates
            else "; check that a pattern or an in-context reference doesn't hold it."
        )


def shown_components(
    adapter: Any, assembly: Any, leave_out: Collection[str] = ()
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The top-level components that are shown and not suppressed, by name.

    Returns:
        tuple: The components (``IComponent2``, flagged) and those passed
        over (``name`` and ``why``: ``suppressed`` or ``hidden``).

    Raises:
        RuntimeError: The assembly's components can't be read.
    """
    from .io import _as_com

    raw = adapter._attempt(lambda: assembly.GetComponents(True), default=None)
    if not isinstance(raw, (list, tuple)):
        raise RuntimeError("Could not read the assembly's components.")
    found: dict[str, Any] = {}
    skipped: list[dict[str, str]] = []
    for item in raw:
        component = _as_com(adapter, item, "IComponent2")
        if component is None:
            continue
        name = _attempt(adapter, lambda c=component: c.Name2)
        if not name or str(name) in leave_out:
            continue
        state = _attempt(adapter, lambda c=component: c.GetSuppression2())
        if state == SUPPRESSED:
            skipped.append({"name": str(name), "why": "suppressed"})
        elif is_visible(adapter, component) is False:
            skipped.append({"name": str(name), "why": "hidden"})
        else:
            found[str(name)] = component
    return found, skipped


def unusable(refusal: Exception) -> str:
    """Why ``clearance._solid_bodies`` refused a component, in a word or two."""
    text = str(refusal)
    for word in ("suppressed", "lightweight"):
        if word in text:
            return word
    return "no solid body"


def placed_bodies(
    adapter: Any, utility: Any, name: str, component: Any, label: str
) -> tuple[list[Any], list[tuple[Any, Box | None]], list[float]]:
    """A component's bodies, copies of them placed in the assembly, its placement.

    The bodies come in its part's coordinates; each copy is moved by the
    component's ``Transform2`` (none when it moves nothing), as
    ``check_interference`` places them.

    Raises:
        InvalidRequest: The component is suppressed, lightweight or holds no
            solid body.
        RuntimeError: Its placement can't be read, or a copy made or moved.
    """
    raw = _solid_bodies(adapter, component, label)
    data = _transform_data(adapter, component)
    if data is None:
        raise RuntimeError(f"The placement of {label} could not be read (Transform2).")
    moves = None if tuple(data[:13]) == _IDENTITY else data
    bodies = [_wrapped(adapter, body, "Copy", "GetBodyBox") for body in raw]
    pieces = []
    for body in bodies:
        piece = _placed_copy(adapter, utility if moves else None, body, moves, name)
        pieces.append((piece, _box_m(adapter, piece)))
    return bodies, pieces, data


def component_linear_travel(
    adapter: Any,
    moving: str,
    others: Sequence[str] | None,
    direction: Sequence[float],
    axis_frame: str,
    range_mm: Sequence[float],
    step_mm: float,
    tolerance_mm: float,
) -> dict[str, Any]:
    """Slide component ``moving`` of the active assembly and find where it meets the others.

    The component is placed at each position and put back at the end, even
    when the search fails or is stopped.

    Args:
        adapter: A connected adapter with an assembly as ``currentModel``.
        moving: The component that slides.
        others: The components it must not hit; every other shown one when
            None (those without a solid body are passed over: ``skipped``).
        direction: The direction it slides (a unit vector).
        axis_frame: ``assembly``, or ``moving`` for a direction in the
            moving component's own axes.
        range_mm: ``[from, to]``, 0 inside it.
        step_mm: The coarse step.
        tolerance_mm: How finely contacts are found.

    Raises:
        InvalidRequest: ``moving`` among the others, a range that can't be
            searched, an other that is suppressed or holds no solid body, or
            no other at all.
        Exception: A component isn't in the assembly.
        RuntimeError: Mates hold the component, or a placement or copy fails.
    """
    from .io import _find_components

    check_range(range_mm, step_mm, tolerance_mm)
    if others is not None and moving in others:
        raise InvalidRequest(
            f"{moving!r} is the component that slides; leave it out of others."
        )
    model = adapter.currentModel
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    skipped: list[dict[str, str]] = []
    if others:
        found = _find_components(adapter, assembly, [moving, *others])
        names = list(others)
    else:
        found = _find_components(adapter, assembly, [moving])
        shown, skipped = shown_components(adapter, assembly, {moving})
        found.update(shown)
        names = list(shown)
    utility = _math_utility(adapter)
    label = f"moving {moving!r}"
    slide = _ComponentSlide(adapter, model, assembly, found[moving], label, utility)
    rows = [slide.start[0:3], slide.start[3:6], slide.start[6:9]]
    u = in_frame(direction, rows) if axis_frame == "moving" else unit_vector(direction)
    mates = _mate_count(adapter, found[moving])
    moving_bodies = _component_bodies(adapter, found[moving], label)
    boxes = [box for _body, box in moving_bodies]
    start_box = None
    if all(box is not None for box in boxes):
        start_box = _union([transform_box(b, rows, slide.start[9:12]) for b in boxes])
    table: dict[str, _Other] = {}
    for name in names:
        try:
            bodies, pieces, data = placed_bodies(
                adapter, utility, name, found[name], f"other {name!r}"
            )
        except InvalidRequest as exc:
            if others:
                raise
            skipped.append({"name": name, "why": unusable(exc)})
            continue
        table[name] = _Other(name, bodies, pieces, data, found[name])
    names = list(table)
    if not names:
        raise InvalidRequest(
            f"the assembly has no shown component with a solid body but {moving!r} "
            "to slide it against."
        )
    _flag(adapter, model, "ClosestDistance")

    def evaluate(at: float, measure: bool, active: Sequence[str]) -> Sample:
        values = slid(slide.start, u, at)
        if at or slide.moved:
            slide.put(values)
        pieces = []
        for body, _box in moving_bodies:
            piece = _placed_copy(adapter, utility, body, values, moving)
            pieces.append((piece, _box_m(adapter, piece)))
        sample = _overlaps(adapter, Sample(at), pieces, table, active)
        if sample.blocked or not measure:
            return sample
        box = (
            translate_box(start_box, [v * at / 1000.0 for v in u])
            if start_box
            else None
        )

        def whole(name: str, into: Sample) -> Sample:
            return _gap(
                into,
                [box],
                [table[name].box],
                [name],
                lambda _i, _j: _closest(
                    adapter, model, found[moving], table[name].entity
                ),
                "measuring the gap while sliding",
            )

        return _nearest_other(sample, box, active, table, whole)

    try:
        reply = travel(
            evaluate,
            names,
            range_mm,
            step_mm,
            tolerance_mm,
            check=lambda: limits.check(f"sliding {moving} through the range"),
        )
        _describe_hits(adapter, reply, table)
    finally:
        restored = slide.restore()
    return {
        "kind": "components",
        "moving": moving,
        **_facts(u, range_mm, step_mm, tolerance_mm),
        "axis_frame": axis_frame,
        "others": names,
        "skipped": skipped,
        **reply,
        "restored": restored,
        "mates": mates,
    }
