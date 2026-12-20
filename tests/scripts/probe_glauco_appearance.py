"""Check the GlauCO pump's asks live: colours per part, body and component, and replacing a component.

The GlauCO session (airless pump, 2026-12) wanted renders with a clear
housing, a blue valve and a steel spring, and to swap a placeholder ``Part1``
for the new pump sub-assembly without losing its place and mates. The code
(``adapters/solidworks/appearance.py``, ``component_replace.py``) was written
from the API help and hjbaard's notes, and has never run on SolidWorks; these
checks settle what only SolidWorks can:

``part_colour``
    A 40 x 20 x 10 block. ``get_appearance`` reads the part; ``set_appearance``
    with ``#C81E1E`` reads back red, and a BMP of the part shows red in its
    middle where it showed grey before (does ``MaterialPropertyValues`` show,
    or does an appearance win?); ``transparency`` alone keeps the red; the
    ``steel`` preset reads back; saved, closed and reopened, it is still steel.
    Which writer took (``method``) is recorded.
``body_colour``
    Two blocks as two bodies (``merge_result`` false). The second is coloured
    blue through ``body``; the first still shows the part's colour
    (``source: part``) and the part keeps its own.
``component_colour``
    One saved block inserted twice in an assembly. The second instance is
    coloured blue and the first stays the part's; ``get_appearance`` with no
    component lists both; the ``clear`` preset reads back 0.75; the block's
    own file is not modified (its ``GetSaveFlag`` stays false).
``replace``
    The clearance parts (plate 40 x 40 x 5, pin, holed block 30 x 30 x 10 with
    a 10 mm hole). An assembly holds the holed block at the origin and the
    pin, mated Front-to-Front coincident and concentric in the hole. The
    holed block is replaced by the plate: it succeeds, the new component holds
    the plate's file at the old origin, its box is [0, 0, 0, 40, 40, 5], the
    concentric mate is reported failed or removed while the plane mate is
    not, the assembly is still the active document. Then the plate is
    replaced by a sub-assembly file (holding the holed block), and the
    refusals (a sub-assembly part, a missing file, a part active) are
    checked. Every reply's timing is recorded.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes is under the run folder with the
``GlaucoProbe_`` prefix, and only those are closed (nothing saved) and
deleted. It drives SolidWorks only with ``--live``; ``--dry-run`` runs the
checks on ``MockSolidWorksAdapter`` (empty stand-in files are written for the
mock's file checks, and pictures and raw reads are skipped there).

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_appearance.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_appearance.py --live --only replace
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_appearance.py --dry-run
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import appearance, bitmap, component_replace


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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_appearance_probe"
PREFIX = "GlaucoProbe_"
TAG = "glauco-appearance-probe"

RED = [200, 30, 30]
BLUE = [30, 90, 200]


def _find(value: Any, key: str) -> Any:
    """The first value under ``key`` anywhere in ``value``, or None."""
    if isinstance(value, dict):
        if key in value:
            return value[key]
        for inner in value.values():
            found = _find(inner, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for inner in value:
            found = _find(inner, key)
            if found is not None:
                return found
    return None


def _brief(reply: dict[str, Any]) -> dict[str, Any]:
    return {
        k: reply.get(k)
        for k in ("status", "message", "error_type", "warning", "server_time_s")
        if k in reply
    }


def _data(reply: dict[str, Any]) -> dict[str, Any]:
    data = reply.get("data")
    return data if isinstance(data, dict) else {}


def _inserted(reply: dict[str, Any]) -> str:
    """The instance name ``insert_component`` gave the new component."""
    name = (reply.get("component") or {}).get("component")
    if not name:
        raise CheckFailed(f"insert_component named no component: {_brief(reply)}")
    return str(name)


def _on_disk(p: Any, path: Path) -> Path:
    """Dry run only: an empty stand-in, so the mock's file checks find the file."""
    if not p.live and not path.exists():
        path.write_bytes(b"")
    return path


def _timed(r: Any, label: str, reply: dict[str, Any]) -> None:
    r.measure(label, _brief(reply))
    r.time(f"{label}_server_s", reply.get("server_time_s"))


# ---- pictures ----------------------------------------------------------------------


def centre_colour(path: Path) -> list[float] | None:
    """The mean RGB of the middle fifth of a BMP (the model, zoomed to fit); None unread."""
    try:
        width, height, rows = bitmap.read_bmp(path)
    except (OSError, ValueError):
        return None
    total, count = [0.0, 0.0, 0.0], 0
    for y in range(int(height * 0.4), int(height * 0.6)):
        row = rows[y]
        for x in range(int(width * 0.4), int(width * 0.6)):
            for k in range(3):
                total[k] += row[3 * x + k]
            count += 1
    return [round(t / count, 1) for t in total] if count else None


def reddish(colour: list[float] | None) -> bool | None:
    """Whether red stands clear of green and blue; None when there is no picture."""
    if colour is None:
        return None
    r, g, b = colour
    return r > g + 40 and r > b + 40


async def picture(p: Any, r: Any, label: str) -> list[float] | None:
    """A BMP of the active document (isometric, zoomed to fit) and its middle colour."""
    path = p.file(label, ".bmp")
    reply = await p.call(
        "export_image",
        {
            "file_path": str(path),
            "format_type": "bmp",
            "width": 400,
            "height": 300,
            "view_orientation": "isometric",
        },
    )
    _timed(r, f"{label}_picture", reply)
    colour = centre_colour(path) if p.live else None
    r.measure(f"{label}_centre_rgb", colour)
    return colour


# ---- part_colour -------------------------------------------------------------------


async def check_part_colour(p: Any, r: Any) -> None:
    path = await p.new_part("part_colour")
    await speed.block(p, 0.0, 0.0, 40.0, 20.0, 10.0)
    first = await p.ok("get_appearance", {})
    _timed(r, "first_read", first)
    r.expect(
        "the part reads as its own colour",
        _data(first).get("scope") == "part" and _data(first).get("source") == "own",
        _data(first),
    )
    grey = await picture(p, r, "before")

    red = await p.ok("set_appearance", {"color": "#C81E1E"})
    _timed(r, "red", red)
    r.measure("red.method", _data(red).get("method"))
    r.expect(
        "the red reads back", _data(red).get("rgb") == RED, _data(red).get("rgb"), RED
    )
    again = await p.ok("get_appearance", {})
    r.expect(
        "get_appearance reads the red",
        _data(again).get("hex") == "#C81E1E",
        _data(again).get("hex"),
    )
    shown = await picture(p, r, "red")
    if p.live:
        before = reddish(grey)
        r.expect(
            "the picture was grey before",
            None if before is None else not before,
            grey,
        )
        r.expect(
            "the picture is red after (the colour shows, no appearance wins)",
            reddish(shown),
            shown,
        )

    half = await p.ok("set_appearance", {"transparency": 0.5})
    r.expect(
        "transparency alone keeps the red",
        _data(half).get("rgb") == RED and _data(half).get("transparency") == 0.5,
        {k: _data(half).get(k) for k in ("rgb", "transparency")},
    )
    steel = await p.ok("set_appearance", {"preset": "steel"})
    want = appearance.rgb_of(appearance.PRESETS["steel"])
    r.expect(
        "the steel preset reads back", _data(steel).get("rgb") == want, _data(steel)
    )

    if not p.live:
        r.note("saved, closed and reopened: live only (the mock keeps no files)")
        return
    await p.save_in_place()
    await p.ok("close_model", {})
    await p.ok("open_model", {"file_path": str(path)})
    reopened = await p.ok("get_appearance", {})
    r.expect(
        "saved, closed and reopened, it is still steel",
        _data(reopened).get("rgb") == want,
        _data(reopened),
    )


# ---- body_colour -------------------------------------------------------------------


async def check_body_colour(p: Any, r: Any) -> None:
    await p.new_part("body_colour")
    await speed.block(p, 0.0, 0.0, 40.0, 20.0, 10.0)
    await p.ok("create_sketch", {"plane": "Front"})
    await p.ok("add_rectangle", {"x1": 60.0, "y1": 0.0, "x2": 100.0, "y2": 20.0})
    await p.ok("exit_sketch")
    await p.ok("create_extrusion", {"depth": 10.0, "merge_result": False})
    listed = await p.ok("list_bodies", {})
    names = [
        str(b.get("name"))
        for b in _find(listed, "bodies") or []
        if isinstance(b, dict) and b.get("name")
    ]
    r.measure("bodies", names)
    r.expect("the part has two bodies", len(names) == 2, names)
    if not names:
        raise CheckFailed("list_bodies named no body")
    part_before = _data(await p.ok("get_appearance", {}))

    blue = await p.ok("set_appearance", {"color": BLUE, "body": names[-1]})
    _timed(r, "blue_body", blue)
    r.measure("blue_body.method", _data(blue).get("method"))
    r.expect(
        "the body reads back blue",
        _data(blue).get("rgb") == BLUE and _data(blue).get("body") == names[-1],
        _data(blue),
    )
    r.expect(
        "before, the body showed the part's colour",
        (_data(blue).get("before") or {}).get("source") == "part",
        _data(blue).get("before"),
    )
    if len(names) == 2:
        other = await p.ok("get_appearance", {"body": names[0]})
        r.expect(
            "the other body still shows the part's colour",
            _data(other).get("source") == "part"
            and _data(other).get("rgb") == part_before.get("rgb"),
            _data(other),
        )
    part_after = _data(await p.ok("get_appearance", {}))
    r.expect(
        "the part keeps its own colour",
        part_after.get("rgb") == part_before.get("rgb"),
        (part_before.get("rgb"), part_after.get("rgb")),
    )


# ---- component_colour --------------------------------------------------------------


def _part_save_flag(p: Any, path: Path) -> Any:
    """``GetSaveFlag`` of the open document at ``path`` (live, raw)."""
    adapter = p.adapter

    def read() -> Any:
        doc = adapter.swApp.GetOpenDocumentByName(str(path))
        return adapter._get_attr_or_call(doc, "GetSaveFlag") if doc else None

    return p.raw("part_save_flag", read)


async def check_component_colour(p: Any, r: Any) -> None:
    block = await p.new_part("component_block")
    await speed.block(p, 0.0, 0.0, 40.0, 20.0, 10.0)
    await p.save_in_place()
    _on_disk(p, block)
    await p.new_assembly("component_colour")
    names = []
    for x in (0.0, 60.0):
        placed = await p.ok("insert_component", {"file_path": str(block), "x": x})
        names.append(_inserted(placed))
    r.measure("components", names)

    blue = await p.ok("set_appearance", {"component": names[1], "color": BLUE})
    _timed(r, "blue_component", blue)
    r.measure("blue_component.method", _data(blue).get("method"))
    r.expect(
        "the instance reads back blue", _data(blue).get("rgb") == BLUE, _data(blue)
    )
    listed = await p.ok("get_appearance", {})
    rows = {row.get("name"): row for row in _data(listed).get("components") or []}
    r.measure("listed", rows)
    r.expect(
        "the other instance keeps the part's colour",
        (rows.get(names[0]) or {}).get("source") in ("part", "default"),
        rows.get(names[0]),
    )
    r.expect(
        "the coloured one lists as its own",
        (rows.get(names[1]) or {}).get("source") == "own",
        rows.get(names[1]),
    )
    clear = await p.ok("set_appearance", {"component": names[0], "preset": "clear"})
    r.expect(
        "the clear preset reads back 0.75",
        _data(clear).get("transparency") == 0.75,
        _data(clear),
    )
    if p.live:
        r.expect(
            "the block's own file is not modified",
            _part_save_flag(p, block) is False,
            _part_save_flag(p, block),
        )
        await picture(p, r, "assembly")


# ---- replace -----------------------------------------------------------------------


async def _pin_in_hole(p: Any, parts: dict[str, Path]) -> dict[str, str]:
    """An assembly: the holed block at the origin, the pin mated in its hole."""
    await p.new_assembly("replace")
    names = {}
    for key, at in (("holed", (0.0, 0.0, 0.0)), ("pin", (15.0, 15.0, 1.0))):
        placed = await p.ok(
            "insert_component",
            {
                "file_path": str(_on_disk(p, parts[key])),
                "x": at[0],
                "y": at[1],
                "z": at[2],
                "fixed": key == "holed",
            },
        )
        names[key] = _inserted(placed)
    await p.ok(
        "add_mate",
        {
            "component_a": names["pin"],
            "component_b": names["holed"],
            "mate_type": "concentric",
            "face_a": [4.8, 0.0, 4.0],
            "face_b": [20.0, 15.0, 5.0],
        },
    )
    await p.ok(
        "add_mate",
        {
            "component_a": names["pin"],
            "component_b": names["holed"],
            "entity_a": "Right Plane",
            "entity_b": "Right Plane",
            "mate_type": "parallel",
        },
    )
    return names


async def check_replace(p: Any, r: Any) -> None:
    parts = await speed.clearance_parts(p)
    names = await _pin_in_hole(p, parts)
    assembly = await p.active_title()
    r.measure("components", names)
    plate = _on_disk(p, parts["plate"])

    swapped = await p.ok(
        "replace_component", {"component": names["holed"], "file_path": str(plate)}
    )
    _timed(r, "replace", swapped)
    data = _data(swapped)
    new = data.get("component") or {}
    r.measure("replace.data", data)
    r.expect(
        "the holed block is the one replaced",
        data.get("replaced") == [names["holed"]],
        data.get("replaced"),
    )
    r.expect(
        "the new component holds the plate's file",
        component_replace.same_path(str(new.get("file_path") or ""), str(plate)),
        new.get("file_path"),
    )
    origin = (new.get("placement") or {}).get("origin_mm")
    r.expect(
        "it keeps the old origin",
        origin is not None and all(abs(v) < 1e-3 for v in origin),
        origin,
        [0.0, 0.0, 0.0],
    )
    if p.live:
        box = new.get("bounding_box_mm")
        r.expect(
            "its box is the plate's in assembly coordinates",
            box is not None
            and all(
                abs(a - b) < 0.01
                for a, b in zip(box, [0, 0, 0, 40, 40, 5], strict=True)
            ),
            box,
            [0, 0, 0, 40, 40, 5],
        )
        failed = [e.get("mate") for e in data.get("mate_errors") or []]
        lost = set(failed) | set(data.get("mates_removed") or [])
        r.measure("lost_mates", sorted(lost))
        r.expect(
            "the concentric mate is reported failed or removed",
            any(str(m).startswith("Concentric") for m in lost),
            sorted(lost),
        )
        r.expect(
            "the plane mate is not",
            not any(str(m).startswith("Parallel") for m in lost),
            sorted(lost),
        )
        r.expect(
            "the assembly is still the active document",
            await p.active_title() == assembly,
            (await p.active_title(), assembly),
        )

    sub = await p.new_assembly("pump_sub")
    await p.ok("insert_component", {"file_path": str(_on_disk(p, parts["holed"]))})
    await p.save_in_place()
    _on_disk(p, sub)
    if assembly:
        await p.ok("activate_document", {"title_or_path": assembly})
    into_sub = await p.ok(
        "replace_component",
        {"component": str(new.get("name")), "file_path": str(sub)},
    )
    _timed(r, "replace_with_sub_assembly", into_sub)
    sub_new = _data(into_sub).get("component") or {}
    r.measure("replace_with_sub_assembly.data", _data(into_sub))
    r.expect(
        "a sub-assembly file takes the plate's place",
        str(sub_new.get("file_path") or "").lower().endswith(".sldasm"),
        sub_new.get("file_path"),
    )

    refusals = (
        ({"component": "a-1/b-1", "file_path": str(plate)}, "invalid_input"),
        (
            {
                "component": str(sub_new.get("name")),
                "file_path": str(p.run_dir / "none.SLDPRT"),
            },
            "not_found",
        ),
    )
    for args, kind in refusals:
        reply = await p.call("replace_component", args)
        r.expect(
            f"{args['component']}: refused as {kind}",
            reply.get("error_type") == kind,
            _brief(reply),
        )
    await p.new_part("replace_on_a_part")
    on_part = await p.call(
        "replace_component", {"component": "x-1", "file_path": str(plate)}
    )
    r.expect(
        "on a part: wrong_document_type",
        on_part.get("error_type") == "wrong_document_type",
        _brief(on_part),
    )


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "part_colour",
            check_part_colour,
            "a part's colour reads back, shows in a picture and survives a reopen",
            (
                *speed._BUILD,
                "get_appearance",
                "set_appearance",
                "export_image",
                "close_model",
                "open_model",
            ),
            (
                "GlaucoProbe_part_colour.SLDPRT",
                "GlaucoProbe_before.bmp",
                "GlaucoProbe_red.bmp",
            ),
            1.5,
            raw_com="reads the BMPs' pixels",
        ),
        Check(
            "body_colour",
            check_body_colour,
            "one body takes a colour; the other and the part keep theirs",
            (*speed._BUILD, "list_bodies", "get_appearance", "set_appearance"),
            ("GlaucoProbe_body_colour.SLDPRT",),
            1.0,
        ),
        Check(
            "component_colour",
            check_component_colour,
            "one instance takes a colour; the other and the part file keep theirs",
            (
                *speed._BUILD,
                "create_assembly",
                "insert_component",
                "get_appearance",
                "set_appearance",
                "export_image",
            ),
            (
                "GlaucoProbe_component_block.SLDPRT",
                "GlaucoProbe_component_colour.SLDASM",
            ),
            1.5,
            raw_com="IModelDoc2.GetSaveFlag of the block",
        ),
        Check(
            "replace",
            check_replace,
            "a component is replaced in place; failed mates are named; refusals",
            (
                *speed._BUILD,
                *speed._CUT,
                "close_model",
                "create_assembly",
                "insert_component",
                "add_mate",
                "replace_component",
                "activate_document",
            ),
            (
                "GlaucoProbe_plate/pin/holed.SLDPRT",
                "GlaucoProbe_replace.SLDASM",
                "GlaucoProbe_pump_sub.SLDASM",
                "GlaucoProbe_replace_on_a_part.SLDPRT",
            ),
            3.0,
        ),
    )
}

MEMBERS = (
    (PyWin32Adapter, "_handle_com_operation"),
    (PyWin32Adapter, "replace_component"),
    (PyWin32Adapter, "get_appearance"),
    (PyWin32Adapter, "set_appearance"),
    (appearance, "apply_appearance"),
    (appearance, "read_appearance"),
    (component_replace, "replace"),
    (bitmap, "read_bmp"),
)

COM_MEMBERS = {
    "IAssemblyDoc": ("ReplaceComponents2", "GetComponents"),
    "IComponent2": (
        "GetMaterialPropertyValues2",
        "SetMaterialPropertyValues2",
        "GetModelMaterialPropertyValues",
        "HasMaterialPropertyValues",
        "GetBox",
        "Select4",
    ),
    "IModelDocExtension": ("SetMaterialPropertyValues",),
    "IBody2": ("HasMaterialPropertyValues",),
    "ISldWorks": ("OpenDoc6", "ActivateDoc3", "GetOpenDocumentByName"),
}

GLAUCO = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the GlauCO pump's colours and component replacement",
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
