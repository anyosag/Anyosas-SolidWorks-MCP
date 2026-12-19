"""Check linear_travel and enclosed_volume live, on scratch assemblies with known answers.

The GlauCO airless pump session (2026-12-19) asked for a plunger's stroke and
its dose chamber's volume. ``linear_travel`` and ``enclosed_volume`` were
written and unit-tested on fakes; this probe runs them on real SolidWorks and
records what they find against the geometry's own answers.

Checks, in order (``--only`` takes these names, comma-separated):

``travel``
    The speed probe's clearance parts: a 30 x 30 x 10 mm block with a 10 mm
    hole through it at (15, 15) (inserted first, so fixed), a 9.6 mm pin
    8 mm long in the hole (base at z 1, 0.2 mm radial play) and a 40 x 40 x
    5 mm plate 2 mm under the block (top at z -2). ``linear_travel`` on the
    pin along Z over [-20, 20]: the - way hits the plate at -3 mm (its top
    face, a plane), the + way is free to 20; 0.2 mm from the block at the
    start; the pin put back at (15, 15, 1). The same along "-z" in the pin's
    own axes, against the plate only, over [0, 10]: 3 mm. The fixed block
    along Z against the plate over [-5, 0]: -2 mm, and still fixed and in
    place after. Settles: ``Transform2`` slides without a rebuild,
    ``ClosestDistance`` on the moved component whole (the jump), the face
    found through ``GetClosestPointOn`` in the plate's part coordinates.
``cavity``
    A 30 x 30 x 20 mm cup whose 20 x 20 x 15 mm pocket opens at z 0, and a
    30 x 30 x 5 mm lid under it (z -5 to 0): ``enclosed_volume`` finds one
    6000 mm3 cavity, box [5, 5, 0, 25, 25, 15]. With the lid 1 mm lower,
    none (a leak); with a box cutting through it, none; with a box around
    it, 6000. A 20 x 20 x 5 mm piston in the pocket at z 2 (line to line with
    its walls) leaves 800 below and 3200 above; pressed to z 6, 2400 and
    1600. Hidden, and a 19.8 mm piston put in its place instead: one cavity
    of 4039.8 mm3 (the play joins both sides), the hidden piston skipped.
    The assembly's feature tree is the same before and after. Settles:
    ``CreateBodyFromBox3`` as a cube around the region, the cut of the
    placed copies into pieces, and coincident faces (the sealed piston).

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes is under the run folder with the
``GlaucoProbe_`` prefix, and only those are closed (nothing saved) and
deleted. It drives SolidWorks only with ``--live``; ``--dry-run`` runs the
checks on ``MockSolidWorksAdapter`` (its boxes give made-up numbers: only an
``error`` there means something).

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_travel.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_travel.py --live --only cavity
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_travel.py --dry-run
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import enclosed_volume, linear_travel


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
_close = speed._close

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_travel_probe"
PREFIX = "GlaucoProbe_"
TAG = "glauco-travel-probe"

#: The pocket the cup and lid close, mm3, and the 19.8 mm piston's share of it.
POCKET_MM3 = 20.0 * 20.0 * 15.0
GAP_PISTON_MM3 = POCKET_MM3 - 19.8 * 19.8 * 5.0


def _brief(reply: dict[str, Any]) -> dict[str, Any]:
    return {
        k: reply.get(k)
        for k in ("status", "message", "warning", "error_type", "server_time_s")
        if k in reply
    }


async def _insert(p: Any, path: Path, at: tuple[float, float, float]) -> str:
    """Insert ``path`` with its origin at ``at``; the component's name."""
    placed = await p.ok(
        "insert_component", {"file_path": str(path), "x": at[0], "y": at[1], "z": at[2]}
    )
    return str((placed.get("component") or {}).get("component"))


async def _place(
    p: Any, name: str, origin: list[float] | None = None
) -> dict[str, Any]:
    """Move a component's origin (or only read its placement, with None)."""
    args: dict[str, Any] = {"component": name}
    if origin is not None:
        args["origin_mm"] = origin
    return await p.ok("set_component_transform", args)


def _way(data: dict[str, Any], key: str) -> dict[str, Any]:
    return data.get(key) or {}


def _hit(data: dict[str, Any], key: str) -> dict[str, Any]:
    return _way(data, key).get("hit") or {}


# ---- travel ------------------------------------------------------------------------


async def check_travel(p: Any, r: Any) -> None:
    parts = await speed.clearance_parts(p)
    await p.new_assembly("travel")
    holed = await _insert(p, parts["holed"], (0.0, 0.0, 0.0))
    pin = await _insert(p, parts["pin"], (15.0, 15.0, 1.0))
    plate = await _insert(p, parts["plate"], (-5.0, -5.0, -7.0))
    await p.save_in_place()
    r.measure("components", {"holed": holed, "pin": pin, "plate": plate})

    slide = await p.ok(
        "linear_travel",
        {"moving": pin, "axis": "z", "range_mm": [-20, 20], "tolerance_mm": 0.01},
    )
    data = slide.get("data") or {}
    r.measure("pin", {**_brief(slide), "data": data})
    r.time("pin_server_s", slide.get("server_time_s"))
    down, up = _way(data, "negative"), _way(data, "positive")
    r.expect(
        "the pin's - way hits the plate at -3 mm",
        _close(down.get("first_contact_mm"), -3.0, 0.02),
        down.get("first_contact_mm"),
        -3.0,
    )
    r.expect(
        "what it hit is the plate",
        _hit(data, "negative").get("other") == plate,
        _hit(data, "negative").get("other"),
        plate,
    )
    face = _hit(data, "negative").get("face") or {}
    box = face.get("box_mm") or []
    r.expect(
        "the face hit is the plate's top: a plane at z -2",
        face.get("kind") == "plane" and len(box) == 6 and _close(box[5], -2.0, 0.2),
        face,
    )
    r.expect(
        "the + way is free to 20 mm",
        up.get("first_contact_mm") is None and up.get("free_to_mm") == 20.0,
        up,
    )
    r.expect(
        "at the start it is 0.2 mm from the block",
        _close(data.get("start_clearance_mm"), 0.2, 0.01)
        and data.get("start_nearest") == holed,
        (data.get("start_clearance_mm"), data.get("start_nearest")),
    )
    r.expect("nothing was left out", data.get("left_out") == [], data.get("left_out"))
    r.expect("the pin was put back", data.get("restored") is True, data.get("restored"))
    r.measure("pin.evaluations", data.get("evaluations"))
    after = await _place(p, pin)
    origin = (after.get("transform") or {}).get("origin_mm") or []
    r.expect(
        "the pin's placement reads (15, 15, 1) after",
        len(origin) == 3
        and all(_close(a, b, 1e-4) for a, b in zip(origin, (15, 15, 1), strict=True)),
        origin,
    )

    own = await p.ok(
        "linear_travel",
        {
            "moving": pin,
            "axis": "-z",
            "axis_frame": "moving",
            "others": [plate],
            "range_mm": [0, 10],
        },
    )
    own_data = own.get("data") or {}
    r.measure("pin_own_axes", {**_brief(own), "data": own_data})
    r.expect(
        "along -z in its own axes, against the plate only: 3 mm",
        _close(_way(own_data, "positive").get("first_contact_mm"), 3.0, 0.02),
        _way(own_data, "positive").get("first_contact_mm"),
        3.0,
    )

    block = await p.ok(
        "linear_travel",
        {"moving": holed, "axis": "z", "others": [plate], "range_mm": [-5, 0]},
    )
    block_data = block.get("data") or {}
    r.measure("block", {**_brief(block), "data": block_data})
    r.expect(
        "the fixed block slid down hits the plate at -2 mm",
        _close(_way(block_data, "negative").get("first_contact_mm"), -2.0, 0.02),
        _way(block_data, "negative").get("first_contact_mm"),
        -2.0,
    )
    kept = await _place(p, holed)
    origin = (kept.get("transform") or {}).get("origin_mm") or []
    r.expect(
        "the block is still fixed and at the origin after",
        kept.get("fixed") is True
        and len(origin) == 3
        and all(_close(v, 0.0, 1e-4) for v in origin),
        (kept.get("fixed"), origin),
    )


# ---- cavity ------------------------------------------------------------------------


async def _rectangle_cut(p: Any, x1: float, y1: float, x2: float, y2: float) -> None:
    """A rectangle on Front cut 15 mm deep into the block above it."""
    sketch = await p.ok("create_sketch", {"plane": "Front"})
    await p.ok("add_rectangle", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})
    await p.ok("exit_sketch")
    await p.ok(
        "create_cut_extrude",
        {"depth": 15.0, "sketch_name": (sketch.get("sketch") or {}).get("name")},
    )


async def cavity_parts(p: Any) -> dict[str, Path]:
    """The cup, lid and two pistons, built and saved, then closed."""
    parts: dict[str, Path] = {}
    for label, build in (
        ("cup", lambda: speed.block(p, 0, 0, 30, 30, 20)),
        ("lid", lambda: speed.block(p, 0, 0, 30, 30, 5)),
        ("piston", lambda: speed.block(p, 0, 0, 20, 20, 5)),
        ("piston_play", lambda: speed.block(p, 0, 0, 19.8, 19.8, 5)),
    ):
        parts[label] = await p.new_part(label)
        await build()
        if label == "cup":
            await _rectangle_cut(p, 5, 5, 25, 25)
        await p.save_in_place()
        await p.ok("close_model", {})
    return parts


def _volumes(data: dict[str, Any]) -> list[float]:
    return sorted(float(c.get("volume_mm3") or 0) for c in data.get("cavities") or [])


async def _cavities(p: Any, r: Any, label: str, args: dict[str, Any]) -> dict[str, Any]:
    reply = await p.ok("enclosed_volume", args)
    data = reply.get("data") or {}
    r.measure(label, {**_brief(reply), "data": data})
    r.time(f"{label}_server_s", reply.get("server_time_s"))
    return data


async def check_cavity(p: Any, r: Any) -> None:
    parts = await cavity_parts(p)
    await p.new_assembly("cavity")
    cup = await _insert(p, parts["cup"], (0.0, 0.0, 0.0))
    lid = await _insert(p, parts["lid"], (0.0, 0.0, -5.0))
    await p.save_in_place()
    tree = await p.feature_names()

    closed = await _cavities(p, r, "cup_and_lid", {"components": [cup, lid]})
    box = ((closed.get("cavities") or [{}])[0]).get("box_mm") or []
    r.expect(
        f"the cup and lid close one {POCKET_MM3:g} mm3 cavity",
        len(_volumes(closed)) == 1 and closed.get("closed") is True,
        _volumes(closed),
    )
    r.expect(
        "its volume",
        _close(closed.get("total_mm3"), POCKET_MM3, 0.5),
        closed.get("total_mm3"),
        POCKET_MM3,
    )
    r.expect(
        "its box is [5, 5, 0, 25, 25, 15]",
        len(box) == 6
        and all(
            _close(a, b, 0.01) for a, b in zip(box, (5, 5, 0, 25, 25, 15), strict=True)
        ),
        box,
    )
    every = await _cavities(p, r, "every_component", {})
    r.expect(
        "every shown component gives the same",
        _close(every.get("total_mm3"), POCKET_MM3, 0.5),
        every.get("total_mm3"),
    )

    await _place(p, lid, [0.0, 0.0, -6.0])
    leak = await _cavities(p, r, "lid_lowered", {"components": [cup, lid]})
    r.expect(
        "with the lid 1 mm lower nothing is closed",
        leak.get("closed") is False,
        leak.get("closed"),
    )
    await _place(p, lid, [0.0, 0.0, -5.0])

    cut = await _cavities(
        p, r, "box_cutting", {"components": [cup, lid], "box_mm": [0, 0, 0, 30, 30, 7]}
    )
    around = await _cavities(
        p,
        r,
        "box_around",
        {"components": [cup, lid], "box_mm": [-10, -10, -10, 40, 40, 30]},
    )
    r.expect(
        "a box cutting through it opens it",
        cut.get("closed") is False,
        cut.get("closed"),
    )
    r.expect(
        "a box around it keeps it",
        _close(around.get("total_mm3"), POCKET_MM3, 0.5),
        around.get("total_mm3"),
    )

    piston = await _insert(p, parts["piston"], (5.0, 5.0, 2.0))
    rest = await _cavities(p, r, "piston_rest", {"components": [cup, lid, piston]})
    r.expect(
        "the sealed piston at z 2 leaves 800 below and 3200 above",
        len(_volumes(rest)) == 2
        and all(
            _close(a, b, 0.5) for a, b in zip(_volumes(rest), (800, 3200), strict=True)
        ),
        _volumes(rest),
    )
    await _place(p, piston, [5.0, 5.0, 6.0])
    pressed = await _cavities(
        p, r, "piston_pressed", {"components": [cup, lid, piston]}
    )
    r.expect(
        "pressed to z 6: 2400 below and 1600 above",
        len(_volumes(pressed)) == 2
        and all(
            _close(a, b, 0.5)
            for a, b in zip(_volumes(pressed), (1600, 2400), strict=True)
        ),
        _volumes(pressed),
    )
    await p.ok("set_component_visibility", {"components": [piston], "visible": False})
    play = await _insert(p, parts["piston_play"], (5.1, 5.1, 2.0))
    joined = await _cavities(p, r, "piston_with_play", {})
    r.expect(
        f"a 19.8 mm piston leaves one cavity of {GAP_PISTON_MM3:g} mm3",
        len(_volumes(joined)) == 1
        and _close(joined.get("total_mm3"), GAP_PISTON_MM3, 0.5),
        _volumes(joined),
        GAP_PISTON_MM3,
    )
    r.expect(
        "the hidden piston is skipped",
        {"name": piston, "why": "hidden"} in (joined.get("skipped") or []),
        joined.get("skipped"),
    )
    r.measure("components", {"cup": cup, "lid": lid, "piston": piston, "play": play})
    after = await p.feature_names()
    r.expect(
        "nothing was added to the assembly's tree but the components inserted",
        [name for name in after if name in tree] == tree,
        {"before": tree, "after": after},
    )


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "travel",
            check_travel,
            "linear_travel: a pin in a bore hits the stop under it at -3 mm and is put back",
            (
                *speed._BUILD,
                *speed._CUT,
                "close_model",
                "create_assembly",
                "insert_component",
                "linear_travel",
                "set_component_transform",
            ),
            (
                "GlaucoProbe_plate",
                "GlaucoProbe_pin",
                "GlaucoProbe_holed",
                "GlaucoProbe_travel",
            ),
            2.0,
        ),
        Check(
            "cavity",
            check_cavity,
            "enclosed_volume: a cup and lid close 6000 mm3; leaks, boxes and pistons",
            (
                *speed._BUILD,
                "add_rectangle",
                "create_cut_extrude",
                "close_model",
                "create_assembly",
                "insert_component",
                "enclosed_volume",
                "set_component_transform",
                "set_component_visibility",
            ),
            (
                "GlaucoProbe_cup",
                "GlaucoProbe_lid",
                "GlaucoProbe_piston",
                "GlaucoProbe_piston_play",
                "GlaucoProbe_cavity",
            ),
            3.0,
        ),
    )
}

MEMBERS = (
    (linear_travel, "component_linear_travel"),
    (linear_travel, "touched_face"),
    (enclosed_volume, "component_enclosed_volume"),
    (enclosed_volume, "lies_within"),
)

#: COM methods the two tools call, checked in the type library wrapper.
COM_MEMBERS = {
    "IModeler": ("CreateBodyFromBox3",),
    "IBody2": (
        "Copy",
        "ApplyTransform",
        "Operations2",
        "GetBodyBox",
        "GetExtremePoint",
        "GetMassProperties",
        "GetFaces",
    ),
    "IFace2": ("GetBox", "GetClosestPointOn"),
    "IModelDoc2": ("ClosestDistance",),
    "IComponent2": ("GetBodies2", "GetMates", "GetSuppression2"),
    "IMathUtility": ("CreateTransform",),
}

GLAUCO = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="linear_travel and enclosed_volume (the GlauCO request)",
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
    return speed.main(args, GLAUCO)


if __name__ == "__main__":
    raise SystemExit(main())
