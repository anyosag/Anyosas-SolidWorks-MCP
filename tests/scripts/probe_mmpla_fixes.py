"""Probe the MMPLA field report's fixes (branch ``mmpla-field-fixes``) on real SolidWorks.

The MMPLA Design session's report on the Lid v29/v30 builds (2026-12-06)
led to fixes tested on fakes and the mock adapter only. Three reach
SolidWorks:

- ``add_sketch_constraint`` takes ``midpoint`` (``swConstraintType_ATMIDDLE``,
  12): a point at a line's middle, a circle tied by its centre.
- ``export_image``'s ``top`` / ``bottom`` view, with ``up_axis`` left out,
  reads the model's box (``IPartDoc.GetPartBox``) and warns when the model
  lies flat in XY (modelled Z-up), as the picture then shows its side.
- ``add_chamfer`` / ``add_fillet``: a point more than 1 m from the origin
  that hits nothing says the points are metres, and gives the one to use.

It is the speed probe's machinery, loaded from ``probe_speed_plan.py`` (the
warm-up, the ``PyWin32Adapter`` connect and disconnect, the tools called in
the probe's own process, the report, the log, the table, ``--only``,
``--dry-run`` and ``--keep-scratch``), with checks of its own (:data:`MMPLA`).

Checks, in order (``--only`` takes these names, comma-separated):

``midpoint``
    A sketch on Front: a fixed line (0, 0)-(40, 0), a circle at (5, 10) r 2
    and a line (5, 20)-(15, 30). ``midpoint`` between the circle and the
    first line: added (``verified_by`` ``relation_count``), the circle's
    centre tied, and after ``exit_sketch`` the centre at (20, 0) and a
    ``midpoint`` relation listed. Then the second line's start and the first
    line: added too.
``side_view``
    A 100 x 80 mm rectangle on Front, 12 mm deep (flat in XY, Z-up), and the
    same on Top (Y-up). ``export_image`` ``bottom`` without ``up_axis``: the
    Z-up plate's reply has ``model_size_mm`` about [100, 80, 12] and the
    warning, "looks from -Y"; with ``up_axis`` "z" neither; the Y-up plate's
    size about [100, 12, 80] and no warning.
``metres``
    On a Z-up plate, ``add_chamfer`` at ``face:50,40,12`` (the top face's
    centre in mm): an error saying the points are metres and giving
    ``face:0.05,0.04,0.012``; then that point: a chamfer that removes
    material.

Safety, as the speed probe's. It attaches to the SolidWorks that is running
and never starts one. Every document it makes is saved at once under the run
folder as ``MmplaFixProbe_<name>``; it opens no other file, and never touches
the MMPLA documents. After each check, and at the end, it closes only its
own documents and never one open before. It changes no SolidWorks setting
and makes no raw COM call. The SolidWorks files are deleted at the end
unless ``--keep-scratch``. It drives SolidWorks only with ``--live``; without
``--live`` or ``--dry-run`` it says so and stops.

Output, under ``<out>/<YYYYmmdd-HHMMSS>/`` (``tests/.generated/mmpla_fix_probe/``
by default): ``report.json``, ``server.log`` and the pictures.

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_fixes.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_fixes.py --live --only midpoint
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_fixes.py --dry-run

``--dry-run`` never touches SolidWorks: it runs every check on
``MockSolidWorksAdapter``, which has no geometry, so the centre, the box and
the picks are live only. A live run takes about two minutes besides
SolidWorks' own warm-up.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import features, io


def _load_speed_probe() -> Any:
    """``probe_speed_plan.py``, loaded from its file beside this one.

    It goes into ``sys.modules`` before it runs: its dataclasses look their
    module up there.
    """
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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "mmpla_fix_probe"
#: Every scratch file the probe writes starts with this. Never ``MMPLA_``:
#: those are the user's files.
PREFIX = "MmplaFixProbe_"
TAG = "mmpla-fix-probe"

#: The plate: a rectangle this size (mm), extruded this deep.
PLATE_MM = (100.0, 80.0)
DEPTH_MM = 12.0
#: How far a measured size or position may be from the one built, mm.
TOLERANCE_MM = 0.01


# ---- helpers -------------------------------------------------------------------------


def _live(p: Any, ok: bool) -> bool | None:
    """``ok`` live; None on the mock, which has no geometry."""
    return ok if p.live else None


def _near(got: Any, want: list[float], tolerance: float = TOLERANCE_MM) -> bool:
    """Whether ``got`` is a list of numbers within ``tolerance`` of ``want``."""
    if not isinstance(got, list | tuple) or len(got) != len(want):
        return False
    try:
        return all(
            abs(float(g) - w) <= tolerance for g, w in zip(got, want, strict=True)
        )
    except (TypeError, ValueError):
        return False


def _reply(reply: dict[str, Any]) -> dict[str, Any]:
    """The parts of a reply the report keeps."""
    return {
        key: reply.get(key)
        for key in ("status", "error_type", "message", "hint", "warning")
        if reply.get(key) is not None
    }


async def plate(p: Any, label: str, plane: str) -> None:
    """A new part, saved, with the plate on ``plane`` extruded ``DEPTH_MM``."""
    await p.new_part(label)
    await p.ok("create_sketch", {"plane": plane})
    width, height = PLATE_MM
    await p.ok("add_rectangle", {"x1": 0, "y1": 0, "x2": width, "y2": height})
    await p.ok("exit_sketch", {})
    await p.ok("create_extrusion", {"depth": DEPTH_MM})


async def picture(p: Any, r: Any, label: str, **arguments: Any) -> dict[str, Any]:
    """``export_image`` into the run folder, recorded; its reply."""
    path = p.file(label, ".png")
    reply = await p.call(
        "export_image", {"file_path": str(path), "inline": False, **arguments}
    )
    data = reply.get("data") or {}
    r.measure(
        f"{label}.reply",
        {
            **_reply(reply),
            "view": data.get("view"),
            "up_axis": data.get("up_axis"),
            "model_size_mm": data.get("model_size_mm"),
            "window_state": data.get("window_state"),
            "file": str(path),
        },
    )
    return reply


# ---- 1. midpoint ---------------------------------------------------------------------


async def check_midpoint(p: Any, r: Any) -> None:
    await p.new_part("midpoint")
    await p.ok("create_sketch", {"plane": "Front", "sketch_name": "Midpoints"})
    base = (await p.ok("add_line", {"x1": 0, "y1": 0, "x2": 40, "y2": 0}))["line"]["id"]
    circle = (await p.ok("add_circle", {"center_x": 5, "center_y": 10, "radius": 2}))[
        "circle"
    ]["id"]
    other = (await p.ok("add_line", {"x1": 5, "y1": 20, "x2": 15, "y2": 30}))["line"][
        "id"
    ]
    await p.ok("add_sketch_constraint", {"entity1": base, "relation_type": "fix"})

    tied = await p.call(
        "add_sketch_constraint",
        {"entity1": circle, "entity2": base, "relation_type": "midpoint"},
    )
    constraint = tied.get("constraint") or {}
    r.measure("circle.reply", {**_reply(tied), **constraint})
    r.expect("circle: added", tied.get("status") == "success", tied.get("message"))
    r.expect(
        "circle: its centre tied to the line",
        _live(p, constraint.get("entities_used") == [f"{circle}.center", base]),
        constraint.get("entities_used"),
    )
    r.expect(
        "circle: GetRelationsCount rose",
        _live(p, constraint.get("verified_by") == "relation_count"),
        constraint.get("verified_by"),
    )

    point = await p.call(
        "add_sketch_constraint",
        {"entity1": f"{other}.start", "entity2": base, "relation_type": "Midpoint"},
    )
    r.measure("point.reply", {**_reply(point), **(point.get("constraint") or {})})
    r.expect(
        "a line's start at the middle (named 'Midpoint'): added",
        point.get("status") == "success",
        point.get("message"),
    )

    exited = await p.ok("exit_sketch", {})
    name = (exited.get("sketch") or {}).get("name") or "Midpoints"
    summary = (await p.ok("get_sketch", {"name": name, "detail": "summary"})).get(
        "sketch"
    ) or {}
    circles = summary.get("circles") or []
    kinds = [row.get("type") for row in summary.get("relations") or []]
    r.measure("summary", {"circles": circles, "relations": kinds})
    centre = circles[0].get("center_mm") if circles else None
    r.expect(
        "the circle's centre at the line's middle, (20, 0)",
        _live(p, _near(centre, [20.0, 0.0])),
        centre,
    )
    r.expect(
        "GetRelations lists two midpoint relations",
        _live(p, kinds.count("midpoint") == 2),
        kinds,
    )


# ---- 2. side_view --------------------------------------------------------------------


async def check_side_view(p: Any, r: Any) -> None:
    width, height = PLATE_MM
    await plate(p, "z_up", "Front")
    bottom = await picture(p, r, "z_up_bottom", view_orientation="bottom")
    size = (bottom.get("data") or {}).get("model_size_mm")
    warning = str(bottom.get("warning") or "")
    r.expect(
        "Z-up bottom: taken", bottom.get("status") == "success", bottom.get("message")
    )
    r.expect(
        f"Z-up bottom: model_size_mm about [{width:g}, {height:g}, {DEPTH_MM:g}]",
        _live(p, _near(size, [width, height, DEPTH_MM])),
        size,
    )
    r.expect(
        "Z-up bottom: the warning says it looks from -Y and to give up_axis 'z'",
        _live(p, "'bottom' looks from -Y" in warning and "up_axis 'z'" in warning),
        warning,
    )

    turned = await picture(
        p, r, "z_up_bottom_z", view_orientation="bottom", up_axis="z"
    )
    r.expect(
        "Z-up bottom with up_axis 'z': no size read, no warning",
        turned.get("status") == "success"
        and "model_size_mm" not in (turned.get("data") or {})
        and "looks from" not in str(turned.get("warning") or ""),
        _reply(turned),
    )

    await plate(p, "y_up", "Top")
    upright = await picture(p, r, "y_up_bottom", view_orientation="bottom")
    size = (upright.get("data") or {}).get("model_size_mm")
    r.expect(
        f"Y-up bottom: model_size_mm about [{width:g}, {DEPTH_MM:g}, {height:g}]",
        _live(p, _near(size, [width, DEPTH_MM, height])),
        size,
    )
    r.expect(
        "Y-up bottom: no warning",
        "looks from" not in str(upright.get("warning") or ""),
        upright.get("warning"),
    )


# ---- 3. metres -----------------------------------------------------------------------


async def check_metres(p: Any, r: Any) -> None:
    width, height = PLATE_MM
    await plate(p, "metres", "Front")
    in_mm = f"face:{width / 2:g},{height / 2:g},{DEPTH_MM:g}"
    in_metres = f"face:{width / 2000:g},{height / 2000:g},{DEPTH_MM / 1000:g}"
    missed = await p.call("add_chamfer", {"distance": 1, "edge_names": [in_mm]})
    message = str(missed.get("message") or "")
    r.measure("mm.reply", _reply(missed))
    r.expect(
        "a point in mm: refused",
        _live(p, missed.get("status") == "error"),
        missed.get("status"),
    )
    r.expect(
        f"a point in mm: it says the points are metres and gives '{in_metres}'",
        _live(p, "in metres, not mm" in message and f"give '{in_metres}'" in message),
        message,
    )

    before = await p.volume()
    made = await p.call("add_chamfer", {"distance": 1, "edge_names": [in_metres]})
    after = await p.volume()
    r.measure("metres.reply", {**_reply(made), "volume": [before, after]})
    r.expect(
        f"the point it gave ({in_metres}): a chamfer",
        made.get("status") == "success",
        made.get("message"),
    )
    r.expect(
        "the chamfer removed material",
        _live(p, before is not None and after is not None and after < before),
        [before, after],
    )


# ---- the plan ------------------------------------------------------------------------

_PLATE = (
    "create_part",
    "create_sketch",
    "add_rectangle",
    "exit_sketch",
    "create_extrusion",
)

CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "midpoint",
            check_midpoint,
            "add_sketch_constraint's midpoint ties a circle's centre and a point",
            (
                "create_part",
                "create_sketch",
                "add_line",
                "add_circle",
                "add_sketch_constraint",
                "exit_sketch",
                "get_sketch",
            ),
            ("MmplaFixProbe_midpoint",),
            0.4,
        ),
        Check(
            "side_view",
            check_side_view,
            "export_image bottom of a Z-up plate warns; of a Y-up plate it doesn't",
            (*_PLATE, "export_image"),
            ("MmplaFixProbe_z_up", "MmplaFixProbe_y_up"),
            0.6,
        ),
        Check(
            "metres",
            check_metres,
            "a chamfer point in mm says the points are metres, and its point works",
            (*_PLATE, "add_chamfer"),
            ("MmplaFixProbe_metres",),
            0.4,
        ),
    )
}

#: The adapter and module members the checks reach past the tools.
MEMBERS = (
    (PyWin32Adapter, "list_open_documents"),
    (PyWin32Adapter, "save_file"),
    (PyWin32Adapter, "get_model_geometry_summary"),
    (io, "model_size_mm"),
    (features, "_metres_hint"),
)
#: COM methods the changes under test call.
COM_MEMBERS = {
    "IPartDoc": ("GetPartBox",),
    "IAssemblyDoc": ("GetBox",),
    "ISketchRelationManager": ("AddRelation", "GetRelationsCount"),
}

MMPLA = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the MMPLA field report's fixes",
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
    return speed.main(args, MMPLA)


if __name__ == "__main__":
    sys.exit(main())
