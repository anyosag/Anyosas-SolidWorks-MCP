"""Helices and spirals on a circle sketch (``create_helix``, ``create_spring``).

SolidWorks' Helix/Spiral feature is built from a sketch holding one circle,
while that sketch is still open: the live sweep test
(``test_create_sweep_circular_profile_along_helix``) found that
``IModelDoc2.InsertHelix`` takes the open sketch and must not have it exited
or selected again first. ``InsertHelix`` returns nothing, so the new feature
is read with ``IModelDocExtension.GetLastFeatureAdded``
(:func:`edge_feature_check.newest_feature`) and must be a ``Helix``.

The calls, from the type library (gen_py) and the API help (SOLIDWORKS 2026):

* constant pitch: ``IModelDoc2.InsertHelix(Reversed, Clockwised, Tapered,
  Outward, Helixdef, Height, Pitch, Revolution, TaperAngle, Startangle)``,
  lengths in metres and angles in radians. ``Helixdef`` is
  ``swHelixDefinedBy_e``; a helix is always given by height and pitch (2),
  as the live test built it, and a spiral is ``swHelixDefinedBySpiral`` (3)
  with pitch and revolutions. ``Reversed`` false runs the helix along the
  circle's normal.
* variable pitch: ``IFeatureManager.InsertVariablePitchHelix(Reversed,
  Clockwise, Helixdef, Startangle)`` with
  ``swHelixDefinedByHeightAndRevolution`` (1), then
  ``AddVariablePitchHelixFirstPitchAndDiameter(FirstPitch, FirstDiameter)``
  for the start and ``AddVariablePitchHelixSegment(Height, Diameter, Pitch)``
  for each later row, where, defined by height and revolution, the third
  argument is the turns (the API help's two variable-pitch examples pass
  heights and turns counted from the start). ``EndVariablePitchHelix``
  returns the feature.

The ends and the hand are read back from the curve
(``IFeature.GetSpecificFeature2`` is an ``IReferenceCurve``; its segments are
edges): ``GetCurveParams2`` gives each edge's end points and parameters, and
``IEdge.Evaluate2`` a point just past the start, which with the axis gives
the hand. Every read is best-effort: one that fails leaves None.

Which way ``Clockwise`` turns is not in the API help. Taken here: seen from
the side the sketch's normal points to, so an unreversed helix (coming
toward that viewer) is right-handed when counter-clockwise. A call that
asks for a ``hand`` reads the hand built, and builds the helix again the
other way when it came out wrong.

Not yet run on SolidWorks: the variable-pitch calls, the taper and spiral,
the hand and the curve reads (``tests/scripts/probe_glauco_helix.py``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .com_utils import as_list
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .raw_dispatch import call

#: ``swHelixDefinedBy_e``.
DEFINED_BY_HEIGHT_AND_REVOLUTION = 1
DEFINED_BY_HEIGHT_AND_PITCH = 2
DEFINED_BY_SPIRAL = 3
#: ``IFeature.GetTypeName2`` of a Helix/Spiral feature.
HELIX_TYPE = "Helix"
#: The most turns a helix may have: each one is curve the sweep must follow.
MAX_REVOLUTIONS = 500.0
#: The steepest taper SolidWorks can build, degrees.
MAX_TAPER_DEG = 89.0
#: How far past the start (a share of the edge's parameter range) the
#: point that gives the hand is read.
NEAR_START = 0.01
HANDS = ("right", "left")


def _invalid(text: str) -> ValueError:
    return ValueError(f"Invalid request: {text}")


def _positive(value: float | None, name: str) -> float | None:
    if value is not None and not value > 0:
        raise _invalid(f"{name} must be positive, not {value:g}")
    return value


def helix_numbers(
    pitch: float | None, height: float | None, revolutions: float | None
) -> tuple[float, float, float]:
    """Pitch, height and turns of a constant-pitch helix from any two of them.

    Raises:
        ValueError: ``Invalid request``: not exactly two given, or one isn't
            positive.
    """
    given = {
        "pitch_mm": _positive(pitch, "pitch_mm"),
        "height_mm": _positive(height, "height_mm"),
        "revolutions": _positive(revolutions, "revolutions"),
    }
    named = [name for name, value in given.items() if value is not None]
    if len(named) != 2:
        raise _invalid(
            "give two of pitch_mm, height_mm and revolutions"
            + (f" (got {', '.join(named)})" if named else "")
        )
    if pitch is not None and height is not None:
        return float(pitch), float(height), float(height) / float(pitch)
    turns = float(revolutions or 0.0)
    if pitch is not None:
        return float(pitch), float(pitch) * turns, turns
    return float(height or 0.0) / turns, float(height or 0.0), turns


def _check_regions(
    regions: Sequence[Sequence[float]], first_pitch: float | None
) -> None:
    """Refuse variable-pitch rows that don't start at 0 or don't climb."""
    rows = [[float(v) for v in row] for row in regions]
    if len(rows) < 2 or any(len(row) != 2 for row in rows):
        raise _invalid("regions needs two or more [revolutions, height_mm] rows")
    if rows[0] != [0.0, 0.0]:
        raise _invalid(f"the first region row must be [0, 0], not {rows[0]}")
    for before, after in zip(rows, rows[1:], strict=False):
        if not (after[0] > before[0] and after[1] > before[1]):
            raise _invalid(
                f"region rows must climb in turns and height: {before}, {after}"
            )
    if first_pitch is None or not first_pitch > 0:
        raise _invalid("a variable-pitch helix needs a positive first_pitch_mm")


def check_helix(params: Any) -> dict[str, Any]:
    """The helix's numbers, or why it can't be built (before SolidWorks is touched).

    Args:
        params: A :class:`~solidworks_mcp.adapters.base.HelixParameters`.

    Returns:
        dict[str, Any]: ``kind`` (``helix``, ``spiral`` or ``variable``),
        ``pitch_mm`` (None for a variable pitch), ``height_mm`` (None for a
        spiral) and ``revolutions``.

    Raises:
        ValueError: ``Invalid request``: the reason.
    """
    _positive(params.diameter_mm, "diameter_mm")
    if params.hand is not None and params.hand not in HANDS:
        raise _invalid(f"hand {params.hand!r} is not right or left")
    taper = float(params.taper_angle_deg or 0.0)
    if abs(taper) > MAX_TAPER_DEG:
        raise _invalid(f"taper_angle_deg {taper:g} is steeper than {MAX_TAPER_DEG:g}")
    if params.regions:
        if params.spiral or taper:
            raise _invalid("a variable-pitch helix takes no spiral or taper")
        _check_regions(params.regions, params.first_pitch_mm)
        turns, height = (float(v) for v in params.regions[-1])
        numbers = {
            "kind": "variable",
            "pitch_mm": None,
            "height_mm": height,
            "revolutions": turns,
        }
    elif params.spiral:
        if params.height_mm is not None or taper:
            raise _invalid("a spiral lies in its plane: it takes no height_mm or taper")
        if params.pitch_mm is None or params.revolutions is None:
            raise _invalid(
                "a spiral needs pitch_mm (the gap between turns) and revolutions"
            )
        _positive(params.pitch_mm, "pitch_mm")
        _positive(params.revolutions, "revolutions")
        numbers = {
            "kind": "spiral",
            "pitch_mm": float(params.pitch_mm),
            "height_mm": None,
            "revolutions": float(params.revolutions),
        }
    else:
        pitch, height, turns = helix_numbers(
            params.pitch_mm, params.height_mm, params.revolutions
        )
        if (
            taper < 0
            and height * math.tan(math.radians(-taper)) >= params.diameter_mm / 2
        ):
            raise _invalid(
                f"a {-taper:g} degree inward taper over {height:g} mm narrows the "
                f"Ø{params.diameter_mm:g} mm helix to nothing"
            )
        numbers = {
            "kind": "helix",
            "pitch_mm": pitch,
            "height_mm": height,
            "revolutions": turns,
        }
    if numbers["revolutions"] > MAX_REVOLUTIONS:
        raise _invalid(
            f"{numbers['revolutions']:g} turns is more than {MAX_REVOLUTIONS:g}; "
            "split it or use a coarser pitch"
        )
    return numbers


def clockwise_for(hand: str, reverse: bool) -> bool:
    """SolidWorks' Clockwise for a hand, as this module takes it (see the notes)."""
    return (hand == "right") == bool(reverse)


# ---- geometry ---------------------------------------------------------------


def _sub(a: Sequence[float], b: Sequence[float]) -> list[float]:
    return [float(x) - float(y) for x, y in zip(a, b, strict=True)]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return float(sum(float(x) * float(y) for x, y in zip(a, b, strict=True)))


def _cross(a: Sequence[float], b: Sequence[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _unit(v: Sequence[float]) -> list[float] | None:
    length = math.sqrt(_dot(v, v))
    return [float(c) / length for c in v] if length > 1e-12 else None


def axis_of(axes: Any, center_mm: Sequence[float]) -> dict[str, Any] | None:
    """The helix's axis in model mm: the circle's centre and the plane's normal.

    Args:
        axes: ``create_sketch``'s ``axes`` (``x``, ``y``, ``normal``,
            ``origin_mm``), or None.
        center_mm: The circle's centre in sketch [x, y], mm.

    Returns:
        dict | None: ``point_mm`` and ``normal`` (unit), or None without axes.
    """
    if not isinstance(axes, dict):
        return None
    try:
        origin = [float(c) for c in axes["origin_mm"]]
        x_axis = [float(c) for c in axes["x"]]
        y_axis = [float(c) for c in axes["y"]]
        normal = _unit([float(c) for c in axes["normal"]])
    except (KeyError, TypeError, ValueError):
        return None
    if normal is None or len(origin) != 3:
        return None
    cx, cy = (float(c) for c in center_mm)
    point = [
        o + cx * a + cy * b for o, a, b in zip(origin, x_axis, y_axis, strict=True)
    ]
    return {"point_mm": point, "normal": normal}


def _axial_radial(point: Sequence[float], axis: dict[str, Any]) -> tuple[float, float]:
    offset = _sub(point, axis["point_mm"])
    along = _dot(offset, axis["normal"])
    radial = math.sqrt(max(_dot(offset, offset) - along * along, 0.0))
    return along, radial


def hand_of(
    start: Sequence[float],
    near: Sequence[float],
    end: Sequence[float],
    axis: dict[str, Any],
) -> str | None:
    """``right`` or ``left``: how the curve turns about the way it advances.

    Args:
        start: The curve's start, mm.
        near: A point just past the start, mm.
        end: The curve's end, mm.
        axis: :func:`axis_of`.

    Returns:
        str | None: None for a curve that doesn't advance along the axis (a
        spiral) or doesn't turn.
    """
    normal = axis["normal"]
    advance = _dot(_sub(end, start), normal)
    if abs(advance) < 1e-9:
        return None
    way = normal if advance > 0 else [-c for c in normal]

    def radial(point: Sequence[float]) -> list[float]:
        offset = _sub(point, axis["point_mm"])
        along = _dot(offset, way)
        return [o - along * w for o, w in zip(offset, way, strict=True)]

    turn = _dot(_cross(radial(start), radial(near)), way)
    if abs(turn) < 1e-12:
        return None
    return "right" if turn > 0 else "left"


# ---- COM --------------------------------------------------------------------


def _metres(value: float | None) -> float:
    return float(value or 0.0) / 1000.0


def _insert_constant(
    adapter: Any, model: Any, params: Any, numbers: dict[str, Any], clockwise: bool
) -> Any:
    """``IModelDoc2.InsertHelix`` for a helix or a spiral; returns nothing."""
    taper = float(params.taper_angle_deg or 0.0)
    spiral = numbers["kind"] == "spiral"
    _flag(adapter, model, "InsertHelix")
    model.InsertHelix(
        bool(params.reverse_direction),
        bool(clockwise),
        bool(taper),
        taper > 0,
        DEFINED_BY_SPIRAL if spiral else DEFINED_BY_HEIGHT_AND_PITCH,
        0.0 if spiral else _metres(numbers["height_mm"]),
        _metres(numbers["pitch_mm"]),
        float(numbers["revolutions"]),
        math.radians(abs(taper)),
        math.radians(float(params.start_angle_deg or 0.0)),
    )
    return None


def _insert_variable(adapter: Any, model: Any, params: Any, clockwise: bool) -> Any:
    """The variable-pitch calls, start to end; the feature ``EndVariablePitchHelix`` gave."""
    manager = _attempt(adapter, lambda: model.FeatureManager)
    if manager is None:
        raise RuntimeError("the part's FeatureManager could not be read")
    _flag(adapter, manager, "EndVariablePitchHelix")
    started = manager.InsertVariablePitchHelix(
        bool(params.reverse_direction),
        bool(clockwise),
        DEFINED_BY_HEIGHT_AND_REVOLUTION,
        math.radians(float(params.start_angle_deg or 0.0)),
    )
    if not started:
        raise RuntimeError(
            "SolidWorks would not start a variable-pitch helix "
            "(IFeatureManager.InsertVariablePitchHelix returned false)"
        )
    diameter = _metres(params.diameter_mm)
    if not manager.AddVariablePitchHelixFirstPitchAndDiameter(
        _metres(params.first_pitch_mm), diameter
    ):
        raise RuntimeError(
            "SolidWorks refused the variable-pitch helix's first region "
            f"(pitch {params.first_pitch_mm:g} mm)"
        )
    for turns, height in list(params.regions)[1:]:
        if not manager.AddVariablePitchHelixSegment(
            _metres(height), diameter, float(turns)
        ):
            raise RuntimeError(
                f"SolidWorks refused the variable-pitch region at {turns:g} turns, "
                f"{height:g} mm"
            )
    return manager.EndVariablePitchHelix()


def new_helix(adapter: Any, model: Any, returned: Any) -> Any:
    """The helix the call made, or None when no new feature is one.

    The feature the call returned or the last one added
    (``GetLastFeatureAdded``), then the last in the tree
    (``FeatureByPositionReverse(0)``): a helix is never refused for being
    found the second way.
    """
    from .edge_feature_check import newest_feature

    _flag(adapter, model, "FeatureByPositionReverse")
    for find in (
        lambda: newest_feature(adapter, returned),
        lambda: model.FeatureByPositionReverse(0),
    ):
        feature = _attempt(adapter, find)
        if feature is None:
            continue
        kind = _attempt(adapter, lambda f=feature: call(f, "IFeature", "GetTypeName2"))
        if kind == HELIX_TYPE:
            return feature
    return None


def _edge_ends(adapter: Any, edge: Any) -> list[tuple[list[float], list[float]]]:
    """Each end of an edge (mm) with a point just inside it (mm)."""
    _attempt(adapter, lambda: call(edge, "IEdge", "GetCurve"))
    params = [
        float(v)
        for v in as_list(
            _attempt(adapter, lambda: call(edge, "IEdge", "GetCurveParams2"))
        )
    ]
    if len(params) < 8:
        return []
    low, high = params[6], params[7]
    ends = []
    for point, inside in (
        (params[0:3], low + NEAR_START * (high - low)),
        (params[3:6], high - NEAR_START * (high - low)),
    ):
        near = as_list(
            _attempt(adapter, lambda u=inside: call(edge, "IEdge", "Evaluate2", u, 0))
        )
        if len(near) < 3:
            continue
        ends.append(
            ([c * 1000.0 for c in point], [float(c) * 1000.0 for c in near[:3]])
        )
    return ends


def curve_reads(
    adapter: Any, feature: Any, axis: dict[str, Any] | None, diameter_mm: float
) -> dict[str, Any]:
    """The helix's start and end (mm) and its hand, read from its curve.

    The start is the end on the base circle (on the plane, at the circle's
    radius), whichever way SolidWorks runs the edges.

    Returns:
        dict[str, Any]: ``start_mm``, ``end_mm`` and ``hand``; each None when
        it couldn't be read.
    """
    found: dict[str, Any] = {"start_mm": None, "end_mm": None, "hand": None}
    curve = _attempt(adapter, lambda: call(feature, "IFeature", "GetSpecificFeature2"))
    if curve is None or axis is None:
        return found
    edges = as_list(
        _attempt(adapter, lambda: call(curve, "IReferenceCurve", "GetSegments"))
    )
    if not edges:
        edges = as_list(
            _attempt(adapter, lambda: call(curve, "IReferenceCurve", "GetFirstSegment"))
        )
    ends = [end for edge in edges for end in _edge_ends(adapter, edge)]
    if len(ends) < 2:
        return found

    def off_start(end: tuple[list[float], list[float]]) -> float:
        along, radial = _axial_radial(end[0], axis)
        return abs(along) + abs(radial - diameter_mm / 2.0)

    ordered = sorted(ends, key=off_start)
    (start, near), (end, _inside) = ordered[0], ordered[-1]
    found["start_mm"] = [round(c, 4) + 0.0 for c in start]
    found["end_mm"] = [round(c, 4) + 0.0 for c in end]
    found["hand"] = hand_of(start, near, end, axis)
    return found


def _sketch_closed(adapter: Any) -> None:
    """The helix took its sketch: the adapter has no sketch open now."""
    manager = getattr(adapter, "currentSketchManager", None)
    if manager is not None:
        _attempt(adapter, lambda: setattr(manager, "AddToDB", False))
    adapter.currentSketch = None
    adapter.currentSketchManager = None
    adapter._last_sketch_name = None
    reset = getattr(adapter, "_reset_sketch_entity_registry", None)
    if callable(reset):
        reset()


def make_helix(
    adapter: Any,
    params: Any,
    numbers: dict[str, Any],
    clockwise: bool,
    sketch: str,
    opened: dict[str, Any],
) -> dict[str, Any]:
    """Build the helix from the open circle sketch; what was built.

    Args:
        adapter: A connected adapter, the circle sketch open.
        params: The helix (``HelixParameters``).
        numbers: :func:`check_helix`'s numbers.
        clockwise: SolidWorks' Clockwise to build with.
        sketch: The circle sketch's name.
        opened: The sketch's ``create_sketch`` metadata: ``plane`` (its tree
            name) and ``axes``.

    Returns:
        dict[str, Any]: ``name``, ``sketch``, ``plane``, the numbers, the
        options, ``axis`` and :func:`curve_reads`.

    Raises:
        RuntimeError: SolidWorks refused a call or made no helix.
    """
    model = adapter.currentModel
    if numbers["kind"] == "variable":
        returned = _insert_variable(adapter, model, params, clockwise)
    else:
        returned = _insert_constant(adapter, model, params, numbers, clockwise)
    feature = new_helix(adapter, model, returned)
    if feature is None:
        raise RuntimeError(
            f"SolidWorks made no {numbers['kind']} from the Ø{params.diameter_mm:g} mm "
            f"circle on {params.plane} (the last feature added is not a Helix). "
            "Check that the plane exists and the numbers are sensible."
        )
    _sketch_closed(adapter)
    name = _attempt(adapter, lambda: call(feature, "IFeature", "Name"))
    axis = axis_of(opened.get("axes"), params.center_mm)
    reads = curve_reads(adapter, feature, axis, float(params.diameter_mm))
    data: dict[str, Any] = {
        "name": str(name) if name else None,
        "sketch": sketch,
        "plane": opened.get("plane") or params.plane,
        **numbers,
        "diameter_mm": float(params.diameter_mm),
        "start_angle_deg": float(params.start_angle_deg or 0.0),
        "clockwise": bool(clockwise),
        "reverse_direction": bool(params.reverse_direction),
        "taper_angle_deg": float(params.taper_angle_deg or 0.0),
        "axis": axis,
        **reads,
    }
    if numbers["kind"] == "variable":
        data["regions"] = [list(row) for row in params.regions]
        data["first_pitch_mm"] = float(params.first_pitch_mm)
    return data


def _name(data: Any) -> str:
    """The sketch name ``create_sketch`` gave (``PyWin32Adapter`` gives a string)."""
    return str(data or "")


async def _discard_sketch(adapter: Any, sketch: str) -> None:
    """Close the helix's sketch if it is still open, and delete it."""
    from .bodies import delete_features

    await adapter.exit_sketch()

    def delete() -> None:
        model = adapter.currentModel
        feature = _attempt(adapter, lambda: model.FeatureByName(sketch))
        if feature is not None:
            delete_features(adapter, model, [feature])

    if sketch:
        adapter._handle_com_operation("discard_helix_sketch", delete)


async def build_helix(
    adapter: Any, params: Any, numbers: dict[str, Any], clockwise: bool
) -> Any:
    """Sketch the circle, build the helix from it; a refused helix leaves nothing."""
    from ..base import AdapterResult, AdapterResultStatus

    opened = await adapter.create_sketch(params.plane)
    if not opened.is_success:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=f"Could not open a sketch on {params.plane} for the helix: {opened.error}",
        )
    sketch = _name(opened.data)
    found = dict(opened.metadata or {})
    cx, cy = (float(c) for c in params.center_mm)
    circle = await adapter.add_circle(cx, cy, float(params.diameter_mm) / 2.0)
    if not circle.is_success:
        await _discard_sketch(adapter, sketch)
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=f"Could not draw the helix's circle: {circle.error}",
        )
    made = adapter._handle_com_operation(
        "create_helix",
        lambda: make_helix(adapter, params, numbers, clockwise, sketch, found),
    )
    if not made.is_success:
        await _discard_sketch(adapter, sketch)
    return made


class SolidWorksHelixMixin:
    """``create_helix`` on ``PyWin32Adapter``."""

    async def create_helix(self, params: Any) -> Any:
        """Make a helix or spiral on a new circle sketch.

        A ``hand`` that came out the other way is built again with
        Clockwise turned over, once; the reply says so
        (``clockwise_turned``).

        Returns:
            AdapterResult[dict[str, Any]]: :func:`make_helix`'s data.
        """
        from ..base import AdapterResult, AdapterResultStatus
        from .threads import part_guard

        try:
            numbers = check_helix(params)
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        refused = part_guard(self, "create_helix")
        if refused is not None:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=refused)
        clockwise = (
            bool(params.clockwise)
            if params.hand is None
            else clockwise_for(params.hand, params.reverse_direction)
        )
        made = await build_helix(self, params, numbers, clockwise)
        built = (made.data or {}).get("hand") if made.is_success else None
        if params.hand is None or built is None or built == params.hand:
            return made
        removed = await self.delete_feature(  # type: ignore[attr-defined]
            made.data["name"], delete_absorbed=True
        )
        if not removed.is_success:
            made.data["warning"] = (
                f"It came out {built}-handed, not {params.hand}, and could not be "
                f"deleted to build again: {removed.error}"
            )
            return made
        again = await build_helix(self, params, numbers, not clockwise)
        if again.is_success:
            again.data["clockwise_turned"] = True
        return again
