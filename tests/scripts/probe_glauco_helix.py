"""Check the GlauCO helix and spring tools live: helices, circular sweeps, springs.

The GlauCO session (an airless pump core: cap, valve disc, plunger, spring)
needed a spring, and the sketch tools only drew flat shapes. ``create_helix``,
``create_sweep``'s ``circular_profile_diameter_mm``, ``create_spring`` and
``calculate_spring`` were written against the type library and the API help
and tested on fakes and the mock only. This probe settles what only
SolidWorks can:

``helix``
    ``IModelDoc2.InsertHelix`` on the open circle sketch: a Ø20 mm helix on
    Top, pitch 5 mm, 4 turns. The curve reads (``GetSpecificFeature2`` as an
    ``IReferenceCurve``, ``GetCurveParams2``, ``Evaluate2``) give its start,
    end and hand; which way ``Clockwise`` turns (``helix.clockwise_for``
    takes counter-clockwise, unreversed, as right-handed); that clockwise
    turns the hand over; ``reverse_direction`` runs it down; a 10 degree
    taper widens it; a spiral lies flat and grows by its pitch each turn.
``sweep_circle``
    ``InsertProtrusionSwept4`` with ``CircularProfile``: a Ø4 mm circle along
    a 50 mm sketch line (628.3 mm3) and a Ø2 mm circle along the helix
    (pi r^2 times the helix's length): the volumes, one body each.
``spring_closed``
    ``create_spring`` wire 1, OD 10, pitch 3, 6 active coils, closed ends
    (the variable-pitch calls): the volume against the wire's, the coil's
    box (21 mm long, 10 across), the hand, and the regions SolidWorks holds
    (``IHelixFeatureData``: count, turns, heights and the pitches it derived,
    which say how ``AddVariablePitchHelixSegment`` read its arguments).
``spring_plain_left``
    The same spring with plain ends, left-handed: 19 mm long, left hand.
``spring_ground``
    Closed and ground: two planes and two cuts, 20 mm long, flat ends, less
    volume than the wire.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes is a new part under the run folder with
the ``GlaucoHelixProbe_`` prefix, and only those are closed (nothing saved)
and deleted. It drives SolidWorks only with ``--live``; ``--dry-run`` runs
the checks on ``MockSolidWorksAdapter`` (no geometry there: only ``error``
means a fault in the probe).

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_helix.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_helix.py --live --only helix,spring_closed
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_helix.py --dry-run
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import features, helix
from solidworks_mcp.adapters.solidworks.raw_dispatch import call
from solidworks_mcp.utils import spring_design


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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_helix_probe"
PREFIX = "GlaucoHelixProbe_"
TAG = "glauco-helix-probe"

#: The probe's helix: Ø20 mm on Top, pitch 5 mm, 4 turns.
HELIX = {"plane": "Top", "diameter_mm": 20.0, "pitch_mm": 5.0, "revolutions": 4.0}
#: The probe's spring: wire 1, OD 10 (mean 9), pitch 3, 6 active coils.
SPRING = {
    "wire_diameter_mm": 1.0,
    "outer_diameter_mm": 10.0,
    "pitch_mm": 3.0,
    "active_coils": 6.0,
}
#: How close a measured length may be, mm, and a volume, as a share.
LENGTH_MM = 0.3
VOLUME_SHARE = 0.02


def _brief(reply: dict[str, Any]) -> dict[str, Any]:
    return {
        k: reply.get(k)
        for k in ("status", "message", "error_type", "warning", "server_time_s")
        if k in reply
    }


def _near(value: Any, want: float, within: float) -> bool | None:
    """Whether ``value`` is within ``within`` of ``want``; None when it wasn't measured."""
    if not isinstance(value, int | float):
        return None
    return abs(float(value) - want) <= within


def _radial(point: Any) -> float | None:
    """A point's distance from the Y axis (the Top plane's normal through the origin)."""
    if not isinstance(point, list) or len(point) != 3:
        return None
    return math.hypot(float(point[0]), float(point[2]))


def _axial(reply: dict[str, Any]) -> float | None:
    """How far the helix runs along Y, end minus start; None unread."""
    data = reply.get("helix") or {}
    start, end = data.get("start_mm"), data.get("end_mm")
    if not isinstance(start, list) or not isinstance(end, list):
        return None
    return float(end[1]) - float(start[1])


def _change(reply: dict[str, Any], key: str) -> Any:
    return (reply.get("measured_change") or {}).get(key)


# ---- helix -----------------------------------------------------------------------


async def check_helix(p: Any, r: Any) -> None:
    await p.new_part("helix")
    plain = await p.ok("create_helix", dict(HELIX))
    data = plain.get("helix") or {}
    r.measure("helix", _brief(plain))
    r.measure("helix.data", data)
    r.expect(
        "InsertHelix made a Helix feature from the open sketch",
        str(data.get("name") or "").startswith("Helix"),
        data.get("name"),
    )
    r.expect(
        "the curve reads give its start on the circle",
        _near(_radial(data.get("start_mm")), 10.0, 0.01),
        data.get("start_mm"),
        "10 mm from the axis",
    )
    r.expect(
        "it runs 20 mm up the plane's normal (+Y)",
        _near(_axial(plain), 20.0, 0.01),
        _axial(plain),
        20.0,
    )
    r.expect(
        "the curve reads give a hand", data.get("hand") in helix.HANDS, data.get("hand")
    )
    r.expect(
        "counter-clockwise, unreversed, is right-handed (helix.clockwise_for)",
        data.get("hand") == "right" if data.get("hand") else None,
        data.get("hand"),
        "right",
    )
    r.measure("start_angle_0_start_mm", data.get("start_mm"))

    turned = await p.ok("create_helix", {**HELIX, "clockwise": True})
    hands = (data.get("hand"), (turned.get("helix") or {}).get("hand"))
    r.expect(
        "clockwise turns the hand over",
        hands[0] != hands[1] if None not in hands else None,
        hands,
    )

    down = await p.ok("create_helix", {**HELIX, "reverse_direction": True})
    r.expect(
        "reverse_direction runs it down (-Y)",
        _near(_axial(down), -20.0, 0.01),
        _axial(down),
        -20.0,
    )

    tapered = await p.ok("create_helix", {**HELIX, "taper_angle_deg": 10.0})
    end = (tapered.get("helix") or {}).get("end_mm")
    widened = 10.0 + 20.0 * math.tan(math.radians(10.0))
    r.expect(
        "a 10 degree taper widens it to 13.53 mm from the axis at the top",
        _near(_radial(end), widened, 0.05),
        _radial(end),
        round(widened, 3),
    )

    spiral = await p.ok(
        "create_helix",
        {
            "plane": "Top",
            "diameter_mm": 20.0,
            "pitch_mm": 5.0,
            "revolutions": 3.0,
            "spiral": True,
        },
    )
    flat = spiral.get("helix") or {}
    r.measure("spiral.data", flat)
    r.expect("a spiral has no hand", flat.get("hand") is None, flat.get("hand"))
    r.expect(
        "a spiral grows by its pitch each turn (end 25 mm from the axis)",
        _near(_radial(flat.get("end_mm")), 25.0, 0.05),
        _radial(flat.get("end_mm")),
        25.0,
    )
    r.expect(
        "a spiral lies in its plane",
        _near(_axial(spiral), 0.0, 0.01),
        _axial(spiral),
        0.0,
    )


# ---- circular sweeps -------------------------------------------------------------


async def _summary(p: Any) -> dict[str, Any]:
    """The part's geometry summary (volume, box, bodies); empty when unread."""
    read = await p.adapter.get_model_geometry_summary()
    return dict(read.data or {}) if read.is_success else {}


async def check_sweep_circle(p: Any, r: Any) -> None:
    await p.new_part("sweep_circle")
    sketch = await p.ok("create_sketch", {"plane": "Front"})
    await p.ok("add_line", {"x1": 0.0, "y1": 0.0, "x2": 50.0, "y2": 0.0})
    await p.ok("exit_sketch")
    rod = await p.call(
        "create_sweep",
        {"path": sketch["sketch"]["name"], "circular_profile_diameter_mm": 4.0},
    )
    r.measure("rod", _brief(rod))
    rod_volume = (await _summary(p)).get("volume_mm3")
    rod_mm3 = math.pi * 4.0 * 50.0
    r.expect(
        "a Ø4 circle along a 50 mm line is a 628.3 mm3 rod",
        _near(rod_volume, rod_mm3, VOLUME_SHARE * rod_mm3)
        if rod.get("status") == "success"
        else False,
        rod_volume if rod.get("status") == "success" else rod.get("message"),
        round(rod_mm3, 2),
    )

    await p.new_part("sweep_helix")
    made = await p.ok("create_helix", dict(HELIX))
    name = (made.get("helix") or {}).get("name")
    coil = await p.call(
        "create_sweep",
        {"path": name, "circular_profile_diameter_mm": 2.0, "merge_result": False},
    )
    r.measure("coil", _brief(coil))
    after = await _summary(p)
    length = 4.0 * math.hypot(math.pi * 20.0, 5.0)
    coil_mm3 = math.pi * length
    r.expect(
        "a Ø2 circle along the helix is pi r^2 times its length",
        _near(after.get("volume_mm3"), coil_mm3, VOLUME_SHARE * coil_mm3)
        if coil.get("status") == "success"
        else False,
        after.get("volume_mm3")
        if coil.get("status") == "success"
        else coil.get("message"),
        round(coil_mm3, 2),
    )
    r.expect(
        "it is one solid body",
        _near(after.get("solid_body_count"), 1, 0),
        after.get("solid_body_count"),
        1,
    )


# ---- springs ---------------------------------------------------------------------


async def _spring(p: Any, r: Any, label: str, **fields: Any) -> dict[str, Any]:
    """A spring in a new part; checks its volume, box and hand; the reply."""
    await p.new_part(label)
    args = {**SPRING, **fields}
    reply = await p.call("create_spring", args)
    r.measure("spring", _brief(reply))
    r.time("spring_server_s", reply.get("server_time_s"))
    spring = reply.get("spring") or {}
    r.measure("spring.data", spring)
    r.expect(
        "create_spring succeeds", reply.get("status") == "success", reply.get("message")
    )
    ends = args.get("ends", "closed")
    free = spring_design.free_length(3.0, 6.0, 1.0, ends)
    box = _change(reply, "bounding_box_after_mm")
    r.measure("box_mm", box)
    along = box[1] if isinstance(box, list) else None
    across = max(box[0], box[2]) if isinstance(box, list) else None
    r.expect(
        f"it is {free:g} mm long along Y ({ends} ends)",
        _near(along, free, LENGTH_MM),
        along,
        free,
    )
    r.expect("it is 10 mm across", _near(across, 10.0, 0.2), across, 10.0)
    hand = args.get("hand", "right")
    r.expect(
        f"it is {hand}-handed",
        spring.get("hand_built") == hand if spring.get("hand_built") else None,
        spring.get("hand_built"),
        hand,
    )
    calculated = await p.ok("calculate_spring", {**SPRING, "ends": ends})
    r.measure("calculated", calculated.get("spring"))
    r.expect(
        "calculate_spring gives the same free length",
        (calculated.get("spring") or {}).get("free_length_mm")
        == spring.get("free_length_mm"),
        (calculated.get("spring") or {}).get("free_length_mm"),
        spring.get("free_length_mm"),
    )
    return reply


def _regions(p: Any, name: str) -> dict[str, Any]:
    """The regions SolidWorks holds for a variable-pitch helix (raw COM, live only)."""

    def read() -> dict[str, Any]:
        feature = p.adapter.currentModel.FeatureByName(name)
        data = call(feature, "IFeature", "GetDefinition")
        count = int(call(data, "IHelixFeatureData", "PitchCount"))
        rows = [
            [
                float(
                    call(data, "IHelixFeatureData", "GetRegionParameterAtIndex", i, k)
                )
                for k in (0, 1, 2, 3)
            ]
            for i in range(1, count + 1)
        ]
        return {
            "variable": bool(call(data, "IHelixFeatureData", "VariablePitch")),
            "defined_by": call(data, "IHelixFeatureData", "DefinedBy"),
            "count": count,
            "rows_turns_pitch_height_diameter": rows,
        }

    return p.raw("helix_regions", read)


async def check_spring_closed(p: Any, r: Any) -> None:
    reply = await _spring(p, r, "spring_closed")
    spring = reply.get("spring") or {}
    wire = spring.get("wire_volume_mm3")
    delta = _change(reply, "volume_delta_mm3")
    r.expect(
        "the sweep's volume is the wire's",
        _near(delta, float(wire), VOLUME_SHARE * float(wire)) if wire else None,
        delta,
        wire,
    )
    if not p.live or not spring.get("helix"):
        return
    held = _regions(p, str(spring["helix"]))
    r.measure("regions", held)
    want = spring_design.coil_rows(1.0, 3.0, 6.0, "closed")
    rows = held["rows_turns_pitch_height_diameter"]
    r.expect(
        "SolidWorks holds a variable-pitch helix", held["variable"], held["variable"]
    )
    r.expect(
        "it holds the six rows given",
        held["count"] == len(want),
        held["count"],
        len(want),
    )
    r.expect(
        "each row's turns and height are the ones given (height and turns)",
        len(rows) == len(want)
        and all(
            abs(row[0] - t) < 1e-6 and abs(row[2] * 1000.0 - h) < 1e-3
            for row, (t, h) in zip(rows, want, strict=False)
        ),
        [[row[0], round(row[2] * 1000.0, 4)] for row in rows],
        want,
    )
    r.note(
        "pitches SolidWorks derived, mm (even change between rows gives "
        f"{spring_design.row_pitches(want, 1.0)}): "
        f"{[round(row[1] * 1000.0, 4) for row in rows]}"
    )


async def check_spring_plain_left(p: Any, r: Any) -> None:
    reply = await _spring(p, r, "spring_plain", ends="plain", hand="left")
    spring = reply.get("spring") or {}
    wire = spring.get("wire_volume_mm3")
    delta = _change(reply, "volume_delta_mm3")
    r.expect(
        "the sweep's volume is the wire's",
        _near(delta, float(wire), VOLUME_SHARE * float(wire)) if wire else None,
        delta,
        wire,
    )


async def check_spring_ground(p: Any, r: Any) -> None:
    reply = await _spring(p, r, "spring_ground", ends="closed_ground")
    spring = reply.get("spring") or {}
    grind = spring.get("grind_features") or []
    r.measure("grind_features", grind)
    r.expect("two planes, two sketches, two cuts", len(grind) == 6, grind)
    delta, wire = _change(reply, "volume_delta_mm3"), spring.get("wire_volume_mm3")
    r.expect(
        "grinding took some of the wire",
        delta < wire if isinstance(delta, int | float) and wire else None,
        delta,
        f"under {wire}",
    )
    r.expect(
        "still one solid body",
        _near(_change(reply, "solid_body_count_after"), 1, 0),
        _change(reply, "solid_body_count_after"),
        1,
    )


_NEW_PART = ("create_part",)

CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "helix",
            check_helix,
            "InsertHelix, the curve reads, which way Clockwise turns, reverse, taper, spiral",
            (*_NEW_PART, "create_helix"),
            ("GlaucoHelixProbe_helix.SLDPRT",),
            1.5,
        ),
        Check(
            "sweep_circle",
            check_sweep_circle,
            "a circular-profile sweep along a sketch line and along a helix",
            (
                *_NEW_PART,
                "create_sketch",
                "add_line",
                "exit_sketch",
                "create_sweep",
                "create_helix",
            ),
            (
                "GlaucoHelixProbe_sweep_circle.SLDPRT",
                "GlaucoHelixProbe_sweep_helix.SLDPRT",
            ),
            1.5,
        ),
        Check(
            "spring_closed",
            check_spring_closed,
            "a closed-end spring: variable-pitch helix, volume, box, hand, regions held",
            (*_NEW_PART, "create_spring", "calculate_spring"),
            ("GlaucoHelixProbe_spring_closed.SLDPRT",),
            1.5,
            raw_com="reads IHelixFeatureData's regions",
        ),
        Check(
            "spring_plain_left",
            check_spring_plain_left,
            "a plain-end, left-handed spring: length, volume, hand",
            (*_NEW_PART, "create_spring", "calculate_spring"),
            ("GlaucoHelixProbe_spring_plain.SLDPRT",),
            1.0,
        ),
        Check(
            "spring_ground",
            check_spring_ground,
            "a closed and ground spring: two cuts, 20 mm long, one body",
            (*_NEW_PART, "create_spring", "calculate_spring"),
            ("GlaucoHelixProbe_spring_ground.SLDPRT",),
            1.5,
        ),
    )
}

MEMBERS = (
    (helix, "make_helix"),
    (helix, "curve_reads"),
    (helix, "clockwise_for"),
    (features, "_select_profile_and_path"),
    (spring_design, "coil_rows"),
)

COM_MEMBERS = {
    "IModelDoc2": ("InsertHelix",),
    "IFeatureManager": (
        "InsertVariablePitchHelix",
        "AddVariablePitchHelixFirstPitchAndDiameter",
        "AddVariablePitchHelixSegment",
        "EndVariablePitchHelix",
        "InsertProtrusionSwept4",
    ),
    "IReferenceCurve": ("GetSegments", "GetFirstSegment"),
    "IEdge": ("GetCurveParams2", "Evaluate2"),
    "IHelixFeatureData": ("GetRegionParameterAtIndex",),
}

GLAUCO_HELIX = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the GlauCO helix, circular sweep and spring tools",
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
    return speed.main(args, GLAUCO_HELIX)


if __name__ == "__main__":
    raise SystemExit(main())
