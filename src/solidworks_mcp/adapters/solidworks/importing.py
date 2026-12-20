"""Import a supplier's STEP, IGES, Parasolid or STL file as a part, bodies or a component.

The GlauCO session's airless pump needed a supplier's STEP and STL models as
reference parts; only ``export_step`` existed. ``import_model`` converts the
file to a ``.SLDPRT`` and leaves it open, or puts it into the active part
(``insert_part``) or assembly (``insert_component``).

The API, from the SOLIDWORKS 2026 help and type library (none of it run live
yet; ``tests/scripts/probe_glauco_import.py`` checks it):

* ``ISldWorks.LoadFile4(FileName, ArgString, ImportData, Errors)`` "loads a
  foreign file" into a new document. With 3D Interconnect off, ``ArgString``
  ``"r"`` imports into a new document without the translation dialogs an
  empty string may show, and ``ImportData`` is "null or Nothing if 3D
  Interconnect is not enabled" (Remarks), passed as a ``VT_DISPATCH`` null
  (pitfall #1); ``Errors`` is a by-ref ``swFileLoadError_e`` (pitfall #25).
  ``OpenDoc6`` on a STEP file failed on SOLIDWORKS 2025 with
  ``swFileRequiresRepairError`` (``src/utils/convert_step_to_sldprt.py``),
  so it isn't used.
* 3D Interconnect (``swMultiCAD_Enable3DInterconnect``, toggle 691) makes an
  import a link to the file instead of geometry, so it is off for the call.
* ``swImportNeutralAssemblyStructureMapping`` (integer 579) set to 2
  (``MultibodyPart``) makes a STEP assembly one part with a body per part.
* STL has no import-data interface: ``swImportStlVrmlModelType`` (integer
  208; ``swImportStlVrmlModelType_e`` graphics 0, surface 1, solid 2) and
  ``swImportStlVrmlUnits`` (integer 210, ``swLengthUnit_e``) say what to make
  and what unit the file's numbers are in.

These are the user's application options, so each is read first, set for
the import and put back right after ``LoadFile4``, whatever happens. The
imported document is saved silently (``saving.save_document``, which records
it as this session's own file), then left open and active, or closed again
and the user's document made active for the insert.

Before SolidWorks is touched, the file is checked here in Python: it exists
and can be read (a PDM vault file not got, or a cloud file not downloaded,
can't), a STEP or IGES file is its format (``utils/export_check``), an STL is
read whole (``utils/stl_mesh``: triangles, closed, volume, size), and a solid
or surface from more than ``max_triangles`` triangles is refused, as each
triangle becomes a face. The ``.SLDPRT`` goes beside the file unless a path
or folder is given, and one already there is never replaced unless asked.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ...utils import export_check, stl_mesh
from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult, AdapterResultStatus
from . import file_access, saving
from . import loaded_documents as _loaded
from .clearance import InvalidRequest
from .com_utils import as_list, strip_op_prefix
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .stl_settings import PREFERENCE_METHODS, restore

#: The formats imported, by extension.
FORMATS: dict[str, str] = {
    ".step": "STEP",
    ".stp": "STEP",
    ".igs": "IGES",
    ".iges": "IGES",
    ".x_t": "Parasolid",
    ".x_b": "Parasolid",
    ".stl": "STL",
}
#: Where an import goes: a new part (None), or into the active document.
INTO = {None: None, "part": 1, "assembly": 2}

#: ``swUserPreferenceToggle_e.swMultiCAD_Enable3DInterconnect``.
INTERCONNECT = 691
#: ``swUserPreferenceIntegerValue_e.swImportNeutralAssemblyStructureMapping``
#: and its ``MultibodyPart`` value.
ASSEMBLY_MAPPING = 579
MULTIBODY_PART = 2
#: ``swImportStlVrmlModelType`` and ``swImportStlVrmlUnits``.
STL_MODEL_TYPE = 208
STL_UNITS = 210
#: ``swImportStlVrmlModelType_e``.
STL_KINDS = {"graphics": 0, "surface": 1, "solid": 2}
#: ``swLengthUnit_e``.
UNITS = {"mm": 0, "cm": 1, "m": 2, "in": 3, "ft": 4}
#: ``swBodyType_e``: the bodies ``IPartDoc.GetBodies2`` gives (solid, sheet).
BODY_TYPES = (("solid", 0), ("surface", 1))

#: A solid or surface from an STL of more triangles is refused by default.
MAX_TRIANGLES = 200_000
#: At most this many bodies and features are listed in a reply.
MAX_LISTED = 50

#: ``swFileLoadError_e`` (SW 2026 swconst).
LOAD_ERRORS = {
    1: "swGenericError",
    2: "swFileNotFoundError",
    4: "swIdMatchError",
    8: "swReadOnlyWarn",
    16: "swSharingViolationWarn",
    32: "swDrawingANSIUpdateWarn",
    64: "swSheetScaleUpdateWarn",
    128: "swNeedsRegenWarn",
    256: "swBasePartNotLoadedWarn",
    512: "swFileAlreadyOpenWarn",
    1024: "swInvalidFileTypeError",
    2048: "swDrawingsOnlyRapidDraftWarn",
    4096: "swViewOnlyRestrictions",
    8192: "swFutureVersion",
    16384: "swViewMissingReferencedConfig",
    32768: "swDrawingSFSymbolConvertWarn",
    65536: "swFileWithSameTitleAlreadyOpen",
    131072: "swLiquidMachineDoc",
    262144: "swLowResourcesError",
    524288: "swNoDisplayData",
    1048576: "swAddinInteruptError",
    2097152: "swFileRequiresRepairError",
    4194304: "swFileCriticalDataRepairError",
    8388608: "swApplicationBusy",
    16777216: "swConnectedIsOffline",
}

#: What to do about a file SolidWorks or Python can't read.
UNREADABLE_HINT = (
    "a file in a PDM vault must be got (or checked out) first, a cloud file "
    "downloaded, and a network share reachable"
)

#: One preference to change: (kind, swUserPreference id, value, label).
Change = tuple[str, int, Any, str]


# ---- pure: the plan ----------------------------------------------------------------


def format_of(path: str) -> str | None:
    """The format a file's extension names (``STEP``, ...), or None."""
    return FORMATS.get(Path(str(path)).suffix.lower())


def target_path(source: str, save_path: str | None) -> str:
    """The ``.SLDPRT`` an import writes.

    Args:
        source: The file imported (absolute).
        save_path: A ``.sldprt`` path, or a folder for it; None (or blank)
            for the source's own folder. The file takes the source's name.

    Raises:
        InvalidRequest: ``save_path`` names a file of another kind.
    """
    name = Path(source).stem + ".SLDPRT"
    given = str(save_path or "").strip()
    if not given:
        return os.path.join(os.path.dirname(source), name)
    full = os.path.abspath(given)
    if full.lower().endswith(".sldprt"):
        return full
    if os.path.splitext(full)[1] and not os.path.isdir(full):
        raise InvalidRequest(
            f"save_path must be a .SLDPRT file or a folder, not {full}."
        )
    return os.path.join(full, name)


def wrong_document(into: str, kind: str) -> str:
    """The error when the active document isn't the one ``into`` needs."""
    return (
        f"Importing into the active {into} needs an active {into} document "
        f"(the active document is {kind}); activate one or create it first."
    )


def target_open(target: str, title: str) -> str:
    """The error when SolidWorks has the ``.SLDPRT`` to write open."""
    return (
        f"{target} is open in SolidWorks as {title!r}; close it first, or give "
        "another save_path."
    )


@dataclass(frozen=True)
class ImportPlan:
    """An import checked before SolidWorks is touched.

    Attributes:
        source: The file imported (absolute).
        format: ``STEP``, ``IGES``, ``Parasolid`` or ``STL``.
        target: The ``.SLDPRT`` to write (absolute).
        replaces: A file is at ``target`` and ``overwrite`` was given.
        source_check: What reading the file gave: ``utils/export_check``
            for STEP and IGES, ``utils/stl_mesh.check_stl`` for STL.
        stl_kind: For STL, ``solid``, ``surface`` or ``graphics``.
        stl_units: For STL, the unit its numbers are in.
    """

    source: str
    format: str
    target: str
    replaces: bool = False
    source_check: dict[str, Any] = field(default_factory=dict)
    stl_kind: str | None = None
    stl_units: str | None = None

    def source_facts(self) -> dict[str, Any]:
        """The file imported, for the reply."""
        size = os.path.getsize(self.source) if os.path.isfile(self.source) else None
        facts: dict[str, Any] = {
            "file_path": self.source,
            "format": self.format,
            "size_bytes": size,
        }
        if self.source_check.get("schema"):
            facts["schema"] = self.source_check["schema"]
        return facts

    def stl_facts(self) -> dict[str, Any] | None:
        """For an STL, its units, the body asked for and the mesh read."""
        if self.format != "STL":
            return None
        mesh = {k: v for k, v in self.source_check.items() if k not in ("units",)}
        return {"units": self.stl_units, "kind": self.stl_kind, "mesh": mesh}


def _check_readable(source: str) -> None:
    """Raise unless ``source`` is a file Python can open and read."""
    if not os.path.isfile(source):
        raise LookupError(
            f"File to import not found: {source} (a network share must be reachable)."
        )
    try:
        with open(source, "rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise InvalidRequest(
            f"{source} can't be read ({exc.strerror or exc}): {UNREADABLE_HINT}."
        ) from exc


def _check_stl(
    source: str, units: str, kind: str, max_triangles: int
) -> dict[str, Any]:
    """Read the mesh; refuse one that can't be imported as asked."""
    mesh = stl_mesh.check_stl(source, units)
    error = mesh.get("error")
    too_many = error is not None and "too many" in str(error)
    if error is not None and not (too_many and kind == "graphics"):
        if too_many:
            raise InvalidRequest(
                f"{source} has more than {stl_mesh.MAX_TRIANGLES} triangles: too "
                f"many for a {kind} body; import it with stl_kind 'graphics'."
            )
        raise InvalidRequest(f"{source} is not a valid STL file: {error}")
    triangles = mesh.get("triangles")
    if triangles == 0:
        raise InvalidRequest(f"{source} holds no triangles.")
    if kind != "graphics" and isinstance(triangles, int) and triangles > max_triangles:
        raise InvalidRequest(
            f"{source} has {triangles} triangles, more than max_triangles "
            f"({max_triangles}): as a {kind} body each triangle becomes a face, "
            "which is slow and heavy. Import it with stl_kind 'graphics', or "
            "raise max_triangles."
        )
    return mesh


def _check_target(target: str, overwrite: bool) -> bool:
    """Refuse a target that can't or mustn't be written; whether it replaces one."""
    if "@" in os.path.basename(target):
        raise InvalidRequest(
            f"SolidWorks refuses file names with '@': {target}; give save_path."
        )
    if os.path.isdir(target):
        raise InvalidRequest(f"{target} is a folder; give a .SLDPRT path or a folder.")
    folder = os.path.dirname(target)
    reason = file_access.unwritable_folder(folder)
    if reason:
        raise InvalidRequest(f"{folder} {reason}; give a save_path you can write.")
    exists = os.path.exists(target)
    if exists and not overwrite:
        raise InvalidRequest(
            f"{target} already exists and was left untouched; pass overwrite: "
            "true to replace it, or give another save_path."
        )
    return exists


def plan_import(
    file_path: str,
    save_path: str | None = None,
    *,
    overwrite: bool = False,
    stl_units: str = "mm",
    stl_kind: str = "solid",
    max_triangles: int = MAX_TRIANGLES,
) -> ImportPlan:
    """Check an import and say what it writes, reading only files.

    Raises:
        LookupError: The file isn't there.
        InvalidRequest: The file can't be read or isn't its format, its
            mesh is too big for the body asked, or the ``.SLDPRT`` can't or
            mustn't be written.
    """
    source = os.path.abspath(str(file_path or "").strip())
    fmt = format_of(source)
    if fmt is None:
        known = ", ".join(sorted(FORMATS))
        raise InvalidRequest(f"{source} is not a file to import ({known}).")
    if stl_units not in UNITS:
        raise InvalidRequest(f"stl_units must be one of {', '.join(UNITS)}.")
    if stl_kind not in STL_KINDS:
        raise InvalidRequest(f"stl_kind must be one of {', '.join(STL_KINDS)}.")
    _check_readable(source)
    check: dict[str, Any] = {}
    if fmt == "STL":
        check = _check_stl(source, stl_units, stl_kind, max_triangles)
    elif fmt in ("STEP", "IGES"):
        check = export_check.check_export(source)
        if check.get("format_ok") is False:
            raise InvalidRequest(
                f"{source} is not a valid {fmt} file: {check.get('problem')}."
            )
    target = target_path(source, save_path)
    replaces = _check_target(target, overwrite)
    is_stl = fmt == "STL"
    return ImportPlan(
        source=source,
        format=fmt,
        target=target,
        replaces=replaces,
        source_check=check,
        stl_kind=stl_kind if is_stl else None,
        stl_units=stl_units if is_stl else None,
    )


def preference_changes(plan: ImportPlan) -> list[Change]:
    """The application options to set for ``plan``'s import, in order."""
    changes: list[Change] = [("toggle", INTERCONNECT, False, "3D Interconnect off")]
    if plan.format == "STL":
        kind, units = plan.stl_kind or "solid", plan.stl_units or "mm"
        changes.append(
            ("integer", STL_MODEL_TYPE, STL_KINDS[kind], f"STL as {kind} bodies")
        )
        changes.append(("integer", STL_UNITS, UNITS[units], f"STL read as {units}"))
    else:
        changes.append(
            (
                "integer",
                ASSEMBLY_MAPPING,
                MULTIBODY_PART,
                "an assembly as one multibody part",
            )
        )
    return changes


def load_error_names(code: Any) -> list[str]:
    """The ``swFileLoadError_e`` names of the bits set in ``code``."""
    return saving.flag_names(code, LOAD_ERRORS)


def _same(kind: str, read: Any, wanted: Any) -> bool:
    if read is None:
        return False
    if kind == "toggle":
        return bool(read) is bool(wanted)
    try:
        return int(read) == int(wanted)
    except (TypeError, ValueError):
        return False


@dataclass
class Applied:
    """The options an import set: the user's values, and a label for each."""

    previous: list[tuple[str, int, Any]] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)


def apply_preferences(app: Any, changes: list[Change]) -> Applied:
    """Set each option that isn't so already, reading the user's value first.

    Every option's label is kept, so the reply says what the import ran
    with; only those changed are put back.

    Raises:
        RuntimeError: SolidWorks didn't take one; those set before it are
            put back first.
    """
    applied = Applied()
    for kind, pref, value, label in changes:
        getter, setter = PREFERENCE_METHODS[kind]
        old = getattr(app, getter)(pref)
        if _same(kind, old, value):
            applied.labels.append(label)
            continue
        applied.previous.append((kind, pref, old))
        getattr(app, setter)(pref, value)
        if _same(kind, getattr(app, getter)(pref), value):
            applied.labels.append(label)
            continue
        failed = restore(app, applied.previous)
        raise RuntimeError(
            f"SolidWorks did not take the import option {label}, so nothing was "
            "imported"
            + (
                f"; {len(failed)} option(s) could not be put back"
                if failed
                else "; your import options are as they were"
            )
            + "."
        )
    return applied


# ---- COM: loading, reading, closing --------------------------------------------------


def _null_dispatch() -> Any:
    from .features import _null_callout

    return _null_callout()


def load(adapter: Any, plan: ImportPlan) -> tuple[Any, list[str]]:
    """``LoadFile4(path, "r", null, errors)``: the new document and its load errors.

    3D Interconnect is off, so ``ImportData`` is null (the API help's
    Remarks), as a ``VT_DISPATCH`` null: ``None`` is a type mismatch
    (pitfall #1). ``"r"`` imports into a new document.
    """
    from .io import _byref_int

    app = adapter.swApp
    _flag(adapter, app, "LoadFile4")
    errors = _byref_int()
    model = app.LoadFile4(plan.source, "r", _null_dispatch(), errors)
    return model, load_error_names(errors)


def _bodies_of(adapter: Any, model: Any, body_type: int) -> list[tuple[str, Any]]:
    """``(name, IBody2)`` for the part's bodies of one ``swBodyType_e``."""
    from .bodies import _wrapped

    _flag(adapter, model, "GetBodies2")
    raw = _attempt(adapter, lambda: model.GetBodies2(body_type, False))
    found: list[tuple[str, Any]] = []
    for item in as_list(raw):
        body = _wrapped(adapter, item)
        name = _attempt(adapter, lambda b=body: b.Name)
        found.append((str(name) if name else f"Body{len(found) + 1}", body))
    return found


def body_row(adapter: Any, name: str, body: Any, kind: str) -> dict[str, Any]:
    """One body for the reply: its kind, volume (solid) or area (surface), box."""
    from .bodies import _box_m, _mass_m, _mm

    props = _mass_m(adapter, body)
    box = _box_m(adapter, body)
    _flag(adapter, body, "GetFaceCount")
    faces = _attempt(adapter, lambda: body.GetFaceCount())
    row: dict[str, Any] = {"name": name, "kind": kind}
    if kind == "solid":
        row["volume_mm3"] = round(props[3] * 1e9, 4) + 0.0 if props else None
    else:
        row["area_mm2"] = round(props[3] * 1e6, 4) + 0.0 if props else None
    row["box_mm"] = _mm(box) if box else None
    row["size_mm"] = (
        [round((box[k + 3] - box[k]) * 1000.0, 4) + 0.0 for k in range(3)]
        if box
        else None
    )
    row["face_count"] = int(faces) if isinstance(faces, (int, float)) else None
    return row


def read_bodies(adapter: Any, model: Any) -> list[dict[str, Any]]:
    """The part's solid and surface bodies, as :func:`body_row` gives each."""
    rows = []
    for kind, code in BODY_TYPES:
        for name, body in _bodies_of(adapter, model, code):
            rows.append(body_row(adapter, name, body, kind))
    return rows


def body_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """``bodies`` (at most :data:`MAX_LISTED`), ``body_counts`` and ``volume_mm3``."""
    solids = [r for r in rows if r.get("kind") == "solid"]
    volumes = [r.get("volume_mm3") for r in solids]
    total = (
        round(sum(float(v) for v in volumes if v is not None), 4) + 0.0
        if solids and all(v is not None for v in volumes)
        else None
    )
    summary: dict[str, Any] = {
        "bodies": rows[:MAX_LISTED],
        "body_counts": {"solid": len(solids), "surface": len(rows) - len(solids)},
        "volume_mm3": total,
    }
    if len(rows) > MAX_LISTED:
        summary["bodies_not_listed"] = len(rows) - MAX_LISTED
    return summary


def features_of(adapter: Any, model: Any) -> list[dict[str, Any]]:
    """The document's feature rows (``io.model_contents``), at most a few dozen."""
    from .io import model_contents

    contents = _attempt(adapter, lambda: model_contents(adapter, model)) or {}
    rows = contents.get("features") or []
    return [
        {"name": r.get("name"), "type": r.get("type")}
        for r in rows[: MAX_LISTED + 20]
        if isinstance(r, dict)
    ]


def close_document(adapter: Any, model: Any) -> str | None:
    """Close the imported document and no other; its title, or None when left open.

    ``CloseDoc`` closes every document of the name it gets (pitfall #65):
    a saved one is named as ``close_name`` says; an unsaved one whose title
    another document shares is closed only while it is the active one
    (``CloseDoc("")``), else left open.
    """
    app = adapter.swApp
    title = _loaded._text(adapter, model, "GetTitle")
    path = _loaded._text(adapter, model, "GetPathName")
    if path:
        name = _loaded.close_name(adapter, title, path)
    else:
        shared = any(
            d.title.lower() == title.lower()
            and not _sw_type_info.same_com_object(d.document, model)
            for d in _loaded.loaded_documents(adapter)
        )
        active = _attempt(adapter, lambda: app.ActiveDoc)
        is_active = active is model or _sw_type_info.same_com_object(active, model)
        if shared and not is_active:
            return None
        name = "" if shared else title
    _attempt(adapter, lambda: app.CloseDoc(name))
    return title or None


def make_active(adapter: Any, model: Any, doc_type: int) -> None:
    """Make ``model`` the active document and the adapter's current model."""
    from .io import activate_doc

    title = _loaded._text(adapter, model, "GetTitle")
    activated = (
        activate_doc(adapter, adapter.swApp, title, document=model) if title else None
    )
    current = activated if activated is not None else model
    _attempt(adapter, lambda: _sw_type_info.flag_doc(current, doc_type), 0)
    adapter.currentModel = current


def _document_kind(adapter: Any, model: Any) -> tuple[int, str]:
    kind = saving.document_type(adapter, model)
    names = {1: "a part", 2: "an assembly", 3: "a drawing"}
    return kind, names.get(kind, "of no known type")


def import_file(adapter: Any, plan: ImportPlan, into: str | None) -> dict[str, Any]:
    """Load ``plan``'s file, save it as its ``.SLDPRT``, and leave it as ``into`` says.

    ``into`` None leaves the new part open and active; ``part`` or
    ``assembly`` needs that document active, closes the new part after the
    save and makes the user's document active again, for the insert.

    Raises:
        RuntimeError: SolidWorks loaded nothing, made an assembly, or the
            save failed (the imported document is closed again).
        InvalidRequest: The ``.SLDPRT`` is open in SolidWorks.
    """
    original = adapter.currentModel
    original_type = 0
    if into is not None:
        if original is None:
            raise RuntimeError("No active document to import into")
        original_type, kind = _document_kind(adapter, original)
        if original_type != INTO[into]:
            raise InvalidRequest(wrong_document(into, kind))
    held = next(
        (
            d
            for d in _loaded.loaded_documents(adapter)
            if d.path and _loaded.normalize(d.path) == _loaded.normalize(plan.target)
        ),
        None,
    )
    if held is not None:
        raise InvalidRequest(target_open(plan.target, held.title))
    app = adapter.swApp
    _flag(adapter, app, *(m for pair in PREFERENCE_METHODS.values() for m in pair))
    applied = apply_preferences(app, preference_changes(plan))
    try:
        model, load_errors = load(adapter, plan)
    finally:
        not_restored = restore(app, applied.previous)
    if model is None:
        detail = ", ".join(load_errors) or "no error code"
        raise RuntimeError(
            f"SolidWorks imported nothing from {plan.source} (LoadFile4: {detail}). "
            f"Check that it opens in SolidWorks; {UNREADABLE_HINT}."
        )
    closed: list[str] = []
    saved = False
    bodies: list[dict[str, Any]] = []
    features: list[dict[str, Any]] = []
    title = ""
    try:
        doc_type, kind = _document_kind(adapter, model)
        if doc_type not in (0, 1):
            raise RuntimeError(
                f"{plan.source} came in as {kind}, not a part; nothing was saved."
            )
        _attempt(adapter, lambda: _sw_type_info.flag_doc(model, 1), 0)
        bodies = read_bodies(adapter, model)
        features = features_of(adapter, model)
        saving.save_document(adapter, model, plan.target)
        saved = True
        title = _loaded._text(adapter, model, "GetTitle")
    finally:
        if not saved or into is not None:
            gone = close_document(adapter, model)
            if gone:
                closed.append(gone)
        if into is not None and original is not None:
            make_active(adapter, original, original_type)
        elif not saved:
            adapter.currentModel = original
    if into is None:
        make_active(adapter, model, 1)
    data: dict[str, Any] = {
        "source": plan.source_facts(),
        "file_path": plan.target,
        "replaced": plan.replaces,
        "document": None if into is not None else title,
        **body_summary(bodies),
        "features": features,
        "settings": applied.labels,
        "settings_restored": not not_restored,
    }
    if plan.format == "STL":
        data["stl"] = plan.stl_facts()
    if load_errors:
        data["load_errors"] = load_errors
    if closed:
        data["closed_documents"] = closed
    return data


# ---- the PyWin32 mixin -------------------------------------------------------------


class SolidWorksImportMixin:
    """``import_model`` for ``PyWin32Adapter``."""

    if TYPE_CHECKING:
        currentModel: Any
        swApp: Any

        def is_connected(self) -> bool: ...

        def _handle_com_operation(
            self, operation_name: str, operation: Callable[..., Any], *args: Any
        ) -> AdapterResult[Any]: ...

    async def import_model(
        self,
        file_path: str,
        save_path: str | None = None,
        *,
        into: str | None = None,
        overwrite: bool = False,
        stl_units: str = "mm",
        stl_kind: str = "solid",
        max_triangles: int = MAX_TRIANGLES,
    ) -> AdapterResult[dict[str, Any]]:
        """Import a STEP, IGES, Parasolid or STL file as a saved ``.SLDPRT``.

        Args:
            file_path: The file to import.
            save_path: The ``.sldprt`` to write, or its folder; beside the
                file when None.
            into: None leaves the new part open and active; ``part`` or
                ``assembly`` needs that document active, and closes the new
                part again, for ``insert_part`` / ``insert_component``.
            overwrite: Replace a ``.SLDPRT`` already there.
            stl_units: For STL, the unit its numbers are in.
            stl_kind: For STL, ``solid``, ``surface`` or ``graphics``.
            max_triangles: For an STL solid or surface, the most triangles.

        Returns:
            AdapterResult[dict[str, Any]]: :func:`import_file`'s data; when a
            dialog was cancelled after the work was done, ``dialog`` too and
            a ``warning`` in the metadata.
        """
        from .save_bodies import _tolerate_dialog

        if into not in INTO:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=str(
                    InvalidRequest(f"into must be part or assembly, not {into!r}.")
                ),
            )
        if not self.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        try:
            plan = plan_import(
                file_path,
                save_path,
                overwrite=overwrite,
                stl_units=stl_units,
                stl_kind=stl_kind,
                max_triangles=max_triangles,
            )
        except (LookupError, ValueError) as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        operation = "import_model" if into is None else "import_for_insert"
        holder: dict[str, Any] = {}

        def _work() -> dict[str, Any]:
            holder["data"] = import_file(self, plan, into)
            return cast(dict[str, Any], holder["data"])

        result = _tolerate_dialog(
            self._handle_com_operation(operation, _work),
            holder,
            f"The file was imported and saved as {plan.target}.",
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, operation)
        return cast(AdapterResult[dict[str, Any]], result)
