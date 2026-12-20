"""Check ``import_model`` live: STEP, STL, IGES and Parasolid round trips on scratch blocks.

The GlauCO session's airless pump asked to bring a supplier's STEP or STL
model in as a reference part, body or component. ``import_model``
(``adapters/solidworks/importing.py``) was written and unit-tested on fakes;
none of its SolidWorks calls has run live: ``ISldWorks.LoadFile4`` with
``"r"`` and a null ``ImportData``, the import options it sets and puts back
(3D Interconnect 691, ``swImportNeutralAssemblyStructureMapping`` 579,
``swImportStlVrmlModelType`` 208, ``swImportStlVrmlUnits`` 210), and the silent
save of the document ``LoadFile4`` makes. Each check exports a 40 x 30 x 10 mm
block (12,000 mm3) with the existing tools and imports it back.

Checks, in order (``--only`` takes these names, comma-separated):

``step``
    The block to STEP (``export_step``), imported as a new part: one solid
    body of 12,000 mm3, the .SLDPRT written and the active document. Again
    without ``overwrite``: refused, the file untouched; closed and again with
    ``overwrite``: replaced.
``stl``
    The block to STL in mm (``export_stl``), imported as a solid (12,000 mm3,
    as the mesh), as a surface (3,800 mm2 of faces), as graphics (no solid or
    surface body; its features recorded), and read as cm (12,000,000 mm3: the
    unit option takes).
``iges``
    The block to IGES (``export_iges``), imported: what came in (IGES may
    come in as surfaces), and the volume when a solid did.
``into``
    The STEP imported into a scratch part at (100, 0, 0) (``insert_part``):
    two bodies, 24,000 mm3, the part still active; and into a scratch
    assembly at (0, 50, 0) (``insert_component``): one component.
``assembly_step``
    An assembly of the block twice, 100 mm apart, to STEP, imported: one
    part with two solid bodies (the multibody option), 24,000 mm3.
``parasolid``
    Live only (raw ``SaveAs3`` to .x_t): the block as Parasolid, imported.
``options``
    Live only (raw reads): the user's import options before and after a STEP
    and an STL import are the same; the STL mesh toggles 679 and 682, which
    the import leaves alone, are recorded.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes or imports is under the run folder with
the ``GlaucoImportProbe_`` prefix, and only those are closed (nothing saved)
and deleted. The STEP, STL, IGES and Parasolid files stay in the run folder.
It drives SolidWorks only with ``--live``; ``--dry-run`` runs the checks on
``MockSolidWorksAdapter`` (its numbers are made up: only ``error`` counts).

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_import.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_import.py --live --only step,stl
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_import.py --dry-run
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import importing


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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_import_probe"
PREFIX = "GlaucoImportProbe_"
TAG = "glauco-import-probe"

#: The block: 40 x 30 x 10 mm.
BLOCK = (0.0, 0.0, 40.0, 30.0, 10.0)
BLOCK_MM3 = 40.0 * 30.0 * 10.0
BLOCK_AREA_MM2 = 2 * (40.0 * 30.0 + 40.0 * 10.0 + 30.0 * 10.0)
#: Volumes and areas read back within this share.
SHARE = 0.001
#: The import options read in ``options``: (kind, id, name).
OPTIONS = (
    ("toggle", importing.INTERCONNECT, "swMultiCAD_Enable3DInterconnect"),
    ("integer", importing.ASSEMBLY_MAPPING, "swImportNeutralAssemblyStructureMapping"),
    ("integer", importing.STL_MODEL_TYPE, "swImportStlVrmlModelType"),
    ("integer", importing.STL_UNITS, "swImportStlVrmlUnits"),
    ("toggle", 679, "swVrmlStlImportAsPSMesh"),
    ("toggle", 682, "swVrmlStlImportSegmented"),
)


def _brief(reply: dict[str, Any]) -> dict[str, Any]:
    keys = ("status", "message", "error_type", "warning", "server_time_s")
    return {k: reply.get(k) for k in keys if k in reply}


def _near(got: Any, want: float, share: float = SHARE) -> bool:
    return isinstance(got, int | float) and abs(float(got) - want) <= share * want


def _data(reply: dict[str, Any]) -> dict[str, Any]:
    data = reply.get("data")
    return data if isinstance(data, dict) else {}


def _counts(reply: dict[str, Any]) -> dict[str, Any]:
    counts = _data(reply).get("body_counts")
    return counts if isinstance(counts, dict) else {}


async def _block_part(p: Any, label: str) -> Path:
    """A new part holding the block, saved in the run folder."""
    path = await p.new_part(label)
    await speed.block(p, *BLOCK)
    await p.save_in_place()
    return path


async def _exported(p: Any, label: str, tool: str, suffix: str, **extra: Any) -> Path:
    """The block, exported with ``tool`` to a new file in the run folder."""
    await _block_part(p, label)
    target = p.file(label, suffix)
    await p.ok(tool, {"file_path": str(target), **extra})
    return target


async def _import(p: Any, r: Any, key: str, **arguments: Any) -> dict[str, Any]:
    """``import_model``, measured under ``key``; its reply."""
    reply = await p.call("import_model", arguments)
    r.measure(key, _brief(reply))
    r.time(f"{key}_server_s", reply.get("server_time_s"))
    if reply.get("status") == "success":
        data = _data(reply)
        r.measure(
            f"{key}.data",
            {
                k: data.get(k)
                for k in (
                    "body_counts",
                    "volume_mm3",
                    "features",
                    "settings",
                    "settings_restored",
                    "load_errors",
                    "closed_documents",
                )
            },
        )
    return reply


def _imported_ok(r: Any, what: str, reply: dict[str, Any]) -> bool:
    return r.expect(
        f"{what} is imported", reply.get("status") == "success", reply.get("message")
    )


# ---- step ------------------------------------------------------------------------


async def check_step(p: Any, r: Any) -> None:
    step = await _exported(p, "StepBlock", "export_step", ".step")
    target = p.file("FromStep", ".SLDPRT")
    reply = await _import(p, r, "import", file_path=str(step), save_path=str(target))
    if not _imported_ok(r, "the STEP block", reply):
        return
    data = _data(reply)
    r.expect("one solid body", _counts(reply).get("solid") == 1, _counts(reply))
    r.expect(
        "it holds the block's volume",
        _near(data.get("volume_mm3"), BLOCK_MM3),
        data.get("volume_mm3"),
        BLOCK_MM3,
    )
    r.expect("the .SLDPRT is written", target.exists(), str(target))
    title = data.get("document")
    if title:
        p.created.add(str(title))
    active = await p.active_title()
    r.expect("the new part is active", active == title, active, title)
    r.expect("the options were put back", data.get("settings_restored") is True, data)

    before = target.stat().st_mtime_ns if target.exists() else None
    again = await _import(p, r, "again", file_path=str(step), save_path=str(target))
    r.expect(
        "a second import without overwrite is refused",
        again.get("error_type") == "invalid_input"
        and "already exists" in str(again.get("message")),
        again.get("message"),
    )
    after = target.stat().st_mtime_ns if target.exists() else None
    r.expect("the file is untouched", before == after, after, before)

    if active != title:
        raise CheckFailed(f"the imported part {title!r} is not active ({active!r})")
    await p.ok("close_model", {})
    replaced = await _import(
        p, r, "overwrite", file_path=str(step), save_path=str(target), overwrite=True
    )
    r.expect(
        "with overwrite it is replaced",
        replaced.get("status") == "success" and _data(replaced).get("replaced"),
        replaced.get("message"),
    )


# ---- stl -------------------------------------------------------------------------


async def check_stl(p: Any, r: Any) -> None:
    stl = await _exported(p, "StlBlock", "export_stl", ".stl", units="mm")
    solid = await _import(
        p, r, "solid", file_path=str(stl), save_path=str(p.file("StlSolid", ".SLDPRT"))
    )
    if _imported_ok(r, "the STL as a solid", solid):
        data = _data(solid)
        mesh = (data.get("stl") or {}).get("mesh") or {}
        r.measure("mesh", mesh)
        r.expect("one solid body", _counts(solid).get("solid") == 1, _counts(solid))
        r.expect(
            "the solid holds the block's volume",
            _near(data.get("volume_mm3"), BLOCK_MM3),
            data.get("volume_mm3"),
            BLOCK_MM3,
        )
        r.expect(
            "the solid holds the mesh's volume",
            _near(data.get("volume_mm3"), float(mesh.get("volume_mm3") or 0) or 1.0),
            data.get("volume_mm3"),
            mesh.get("volume_mm3"),
        )
        r.expect("no warning", "warning" not in solid, solid.get("warning"))

    surface = await _import(
        p,
        r,
        "surface",
        file_path=str(stl),
        save_path=str(p.file("StlSurface", ".SLDPRT")),
        stl_kind="surface",
    )
    if _imported_ok(r, "the STL as a surface", surface):
        bodies = _data(surface).get("bodies") or []
        area = sum(float(b.get("area_mm2") or 0) for b in bodies if isinstance(b, dict))
        r.expect(
            "surface bodies and no solid",
            _counts(surface).get("solid") == 0
            and _counts(surface).get("surface", 0) > 0,
            _counts(surface),
        )
        r.expect(
            "the surfaces hold the block's area",
            _near(area, BLOCK_AREA_MM2),
            area,
            BLOCK_AREA_MM2,
        )

    graphics = await _import(
        p,
        r,
        "graphics",
        file_path=str(stl),
        save_path=str(p.file("StlGraphics", ".SLDPRT")),
        stl_kind="graphics",
    )
    if _imported_ok(r, "the STL as graphics", graphics):
        r.expect(
            "no solid or surface body",
            not _counts(graphics).get("solid") and not _counts(graphics).get("surface"),
            _counts(graphics),
        )
        r.note(f"a graphics import's features: {_data(graphics).get('features')}")

    as_cm = await _import(
        p,
        r,
        "as_cm",
        file_path=str(stl),
        save_path=str(p.file("StlAsCm", ".SLDPRT")),
        stl_units="cm",
    )
    if _imported_ok(r, "the STL read as cm", as_cm):
        r.expect(
            "read as cm it is 1000 times the volume",
            _near(_data(as_cm).get("volume_mm3"), BLOCK_MM3 * 1000.0),
            _data(as_cm).get("volume_mm3"),
            BLOCK_MM3 * 1000.0,
        )


# ---- iges ------------------------------------------------------------------------


async def check_iges(p: Any, r: Any) -> None:
    iges = await _exported(p, "IgesBlock", "export_iges", ".igs")
    reply = await _import(
        p,
        r,
        "import",
        file_path=str(iges),
        save_path=str(p.file("FromIges", ".SLDPRT")),
    )
    if not _imported_ok(r, "the IGES block", reply):
        return
    counts = _counts(reply)
    r.note(f"IGES came in as {counts}")
    if counts.get("solid"):
        r.expect(
            "the solid holds the block's volume",
            _near(_data(reply).get("volume_mm3"), BLOCK_MM3),
            _data(reply).get("volume_mm3"),
            BLOCK_MM3,
        )
    else:
        r.expect("surfaces came in", counts.get("surface", 0) > 0, counts)


# ---- into ------------------------------------------------------------------------


async def check_into(p: Any, r: Any) -> None:
    step = await _exported(p, "IntoSource", "export_step", ".step")
    target = await _block_part(p, "IntoTarget")
    title = await p.active_title()
    reply = await _import(
        p,
        r,
        "into_part",
        file_path=str(step),
        save_path=str(p.file("IntoPart", ".SLDPRT")),
        into="active_part",
        at_mm=[100.0, 0.0, 0.0],
    )
    if _imported_ok(r, "the STEP into the active part", reply):
        inserted = _data(reply).get("inserted") or {}
        r.measure("inserted", inserted)
        r.expect(
            "one body inserted",
            len(inserted.get("bodies_added") or []) == 1,
            inserted.get("bodies_added"),
        )
        listed = await p.ok("list_bodies")
        bodies = _data(listed).get("bodies") or []
        total = sum(float(b.get("volume_mm3") or 0) for b in bodies)
        r.expect("the part holds two bodies", len(bodies) == 2, len(bodies))
        r.expect("they hold twice the block", _near(total, 2 * BLOCK_MM3), total)
        moved = [b.get("box_mm") for b in bodies if (b.get("box_mm") or [0])[0] >= 99]
        r.expect(
            "one is at x = 100 mm", len(moved) == 1, [b.get("box_mm") for b in bodies]
        )
        active = await p.active_title()
        r.expect("the target part is still active", active == title, active, title)
    r.note(f"target part: {target.name}")

    await p.new_assembly("IntoAssembly")
    reply = await _import(
        p,
        r,
        "into_assembly",
        file_path=str(step),
        save_path=str(p.file("IntoAsm", ".SLDPRT")),
        into="active_assembly",
        at_mm=[0.0, 50.0, 0.0],
    )
    if _imported_ok(r, "the STEP into the active assembly", reply):
        component = _data(reply).get("component") or {}
        r.measure("component", component)
        r.expect(
            "one component added",
            component.get("components_after") == 1,
            component.get("components_after"),
        )
        r.expect(
            "it is where asked",
            (component.get("placement") or {}).get("placed") is not False,
            component.get("placement"),
        )


# ---- assembly_step -----------------------------------------------------------------


async def check_assembly_step(p: Any, r: Any) -> None:
    brick = await _block_part(p, "Brick")
    await p.new_assembly("Pair")
    for x in (0.0, 100.0):
        await p.ok("insert_component", {"file_path": str(brick), "x": x})
    await p.save_in_place()
    step = p.file("Pair", ".step")
    await p.ok("export_step", {"file_path": str(step)})
    reply = await _import(
        p,
        r,
        "import",
        file_path=str(step),
        save_path=str(p.file("FromPair", ".SLDPRT")),
    )
    if not _imported_ok(r, "the assembly's STEP", reply):
        return
    r.expect(
        "one part with two solid bodies",
        _counts(reply).get("solid") == 2,
        _counts(reply),
    )
    r.expect(
        "they hold twice the block",
        _near(_data(reply).get("volume_mm3"), 2 * BLOCK_MM3),
        _data(reply).get("volume_mm3"),
    )


# ---- parasolid ---------------------------------------------------------------------


async def check_parasolid(p: Any, r: Any) -> None:
    p.require_live("parasolid")
    await _block_part(p, "XtBlock")
    xt = p.file("XtBlock", ".x_t")
    code = p.raw("save_x_t", lambda: p.adapter.currentModel.SaveAs3(str(xt), 0, 3))
    r.measure("save_as3", code)
    if not r.expect("the block is saved as Parasolid", xt.exists(), str(xt)):
        return
    reply = await _import(
        p, r, "import", file_path=str(xt), save_path=str(p.file("FromXt", ".SLDPRT"))
    )
    if _imported_ok(r, "the Parasolid block", reply):
        r.expect(
            "the solid holds the block's volume",
            _near(_data(reply).get("volume_mm3"), BLOCK_MM3),
            _data(reply).get("volume_mm3"),
            BLOCK_MM3,
        )


# ---- options -----------------------------------------------------------------------


def _read_options(p: Any) -> dict[str, Any]:
    app = p.adapter.swApp

    def read() -> dict[str, Any]:
        values = {}
        for kind, pref, name in OPTIONS:
            getter = importing.PREFERENCE_METHODS[kind][0]
            values[name] = getattr(app, getter)(pref)
        return values

    return dict(p.raw("read_import_options", read))


async def check_options(p: Any, r: Any) -> None:
    p.require_live("options")
    before = r.measure("before", _read_options(p))
    step = await _exported(p, "OptionsBlock", "export_step", ".step")
    stl = p.file("OptionsBlock", ".stl")
    await p.ok("export_stl", {"file_path": str(stl), "units": "mm"})
    for kind, source in (("step", step), ("stl", stl)):
        reply = await _import(
            p,
            r,
            kind,
            file_path=str(source),
            save_path=str(p.file(f"Options_{kind}", ".SLDPRT")),
        )
        _imported_ok(r, f"the {kind.upper()} block", reply)
    after = r.measure("after", _read_options(p))
    r.expect("every import option is as it was", after == before, after, before)


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "step",
            check_step,
            "a STEP block comes in as a saved part of its volume; no silent overwrite",
            (*speed._BUILD, "export_step", "import_model", "close_model"),
            ("GlaucoImportProbe_StepBlock.SLDPRT", "GlaucoImportProbe_FromStep.SLDPRT"),
            1.5,
        ),
        Check(
            "stl",
            check_stl,
            "an STL comes in as a solid, a surface or graphics, in its units",
            (*speed._BUILD, "export_stl", "import_model"),
            ("GlaucoImportProbe_StlBlock.SLDPRT", "four GlaucoImportProbe_Stl*.SLDPRT"),
            2.0,
        ),
        Check(
            "iges",
            check_iges,
            "an IGES block comes in",
            (*speed._BUILD, "export_iges", "import_model"),
            ("GlaucoImportProbe_IgesBlock.SLDPRT", "GlaucoImportProbe_FromIges.SLDPRT"),
            1.0,
        ),
        Check(
            "into",
            check_into,
            "a STEP goes into the active part as a body and the assembly as a component",
            (
                *speed._BUILD,
                "export_step",
                "import_model",
                "list_bodies",
                "create_assembly",
            ),
            (
                "GlaucoImportProbe_IntoSource/IntoTarget.SLDPRT",
                "GlaucoImportProbe_IntoAssembly.SLDASM",
            ),
            2.0,
        ),
        Check(
            "assembly_step",
            check_assembly_step,
            "a STEP assembly comes in as one multibody part",
            (
                *speed._BUILD,
                "create_assembly",
                "insert_component",
                "export_step",
                "import_model",
            ),
            ("GlaucoImportProbe_Brick.SLDPRT", "GlaucoImportProbe_Pair.SLDASM"),
            2.0,
        ),
        Check(
            "parasolid",
            check_parasolid,
            "a Parasolid block comes in",
            (*speed._BUILD, "import_model"),
            ("GlaucoImportProbe_XtBlock.SLDPRT", "GlaucoImportProbe_FromXt.SLDPRT"),
            1.0,
            raw_com="IModelDoc2.SaveAs3 to .x_t",
        ),
        Check(
            "options",
            check_options,
            "the user's import options are put back after each import",
            (*speed._BUILD, "export_step", "export_stl", "import_model"),
            (
                "GlaucoImportProbe_OptionsBlock.SLDPRT",
                "two GlaucoImportProbe_Options_*",
            ),
            1.0,
            raw_com="ISldWorks.GetUserPreferenceToggle / GetUserPreferenceIntegerValue",
        ),
    )
}

MEMBERS = (
    (PyWin32Adapter, "import_model"),
    (importing, "import_file"),
    (importing, "load"),
    (importing, "apply_preferences"),
)
COM_MEMBERS = {
    "ISldWorks": (
        "LoadFile4",
        "GetUserPreferenceToggle",
        "SetUserPreferenceToggle",
        "GetUserPreferenceIntegerValue",
        "SetUserPreferenceIntegerValue",
        "CloseDoc",
    ),
    "IModelDoc2": ("SaveAs3", "GetTitle", "GetPathName"),
    "IPartDoc": ("GetBodies2",),
    "IBody2": ("GetMassProperties", "GetBodyBox", "GetFaceCount"),
}

GLAUCO_IMPORT = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="import_model (STEP, STL, IGES, Parasolid)",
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
    return int(speed.main(args, GLAUCO_IMPORT))


if __name__ == "__main__":
    raise SystemExit(main())
