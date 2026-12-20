"""Model I/O mixin for PyWin32 SolidWorks operations."""

from __future__ import annotations

import ctypes
import math
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult, AdapterResultStatus, MassProperties, SolidWorksModel
from . import loaded_documents as _loaded
from . import placement as _placement
from . import reference_check as _reference_check
from . import references as _references
from . import saving
from .face_selection import mate_entity_label

try:
    import pythoncom
    import win32com.client
    import win32com.client.dynamic as _dynamic
except ImportError:
    pythoncom = SimpleNamespace()
    win32com = SimpleNamespace(client=SimpleNamespace())
    _dynamic = SimpleNamespace(Dispatch=lambda *_a, **_kw: None)

try:
    import comtypes  # type: ignore[import-untyped]
    import comtypes.client as _comtypes_client  # type: ignore[import-untyped]

    _COMTYPES_AVAILABLE = True
except ImportError:
    _COMTYPES_AVAILABLE = False

# SolidWorks type library GUID (stable across SW versions)
_SW_TLB_GUID = "{83A33D31-27C5-11CE-BFD4-00400513BB57}"
# Cached comtypes wrapper module (loaded once per process)
_sw_comtypes_lib: Any = None


def _get_sw_comtypes_lib() -> Any:
    """Return the comtypes wrapper for the SolidWorks type library.

    Tries SW version numbers 35..30 (newest to oldest). Returns ``None`` when
    comtypes is unavailable or the TLB cannot be found in the registry.
    """
    global _sw_comtypes_lib
    if _sw_comtypes_lib is not None:
        return _sw_comtypes_lib
    if not _COMTYPES_AVAILABLE:
        return None
    for major in (35, 34, 33, 32, 31, 30):
        try:
            _sw_comtypes_lib = _comtypes_client.GetModule(
                (comtypes.GUID(_SW_TLB_GUID), major, 0)
            )
            return _sw_comtypes_lib
        except Exception:
            continue
    return None


def _bridge_com_to_comtypes(pywin32_obj: Any, iface: Any) -> Any:
    """Bridge a pywin32 CDispatch/COM object to a comtypes interface pointer.

    Extracts the raw IUnknown pointer from pywin32's repr string, then
    QueryInterface-es for *iface* via comtypes.  The AddRef keeps the object
    alive through the Python reference.
    """
    unk = pywin32_obj._oleobj_.QueryInterface(pythoncom.IID_IUnknown)
    m = re.search(r"obj at (0x[0-9a-fA-F]+)", repr(unk))
    if not m:
        raise RuntimeError(f"Could not extract COM pointer from {repr(unk)!r}")
    ptr_int = int(m.group(1), 16)
    ct_unk = ctypes.cast(ptr_int, ctypes.POINTER(comtypes.IUnknown))
    ct_unk.AddRef()
    return ct_unk.QueryInterface(iface)


_MATE_TYPES: dict[str, int] = {
    "coincident": 0,
    "concentric": 1,
    "perpendicular": 2,
    "parallel": 3,
    "tangent": 4,
    "distance": 5,
    "angle": 6,
}


_MATE_ALIGNMENTS: dict[str, int] = {
    "aligned": 0,
    "anti_aligned": 1,
    "closest": 2,
}


#: ``swDwgTemplates_e`` / ``swDwgPaperSizes_e`` values (read from swconst.tlb).
#: ``IDimension.GetType()`` (swDimensionParamType_e, read from swconst.tlb):
#: what a dimension measures, the unit the tools use for it, and the factor
#: from that unit to ``SystemValue`` (metres, radians, or the count itself).
DIMENSION_KINDS: dict[int, tuple[str, str | None, float]] = {
    0: ("length", "mm", 0.001),
    1: ("angle", "deg", math.pi / 180.0),
    2: ("count", "count", 1.0),
}

#: A value with no unit that may have decimals, such as a thread's
#: revolutions (a SweepThread's D5): ``SystemValue`` is the number itself.
NUMBER_KIND: tuple[str, str | None, float] = ("number", None, 1.0)

#: ``IDisplayDimension.GetType()`` (``swDimensionType_e``) values that
#: measure an angle: ``swAngularDimension``, ``swAngularOrdinateDimension``.
ANGULAR_DISPLAY_TYPES = frozenset({3, 16})


def _has_no_unit(adapter: Any, dimension: Any) -> bool:
    """Whether a dimension's value is a plain number, by its two values.

    ``Value`` is in the document's units and ``SystemValue`` in metres or
    radians, so a length in a millimetre part reads 3 and 0.003 (in an inch
    part, 0.0591 and 0.0015 for 1.5 mm, live 2026-12-19); a number with no
    unit reads the same in both. A length in a part whose length unit is the
    metre reads the same too, so the document's unit is asked then
    (``equations.document_units``). A zero is no evidence: every kind reads
    0 in both (two thread angles at 0, live 2026-12-19), so it keeps its
    named kind, a length by default; nor is a value or unit that can't be
    read.
    """
    from .equations import document_units

    value = adapter._attempt(lambda: dimension.Value, default=None)
    system = adapter._attempt(lambda: dimension.SystemValue, default=None)
    numbers = all(
        isinstance(v, int | float) and not isinstance(v, bool) for v in (value, system)
    )
    if not numbers or system == 0:
        return False
    if not math.isclose(value, system, rel_tol=1e-9):
        return False
    unit = document_units(adapter, adapter.currentModel)
    return unit is not None and unit != "m"


def dimension_kind(
    adapter: Any, dimension: Any, display: Any = None
) -> tuple[str, str | None, float]:
    """``(kind, unit, factor)`` for an ``IDimension``.

    ``GetType()`` (``swDimensionParamType_e``) names an angle or a count. A
    length, or a type it doesn't name (``swDimensionParamTypeUnknown``, -1,
    or no answer), is checked further, as a thread's revolution count was
    read as 3000 mm (GlauCO session, 2026-12-19):

    * an unnamed type whose display dimension (``display``, an
      ``IDisplayDimension``) is angular (:data:`ANGULAR_DISPLAY_TYPES`) is an
      angle;
    * one whose ``Value`` and ``SystemValue`` agree, and aren't 0, is a
      plain number (:data:`NUMBER_KIND`: units None, decimals kept), unless
      the part's length unit is the metre (:func:`_has_no_unit`);
    * anything else is a length, as every dimension was before.
    """
    dimension = _sw_type_info.flagged(dimension, "IDimension")
    code = adapter._attempt(lambda: dimension.GetType(), default=None)
    known = (
        DIMENSION_KINDS.get(int(code))
        if isinstance(code, int | float) and not isinstance(code, bool)
        else None
    )
    if known is not None and known[0] != "length":
        return known
    if known is None and display is not None:
        _sw_type_info.flag_members(display, "GetType")
        shape = adapter._attempt(lambda: display.GetType(), default=None)
        if shape in ANGULAR_DISPLAY_TYPES:
            return DIMENSION_KINDS[1]
    if _has_no_unit(adapter, dimension):
        return NUMBER_KIND
    return DIMENSION_KINDS[0]


def document_names(title: Any, path: Any) -> set[str]:
    """The names a document answers to, lower case: title, path, file name."""
    names = {
        str(title).lower() if title else "",
        str(path).lower() if path else "",
        Path(str(path)).name.lower() if path else "",
    }
    names.discard("")
    return names


def document_label(title: Any, path: Any) -> str:
    """How a message names an open document: its file name, else its title."""
    if path:
        return Path(str(path)).name
    return f"{title} (not saved)" if title else "a document with no name"


def ambiguous_document(target: str, labels: list[str]) -> str:
    """The refusal for a name that more than one open document answers to.

    A part and an assembly of one name have one title when Windows hides file
    extensions (``Tray``); a file name with its extension, or a full path,
    names one document.
    """
    return (
        f"Invalid request: {target!r} matches {len(labels)} open documents: "
        f"{', '.join(labels)}. Pass one of those file names, with its "
        "extension, or the document's full path."
    )


def from_system_value(system_value: float, kind: str, factor: float) -> float:
    """A ``SystemValue`` in the tools' unit: mm, degrees, or a whole count."""
    if kind == "count":
        return float(round(system_value))
    return round(float(system_value) / factor, 9)


_SW_DWG_TEMPLATE_NONE = 13
_SW_DWG_PAPER_A_SIZE = 0
_SW_DWG_PAPERS_USER_DEFINED = 12


#: SolidWorks named views. The leading asterisk is part of the name and
#: ``CreateDrawViewFromModelView3`` rejects the name without it.
_NAMED_VIEWS: dict[str, str] = {
    "front": "*Front",
    "back": "*Back",
    "left": "*Left",
    "right": "*Right",
    "top": "*Top",
    "bottom": "*Bottom",
    "isometric": "*Isometric",
    "iso": "*Isometric",
    "trimetric": "*Trimetric",
    "dimetric": "*Dimetric",
    "current": "*Current",
}


#: Points to millimetres. Note schemas express text height in points.
_POINTS_TO_MM = 25.4 / 72.0


def _payload(data: Any) -> dict[str, Any]:
    """Coerce a tool payload into a plain dict.

    The drawing tools hand the adapter either a ``model_dump()`` result or a
    raw dict, depending on the tool. Accept a Pydantic model too, so a direct
    adapter call from a test or script behaves the same as one through a tool.

    Args:
        data: A dict, a Pydantic model, or an object with attributes.

    Returns:
        dict[str, Any]: The payload as a dict; empty when nothing was given.
    """
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    dump = getattr(data, "model_dump", None)
    if callable(dump):
        return cast("dict[str, Any]", dump())
    return {key: value for key, value in vars(data).items() if not key.startswith("_")}


def _first(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """Return the first key present and not None.

    The drawing tools disagree on field names for the same thing — a model is
    ``model_path`` on one schema and ``model_file`` on another — so each
    adapter method accepts every spelling its callers use.

    Args:
        payload: The tool payload.
        *keys: Candidate key names, in priority order.
        default: Returned when no key is present.

    Returns:
        Any: The first value found, otherwise ``default``.
    """
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return default


def _view_names(adapter: Any, drawing: Any) -> list[str]:
    """Return the drawing's view names, excluding sheet formats.

    ``CreateDrawViewFromModelView3`` returns ``None`` for a model SolidWorks
    could not resolve, and ``Create3rdAngleViews2`` returns a bare boolean, so
    the view list is the ground truth for whether views were really added.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        drawing: The drawing document, flagged for ``IDrawingDoc``.

    Returns:
        list[str]: View names in sheet order.
    """
    sheets = adapter._attempt(lambda: drawing.GetViews(), default=None)
    if not isinstance(sheets, (list, tuple)):
        return []

    names: list[str] = []
    for sheet in sheets:
        views = sheet if isinstance(sheet, (list, tuple)) else [sheet]
        for index, view in enumerate(views):
            # GetViews returns (sheet, view, view, ...) per sheet; entry 0 is
            # the sheet itself, not a drawing view.
            if index == 0 and isinstance(sheet, (list, tuple)):
                continue
            wrapped = _as_com(adapter, view, "IView")
            if wrapped is None:
                continue
            name = adapter._attempt(lambda w=wrapped: w.GetName2(), default=None)
            if name:
                names.append(str(name))
    return names


def _component_transforms(adapter: Any, assembly: Any) -> dict[str, tuple[float, ...]]:
    """Snapshot every component's placement, for before/after comparison.

    ``IComponent2.Transform2`` is the component's position relative to the
    assembly root, as a ``MathTransform`` whose ``ArrayData`` is 16 doubles
    (a 3x3 rotation, a translation, and a scale). Comparing the snapshot
    before and after a mate is what distinguishes a mate that actually
    positioned geometry from one that SolidWorks accepted and ignored.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The ``IAssemblyDoc`` dispatch to snapshot.

    Returns:
        dict[str, tuple[float, ...]]: Component name to transform matrix.
        Components whose transform cannot be read are omitted rather than
        recorded as unchanged — an unreadable transform is not evidence of
        anything, and treating it as "same" would fake a passing comparison.
    """
    snapshot: dict[str, tuple[float, ...]] = {}
    for name, component in _component_pairs(adapter, assembly):
        if component is None:
            continue
        transform = adapter._attempt(lambda c=component: c.Transform2, default=None)
        if transform is None:
            continue
        data = adapter._attempt(lambda t=transform: t.ArrayData, default=None)
        if not isinstance(data, (list, tuple)):
            continue
        try:
            snapshot[name] = tuple(round(float(value), 9) for value in data)
        except (TypeError, ValueError):
            continue
    return snapshot


class _ByrefFallback:
    """Stand-in for a byref VARIANT when pywin32 is unavailable.

    The callers' contract for a byref holder is "an object whose ``.value``
    the COM call fills in". Returning a bare ``0`` or ``""`` broke that: on any
    machine without pywin32 (Linux CI, mock runs) ``_read_material_name`` could
    never read its database out-parameter back, so it silently reported
    ``None``. This keeps the contract on both platforms.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: Any) -> bool:
        """Compare equal to the seeded value, so callers can treat it as one."""
        if isinstance(other, _ByrefFallback):
            return bool(self.value == other.value)
        return bool(self.value == other)

    def __hash__(self) -> int:
        """Hash as the seeded value."""
        return hash(self.value)

    def __bool__(self) -> bool:
        """Truthiness follows the seeded value."""
        return bool(self.value)

    def __repr__(self) -> str:
        """Show the seeded value for readable assertion output."""
        return f"_ByrefFallback({self.value!r})"


def _byref_bstr() -> Any:
    """Return a byref string VARIANT for a SolidWorks ``String`` out-parameter.

    Under forced late binding an omitted out-parameter raises "Parameter not
    optional", and ``pythoncom.Missing`` cannot be converted to a COM VARIANT,
    so pass ``VARIANT(VT_BYREF | VT_BSTR, "")`` and read ``.value`` afterwards
    (e.g. ``IPartDoc::GetMaterialPropertyName2``'s ``Database``; confirmed live
    on R2026x).

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback("")`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback("")
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_BSTR", 0)),
        "",
    )


def _find_components(adapter: Any, assembly: Any, names: list[str]) -> dict[str, Any]:
    """The named top-level components of ``assembly``, as ``IComponent2``.

    Args:
        adapter: The connected adapter.
        assembly: The ``IAssemblyDoc`` dispatch.
        names: Instance names, e.g. ``["bracket-1", "pin-1"]``.

    Returns:
        dict[str, Any]: Name to wrapped component, one per name.

    Raises:
        Exception: When the components can't be read, or a name isn't there
            (the message lists what the assembly holds).
    """
    components = adapter._attempt(lambda: assembly.GetComponents(True), default=None)
    if not isinstance(components, (list, tuple)):
        raise Exception("Could not read the assembly's components")

    found: dict[str, Any] = {}
    for component in components:
        wrapped = _as_com(adapter, component, "IComponent2")
        if wrapped is None:
            continue
        name = adapter._attempt(lambda w=wrapped: w.Name2, default=None)
        if name and str(name) in names:
            found[str(name)] = wrapped

    missing = [n for n in names if n not in found]
    if missing:
        available = [
            str(
                adapter._attempt(
                    lambda c=c: _as_com(adapter, c, "IComponent2").Name2,
                    default="?",
                )
            )
            for c in components
        ]
        raise Exception(
            f"Component(s) not found: {', '.join(missing)}. "
            f"The assembly holds: {', '.join(available)}."
        )
    return found


def _component_state(adapter: Any, component: Any) -> dict[str, Any]:
    """Read what ``CompConfigProperties5`` sets, plus whether it is fixed."""
    visible = adapter._attempt(lambda: component.Visible, default=None)
    return {
        "fixed": adapter._attempt(lambda: bool(component.IsFixed()), default=None),
        "flexible": adapter._attempt(lambda: component.Solving == 1, default=None),
        "suppression": adapter._attempt(
            lambda: component.GetSuppression2(), default=None
        ),
        "visible": None if visible is None else visible == 1,
        "referenced_configuration": adapter._attempt(
            lambda: component.ReferencedConfiguration, default=None
        ),
        "exclude_from_bom": adapter._attempt(
            lambda: bool(component.ExcludeFromBOM), default=None
        ),
        "envelope": adapter._attempt(
            lambda: bool(component.IsEnvelope()), default=None
        ),
    }


def _select_component_face(
    adapter: Any,
    model: Any,
    component: Any,
    component_name: str,
    point: list[float],
    append: bool,
) -> None:
    """Select the face of ``component`` at ``point`` (its part coordinates, mm).

    Only that component's faces are searched, so coincident surfaces of two
    parts (a pin in its hole) can't be confused.

    Args:
        adapter: The connected adapter.
        model: The active assembly document.
        component: The ``IComponent2`` dispatch.
        component_name: Its instance name, for messages.
        point: ``[x, y, z]`` mm on the face, in the component's part coordinates.
        append: Add to the current selection.

    Raises:
        Exception: When no face of the component lies at the point, or it
            won't select.
    """
    from .face_selection import FaceEdgeSelector

    selector = FaceEdgeSelector(adapter)
    try:
        face = selector.face_at_point(selector.component_faces(component), point)
    except LookupError as exc:
        raise Exception(
            f"Face not found on {component_name} at {list(point)} mm (part "
            f"coordinates): {exc}"
        ) from exc
    sel_mgr = _sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")
    select_data = adapter._attempt(lambda: sel_mgr.CreateSelectData(), default=None)
    handle = _sw_type_info.flagged(face.handle, "IEntity")
    if not adapter._attempt(lambda: handle.Select4(append, select_data), default=False):
        raise Exception(
            f"Failed to select the face of {component_name} at {list(point)} mm"
        )


def _byref_int() -> Any:
    """Return a byref long VARIANT for a SolidWorks out-parameter.

    See :func:`_byref_bstr` for why ``pythoncom.Missing`` does not work.

    Returns:
        Any: A ``VARIANT(VT_BYREF | VT_I4, 0)``, or ``0`` when pywin32 is
        unavailable (test/mock environments).
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(0)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_I4", 0)), 0
    )


#: swRebuildOnActivationOptions_e.swDontRebuildActiveDoc (SW 2026 swconst.tlb).
_DONT_REBUILD_ACTIVE_DOC = 1


def activate_doc(adapter: Any, app: Any, title: str, *, document: Any = None) -> Any:
    """``ISldWorks.ActivateDoc3(title)``, then rebuild, with no SolidWorks window.

    ``ActivateDoc3(Name, UseUserPreferences, Option, Errors)``: with
    ``UseUserPreferences`` false, ``Option`` (``swRebuildOnActivationOptions_e``)
    says what to do when an assembly's parts changed since it was last
    active. Live probes on SW 2026 SP4.1 (2026-11-10, keep-solidworks-minimized
    design D4d), activating such an assembly:

    - ``0`` (``swUserDecision``), which every call here used to pass: "Models
      contained within the assembly have changed. Would you like to rebuild
      the assembly now?", a box that took the foreground and held the call
      until it dismissed itself 5 s later.
    - ``2`` (``swRebuildActiveDoc``): no box, but a "Loading..." progress
      dialog that took the foreground for about half a second.
    - ``1`` (``swDontRebuildActiveDoc``) and then a rebuild of the document:
      no window at all, and the assembly is rebuilt.

    So it activates with ``1`` and then rebuilds what changed
    (``EditRebuild3``), unless ``NeedsRebuild2`` says the document is up to
    date. The user's own preference (``swRebuildOnActivation``) is neither
    read nor changed.

    A name without its extension may activate either of two documents of
    that name (API help, Remarks: ``12345.sldprt`` and ``12345.sldasm``), and
    with Windows hiding extensions both are titled ``12345``. So when another
    loaded document has ``document``'s title, its file name with the
    extension is given instead, then its full path (whether SolidWorks takes
    one is to be checked live), and the result counts only if it is that
    document (same path).

    Args:
        adapter: The connected adapter.
        app: The ``SldWorks.Application`` dispatch.
        title: The document's title-bar name.
        document: The document itself, to tell it from another of its title.

    Returns:
        Any: What ``ActivateDoc3`` returned, or ``None`` when it failed (or
        activated another document of the same title).
    """
    path = (
        _loaded._text(adapter, document, "GetPathName") if document is not None else ""
    )
    shared = _loaded.title_shared(adapter, str(title), path)
    names = [os.path.basename(path), path] if shared else [title]
    activated = None
    for name in names:
        candidate = adapter._attempt(
            lambda n=name: app.ActivateDoc3(
                n, False, _DONT_REBUILD_ACTIVE_DOC, _byref_int()
            ),
            default=None,
        )
        if candidate is not None and (
            not shared or _loaded.same_path(adapter, candidate, path)
        ):
            activated = candidate
            break
    if activated is not None:
        # swModelRebuildStatus_e: 0 = fully rebuilt.
        status = adapter._attempt(lambda: activated.Extension.NeedsRebuild2)
        if status != 0:
            adapter._attempt(
                lambda: adapter._get_attr_or_call(activated, "EditRebuild3")
            )
    return activated


def _is_document(
    adapter: Any, doc: Any, title: Any, path: Any
) -> tuple[Any, Any, bool | None]:
    """Whether ``doc``, read back as the active document, is the one asked for.

    By path when the one asked for has one, so another document of its title
    can't pass for it; by title for a document never saved.

    Returns:
        tuple[Any, Any, bool | None]: ``doc``'s title and path as read, and
        the answer (None when ``doc`` or what to compare can't be read).
    """
    if doc is None:
        return None, None, None
    now_title = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetTitle"), default=None
    )
    now_path = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetPathName"), default=None
    )
    if path:
        if not isinstance(now_path, str):
            return now_title, now_path, None
        same = os.path.normcase(now_path.strip()) == os.path.normcase(str(path).strip())
        return now_title, now_path, same
    if now_title is None:
        return now_title, now_path, None
    return now_title, now_path, str(now_title) == str(title)


def _open_window(adapter: Any, app: Any, doc: Any, title: str) -> bool:
    """Give a document loaded only inside an assembly a window of its own.

    ``ISldWorks.GetDocuments`` lists every loaded document, also a part an
    assembly loaded as a component. Such a document is not visible
    (``IModelDoc2.Visible`` False) and ``ActivateDoc3`` can't activate it:
    the active document stayed the last one (Cellvis DishRack, 2026-11-12).
    Opening its file (``OpenDoc6``, silent) gives it a window, as
    ``open_model`` did there.

    Returns:
        bool: Whether a window was opened (False for a visible document).

    Raises:
        Exception: SolidWorks would not open it.
    """
    if adapter._attempt(lambda: doc.Visible, default=None) is not False:
        return False
    path = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetPathName"))
    doc_type = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetType"))
    opened = (
        adapter._attempt(
            lambda: app.OpenDoc6(
                str(path), int(doc_type), 1, "", _byref_int(), _byref_int()
            )
        )
        if path and isinstance(doc_type, (int, float))
        else None
    )
    if not opened:
        raise Exception(
            f"{title!r} is loaded only inside an assembly, with no window of its "
            "own, and SolidWorks would not open it"
            + (f" from {path}" if path else "")
            + "; open it with open_model."
        )
    return True


def _byref_variant() -> Any:
    """Return a byref VARIANT for an array/variant out-parameter.

    ``IModelDocExtension::GetWhatsWrong`` fills three of these (features,
    error codes, warning flags); confirmed live on R2026x that late binding
    accepts ``VARIANT(VT_BYREF | VT_VARIANT, None)`` and exposes the result on
    ``.value``. ``pythoncom.Missing`` is rejected ("can not be converted to a
    COM VARIANT").

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback(None)`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(None)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0))
        | int(getattr(pythoncom, "VT_VARIANT", 0)),
        None,
    )


def _byref_bool() -> Any:
    """Return a byref bool VARIANT (e.g. ``IFeature::GetErrorCode2(IsWarning)``).

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback(False)`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(False)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_BOOL", 0)),
        False,
    )


def _byref_double() -> Any:
    """Return a byref double VARIANT for a SolidWorks ``Double`` out-parameter.

    ``IBody2::GetExtremePoint`` reports its point through three of these. See
    :func:`_byref_bstr` for why ``pythoncom.Missing`` does not work.

    Returns:
        Any: A ``VARIANT(VT_BYREF | VT_R8, 0.0)``, or a ``_ByrefFallback(0.0)``
        without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(0.0)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_R8", 0)),
        0.0,
    )


def _doc_type(adapter: Any) -> int | None:
    """Return the active document's type: 1 part, 2 assembly, 3 drawing.

    ``GetType`` is one of the members pywin32 late binding may expose as either
    a bound method or a plain value, so calling it directly returns ``None`` on
    some documents.  ``_get_attr_or_call`` handles both shapes.

    Args:
        adapter: A connected ``PyWin32Adapter``.

    Returns:
        int | None: The document type, or ``None`` when it cannot be read.
    """
    value = adapter._attempt(
        lambda: adapter._get_attr_or_call(adapter.currentModel, "GetType"),
        default=None,
    )
    return int(value) if isinstance(value, (int, float)) else None


def _payload_dict(data: Any) -> dict[str, Any]:
    """Coerce a tool payload into a plain dict.

    ``tools/analysis.py`` hands the adapter ``input_data.model_dump()``, but a
    direct call from a test or script may pass the model itself or nothing.

    Args:
        data: A dict, a Pydantic model, or ``None``.

    Returns:
        dict[str, Any]: The payload as a dict; empty when nothing was given.
    """
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    dump = getattr(data, "model_dump", None)
    if callable(dump):
        return cast("dict[str, Any]", dump())
    return {key: value for key, value in vars(data).items() if not key.startswith("_")}


def interferences_among(
    details: list[dict[str, Any]], wanted: set[str]
) -> list[dict[str, Any]]:
    """The interferences a ``components`` list asks for.

    One component: every interference it is in. Two or more: only those
    between them, each of the interference's components listed, as SolidWorks'
    Interference Detection checks among the components selected. Keeping every
    interference of any listed component, a nut and its tray listed gave back
    the tray's overlaps with all the other nuts (Aggrewell enclosure v2).
    """
    if len(wanted) == 1:
        return [item for item in details if wanted & set(item.get("components", []))]
    return [
        item
        for item in details
        if item.get("components") and set(item["components"]) <= wanted
    ]


def _interference_details(adapter: Any, interferences: Any) -> list[dict[str, Any]]:
    """Describe each interference: the components involved and the overlap.

    ``IInterference::Volume`` is in cubic metres and is converted to mm^3 to
    match every other volume this adapter reports.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        interferences: The sequence returned by ``GetInterferences``.

    Returns:
        list[dict[str, Any]]: One entry per interference. Empty when the
        sequence is absent, which is what SolidWorks returns for a clean
        assembly.
    """
    if not isinstance(interferences, (list, tuple)):
        return []

    details: list[dict[str, Any]] = []
    for item in interferences:
        wrapped = _as_com(adapter, item, "IInterference")
        if wrapped is None:
            continue

        volume_m3 = adapter._attempt(lambda w=wrapped: w.Volume, default=None)
        try:
            volume_mm3 = (
                round(float(volume_m3) * 1e9, 6) if volume_m3 is not None else None
            )
        except (TypeError, ValueError):
            volume_mm3 = None

        component_count = adapter._attempt(
            lambda w=wrapped: w.GetComponentCount(), default=None
        )
        # ``Components`` is a property, not a method. ``GetComponents()``
        # does not exist on IInterference and ``IGetComponents(n)`` rejects
        # its own documented argument with "Invalid number of parameters".
        raw_components = adapter._attempt(lambda w=wrapped: w.Components, default=None)

        names: list[str] = []
        if isinstance(raw_components, (list, tuple)):
            for component in raw_components:
                comp = _as_com(adapter, component, "IComponent2")
                if comp is None:
                    continue
                name = adapter._attempt(lambda c=comp: c.Name2, default=None)
                names.append(str(name) if name else "<unnamed>")

        details.append(
            {
                "components": names,
                "component_count": int(component_count)
                if component_count
                else len(names),
                "volume_mm3": volume_mm3,
            }
        )
    return details


def _manager_interferences(
    adapter: Any,
    assembly: Any,
    coincident: bool,
    include_multibody: bool,
    ignore_hidden: bool,
    wanted_names: set[str],
) -> dict[str, Any]:
    """SolidWorks' own interference detection: ``InterferenceDetectionManager``.

    ``GetInterferenceCount`` is an ordinary return value, so ``0`` is a real
    measurement rather than a swallowed failure, and each ``IInterference``
    carries the overlap ``Volume``. The manager puts the assembly into
    SolidWorks' interference display until ``Done()``, so it may show on
    screen; ``check_interference`` runs it only when the kernel can't answer.

    Args:
        adapter: A connected ``PyWin32Adapter``, on the COM thread.
        assembly: The assembly, flagged for ``IAssemblyDoc``.
        coincident: Treat touching faces as interference.
        include_multibody: Include interferences between a part's bodies.
        ignore_hidden: Leave hidden bodies and components out.
        wanted_names: The ``components`` list (:func:`interferences_among`).

    Returns:
        dict[str, Any]: ``check_interference``'s data, without ``method``.

    Raises:
        Exception: The manager is unavailable, or its count fails.
    """
    manager = adapter._attempt(
        lambda: assembly.InterferenceDetectionManager, default=None
    )
    if manager is None:
        raise Exception(
            "InterferenceDetectionManager is unavailable on this "
            "assembly, so no interference check was performed."
        )
    manager = _sw_type_info.flagged(manager, "IInterferenceDetectionMgr")

    for name, value in (
        ("TreatCoincidenceAsInterference", coincident),
        ("IncludeMultibodyPartInterferences", include_multibody),
        ("IgnoreHiddenBodies", ignore_hidden),
        ("MakeInterferingPartsTransparent", False),
    ):
        adapter._attempt(lambda n=name, v=value: setattr(manager, n, v), default=None)

    try:
        # A real return value: 0 means SolidWorks found nothing, and a COM
        # failure raises instead of flattening into a false clean result.
        count = int(manager.GetInterferenceCount() or 0)
        interferences = (
            adapter._attempt(lambda: manager.GetInterferences(), default=None)
            if count
            else None
        )
        details = _interference_details(adapter, interferences)
    finally:
        # Leaves the assembly out of interference-display mode even when the
        # read above fails.
        adapter._attempt(lambda: manager.Done(), default=None)

    if wanted_names:
        details = interferences_among(details, wanted_names)

    return {
        "interference_found": bool(details) if wanted_names else count > 0,
        "interference_count": len(details) if wanted_names else count,
        "interferences": details,
        "coincident_treated_as_interference": coincident,
        "scope": sorted(wanted_names) if wanted_names else "whole assembly",
        # Said plainly rather than silently dropped: a caller passing a
        # tolerance would otherwise assume it was applied.
        "tolerance_applied": None,
    }


def _component_pairs(adapter: Any, assembly: Any) -> list[tuple[str, Any]]:
    """Return an assembly's top-level components as ``(name, dispatch)``.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The assembly document, flagged for ``IAssemblyDoc``.

    Returns:
        list[tuple[str, Any]]: Component name and its ``IComponent2``
        dispatch. A component whose dispatch cannot be wrapped is reported
        as ``("<unnamed>", None)`` so callers still see the correct count.
    """
    components = adapter._attempt(lambda: assembly.GetComponents(True), default=None)
    if not isinstance(components, (list, tuple)):
        return []

    pairs: list[tuple[str, Any]] = []
    for component in components:
        wrapped = _as_com(adapter, component, "IComponent2")
        if wrapped is None:
            pairs.append(("<unnamed>", None))
            continue
        name = adapter._attempt(lambda c=wrapped: c.Name2, default=None)
        if not name:
            name = adapter._attempt(lambda c=wrapped: c.GetPathName(), default=None)
        pairs.append((str(name) if name else "<unnamed>", wrapped))
    return pairs


def _component_names(adapter: Any, assembly: Any) -> list[str]:
    """Return the names of an assembly's top-level components.

    ``AddComponent*`` can return an object having added nothing, so the
    component list is the ground truth for whether an insert worked.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The assembly document, flagged for ``IAssemblyDoc``.

    Returns:
        list[str]: Component names, empty when the assembly holds none.
    """
    return [name for name, _ in _component_pairs(adapter, assembly)]


def _as_com(adapter: Any, obj: Any, interface: str) -> Any:
    """Wrap a raw dispatch and flag its methods for an interface.

    Objects handed back inside arrays (``GetViews`` and friends) arrive as raw
    ``PyIDispatch``.  Method flagging is a no-op on those, so every call
    against them raises until they are wrapped through ``dynamic.Dispatch``.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        obj: The raw dispatch.
        interface: Interface name, e.g. ``"IView"``.

    Returns:
        Any: The wrapped, flagged object, or ``None``.
    """
    wrapped = adapter._attempt(lambda: _dynamic.Dispatch(obj), default=None)
    if wrapped is None:
        return None
    adapter._attempt(
        lambda: _sw_type_info.flag_methods(wrapped, interface), default=None
    )
    return wrapped


# --- Document unit system -------------------------------------------------
# swUserPreferenceIntegerValue_e - values transcribed from swconst.tlb on a
# live SW 2026 (3DEXPERIENCE R2026x) install; the published API help does not
# print the integers and they are NOT the "obvious" small numbers.
#: swUserPreferenceStringValue_e: the default template for each new document.
_SW_DEFAULT_TEMPLATES = {"part": 8, "assembly": 9, "drawing": 10}

_SW_PREF_UNIT_SYSTEM = 263
_SW_PREF_UNITS_LINEAR = 47
_SW_PREF_UNITS_LINEAR_DECIMALS = 49
# swUserPreferenceOption_e.swDetailingNoOptionSpecified
_SW_PREF_OPTION_NONE = 0
# swUnitSystem_e.swUnitSystem_Custom
_SW_UNIT_SYSTEM_CUSTOM = 4

# unit-system token -> (swUnitSystem_e, swLengthUnit_e)
#   swUnitSystem_e: CGS=1 MKS=2 IPS=3 Custom=4 MMGS=5
#   swLengthUnit_e: swMM=0 swCM=1 swMETER=2 swINCHES=3 swFEET=4
_SW_UNIT_SYSTEMS: dict[str, tuple[int, int]] = {
    "mm": (5, 0),
    "cm": (1, 1),
    "m": (2, 2),
    "in": (3, 3),
    "ft": (4, 4),
}
# Accepted aliases normalised to the canonical token above.
_SW_UNIT_ALIASES: dict[str, str] = {
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "millimetre": "mm",
    "millimetres": "mm",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "in": "in",
    "inch": "in",
    "inches": "in",
    '"': "in",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "'": "ft",
}


def _normalise_unit_system(unit_system: str) -> str | None:
    """Map a user-supplied unit token onto a canonical key of ``_SW_UNIT_SYSTEMS``.

    Args:
        unit_system: e.g. ``"mm"``, ``"inch"``, ``"Millimeters"``.

    Returns:
        str | None: ``"mm" | "cm" | "m" | "in" | "ft"``, or ``None`` when
        the token is not recognised.
    """
    return _SW_UNIT_ALIASES.get((unit_system or "").strip().lower())


def _pref_int(adapter: Any, ext: Any, pref: int) -> int | None:
    """Read one ``IModelDocExtension`` integer user preference.

    Args:
        adapter: A connected adapter (for ``_attempt``).
        ext: The document's ``IModelDocExtension`` dispatch.
        pref: A ``swUserPreferenceIntegerValue_e`` value.

    Returns:
        int | None: The preference value, or ``None`` when the COM call
        fails or returns a non-numeric result.
    """
    value = adapter._attempt(
        lambda: ext.GetUserPreferenceInteger(pref, _SW_PREF_OPTION_NONE),
        default=None,
    )
    return int(value) if isinstance(value, (int, float)) else None


def _apply_unit_system(adapter: Any, model: Any, unit_system: str) -> dict[str, Any]:
    """Set a document's linear unit system and confirm it actually took.

    ``IModelDocExtension::SetUserPreferenceInteger`` accepts the
    ``swUnitSystem`` write and returns quietly even on builds where the
    document's unit system does not move (observed on SW 2026 / 3DEXPERIENCE
    against an assembly). The change is therefore verified by reading the
    *unit-system preference itself* (``swUnitSystem`` = slot 263) back after
    a rebuild - not the ``swUnitsLinear`` slot, which echoes whatever was
    written regardless of whether the document honoured it.

    For the ``mm`` / ``cm`` / ``m`` / ``in`` presets only ``swUnitSystem`` is
    set and the preset drives the linear unit. ``ft`` has no preset, so it is
    applied as ``swUnitSystem_Custom`` plus an explicit ``swUnitsLinear``.

    Args:
        adapter: A connected adapter.
        model: The ``IModelDoc2`` to modify.
        unit_system: Already-normalised token (key of ``_SW_UNIT_SYSTEMS``).

    Returns:
        dict[str, Any]: ``unit_system``; ``applied_unit_system`` /
        ``applied_length_unit`` (the swUnitSystem_e / swLengthUnit_e targets);
        ``observed_unit_system`` / ``observed_length_unit`` (what the document
        reports afterwards); ``set_call_ok`` (bool the COM call returned);
        and ``verified`` (``True`` only when the document's own unit-system
        preference now equals the target; ``None`` when it could not be read).

    Raises:
        Exception: When the extension is unavailable, or the readback shows
            the document did not adopt the requested unit system.
    """
    system_value, length_value = _SW_UNIT_SYSTEMS[unit_system]
    is_custom = system_value == _SW_UNIT_SYSTEM_CUSTOM
    ext = adapter._attempt(lambda: model.Extension, default=None)
    if ext is None:
        raise Exception("Document has no Extension; cannot set units")

    before_system = _pref_int(adapter, ext, _SW_PREF_UNIT_SYSTEM)
    before_linear = _pref_int(adapter, ext, _SW_PREF_UNITS_LINEAR)

    set_system_ok = adapter._attempt(
        lambda: ext.SetUserPreferenceInteger(
            _SW_PREF_UNIT_SYSTEM, _SW_PREF_OPTION_NONE, system_value
        ),
        default=None,
    )
    set_linear_ok: Any = None
    if is_custom:
        set_linear_ok = adapter._attempt(
            lambda: ext.SetUserPreferenceInteger(
                _SW_PREF_UNITS_LINEAR, _SW_PREF_OPTION_NONE, length_value
            ),
            default=None,
        )

    # Nudge SolidWorks to apply and to flag the document dirty.
    adapter._attempt(lambda: model.EditRebuild3(), default=None)
    adapter._attempt(lambda: model.GraphicsRedraw2(), default=None)
    adapter._attempt(lambda: model.SetSaveFlag(), default=None)

    after_system = _pref_int(adapter, ext, _SW_PREF_UNIT_SYSTEM)
    after_linear = _pref_int(adapter, ext, _SW_PREF_UNITS_LINEAR)

    if after_system is None:
        verified: bool | None = None
    else:
        verified = after_system == system_value
        if is_custom and verified:
            verified = after_linear == length_value

    result = {
        "unit_system": unit_system,
        "applied_unit_system": system_value,
        "applied_length_unit": length_value,
        "observed_unit_system": after_system,
        "observed_length_unit": after_linear,
        "unit_system_before": before_system,
        "length_unit_before": before_linear,
        "set_call_ok": bool(set_system_ok) if set_system_ok is not None else None,
        "set_linear_call_ok": (
            bool(set_linear_ok) if set_linear_ok is not None else None
        ),
        "verified": verified,
    }

    if verified is False:
        raise Exception(
            f"Unit system '{unit_system}' (swUnitSystem={system_value}) was not "
            f"adopted: SetUserPreferenceInteger returned {result['set_call_ok']!r}, "
            f"and the document still reports swUnitSystem={after_system}, "
            f"swUnitsLinear={after_linear} (was {before_system}/{before_linear})."
        )

    return result


# --- Open-document enumeration ------------------------------------------
_DOC_TYPE_NAMES: dict[int, str] = {1: "Part", 2: "Assembly", 3: "Drawing"}

# --- Multibody / drawing detailing -------------------------------------
# swBodyType_e.swSolidBody
_SW_SOLID_BODY = 0
# swAutoInsertCenterMarkTypes_e - bitmask for IView::AutoInsertCenterMarks2
_SW_CM_TYPE_HOLE = 1
_SW_CM_TYPE_FILLET = 2
_SW_CM_TYPE_SLOT = 4
# swCenterMarkStyle_e.swCenterMark_Single
_SW_CM_STYLE_SINGLE = 2

# swAnnotationType_e.swCenterMarkSym — annotation type value for centre-mark
# annotations auto-inserted by IView::AutoInsertCenterMarks2. There is no
# member literally named "swAnnotationCenterMark" in swAnnotationType_e; that
# name was a guess and 17 is actually swWeldBeadSymbol, which would have
# reproduced the 0/0/0 bug on drawings with no weld beads (and silently
# miscounted weld bead symbols as centre marks on drawings that have any).
# Value confirmed against the published swconst enum (swAnnotationType_e):
# https://help.solidworks.com/2026/english/api/swconst/SolidWorks.Interop.swconst~SolidWorks.Interop.swconst.swAnnotationType_e.html
_SW_ANNOTATION_CENTER_MARK = 13


def _variant_array(element_vt: int, values: Any) -> Any:
    """Wrap a Python sequence as a SAFEARRAY VARIANT for a SolidWorks call.

    pywin32 late binding otherwise unpacks a bare list into positional
    arguments, so SolidWorks array parameters (``CreateSaveBodyFeature``'s
    bodies/paths, sketch entity lists, ...) need a single ``VT_ARRAY``
    VARIANT.

    Args:
        element_vt: The element type flag, e.g. ``pythoncom.VT_DISPATCH`` or
            ``pythoncom.VT_BSTR``.
        values: The sequence of elements.

    Returns:
        Any: ``VARIANT(VT_ARRAY | element_vt, list(values))``, or the plain
        list when pywin32 is unavailable (test/mock environments).
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    array_flag = getattr(pythoncom, "VT_ARRAY", 0)
    if not callable(variant_ctor) or not array_flag:
        return list(values)
    return variant_ctor(int(array_flag) | int(element_vt), list(values))


def _resolve_drawing_view(adapter: Any, drawing: Any, view_name: str) -> Any:
    """Return the ``IView`` on the active drawing whose name matches.

    Walks ``IDrawingDoc::GetViews`` (a list of sheets, each shaped
    ``(sheet, view, view, ...)``) the same way :func:`_view_names` does. The
    match is case-insensitive.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        drawing: The drawing document, flagged for ``IDrawingDoc``.
        view_name: The drawing-view name to look for.

    Returns:
        Any: The flagged ``IView`` dispatch, or ``None`` when nothing matches.
    """
    target = str(view_name or "").strip().lower()
    if not target:
        return None
    sheets = adapter._attempt(lambda: drawing.GetViews(), default=None)
    if not isinstance(sheets, (list, tuple)):
        return None
    for sheet in sheets:
        views = sheet if isinstance(sheet, (list, tuple)) else [sheet]
        for index, view in enumerate(views):
            if index == 0 and isinstance(sheet, (list, tuple)):
                continue
            wrapped = _as_com(adapter, view, "IView")
            if wrapped is None:
                continue
            name = adapter._attempt(lambda w=wrapped: w.GetName2(), default=None)
            if name and str(name).lower() == target:
                return wrapped
    return None


def _coerce_dispatch_sequence(raw: Any) -> list[Any]:
    """Normalise ``ISldWorks::GetDocuments`` output into a list of dispatches.

    Depending on the SolidWorks build and how many documents are open,
    ``GetDocuments`` returns ``None``, a single ``IModelDoc2``, or a
    tuple/list of them.

    Args:
        raw: Whatever ``GetDocuments()`` returned.

    Returns:
        list[Any]: Zero or more non-``None`` dispatches.
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [d for d in raw if d is not None]
    return [raw]


def _describe_open_document(
    adapter: Any,
    doc: Any,
    active_title: str | None,
    active_path: str | None,
) -> dict[str, Any]:
    """Summarise one open document: title, path, type and whether it is active.

    Args:
        adapter: A connected adapter (for ``_get_attr_or_call``).
        doc: An ``IModelDoc2`` dispatch.
        active_title: Title of ``ISldWorks::ActiveDoc``, if known.
        active_path: Path of ``ISldWorks::ActiveDoc``, if known.

    Returns:
        dict[str, Any]: ``title``, ``path``, ``type`` and ``is_active``.
    """
    title = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetTitle"), default=None
    )
    path = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetPathName"), default=None
    )
    type_raw = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetType"), default=None
    )
    type_name = _DOC_TYPE_NAMES.get(
        int(type_raw) if isinstance(type_raw, (int, float)) else -1, "Unknown"
    )
    # By path when both are known: a part and an assembly of one name are both
    # titled ``Tray`` when Windows hides extensions, and both read active.
    is_active = False
    if path and active_path:
        is_active = str(path).lower() == str(active_path).lower()
    elif title and active_title:
        is_active = str(title) == str(active_title)
    return {
        "title": str(title) if title else None,
        "path": str(path) if path else "",
        "type": type_name,
        "is_active": is_active,
    }


def open_documents(adapter: Any) -> list[dict[str, Any]]:
    """The documents open in SolidWorks, for a document operation's reply.

    Read inside the operation that opened, made, activated, saved or closed a
    document, so the list costs no second operation and no second settle
    gap. ``GetDocuments`` also lists the parts an open assembly loaded with
    no window of their own (``Visible`` False, pitfall #44); they are left
    out, except the active document. COM calls: ``GetDocuments`` and
    ``ActiveDoc``, ``Visible`` of each loaded document but the active one,
    and ``GetTitle``, ``GetType`` and ``GetSaveFlag`` of each document
    listed; the active one is found by COM identity, with no call.

    Args:
        adapter: The connected adapter, on the COM thread.

    Returns:
        list[dict[str, Any]]: ``title``, ``type`` (Part, Assembly, Drawing or
        Unknown), ``active`` and ``modified`` (None when it can't be read),
        in SolidWorks' order.
    """
    app = adapter.swApp
    docs = _coerce_dispatch_sequence(
        adapter._attempt(lambda: app.GetDocuments(), default=None)
    )
    active = adapter._attempt(lambda: getattr(app, "ActiveDoc", None), default=None)
    listed: list[dict[str, Any]] = []
    for doc in docs:
        is_active = _sw_type_info.same_com_object(doc, active)
        if not is_active and adapter._attempt(lambda d=doc: d.Visible) is False:
            continue
        title = adapter._attempt(lambda d=doc: adapter._get_attr_or_call(d, "GetTitle"))
        kind = adapter._attempt(lambda d=doc: adapter._get_attr_or_call(d, "GetType"))
        modified = adapter._attempt(
            lambda d=doc: adapter._get_attr_or_call(d, "GetSaveFlag")
        )
        listed.append(
            {
                "title": str(title) if title else None,
                "type": _DOC_TYPE_NAMES.get(
                    int(kind) if isinstance(kind, (int, float)) else -1, "Unknown"
                ),
                "active": is_active,
                "modified": modified if isinstance(modified, bool) else None,
            }
        )
    return listed


def window_documents(adapter: Any) -> dict[str, str] | None:
    """The documents open in a window of their own, each by key, with its label.

    Keys are as ``loaded_documents`` makes them (the path, or ``<title>`` for
    a document never saved); labels name the document (:func:`document_label`).
    The active document counts even without a window, as in
    :func:`open_documents`.

    Returns:
        dict[str, str] | None: None when ``GetDocuments`` gives nothing:
        before a close, the documents can't be read; after one, none is open.
    """
    app = adapter.swApp
    raw = adapter._attempt(lambda: app.GetDocuments(), default=None)
    if raw is None:
        return None
    active = adapter._attempt(lambda: getattr(app, "ActiveDoc", None), default=None)
    found: dict[str, str] = {}
    for doc in _coerce_dispatch_sequence(raw):
        is_active = _sw_type_info.same_com_object(doc, active)
        if not is_active and adapter._attempt(lambda d=doc: d.Visible) is False:
            continue
        title = _loaded._text(adapter, doc, "GetTitle")
        path = _loaded._text(adapter, doc, "GetPathName")
        found[_loaded.normalize(path) if path else f"<{title}>"] = document_label(
            title, path
        )
    return found


def _close_alone(adapter: Any, app: Any, path: str) -> bool:
    """Close the document at ``path`` and no other of its title; whether it went.

    ``CloseDoc`` closes every document of the name it is given, so it gets
    the full path (whether SolidWorks takes one there is to be checked live).
    If the document still has a window and is the active one,
    ``CloseDoc("")``, which the API help says closes the active document.
    """
    adapter._attempt(lambda: app.CloseDoc(path))
    key = _loaded.normalize(path)
    if key not in (window_documents(adapter) or {}):
        return True
    active = adapter._attempt(lambda: getattr(app, "ActiveDoc", None), default=None)
    if active is not None and _loaded.same_path(adapter, active, path):
        adapter._attempt(lambda: app.CloseDoc(""))
    return key not in (window_documents(adapter) or {})


def model_contents(adapter: Any, model: Any) -> dict[str, Any] | None:
    """A document's own feature tree and its solid bodies, for ``open_model``.

    The rows are ``list_features``' for the document itself (no component's
    features), suppressed ones included; ``bodies`` is the part's solid
    bodies by name (None for an assembly or drawing). About four COM calls a
    feature (name, type, suppression, next), and one a body.

    Args:
        adapter: The connected adapter, on the COM thread.
        model: The document.

    Returns:
        dict[str, Any] | None: ``features`` and ``bodies``, or None when the
        adapter has no feature walk.
    """
    from .bodies import solid_body_names

    selector = getattr(adapter, "_feature_selector", None)
    walk = getattr(selector, "_list_document_features", None)
    if model is None or not callable(walk):
        return None
    rows = adapter._attempt(lambda: walk(model, True), default=None)
    kind = adapter._attempt(lambda: adapter._get_attr_or_call(model, "GetType"))
    bodies = (
        solid_body_names(adapter, _sw_type_info.flagged(model, "IPartDoc"))
        if kind == 1
        else None
    )
    return {
        "features": list(rows) if isinstance(rows, list) else [],
        "bodies": bodies,
    }


def with_metadata(
    result: AdapterResult[Any], extra: dict[str, Any]
) -> AdapterResult[Any]:
    """``result`` with ``extra`` in its metadata, when it succeeded."""
    if result.is_success and extra:
        result.metadata = {**(result.metadata or {}), **extra}
    return result


# --- Geometry summary ------------------------------------------------------
# Read-only helpers for ``get_model_geometry_summary``. None of them rebuilds
# the model or touches the selection (COM pitfall #23), so the summary can be
# read immediately before a feature call.

_FEATURE_WALK_MEMBERS = (
    "GetTypeName2",
    "GetNextFeature",
    "GetFirstSubFeature",
    "GetNextSubFeature",
    "IsSuppressed",
)

#: The six ``GetExtremePoint`` directions, as (axis, is_max, direction).
_EXTREME_DIRECTIONS = (
    (0, False, (-1.0, 0.0, 0.0)),
    (0, True, (1.0, 0.0, 0.0)),
    (1, False, (0.0, -1.0, 0.0)),
    (1, True, (0.0, 1.0, 0.0)),
    (2, False, (0.0, 0.0, -1.0)),
    (2, True, (0.0, 0.0, 1.0)),
)


def _box_from_metres(raw: Any, method: str) -> dict[str, Any] | None:
    """Turn a SolidWorks ``[x1, y1, z1, x2, y2, z2]`` box in metres into mm.

    Args:
        raw: The six-value box, or anything else.
        method: How the box was measured, reported back to the caller.

    Returns:
        dict[str, Any] | None: ``min``, ``max``, ``size`` (mm) and ``method``,
        or ``None`` when ``raw`` is not a six-number box.
    """
    if not isinstance(raw, (list, tuple)) or len(raw) < 6:
        return None
    if not all(isinstance(v, (int, float)) for v in raw[:6]):
        return None
    values = [float(v) * 1000.0 for v in raw[:6]]
    low = [min(values[i], values[i + 3]) for i in range(3)]
    high = [max(values[i], values[i + 3]) for i in range(3)]
    return {
        "min": [round(v, 4) for v in low],
        "max": [round(v, 4) for v in high],
        "size": [round(high[i] - low[i], 4) for i in range(3)],
        "method": method,
    }


def model_size_mm(adapter: Any, doc: Any) -> list[float] | None:
    """A part's or assembly's box size in mm, ``[x, y, z]``, from one call.

    ``IPartDoc.GetPartBox(True)`` or ``IAssemblyDoc.GetBox(0)``: both can be
    loose on curved faces, which is close enough to tell a part that lies
    flat. None for another document or a box that doesn't read.
    """
    kind = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetType"))
    if kind == 1:
        part = _sw_type_info.flagged(doc, "IPartDoc")
        raw = adapter._attempt(lambda: part.GetPartBox(True), default=None)
    elif kind == 2:
        assembly = _sw_type_info.flagged(doc, "IAssemblyDoc")
        raw = adapter._attempt(lambda: assembly.GetBox(0), default=None)
    else:
        return None
    box = _box_from_metres(raw, "box")
    return box["size"] if box else None


def _solid_bodies(adapter: Any, part: Any) -> list[Any] | None:
    """Return the part's solid bodies as wrapped ``IBody2`` dispatches.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        part: The part document, flagged for ``IPartDoc``.

    Returns:
        list[Any] | None: The bodies (possibly empty), or ``None`` when
        ``GetBodies2`` could not be read at all. A part with no bodies yet
        answers null rather than an empty array, so null without an error
        is an empty list.
    """
    raw, error = adapter._attempt_with_error(
        lambda: part.GetBodies2(_SW_SOLID_BODY, False)
    )
    if error is not None:
        return None
    if raw is None:
        return []
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    return [_as_com(adapter, body, "IBody2") or body for body in items if body]


def _extreme_point_box(adapter: Any, bodies: list[Any]) -> dict[str, Any] | None:
    """Tight bounding box from each body's six extreme points.

    ``GetPartBox`` can be loose on curved faces; ``GetExtremePoint`` returns
    the actual farthest point of the body in a direction.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        bodies: Wrapped ``IBody2`` dispatches.

    Returns:
        dict[str, Any] | None: The box, or ``None`` when there are no bodies
        or any extreme point could not be read.
    """
    if not bodies:
        return None
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    for body in bodies:
        for axis, is_max, direction in _EXTREME_DIRECTIONS:
            out = (_byref_double(), _byref_double(), _byref_double())
            found = adapter._attempt(
                lambda b=body, d=direction, o=out: b.GetExtremePoint(*d, *o),
                default=None,
            )
            value = out[axis].value
            if not found or not isinstance(value, (int, float)):
                return None
            if is_max:
                high[axis] = max(high[axis], float(value))
            else:
                low[axis] = min(low[axis], float(value))
    return _box_from_metres([*low, *high], "extreme_points")


def _bodies_volume_mm3(adapter: Any, bodies: list[Any] | None) -> float | None:
    """Sum the solid bodies' volumes, independent of the selection.

    ``IModelDocExtension.CreateMassProperty`` computes for the current
    selection and returns no volume while a sketch or plane is selected,
    which is the state a feature call runs in. ``IBody2.GetMassProperties``
    reads each body directly; element 3 of its array is the volume in m³.
    The density argument only affects mass, which is not used here.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        bodies: Wrapped ``IBody2`` dispatches, ``[]`` for an empty part.

    Returns:
        float | None: Volume in mm³ (``0.0`` for no bodies), or ``None`` when
        the bodies or any body's volume could not be read.
    """
    if bodies is None:
        return None
    total = 0.0
    for body in bodies:
        props = adapter._attempt(lambda b=body: b.GetMassProperties(1.0), default=None)
        if not isinstance(props, (list, tuple)) or len(props) < 4:
            return None
        volume = props[3]
        if not isinstance(volume, (int, float)):
            return None
        total += float(volume)
    return round(total * 1e9, 4)


def _model_volume_mm3(adapter: Any, model: Any) -> float | None:
    """Read the model's volume without forcing a rebuild.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        model: The active ``IModelDoc2``.

    Returns:
        float | None: Volume in mm³, or ``None`` when it cannot be read.
    """
    mass_props = adapter._attempt(
        lambda: model.Extension.CreateMassProperty(), default=None
    )
    if mass_props is None:
        return None
    volume = adapter._attempt(lambda: mass_props.Volume, default=None)
    if not isinstance(volume, (int, float)):
        return None
    return round(float(volume) * 1e9, 4)


def _sub_features(adapter: Any, parent: Any) -> list[Any]:
    """Return a feature's sub-features, each flagged for the tree walk.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        parent: The parent ``IFeature``.

    Returns:
        list[Any]: The sub-features in tree order.
    """
    children: list[Any] = []
    child = adapter._attempt(lambda: parent.GetFirstSubFeature(), default=None)
    while child is not None and len(children) < 10000:
        adapter._attempt(
            lambda c=child: _sw_type_info.flag_members(c, *_FEATURE_WALK_MEMBERS),
            default=0,
        )
        children.append(child)
        child = adapter._attempt(lambda c=child: c.GetNextSubFeature(), default=None)
    return children


def _count_mates(adapter: Any, mate_group: Any) -> int:
    """Count the unsuppressed mates under the assembly's mate group.

    Mates are sub-features whose type name starts with ``Mate``; a mate
    folder (any ``...Folder`` type) is entered one level deep.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        mate_group: The ``MateGroup`` feature.

    Returns:
        int: The number of unsuppressed mates.
    """
    count = 0
    for child in _sub_features(adapter, mate_group):
        kind = str(adapter._attempt(lambda c=child: c.GetTypeName2(), default="") or "")
        members = _sub_features(adapter, child) if kind.endswith("Folder") else [child]
        for mate in members:
            mate_kind = str(
                adapter._attempt(lambda m=mate: m.GetTypeName2(), default="") or ""
            )
            suppressed = adapter._attempt(
                lambda m=mate: m.IsSuppressed(), default=False
            )
            if mate_kind.startswith("Mate") and not suppressed:
                count += 1
    return count


def _assembly_mate_count(adapter: Any, model: Any) -> int | None:
    """Find the ``MateGroup`` feature and count its mates.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        model: The active assembly ``IModelDoc2``.

    Returns:
        int | None: The mate count (``0`` when there is no mate group), or
        ``None`` when the feature tree could not be read.
    """
    feature = adapter._attempt(lambda: model.FirstFeature(), default=None)
    if feature is None:
        return None
    guard = 0
    while feature is not None and guard < 10000:
        guard += 1
        adapter._attempt(
            lambda f=feature: _sw_type_info.flag_members(f, *_FEATURE_WALK_MEMBERS),
            default=0,
        )
        if adapter._attempt(lambda f=feature: f.GetTypeName2(), default="") == (
            "MateGroup"
        ):
            return _count_mates(adapter, feature)
        feature = adapter._attempt(lambda f=feature: f.GetNextFeature(), default=None)
    return 0


def _newest_mate(adapter: Any, model: Any) -> Any:
    """The last mate under the assembly's ``MateGroup`` (the one just added).

    Mates are appended in tree order; a mate folder is entered one level
    deep, as in :func:`_count_mates`. ``add_mate`` calls this for every
    mate, so the walk stops at the first entry whose type doesn't read as
    text: that is no feature tree, and an object that answers every call
    (a ``MagicMock`` model) would otherwise be walked 10,000 levels deep.

    Returns:
        Any: The mate's ``IFeature``, or None when there is none.
    """
    feature = adapter._attempt(lambda: model.FirstFeature(), default=None)
    guard = 0
    while feature is not None and guard < 10000:
        guard += 1
        adapter._attempt(
            lambda f=feature: _sw_type_info.flag_members(f, *_FEATURE_WALK_MEMBERS),
            default=0,
        )
        kind = adapter._attempt(lambda f=feature: f.GetTypeName2(), default="")
        if not isinstance(kind, str):
            return None
        if kind == "MateGroup":
            newest = None
            for child in _sub_features(adapter, feature):
                kind = str(
                    adapter._attempt(lambda c=child: c.GetTypeName2(), default="") or ""
                )
                members = (
                    _sub_features(adapter, child)
                    if kind.endswith("Folder")
                    else [child]
                )
                for mate in members:
                    mate_kind = str(
                        adapter._attempt(lambda m=mate: m.GetTypeName2(), default="")
                        or ""
                    )
                    if mate_kind.startswith("Mate"):
                        newest = mate
            return newest
        feature = adapter._attempt(lambda f=feature: f.GetNextFeature(), default=None)
    return None


def _flip_mate(adapter: Any, model: Any, mate: Any) -> bool:
    """Flip a distance or angle mate to the other side (``FlipDimension``).

    ``IDistanceMateFeatureData`` and ``IAngleMateFeatureData`` both have
    ``FlipDimension``; the definition is put back with ``ModifyDefinition``
    (a Cellvis script flipped a distance mate this way on SolidWorks 2026).

    Returns:
        bool: Whether SolidWorks took the flip.
    """
    from .features import _null_callout

    adapter._attempt(
        lambda: _sw_type_info.flag_members(mate, "GetDefinition", "ModifyDefinition"),
        default=0,
    )
    data = adapter._attempt(lambda: mate.GetDefinition(), default=None)
    current = adapter._attempt(lambda: bool(data.FlipDimension), default=None)
    if data is None or current is None:
        return False
    data.FlipDimension = not current
    return bool(
        adapter._attempt(
            lambda: mate.ModifyDefinition(data, model, _null_callout()), default=False
        )
    )


def _mate_names(adapter: Any, mate: Any, mate_key: str) -> dict[str, Any]:
    """The mate's tree ``name``, and a distance or angle mate's ``dimension``.

    The dimension's name is the one ``set_dimension`` takes
    (``inspection.feature_dimensions``: ``"D1@Distance1"``), so a mate's value
    can be set per configuration. None for what can't be read.
    """
    from .inspection import feature_dimensions

    name = (
        adapter._attempt(lambda: mate.Name, default=None) if mate is not None else None
    )
    named: dict[str, Any] = {"name": name if isinstance(name, str) else None}
    if mate_key in ("distance", "angle"):
        found = feature_dimensions(adapter, mate) if mate is not None else []
        named["dimension"] = found[0]["name"] if found else None
    return named


def _confirmation_or(result: AdapterResult[Any]) -> AdapterResult[Any]:
    """Turn a save that needs the user's confirmation into its error result."""
    if result.is_success and isinstance(result.data, saving.NeedsConfirmation):
        return saving.confirmation_result(result.data.files, result.execution_time)
    return result


def _dialog_of(result: AdapterResult[Any]) -> dict[str, Any] | None:
    """The dialog an operation's ``solidworks_dialog`` error carries, if any.

    ``PyWin32Adapter._dialog_result`` puts what the watchdog saw under
    ``data["dialog"]`` (``DialogInfo.to_dict``).
    """
    data = result.data if result.is_error else None
    dialog = data.get("dialog") if isinstance(data, dict) else None
    return dialog if isinstance(dialog, dict) else None


def _opened_after(dialog: dict[str, Any]) -> dict[str, Any]:
    """The ``warning`` and ``dialog`` of a document that opened despite a dialog."""
    title = str(dialog.get("title") or "").strip()
    text = " ".join(str(t) for t in dialog.get("texts") or [] if t).strip()
    quoted = ": ".join(part for part in (f"'{title}'" if title else "", text) if part)
    if dialog.get("handed_to_user"):
        outcome = "could not cancel it and brought SolidWorks up to answer it"
    else:
        outcome = "cancelled it"
    return {
        "warning": (
            f"SolidWorks showed a dialog while opening the file "
            f"({quoted or 'no text'}); the server {outcome}, and the document "
            "is open. Check that it opened as expected (an assembly's "
            "lightweight parts, for one)."
        ),
        "dialog": dialog,
    }


#: ``swOpenDocOptions_e`` (SW 2026 swconst): open without dialogs, and open so
#: that nothing can be saved over the file.
OPEN_SILENT = 1
OPEN_READ_ONLY = 2


def _opened_read_only(adapter: Any, model: Any) -> bool | None:
    """``IModelDoc2.IsOpenedReadOnly`` of ``model``; None when it can't be read."""
    value = adapter._attempt(
        lambda: adapter._get_attr_or_call(model, "IsOpenedReadOnly"), default=None
    )
    return value if isinstance(value, bool) else None


class SolidWorksIOMixin:
    """Expose model open/save/create/configuration methods through a mixin."""

    @staticmethod
    def _adapter(obj: Any) -> Any:
        """Return the runtime adapter object for dynamic attribute access."""
        return cast(Any, obj)

    def _resolve_template_path(
        self, preferred_indices: list[int], extension: str
    ) -> str | None:
        """Resolve a template path from SolidWorks user preference slots.

        Args:
            preferred_indices: Preference indices to probe in order.
            extension: Expected template extension such as ``.prtdot``.

        Returns:
            str | None: First existing template match, otherwise first non-empty
            path candidate, or ``None`` if nothing is configured.
        """
        adapter = self._adapter(self)
        existing_match: str | None = None
        first_non_empty: str | None = None
        app = adapter.swApp
        if app is None:
            return None

        for index in preferred_indices:
            template = adapter._attempt(
                lambda idx=index: app.GetUserPreferenceStringValue(idx)
            )
            if not template or not isinstance(template, str):
                continue
            if first_non_empty is None:
                first_non_empty = template
            if template.lower().endswith(extension.lower()) and os.path.exists(
                template
            ):
                existing_match = template
                break

        return existing_match or first_non_empty

    def _explicit_template_path(
        self, template: str | None, extension: str
    ) -> str | None:
        """Validate a template path the caller passed explicitly.

        A bad explicit template is an error rather than a silent fall back to
        the configured default, so the caller learns their template was not
        used.

        Args:
            template: Caller-supplied template path, or ``None``/blank.
            extension: Required template extension such as ``.prtdot``.

        Returns:
            str | None: The stripped path, or ``None`` when no template was
            given.

        Raises:
            Exception: When the path has the wrong extension or is not an
                existing file.
        """
        if template is None or not str(template).strip():
            return None
        path = str(template).strip()
        if not path.lower().endswith(extension):
            raise Exception(f"Template {path!r} is not a {extension} file")
        if not os.path.isfile(path):
            raise Exception(f"Template not found: {path}")
        return path

    def _read_model_title(self, model: Any) -> str:
        """Read a model title regardless of COM exposing method or property.

        Args:
            model: SolidWorks model COM object.

        Returns:
            str: Best-effort model title, defaulting to ``"Untitled"``.
        """
        adapter = self._adapter(self)
        title = adapter._attempt(lambda: adapter._get_attr_or_call(model, "GetTitle"))
        if isinstance(title, str) and title:
            return title

        title_value = getattr(model, "Title", None)
        if isinstance(title_value, str) and title_value:
            return title_value

        return "Untitled"

    def _sync_current_model_from_active(self) -> Any:
        """Point ``adapter.currentModel`` at ``ISldWorks::ActiveDoc``.

        The adapter only tracks ``currentModel`` for documents opened or
        activated *through* a tool this session. When the user opens or
        switches documents in the SolidWorks UI, ``currentModel`` goes stale
        (or stays ``None``), so any tool that reads it first must resync -
        exactly what ``get_model_info`` already does after issue #91.

        ``ActiveDoc`` is a fresh, unflagged dispatch; it is flagged for its
        document type here so downstream zero-arg accessors (``GetTitle`` and
        friends) resolve as methods rather than property values that then
        raise when called (COM pitfall #5). When it is the document
        ``currentModel`` already wraps, the flagged ``currentModel`` is kept:
        flagging a part again costs 906 ``GetIDsOfNames`` round trips.

        Returns:
            Any: The active document dispatch, or ``None`` when nothing is
            open.
        """
        adapter = self._adapter(self)
        active_model = (
            getattr(adapter.swApp, "ActiveDoc", None) if adapter.swApp else None
        )
        if _sw_type_info.same_com_object(active_model, adapter.currentModel):
            return adapter.currentModel
        if active_model is not None:
            doc_type = adapter._get_attr_or_call(active_model, "GetType")
            if isinstance(doc_type, (int, float)):
                adapter._attempt(
                    lambda: _sw_type_info.flag_doc(active_model, int(doc_type)),
                    default=0,
                )
            else:
                # Type unknown: flag as a part did before, but name by name,
                # never from the DISPID memo (it is per document type).
                adapter._attempt(
                    lambda: _sw_type_info.flag_methods(
                        active_model, *_sw_type_info.DOC_TYPE_TO_INTERFACES[1]
                    ),
                    default=0,
                )
            adapter.currentModel = active_model
        return adapter.currentModel

    async def open_model(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a SolidWorks model file and set it as active on the adapter.

        A dialog SolidWorks shows while opening is cancelled by the watchdog,
        and the call then reads as ``solidworks_dialog``. When the document
        is open all the same (an assembly whose SOLIDWORKS CAM dialog about
        lightweight parts was cancelled had opened with its four parts), it
        is described as usual and the reply's ``metadata`` carries a
        ``warning`` quoting the dialog, and the ``dialog``.

        Args:
            file_path: Path to a ``.sldprt``, ``.sldasm``, or ``.slddrw`` file.
            list_documents: Also put :func:`open_documents` in the metadata
                (``open_documents``), read in the same operation.
            summarize: Also put :func:`model_contents` of the opened document
                in the metadata (``contents``).
            missing_references: Check the file's references first
                (``reference_check``; ``metadata["reference_check"]``):
                ``"ask"`` refuses an open SolidWorks would wait on a host
                that doesn't answer for, ``"skip"`` opens without looking for
                what is missing, ``"search"`` opens as usual. None (internal
                callers) checks nothing.

        Returns:
            AdapterResult[SolidWorksModel]: Model metadata for the opened document.
        """
        return self._open_document(
            file_path,
            OPEN_SILENT,
            list_documents=list_documents,
            summarize=summarize,
            missing_references=missing_references,
        )

    async def open_model_read_only(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a model read-only (``swOpenDocOptions_Silent | ReadOnly``).

        SolidWorks then refuses to save over the file. A document already open
        for writing is handed back as it is (``OpenDoc6`` warns it is already
        open), so ``properties["read_only"]`` is read back from the document
        (``IModelDoc2.IsOpenedReadOnly``) rather than assumed.

        Args:
            file_path: Path to a ``.sldprt``, ``.sldasm``, or ``.slddrw`` file.
            list_documents: As for :meth:`open_model`.
            summarize: As for :meth:`open_model`.
            missing_references: As for :meth:`open_model`.

        Returns:
            AdapterResult[SolidWorksModel]: As :meth:`open_model`.
        """
        return self._open_document(
            file_path,
            OPEN_SILENT | OPEN_READ_ONLY,
            list_documents=list_documents,
            summarize=summarize,
            missing_references=missing_references,
        )

    def _open_document(
        self,
        file_path: str,
        options: int,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a file with ``OpenDoc6`` ``options`` and make it the active document.

        Args:
            file_path: Path to a ``.sldprt``, ``.sldasm``, or ``.slddrw`` file.
            options: ``swOpenDocOptions_e`` flags.
            list_documents: See :meth:`open_model`.
            summarize: See :meth:`open_model`.
            missing_references: See :meth:`open_model`.

        Returns:
            AdapterResult[SolidWorksModel]: Model metadata for the opened
            document; ``properties["read_only"]`` from the document itself.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        resolved_path = os.path.abspath(file_path)
        # What the operation reads for the metadata, besides the model.
        extra: dict[str, Any] = {}

        def _kind() -> tuple[Any, str]:
            """The document's ``swDocumentTypes_e`` and type name, by extension."""
            file_path_lower = resolved_path.lower()
            if file_path_lower.endswith(".sldprt"):
                return adapter.constants["swDocPART"], "Part"
            if file_path_lower.endswith(".sldasm"):
                return adapter.constants["swDocASSEMBLY"], "Assembly"
            if file_path_lower.endswith(".slddrw"):
                return adapter.constants["swDocDRAWING"], "Drawing"
            raise ValueError(f"Unsupported file type: {resolved_path}")

        def _describe(model: Any, doc_type: Any, model_type: str) -> SolidWorksModel:
            """Make the opened document the active model and describe it."""
            app = adapter.swApp
            adapter._attempt(
                lambda: _sw_type_info.flag_doc(model, int(doc_type)), default=0
            )

            adapter.currentModel = model
            title = self._read_model_title(model)

            # OpenDoc6 with swOpenDocOptions_Silent opens the file but does not
            # make it the active document - SolidWorks keeps the previously
            # focused window active. Without this, get_model_info and every
            # later tool call (exports especially) target the wrong document
            # (issue #91). ActivateDoc3 takes the titlebar name, not the path.
            if title:
                activated = activate_doc(adapter, app, title, document=model)
                if activated is not None:
                    adapter._attempt(
                        lambda: _sw_type_info.flag_doc(activated, int(doc_type)),
                        default=0,
                    )
                    adapter.currentModel = activated
            active_config = adapter._attempt(lambda: model.GetActiveConfiguration())
            config = (
                adapter._attempt(lambda: active_config.GetName(), default="Default")
                if active_config
                else "Default"
            )
            if summarize:
                extra["contents"] = model_contents(adapter, adapter.currentModel)
            if list_documents:
                extra["open_documents"] = open_documents(adapter)

            return SolidWorksModel(
                path=resolved_path,
                name=title,
                type=model_type,
                is_active=True,
                configuration=config,
                properties={
                    "last_modified": (
                        model.GetSaveTime()
                        if callable(getattr(model, "GetSaveTime", None))
                        else None
                    ),
                    "read_only": _opened_read_only(adapter, adapter.currentModel),
                },
            )

        def _open_doc6(doc_type: Any) -> Any:
            """``OpenDoc6`` with ``options``; raise when it opens nothing."""
            app = adapter.swApp
            variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
            vt_byref = int(getattr(pythoncom, "VT_BYREF", 0))
            vt_i4 = int(getattr(pythoncom, "VT_I4", 0))
            if callable(variant_ctor):
                errors = variant_ctor(vt_byref | vt_i4, 0)
                warnings = variant_ctor(vt_byref | vt_i4, 0)
            else:
                errors = 0
                warnings = 0
            model = app.OpenDoc6(resolved_path, doc_type, options, "", errors, warnings)
            if not model:
                raise Exception(f"Failed to open model: {resolved_path}")
            return model

        def _open() -> SolidWorksModel | _reference_check.Refused:
            """Open the model document, its references checked first when asked."""
            doc_type, model_type = _kind()
            if missing_references is None:
                return _describe(_open_doc6(doc_type), doc_type, model_type)
            _references.reachable_file(resolved_path)
            found = adapter._attempt(
                lambda: _reference_check.check(adapter, resolved_path)
            )
            if found is None:
                # Unreadable (not a SolidWorks file, say): open as before.
                return _describe(_open_doc6(doc_type), doc_type, model_type)
            extra["reference_check"] = found
            refused = _reference_check.refusal(
                found, None if missing_references == "ask" else missing_references
            )
            if refused is not None:
                return _reference_check.Refused(refused, found)
            if missing_references != "skip" or not (
                _reference_check.stalls(found) or found["missing"]
            ):
                return _describe(_open_doc6(doc_type), doc_type, model_type)
            model, outcome = _reference_check.open_skipping(
                adapter,
                resolved_path,
                int(doc_type),
                bool(options & OPEN_READ_ONLY),
                found,
                lambda: _open_doc6(doc_type),
            )
            found["skipped"] = outcome
            return _describe(model, doc_type, model_type)

        def _open_anyway() -> SolidWorksModel:
            """Describe the document if it is open now, after a dialog."""
            doc_type, model_type = _kind()
            app = adapter.swApp
            model = adapter._attempt(lambda: app.GetOpenDocumentByName(resolved_path))
            open_path = adapter._attempt(
                lambda: adapter._get_attr_or_call(model, "GetPathName"), default=""
            )
            if model is None or os.path.normcase(
                os.path.abspath(str(open_path or ""))
            ) != os.path.normcase(resolved_path):
                raise LookupError(f"{resolved_path} is not open")
            return _describe(model, doc_type, model_type)

        result = cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("open_model", _open),
        )
        if result.is_success and isinstance(result.data, _reference_check.Refused):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=result.data.message,
                data={"reference_check": result.data.found},
                execution_time=result.execution_time,
            )
        dialog = _dialog_of(result)
        if dialog is None:
            return cast(AdapterResult[SolidWorksModel], with_metadata(result, extra))
        opened = cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("open_model", _open_anyway),
        )
        if not opened.is_success:
            return result
        opened.metadata = {**(opened.metadata or {}), **_opened_after(dialog)}
        return cast(AdapterResult[SolidWorksModel], with_metadata(opened, extra))

    async def close_model(
        self,
        save: bool = False,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
        list_used: bool = False,
    ) -> AdapterResult[Any]:
        """Close the current SolidWorks model and optionally save first.

        Args:
            save: When ``True``, saves silently first (see
                :func:`saving.save_document`); a failed save leaves the
                document open.
            overwrite_modified_references: Let that save overwrite the user's
                modified files the assembly uses.
            list_documents: Also put the documents still open (see
                :func:`open_documents`) in the metadata, read in the same
                operation.
            list_used: Also put the files an assembly holds as components
                (``loaded_documents.used_paths``, read before it closes) in
                ``metadata["used_documents"]``, for
                ``close_leftover_documents``.

        Returns:
            AdapterResult[Any]: Result of the close operation; a
            ``confirmation_required`` error when saving would overwrite the
            user's files (the document stays open).
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.WARNING, error="No active model to close"
            )
        model = adapter.currentModel
        app = adapter.swApp
        if model is None or app is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="SolidWorks application is not connected",
            )
        extra: dict[str, Any] = {}

        def _close() -> None:
            """Close the model document.

            ``currentModel`` may be a raw ``swApp.ActiveDoc`` dispatch that was
            never run through ``flag_doc`` (``get_model_info`` assigns it
            straight from ``ActiveDoc``). On such a dispatch, late binding
            returns zero-arg accessors property-style, so ``model.GetTitle()``
            tries to *call* the returned string and raises
            ``'str' object is not callable`` (issue #91, COM pitfall #5).
            Read them through ``_get_attr_or_call`` which works either way.
            """
            if save:
                outcome = saving.save_document(
                    adapter, model, None, overwrite_modified_references
                )
                if isinstance(outcome, saving.NeedsConfirmation):
                    return outcome
            if list_used:
                extra["used_documents"] = _loaded.used_paths(adapter, model)
            title = adapter._get_attr_or_call(model, "GetTitle")
            path = _loaded._text(adapter, model, "GetPathName")
            own = _loaded.normalize(path) if path else f"<{title}>"
            before = window_documents(adapter)
            if _loaded.title_shared(adapter, str(title), path):
                if not _close_alone(adapter, app, path):
                    raise Exception(
                        f"SolidWorks did not close {document_label(title, path)}: "
                        f"another open document is titled {title!r} too, and "
                        "CloseDoc would close both. Close it in SolidWorks."
                    )
            else:
                app.CloseDoc(title)
            if before is not None:
                after = window_documents(adapter) or {}
                gone = sorted((k for k in before if k not in after), key=own.__ne__)
                extra["closed"] = [before[k] for k in gone]
            adapter.currentModel = None
            if list_documents:
                extra["open_documents"] = open_documents(adapter)
            return None

        return with_metadata(
            _confirmation_or(adapter._handle_com_operation("close_model", _close)),
            extra,
        )

    async def create_part(
        self,
        name: str | None = None,
        units: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new part document and set it as active.

        Args:
            name: Reserved for future naming policy.
            units: Optional linear unit system for the new part - ``mm``,
                ``cm``, ``m``, ``in`` or ``ft`` (aliases such as ``inch``
                accepted). Applied after creation; the outcome is recorded
                under ``properties["units"]`` (or ``properties["units_error"]``
                if it could not be applied). An unrecognised token is an error.
            template: Optional ``.prtdot`` path. When given the part is made
                from it with ``NewDocument``; otherwise ``NewPart`` and then
                the user-preference default templates are tried.
            list_documents: Also put :func:`open_documents` in the metadata,
                read in the same operation.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new part document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        unit_token: str | None = None
        if units is not None and str(units).strip():
            unit_token = _normalise_unit_system(str(units))
            if unit_token is None:
                return AdapterResult(
                    status=AdapterResultStatus.ERROR,
                    error=(
                        f"Unrecognised units {units!r}. "
                        "Expected one of: mm, cm, m, in, ft."
                    ),
                )
        extra: dict[str, Any] = {}

        def _create() -> SolidWorksModel:
            """Create a new part."""
            _ = name
            model = None
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            explicit = self._explicit_template_path(template, ".prtdot")
            if explicit:
                model = app.NewDocument(explicit, 0, 0, 0)
            else:
                new_part = getattr(app, "NewPart", None)
                if callable(new_part):
                    model = adapter._attempt(new_part)

                if not model:
                    part_template = self._resolve_template_path(
                        [8, 0, 1, 2, 3], ".prtdot"
                    )
                    if not part_template:
                        raise Exception(
                            "No part template configured in SolidWorks; "
                            "pass template with the path of a .prtdot file"
                        )
                    model = app.NewDocument(part_template, 0, 0, 0)

            if not model:
                if explicit:
                    raise Exception(f"Failed to create new part from {explicit!r}")
                raise Exception("Failed to create new part")

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 1), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            properties: dict[str, Any] = {"created": datetime.now().isoformat()}
            if unit_token is not None:
                # A units failure must not lose the part that was just made;
                # record it and carry on.
                try:
                    properties["units"] = _apply_unit_system(adapter, model, unit_token)
                except Exception as exc:  # noqa: BLE001 - surfaced, not raised
                    properties["units_error"] = str(exc)
            if list_documents:
                extra["open_documents"] = open_documents(adapter)
            return SolidWorksModel(
                path="",
                name=title,
                type="Part",
                is_active=True,
                configuration="Default",
                properties=properties,
            )

        return cast(
            AdapterResult[SolidWorksModel],
            with_metadata(adapter._handle_com_operation("create_part", _create), extra),
        )

    async def create_assembly(
        self,
        name: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new assembly document and set it as active.

        Args:
            name: Reserved for future naming policy.
            template: Optional ``.asmdot`` path. When given the assembly is
                made from it with ``NewDocument``; otherwise ``NewAssembly``
                and then the user-preference default templates are tried.
            list_documents: Also put :func:`open_documents` in the metadata,
                read in the same operation.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new assembly document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        extra: dict[str, Any] = {}

        def _create() -> SolidWorksModel:
            """Create a new assembly."""
            _ = name
            model = None
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            explicit = self._explicit_template_path(template, ".asmdot")
            if explicit:
                model = app.NewDocument(explicit, 0, 0, 0)
            else:
                new_assembly = getattr(app, "NewAssembly", None)
                if callable(new_assembly):
                    model = adapter._attempt(new_assembly)

                if not model:
                    asm_template = self._resolve_template_path(
                        [9, 2, 3, 1, 0], ".asmdot"
                    )
                    if not asm_template:
                        raise Exception(
                            "No assembly template configured in SolidWorks; "
                            "pass template with the path of a .asmdot file"
                        )
                    model = app.NewDocument(asm_template, 0, 0, 0)

            if not model:
                if explicit:
                    raise Exception(f"Failed to create new assembly from {explicit!r}")
                raise Exception("Failed to create new assembly")

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 2), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            if list_documents:
                extra["open_documents"] = open_documents(adapter)
            return SolidWorksModel(
                path="",
                name=title,
                type="Assembly",
                is_active=True,
                configuration="Default",
                properties={"created": datetime.now().isoformat()},
            )

        return cast(
            AdapterResult[SolidWorksModel],
            with_metadata(
                adapter._handle_com_operation("create_assembly", _create), extra
            ),
        )

    async def create_drawing(
        self, name: str | None = None, template: str | None = None
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new drawing document and set it as active.

        Args:
            name: Reserved for future naming policy.
            template: Optional ``.drwdot`` path, used in place of the
                user-preference default. An explicit template that fails is
                an error; it does not fall back to a blank drawing.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new drawing document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _create() -> SolidWorksModel:
            """Create a new drawing."""
            _ = name
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            # Slot 10 is swDefaultTemplateDrawing. Slot 1 was read here
            # before and comes back empty on SW 2025, after which the
            # fallback did GetUserPreferenceStringValue(0).replace("Part",
            # "Drawing") on another empty string - so NewDocument got "" and
            # every drawing operation was unreachable. Measured live on
            # SW 2025: 8=Part.prtdot, 9=Assembly.asmdot, 10=Drawing.drwdot,
            # 0-3 all empty.
            explicit = self._explicit_template_path(template, ".drwdot")
            drw_template = explicit or self._resolve_template_path(
                [10, 1, 0, 2, 3], ".drwdot"
            )
            model = None
            if drw_template:
                model = app.NewDocument(
                    drw_template, _SW_DWG_PAPERS_USER_DEFINED, 0.2794, 0.2159
                )
            if not model and explicit:
                raise Exception(f"Failed to create a drawing from {explicit!r}")
            if not model:
                # No usable template (a settings reset blanks the slot, or it
                # names a deleted file). Like create_part's NewPart fallback,
                # let SolidWorks make a blank A-size drawing with no sheet
                # format; views can still be placed on it.
                model = adapter._attempt(
                    lambda: app.NewDrawing2(
                        _SW_DWG_TEMPLATE_NONE, "", _SW_DWG_PAPER_A_SIZE, 0.2794, 0.2159
                    )
                )
            if not model:
                if drw_template:
                    tried = f"template {drw_template!r}"
                else:
                    tried = "no drawing template is configured"
                raise Exception(
                    f"Failed to create a drawing: {tried}, and a blank drawing "
                    "without a template (NewDrawing2) also failed"
                )

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 3), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            return SolidWorksModel(
                path="",
                name=title,
                type="Drawing",
                is_active=True,
                configuration="Default",
                properties={"created": datetime.now().isoformat()},
            )

        return cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("create_drawing", _create),
        )

    async def get_dimension(
        self, name: str, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Read a named model dimension: mm for a length, degrees for an angle.

        Args:
            name: Fully-qualified dimension name.
            configurations: Also read it in these configurations (``"this"``,
                ``"all"`` or names; ``configurations.read_dimension``).

        Returns:
            AdapterResult[dict[str, Any]]: ``value``, ``units`` (``mm``,
            ``deg``, ``count``, or None for a number) and ``kind``
            (``length``, ``angle``, ``count`` or ``number``:
            :func:`dimension_kind`); with ``configurations``,
            ``by_configuration`` (each one's value).
        """
        from . import configurations as configs

        adapter = self._adapter(self)
        try:
            scope = configs.read_scope(configurations)
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get() -> dict[str, Any]:
            """Get the dimension value."""
            dimension = adapter.currentModel.Parameter(name)
            if not dimension:
                raise Exception(f"Dimension '{name}' not found")
            kind, unit, factor = dimension_kind(adapter, dimension)
            # SystemValue is reliable on SW 2025 (metres or radians).
            value = adapter._attempt(lambda: dimension.SystemValue, default=None)
            if value is None:
                # Fall back to GetValue3 for older SW versions
                value = adapter._attempt(
                    lambda: dimension.GetValue3(0, 0), default=None
                )
            if value is None:
                raise Exception(f"Failed to read dimension '{name}'")
            read = {
                "value": from_system_value(float(value), kind, factor),
                "units": unit,
                "kind": kind,
            }
            if scope is not None:
                values = configs.read_dimension(
                    adapter, adapter.currentModel, dimension, scope
                )
                read["by_configuration"] = {
                    config: None if v is None else from_system_value(v, kind, factor)
                    for config, v in values.items()
                }
            return read

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_dimension", _get),
        )

    async def set_dimension(
        self, name: str, value: float, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Set a named model dimension and rebuild.

        The unit follows what the dimension measures (:func:`dimension_kind`):
        millimetres for a length, degrees for an angle, a whole number for a
        count such as a pattern's instances, and the number itself for one
        with no unit (a thread's revolutions). Before, every value was taken
        as millimetres, so a count of 2 became 0.002 and 180 degrees 0.18 rad.

        Args:
            name: Fully-qualified dimension name.
            value: The new value, in the dimension's unit.
            configurations: Where: ``"this"``, ``"all"`` or names, written with
                ``SetSystemValue3`` (``configurations.set_dimension``). None
                sets ``SystemValue`` as before.

        A dimension an equation sets is refused before anything is written
        (``equations.driven_map``): the message names the equation.

        Returns:
            AdapterResult[dict[str, Any]]: ``old_value``, ``new_value`` (read
            back after the rebuild), ``units`` and ``kind``; with
            ``configurations``, also ``configurations`` (those reached) and
            ``by_configuration`` (each one's value after).
        """
        from . import configurations as configs

        adapter = self._adapter(self)
        try:
            scope = configs.read_scope(configurations)
        except ValueError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _set() -> dict[str, Any]:
            """Set the dimension value."""
            from .equations import driven_by, driven_map, equation_refusal

            dimension = adapter.currentModel.Parameter(name)
            if not dimension:
                raise Exception(f"Dimension '{name}' not found")
            equation = driven_by(driven_map(adapter, adapter.currentModel), name)
            if equation is not None:
                raise ValueError(equation_refusal(name, equation))
            kind, unit, factor = dimension_kind(adapter, dimension)
            if kind == "count" and value != round(value):
                raise ValueError(
                    f"Dimension '{name}' is a count (such as a pattern's "
                    f"instances); give a whole number, not {value:g}."
                )

            def _read() -> float | None:
                raw = adapter._attempt(lambda: dimension.SystemValue, default=None)
                return None if raw is None else float(raw)

            before = _read()
            # SetValue3 has gen_py parameter mapping issues on SW 2025.
            # SystemValue (metres, radians or the count) is reliable.
            target = float(round(value)) if kind == "count" else value * factor
            if scope is not None:
                values = configs.set_dimension(
                    adapter, adapter.currentModel, dimension, name, target, scope
                )
                by_configuration = {
                    config: None if v is None else from_system_value(v, kind, factor)
                    for config, v in values.items()
                }
                read_back = next(
                    (v for v in by_configuration.values() if v is not None), None
                )
                return {
                    "old_value": (
                        None
                        if before is None
                        else from_system_value(before, kind, factor)
                    ),
                    "new_value": (
                        from_system_value(target, kind, factor)
                        if read_back is None
                        else read_back
                    ),
                    "units": unit,
                    "kind": kind,
                    "configurations": list(values),
                    "by_configuration": by_configuration,
                }
            adapter._attempt(
                lambda: setattr(dimension, "SystemValue", target),
                default=None,
            )

            # Rebuild: try EditRebuild3 first, fall back to ForceRebuild3
            rebuilt = adapter._attempt(
                lambda: adapter.currentModel.EditRebuild3(), default=None
            )
            if rebuilt is None:
                rebuilt = adapter._attempt(
                    lambda: adapter.currentModel.ForceRebuild3(True), default=None
                )
            if rebuilt is None:
                raise Exception("Failed to set dimension")
            after = _read()
            if after is not None and not math.isclose(
                after, target, rel_tol=1e-9, abs_tol=1e-12
            ):
                kept = from_system_value(after, kind, factor)
                shown = f"{kept:g} {unit}" if unit else f"{kept:g}"
                raise Exception(
                    f"SolidWorks kept dimension '{name}' at {shown}, not "
                    f"{value:g}: it may be a driven (reference) dimension, or "
                    "set by an equation or a design table."
                )
            return {
                "old_value": (
                    None if before is None else from_system_value(before, kind, factor)
                ),
                "new_value": from_system_value(
                    target if after is None else after, kind, factor
                ),
                "units": unit,
                "kind": kind,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_dimension", _set),
        )

    async def set_units(self, unit_system: str) -> AdapterResult[dict[str, Any]]:
        """Set the active document's linear unit system.

        Accepts ``mm``, ``cm``, ``m``, ``in`` or ``ft`` (plus common aliases
        such as ``inch`` / ``millimeters``). The choice is applied by setting
        both ``swUnitSystem`` and the exact ``swUnitsLinear`` preference, then
        reading the linear unit back - a mismatch is reported as an error.

        Args:
            unit_system: The target unit token.

        Returns:
            AdapterResult[dict[str, Any]]: What was applied and whether the
            readback confirmed it. ``ERROR`` when there is no active model or
            the token is not recognised.
        """
        adapter = self._adapter(self)
        # Resync from ActiveDoc in case the user switched documents in the UI.
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        token = _normalise_unit_system(unit_system)
        if token is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unrecognised unit system {unit_system!r}. "
                    "Expected one of: mm, cm, m, in, ft."
                ),
            )

        def _apply() -> dict[str, Any]:
            return _apply_unit_system(adapter, adapter.currentModel, token)

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_units", _apply),
        )

    async def save_file(
        self,
        file_path: str | None = None,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[Any]:
        """Save the active model to its current path or to a new file path.

        Saves without a SolidWorks dialog; an assembly's modified parts are
        saved with it, except the user's own files, which need
        ``overwrite_modified_references`` (see :mod:`.saving`).

        Args:
            file_path: Optional target path for Save As. The document's own
                path (in any spelling) is a plain save: Save-As over itself
                once closed the document and wrote an empty part.
            overwrite_modified_references: Let an assembly save overwrite the
                user's modified files it uses.
            list_documents: Also put :func:`open_documents` (a Save As renames
                the document) in the metadata, read in the same operation.

        Returns:
            AdapterResult[Any]: ``file_path``, ``saved_references`` and
            ``warnings``; a ``confirmation_required`` error when the user's
            files would be overwritten (nothing is written).
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            # A session with no document of its own (a new one, or one just
            # reconnected) saves the active document, as list_open_documents
            # shows it, instead of answering "No active model" (MMPLA).
            adapter._attempt(self._sync_current_model_from_active)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        model = adapter.currentModel
        extra: dict[str, Any] = {}

        def _save() -> saving.NeedsConfirmation | dict[str, Any]:
            outcome = saving.save_document(
                adapter, model, file_path, overwrite_modified_references
            )
            if list_documents and not isinstance(outcome, saving.NeedsConfirmation):
                extra["open_documents"] = open_documents(adapter)
            return outcome

        return with_metadata(
            _confirmation_or(adapter._handle_com_operation("save_file", _save)), extra
        )

    async def rebuild_model(
        self, top_level_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Force a rebuild and report exactly which features fail and why.

        Args:
            top_level_only: Rebuild only the top level of an assembly.
                Defaults to False (full rebuild).

        Returns:
            AdapterResult[dict[str, Any]]: ``rebuilt``, ``top_level_only``,
            ``errors`` (see ``rebuild_diagnostics.explain``), ``error_count``,
            ``warning_count`` and a one-line ``summary``; for a part also
            ``solid_body_count_before`` and ``solid_body_count_after``
            (``rebuild_diagnostics.body_counts``: a rebuild that splits a body
            off is otherwise silent until a scoped cut misses). ERROR - still
            carrying that ``data`` - when any error-severity entry remains or
            SolidWorks reports the rebuild itself failed.
        """
        from .bodies import solid_body_names
        from .com_utils import strip_op_prefix
        from .rebuild_diagnostics import (
            body_count_warning,
            body_counts,
            explain,
            summarize,
        )
        from .rebuild_inspector import collect_rebuild_issues

        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _rebuild() -> dict[str, Any]:
            model = adapter.currentModel
            bodies_before = solid_body_names(adapter, model)
            # ForceRebuild3 returns False whenever a feature fails to rebuild
            # (confirmed live 2026-10-13), so False is not "the rebuild call
            # broke" - collect the per-feature issues either way and only fall
            # back to a generic failure when SolidWorks names none.
            rebuilt = bool(model.ForceRebuild3(top_level_only))
            counts = body_counts(bodies_before, solid_body_names(adapter, model))
            entries = [explain(i) for i in collect_rebuild_issues(adapter, model)]
            error_count, warning_count, summary = summarize(entries)
            if not rebuilt and not error_count:
                # Keep any warnings in data; only the cause is unnamed.
                summary = (
                    "SolidWorks reported that the rebuild failed (ForceRebuild3 "
                    "returned False) but listed no failing feature."
                    + (f" Warnings: {summary}" if warning_count else "")
                )
            return {
                "rebuilt": rebuilt,
                "top_level_only": top_level_only,
                "errors": entries,
                "error_count": error_count,
                "warning_count": warning_count,
                "summary": summary,
                **counts,
            }

        result = cast(
            "AdapterResult[dict[str, Any]]",
            adapter._handle_com_operation("rebuild_model", _rebuild),
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, "rebuild_model")
        elif result.data and (result.data["error_count"] or not result.data["rebuilt"]):
            result.status = AdapterResultStatus.ERROR
            split = body_count_warning(result.data)
            result.error = " ".join(w for w in (result.data["summary"], split) if w)
        return result

    async def get_model_info(self) -> AdapterResult[dict[str, Any]]:
        """Collect summary metadata about the active model.

        Returns:
            AdapterResult[dict[str, Any]]: Model information payload.
        """
        adapter = self._adapter(self)
        # Resync from ActiveDoc: the user may have opened or switched
        # documents in the SolidWorks UI since the last tool call (issue #91).
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get_info() -> dict[str, Any]:
            """Get model information."""
            # With late-bound SolidWorks COM, GetActiveConfiguration is
            # exposed as an object-valued property even though the API names
            # it like a method. Calling that COM object raises "member not
            # found", so read it directly.
            active_config = getattr(
                adapter.currentModel, "GetActiveConfiguration", None
            )
            # 'Name' on Configuration is a property, not a method.
            config_name = (
                getattr(active_config, "Name", "Default")
                if active_config
                else "Default"
            )
            # Try GetSaveFlag (method) first, fallback to property
            is_dirty_raw = adapter._attempt(
                lambda: adapter._get_attr_or_call(adapter.currentModel, "GetSaveFlag"),
                default=None,
            )
            is_dirty = bool(is_dirty_raw) if is_dirty_raw is not None else None
            feature_count = adapter._attempt(
                lambda: int(
                    adapter.currentModel.FeatureManager.GetFeatureCount(True) or 0
                ),
                default=0,
            )
            rebuild_status_raw = adapter._attempt(
                lambda: adapter.currentModel.GetRebuildStatus(), default=None
            )
            # GetRebuildStatus returns 0=ok, 1=needs rebuild, or None=failed
            rebuild_status = (
                rebuild_status_raw if rebuild_status_raw is not None else None
            )
            return {
                "title": adapter._get_attr_or_call(adapter.currentModel, "GetTitle"),
                "path": adapter._get_attr_or_call(adapter.currentModel, "GetPathName"),
                "type": adapter._get_document_type(),
                "configuration": config_name,
                "is_dirty": is_dirty,
                "feature_count": feature_count,
                "rebuild_status": rebuild_status,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_model_info", _get_info),
        )

    async def list_open_documents(self) -> AdapterResult[list[dict[str, Any]]]:
        """Enumerate every document currently open in SolidWorks.

        Read-only: uses ``ISldWorks::GetDocuments`` and does not touch the
        active-document selection. Each entry carries ``title``, ``path``,
        ``type`` (``Part`` / ``Assembly`` / ``Drawing`` / ``Unknown``) and
        ``is_active``.

        Returns:
            AdapterResult[list[dict[str, Any]]]: One entry per open document
            (possibly empty). ``ERROR`` only when not connected.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _list() -> list[dict[str, Any]]:
            app = adapter.swApp

            docs = _coerce_dispatch_sequence(
                adapter._attempt(lambda: app.GetDocuments(), default=None)
            )
            active = adapter._attempt(
                lambda: getattr(app, "ActiveDoc", None), default=None
            )
            active_title = (
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(active, "GetTitle"), default=None
                )
                if active is not None
                else None
            )
            active_path = (
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(active, "GetPathName"),
                    default=None,
                )
                if active is not None
                else None
            )
            return [
                _describe_open_document(adapter, d, active_title, active_path)
                for d in docs
            ]

        return cast(
            AdapterResult[list[dict[str, Any]]],
            adapter._handle_com_operation("list_open_documents", _list),
        )

    async def activate_document(
        self, title_or_path: str, *, list_documents: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Make an already-open document the active one.

        Matches ``title_or_path`` against the open documents by exact title,
        by full path, or by file name (all case-insensitive), then calls
        ``ISldWorks::ActivateDoc3`` and updates the adapter's tracked
        ``currentModel``. The resulting ``ActiveDoc`` is read back and
        compared by path, and a mismatch is reported as an error. A name
        that more than one open document answers to (a part and an assembly
        both titled ``Tray`` when Windows hides extensions) is refused,
        listing each by file name; nothing is activated.

        Args:
            title_or_path: A window title (``"bracket.SLDPRT"``), a full path,
                or a bare file name of a document that is already open.
            list_documents: Also put :func:`open_documents` in the metadata,
                read in the same operation.

        Returns:
            AdapterResult[dict[str, Any]]: ``activated`` (the title switched
            to) and ``verified`` (bool, or ``None`` when the readback could
            not be performed). ``ERROR`` when not connected, the argument is
            blank, or nothing open matches.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        target = (title_or_path or "").strip()
        if not target:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="title_or_path is required"
            )
        extra: dict[str, Any] = {}

        def _activate() -> dict[str, Any]:
            app = adapter.swApp

            docs = _coerce_dispatch_sequence(
                adapter._attempt(lambda: app.GetDocuments(), default=None)
            )
            needle = target.lower()
            matches: list[tuple[Any, Any, Any]] = []
            open_titles: list[str] = []
            for doc in docs:
                title = adapter._attempt(
                    lambda d=doc: adapter._get_attr_or_call(d, "GetTitle"),
                    default=None,
                )
                path = adapter._attempt(
                    lambda d=doc: adapter._get_attr_or_call(d, "GetPathName"),
                    default=None,
                )
                if title:
                    open_titles.append(str(title))
                if needle in document_names(title, path):
                    matches.append((doc, title, path))

            if not matches:
                raise Exception(
                    f"No open document matches {target!r}. Open: "
                    + (", ".join(open_titles) or "none")
                )
            if len(matches) > 1:
                raise Exception(
                    ambiguous_document(
                        target, [document_label(t, p) for _d, t, p in matches]
                    )
                )
            match, title, match_path = matches[0]
            match_title = str(title) if title else None
            if not match_title:
                match_title = adapter._attempt(
                    lambda: adapter._get_attr_or_call(match, "GetTitle"), default=None
                )
            if not match_title:
                raise Exception(
                    "Matched an open document but could not read its title to "
                    "activate it"
                )

            opened = _open_window(adapter, app, match, str(match_title))
            activated = activate_doc(adapter, app, match_title, document=match)
            model = activated or adapter._attempt(
                lambda: getattr(app, "ActiveDoc", None), default=None
            )
            if model is not None:
                type_raw = adapter._attempt(
                    lambda: adapter._get_attr_or_call(model, "GetType"), default=1
                )
                adapter._attempt(
                    lambda: _sw_type_info.flag_doc(
                        model,
                        int(type_raw) if isinstance(type_raw, (int, float)) else 1,
                    ),
                    default=0,
                )
                adapter.currentModel = model

            active_after = adapter._attempt(
                lambda: getattr(app, "ActiveDoc", None), default=None
            )
            now_title, now_path, verified = _is_document(
                adapter, active_after, match_title, match_path
            )
            if verified is False:
                raise Exception(
                    f"Requested {document_label(match_title, match_path)!r} but "
                    f"ActiveDoc is {document_label(now_title, now_path)!r} after "
                    "ActivateDoc3; activation did not take. A document loaded "
                    "only inside an assembly has no window to activate: open its "
                    "file with open_model."
                )
            if list_documents:
                extra["open_documents"] = open_documents(adapter)
            return {
                "activated": str(match_title),
                "verified": verified,
                "opened_window": opened,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            with_metadata(
                adapter._handle_com_operation("activate_document", _activate), extra
            ),
        )

    async def use_document(self, title_or_path: str) -> AdapterResult[dict[str, Any]]:
        """Make an open document the one this session works on.

        For a tool's ``document`` argument. When that document is already
        active and this session's own, nothing is activated (a quick check,
        not ``ActivateDoc3`` and its longer settle pause); otherwise it is
        activated as ``activate_document`` does. A name that matches the
        active document only by its title is checked against the other open
        documents first: when one has that title too, ``activate_document``
        refuses the name.

        Args:
            title_or_path: A window title, a full path, or a file name of a
                document that is already open.

        Returns:
            AdapterResult[dict[str, Any]]: ``activated``, ``verified`` and
            ``switched`` (False when it already was the active document).
        """
        adapter = self._adapter(self)
        target = (title_or_path or "").strip().lower()

        def _already_active() -> str | None:
            app = adapter.swApp
            active = getattr(app, "ActiveDoc", None)
            if active is None:
                return None
            title = adapter._get_attr_or_call(active, "GetTitle")
            path = adapter._get_attr_or_call(active, "GetPathName")
            if target not in document_names(title, path):
                return None
            by_file = target in document_names(None, path)
            if not by_file and _loaded.title_shared(
                adapter, str(title), str(path or "")
            ):
                return None  # activate_document names the documents of that title
            key = adapter._document_key(active)
            if key != adapter._last_active_document or key != adapter._document_key(
                adapter.currentModel
            ):
                return None
            return str(title)

        if target and adapter.is_connected():
            check = adapter._handle_com_operation(
                "check_active_document", _already_active
            )
            if check.is_success and check.data:
                return AdapterResult(
                    status=AdapterResultStatus.SUCCESS,
                    data={"activated": check.data, "verified": True, "switched": False},
                    execution_time=check.execution_time,
                )
        result = await self.activate_document(title_or_path)
        if result.is_success and isinstance(result.data, dict):
            result.data["switched"] = True
        return result

    async def list_configurations(self) -> AdapterResult[list[str]]:
        """List all configuration names on the active model.

        Returns:
            AdapterResult[list[str]]: Configuration names, or empty list when
            unavailable; ``metadata["active"]`` is the active one
            (``ConfigurationManager.ActiveConfiguration.Name``, None when
            unreadable).
        """
        from .configurations import active_of

        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="No active model",
            )
        active: dict[str, str | None] = {}

        def _list() -> list[str]:
            """List configurations."""
            active["active"] = active_of(adapter, adapter.currentModel)
            raw_names = getattr(adapter.currentModel, "GetConfigurationNames", None)
            names = raw_names() if callable(raw_names) else raw_names
            if names is None:
                names = []
            if isinstance(names, str):
                return [names]

            normalized_names = [str(name) for name in names]
            if normalized_names:
                return normalized_names

            active_config = adapter._attempt(
                lambda: adapter.currentModel.GetActiveConfiguration(), default=None
            )
            active_name = adapter._attempt(
                lambda: active_config.GetName(), default=None
            )
            if active_name:
                return [str(active_name)]
            return []

        result = cast(
            AdapterResult[list[str]],
            adapter._handle_com_operation("list_configurations", _list),
        )
        if result.is_success:
            result.metadata = {**(result.metadata or {}), **active}
        return result

    async def get_mass_properties(self) -> AdapterResult[MassProperties]:
        """Get mass properties for the active model.

        Returns:
            AdapterResult[MassProperties]: Computed mass, volume, area, COM, and inertia.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get() -> MassProperties:
            """Get mass properties."""
            # EditRebuild3 rebuilds only what is out of date, which is all the
            # mass properties need; ForceRebuild3(False) rebuilt every feature
            # (sub-assemblies included) on every read.
            adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

            # Primary: Extension.CreateMassProperty() object API (most detailed)
            mass_props = adapter._attempt(
                lambda: adapter.currentModel.Extension.CreateMassProperty(),
                default=None,
            )

            if mass_props:
                # Mass first: read after Volume it can give the volume
                # (density.py, SOLIDWORKS 2026 SP4.1).
                mass = mass_props.Mass
                volume = mass_props.Volume * 1e9
                surface_area = mass_props.SurfaceArea * 1e6

                center_of_mass = [0.0, 0.0, 0.0]
                com = adapter._attempt(lambda: mass_props.CenterOfMass, default=None)
                if isinstance(com, (list, tuple)) and len(com) >= 3:
                    center_of_mass = [com[0] * 1000, com[1] * 1000, com[2] * 1000]

                moi = adapter._attempt(
                    lambda: mass_props.GetMomentOfInertia(0), default=None
                )
                if not isinstance(moi, (list, tuple)) or len(moi) < 9:
                    moi = [0.0] * 9
            else:
                # Fallback: GetMassProperties as attribute (tuple) or callable (SW 2022)
                gmp = getattr(adapter.currentModel, "GetMassProperties", None)
                if callable(gmp):
                    raw = adapter._attempt(gmp, default=None)
                elif isinstance(gmp, (list, tuple)):
                    raw = gmp
                else:
                    raw = None

                if not isinstance(raw, (list, tuple)) or len(raw) < 6:
                    raise Exception("Failed to get mass properties")

                center_of_mass = [
                    raw[0] * 1000.0,
                    raw[1] * 1000.0,
                    raw[2] * 1000.0,
                ]
                volume = raw[3] * 1e9
                surface_area = raw[4] * 1e6
                mass = raw[5]

                # GetMassProperties gives Lxx, Lyy, Lzz, Lxy, Lzx, Lyz at
                # 6-11 (API docs); moi is the row-major 3 x 3 tensor that
                # IMassProperty.GetMomentOfInertia returns.
                moi = [0.0] * 9
                if len(raw) >= 12:
                    moi[0] = raw[6]
                    moi[4] = raw[7]
                    moi[8] = raw[8]
                    moi[1] = raw[9]  # Lxy
                    moi[2] = raw[10]  # Lzx = Ixz
                    moi[5] = raw[11]  # Lyz

            return MassProperties(
                volume=volume,
                surface_area=surface_area,
                mass=mass,
                center_of_mass=center_of_mass,
                moments_of_inertia={
                    "Ixx": moi[0],
                    "Iyy": moi[4],
                    "Izz": moi[8],
                    "Ixy": moi[1],
                    "Ixz": moi[2],
                    "Iyz": moi[5],
                },
            )

        return cast(
            AdapterResult[MassProperties],
            adapter._handle_com_operation("get_mass_properties", _get),
        )

    async def get_model_geometry_summary(self) -> AdapterResult[dict[str, Any]]:
        """Summarise the active part or assembly without rebuilding it.

        Unlike ``get_mass_properties`` this never calls ``ForceRebuild3``, so
        it leaves the live selection intact (COM pitfall #23) and can be read
        right before a feature call. A value that cannot be read is ``None``.

        Returns:
            AdapterResult[dict[str, Any]]: See
            ``SolidWorksAdapter.get_model_geometry_summary``.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        doc_type = _doc_type(adapter)
        if doc_type not in (1, 2):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "get_model_geometry_summary needs an active part or assembly "
                    f"(active document type is {doc_type!r})"
                ),
            )

        def _summarise() -> dict[str, Any]:
            model = adapter.currentModel
            summary: dict[str, Any] = {}
            if doc_type == 1:
                part = _sw_type_info.flagged(model, "IPartDoc")
                bodies = _solid_bodies(adapter, part)
                volume = _bodies_volume_mm3(adapter, bodies)
                summary["volume_mm3"] = (
                    volume if volume is not None else _model_volume_mm3(adapter, model)
                )
                box = _extreme_point_box(adapter, bodies or [])
                if box is None:
                    box = _box_from_metres(
                        adapter._attempt(lambda: part.GetPartBox(True), default=None),
                        "part_box",
                    )
                summary["document_type"] = "part"
                summary["solid_body_count"] = None if bodies is None else len(bodies)
            else:
                from .assembly_box import solid_box

                assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
                summary["volume_mm3"] = _model_volume_mm3(adapter, model)
                # GetBox(0) can be loose and counts a part's sketch lines.
                box = solid_box(adapter, assembly) or _box_from_metres(
                    adapter._attempt(lambda: assembly.GetBox(0), default=None),
                    "assembly_box",
                )
                summary["document_type"] = "assembly"
                summary["solid_body_count"] = None
                summary["component_count"] = len(_component_names(adapter, assembly))
                summary["mate_count"] = _assembly_mate_count(adapter, model)
            summary["bounding_box_method"] = box.pop("method") if box else None
            summary["bounding_box_mm"] = box
            return summary

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_model_geometry_summary", _summarise),
        )

    async def get_application_info(self) -> AdapterResult[dict[str, Any]]:
        """Read SolidWorks' revision, language and default templates.

        Each value is read on its own, so one unreadable value is ``None``
        and the rest still come back. Templates are reported by file name
        only, so no path under the user's profile leaves the adapter.

        Returns:
            AdapterResult[dict[str, Any]]: See
            ``SolidWorksAdapter.get_application_info``.
        """
        adapter = self._adapter(self)
        app = adapter.swApp
        if app is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _text(read: Any) -> str | None:
            value = adapter._attempt(read, default=None)
            return str(value) if value else None

        def _template(preference: int) -> dict[str, Any]:
            path = _text(lambda: app.GetUserPreferenceStringValue(preference))
            return {
                "file_name": os.path.basename(path) if path else None,
                "exists": bool(path) and os.path.isfile(str(path)),
            }

        def _read() -> dict[str, Any]:
            return {
                "revision": _text(
                    lambda: adapter._get_attr_or_call(app, "RevisionNumber")
                ),
                "language": _text(lambda: app.GetCurrentLanguage()),
                "templates": {
                    kind: _template(preference)
                    for kind, preference in _SW_DEFAULT_TEMPLATES.items()
                },
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_application_info", _read),
        )

    def _file_operation(
        self, operation_name: str, operation: Any
    ) -> AdapterResult[dict[str, Any]]:
        """Run a ``references`` operation on files; its errors read as sentences.

        Args:
            operation_name: For ``_handle_com_operation`` and its prefix.
            operation: The zero-argument closure doing the work.

        Returns:
            AdapterResult[dict[str, Any]]: Its result; ``Not connected`` first
            when SolidWorks isn't.
        """
        from .com_utils import strip_op_prefix

        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        result = cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation(operation_name, operation),
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, operation_name)
        return result

    async def list_references(
        self, file_path: str, traverse: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """List a file's references without opening it (``references``).

        Args:
            file_path: The part, assembly or drawing on disk.
            traverse: Also list what the referenced files reference.

        Returns:
            AdapterResult[dict[str, Any]]: ``file``, ``traverse``,
            ``references``, ``count`` and ``missing``.
        """
        from .references import list_references

        return self._file_operation(
            "list_references",
            lambda: list_references(self, file_path, traverse),
        )

    async def move_document(
        self,
        source: str,
        destination: str,
        referencing: list[str] | None = None,
        search_folders: list[str] | None = None,
        dry_run: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Move or rename a file and repoint the documents that use it (``references``).

        Args:
            source: The file to move.
            destination: Its new path (same extension), or a folder.
            referencing: Documents known to use it.
            search_folders: Folders searched for more (the source's when None).
            dry_run: Only say what would change.

        Returns:
            AdapterResult[dict[str, Any]]: The plan, and for a move what was
            moved and repointed.
        """
        from .references import move_document

        return self._file_operation(
            "move_document",
            lambda: move_document(
                self, source, destination, referencing, search_folders, dry_run
            ),
        )

    async def pack_and_go_assembly(
        self,
        source_path: str,
        target_dir: str,
    ) -> AdapterResult[dict[str, Any]]:
        """Copy an assembly and all its referenced components to a self-contained folder.

        Uses ``IModelDocExtension.GetPackAndGo()`` → ``IPackAndGo`` via the
        comtypes vtable interface (bypassing the broken IDispatch path present
        in SolidWorks 2026's late-binding layer), then calls
        ``IModelDocExtension.SavePackAndGo()`` to execute the copy.  All file
        paths inside the copied assembly are automatically updated by
        SolidWorks — this is the native Pack-and-Go mechanism.

        Args:
            source_path: Absolute path to the source ``.sldasm`` file.
            target_dir: Directory where the assembly and parts will be copied.
                        Created if it does not exist.

        Returns:
            AdapterResult[dict]: On success, ``data`` is a dict with keys:
            ``source_assembly``, ``target_dir``, ``copied_files``,
            ``source_files``, ``save_statuses``, and ``all_files_saved``.
        """
        adapter = self._adapter(self)
        source = Path(source_path)
        out_dir = Path(target_dir)

        def _do_pack_and_go() -> dict[str, Any]:
            # Load comtypes TLB (cached after first call)
            sw_lib = _get_sw_comtypes_lib()
            if sw_lib is None:
                raise RuntimeError(
                    "comtypes SolidWorks type library not available. "
                    "Ensure comtypes is installed and SolidWorks is registered."
                )

            # Prepare a clean target directory. SW holds file locks on previously
            # opened assemblies so rmtree raises WinError 32. We rename the old
            # dir aside (Windows allows rename with open handles) and delete the
            # backup afterwards; if rename also fails we just proceed and let SW
            # overwrite existing files.
            if out_dir.exists():
                backup = out_dir.parent / f"{out_dir.name}_bak_{uuid.uuid4().hex[:8]}"
                try:
                    os.rename(out_dir, backup)
                    try:
                        shutil.rmtree(backup)
                    except Exception:
                        pass  # best-effort cleanup; stale backup is harmless
                except OSError:
                    pass  # rename also failed — proceed; SW will overwrite files
            out_dir.mkdir(parents=True, exist_ok=True)

            # Open the source assembly
            err, warn = _byref_int(), _byref_int()
            model = adapter.swApp.OpenDoc6(str(source), 2, 1, "", err, warn)
            if model is None and err.value == 65536:
                adapter.swApp.CloseAllDocuments(False)
                err, warn = _byref_int(), _byref_int()
                model = adapter.swApp.OpenDoc6(str(source), 2, 1, "", err, warn)
            if model is None:
                raise RuntimeError(f"OpenDoc6 failed err={err.value} warn={warn.value}")
            _sw_type_info.flag_doc(model, 2)
            adapter.currentModel = model

            # Bridge model.Extension → IModelDocExtension via comtypes vtable
            ext_ct = _bridge_com_to_comtypes(model.Extension, sw_lib.IModelDocExtension)

            # GetPackAndGo() via vtable (IDispatch path broken in SW 2026)
            pg = ext_ct.GetPackAndGo()

            # Configure: flatten all files to root of target directory
            pg.FlattenToSingleFolder = True
            pg.SetSaveToName(True, str(out_dir) + "\\")

            # Record what files will be packed
            names_result = pg.GetDocumentNames()
            source_files: list[str] = list(names_result[0]) if names_result[0] else []

            # Execute Pack and Go — SavePackAndGo returns a tuple of per-file status codes
            ext_ct2 = _bridge_com_to_comtypes(
                model.Extension, sw_lib.IModelDocExtension
            )
            status_arr = ext_ct2.SavePackAndGo(pg)
            save_statuses: list[int] = list(status_arr) if status_arr else []

            copied_files = sorted(
                str(p)
                for p in out_dir.rglob("*")
                if p.is_file() and p.suffix.lower() in {".sldasm", ".sldprt", ".slddrw"}
            )
            return {
                "source_assembly": str(source),
                "target_dir": str(out_dir),
                "copied_files": copied_files,
                "source_files": source_files,
                "save_statuses": save_statuses,
                "all_files_saved": all(s == 0 for s in save_statuses),
            }

        result = adapter._handle_com_operation("pack_and_go_assembly", _do_pack_and_go)
        if not result.is_success:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Pack and Go failed: {result.error}",
            )
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=result.data,
            execution_time=result.execution_time,
        )

    async def insert_component(
        self,
        file_path: str,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        fixed: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a part or sub-assembly into the active assembly.

        Wraps ``IAssemblyDoc::AddComponent4(CompName, ConfigName, X, Y, Z)``,
        falling back to ``AddComponent5``.  Position is in **millimetres**.

        **The component file must contain solid geometry.**  SolidWorks
        silently refuses to insert an empty part — every overload returns
        ``None`` and the component count stays put.  That behaviour is what
        made this look unimplementable until the ``save_file`` bug that was
        writing empty parts got fixed.

        Success is confirmed by the assembly's component count going up, since
        ``AddComponent*`` gives no usable failure signal.

        Args:
            file_path (str): Absolute path to the ``.sldprt`` or ``.sldasm``.
            x (float): X position in millimetres.
            y (float): Y position in millimetres.
            z (float): Z position in millimetres.

        Returns:
            AdapterResult[dict[str, Any]]: Component name and before/after
            counts.  ``ERROR`` when the active document is not an assembly, the
            file is missing, or nothing was inserted.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.insert_component(r"C:\\parts\\bracket.sldprt", 0, 0, 0)
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        path = os.path.abspath(file_path)
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Component file not found: {file_path}",
            )

        doc_type = _doc_type(adapter)
        if doc_type != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "insert_component requires an assembly document "
                    f"(active document type is {doc_type!r}, expected 2). "
                    "Call create_assembly first."
                ),
            )

        def _insert() -> dict[str, Any]:
            assembly = _sw_type_info.flagged(adapter.currentModel, "IAssemblyDoc")
            before = _component_names(adapter, assembly)

            # The document has to be loaded before it can be inserted, and the
            # errors/warnings out-parameters must be byref VARIANTs: with
            # pythoncom.Missing OpenDoc6 returns None and the part stays
            # unloaded, after which every AddComponent overload does nothing.
            app = adapter.swApp
            opened = adapter._attempt(
                lambda: app.OpenDoc6(
                    path,
                    2 if path.lower().endswith(".sldasm") else 1,
                    1,
                    "",
                    _byref_int(),
                    _byref_int(),
                ),
                default=None,
            )
            if not opened:
                raise Exception(
                    f"Could not load '{file_path}' - OpenDoc6 returned nothing."
                )

            title = adapter._attempt(
                lambda: _sw_type_info.flagged(
                    adapter.currentModel, "IModelDoc2"
                ).GetTitle(),
                default=None,
            )
            if title:
                activate_doc(adapter, app, title, document=adapter.currentModel)

            component = adapter._attempt(
                lambda: assembly.AddComponent4(
                    path, "", x / 1000.0, y / 1000.0, z / 1000.0
                ),
                default=None,
            )
            if component is None:
                component = adapter._attempt(
                    lambda: assembly.AddComponent5(
                        path,
                        0,
                        "",
                        False,
                        "",
                        x / 1000.0,
                        y / 1000.0,
                        z / 1000.0,
                    ),
                    default=None,
                )

            adapter._attempt(lambda: assembly.EditRebuild3(), default=None)

            after = _component_names(adapter, assembly)
            if len(after) <= len(before):
                raise Exception(
                    f"Component was not inserted - the assembly still has "
                    f"{len(after)} component(s). The most common cause is a "
                    f"part with no solid geometry: SolidWorks refuses those "
                    f"silently. Check '{file_path}' opens with a body."
                )

            added = [n for n in after if n not in before]
            name = added[-1] if added else after[-1]
            # AddComponent placed its centre at (x, y, z): move its origin there.
            inserted = dict(_component_pairs(adapter, assembly)).get(name)
            placement = (
                _placement.place_origin(
                    adapter,
                    adapter.currentModel,
                    assembly,
                    inserted,
                    (x / 1000.0, y / 1000.0, z / 1000.0),
                    fixed,
                )
                if inserted is not None
                else {"placed": False, "moved": False}
            )
            return {
                "component": name,
                "file_path": path,
                "position": {"x": x, "y": y, "z": z},
                "placement": placement,
                "components_before": len(before),
                "components_after": len(after),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("insert_component", _insert),
        )

    async def add_mate(
        self,
        component_a: str,
        component_b: str,
        entity_a: str = "Front Plane",
        entity_b: str = "Front Plane",
        mate_type: str = "coincident",
        alignment: str = "aligned",
        distance: float = 0.0,
        angle: float = 0.0,
        face_a: list[float] | None = None,
        face_b: list[float] | None = None,
        flip: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Mate two components together.

        Wraps ``IAssemblyDoc::AddMate5``. A named entity (a reference plane or
        axis) is selected via ``IComponent2::FeatureByName`` +
        ``IFeature::Select2``. A face is given as a point on it in the
        component's own part coordinates: the face is found among *that
        component's* faces only (``IComponent2::GetBodies2``, which report
        part coordinates; measured on SW 2026) and selected with
        ``IEntity::Select4``. Searching one component means a pin and the
        hole it sits in, whose surfaces share points, can't be confused.

        Args:
            component_a (str): First component instance name, as reported by
                :meth:`list_components`.
            component_b (str): Second component instance name.
            entity_a (str): Named feature on the first component.
            entity_b (str): Named feature on the second component.
            mate_type (str): ``coincident``, ``concentric``, ``perpendicular``,
                ``parallel``, ``tangent``, ``distance`` or ``angle``.
            alignment (str): ``aligned``, ``anti_aligned`` or ``closest``.
            distance (float): Distance in millimetres, for a distance mate.
            angle (float): Angle in degrees, for an angle mate.
            face_a (list[float] | None): ``[x, y, z]`` mm on a face of the
                first component, in its part coordinates; used instead of
                ``entity_a``.
            face_b (list[float] | None): The same for the second component.
            flip (bool): Put a distance or angle mate's component on the
                other side (the mate's ``FlipDimension``).

        Returns:
            AdapterResult[dict[str, Any]]: The mate created, plus the bounding
            box before and after so the caller can see what moved.  ``ERROR``
            when the entities cannot be selected or SolidWorks rejects the
            mate.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.add_mate("plate-1", "plate-2")
        """
        adapter = self._adapter(self)
        if _doc_type(adapter) != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="add_mate requires an assembly document",
            )

        mate_key = str(mate_type).strip().lower()
        if mate_key not in _MATE_TYPES:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown mate type '{mate_type}'. "
                    f"Use one of: {', '.join(sorted(_MATE_TYPES))}."
                ),
            )
        align_key = str(alignment).strip().lower()
        if align_key not in _MATE_ALIGNMENTS:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown alignment '{alignment}'. "
                    f"Use one of: {', '.join(sorted(_MATE_ALIGNMENTS))}."
                ),
            )

        def _mate() -> dict[str, Any]:
            import math

            model = adapter.currentModel
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")

            wanted = {component_a: entity_a, component_b: entity_b}
            faces = {component_a: face_a, component_b: face_b}
            found = _find_components(adapter, assembly, [component_a, component_b])

            adapter._attempt(lambda: model.ClearSelection2(True), default=None)
            for index, component_name in enumerate((component_a, component_b)):
                wrapped = found[component_name]
                entity_name = wanted[component_name]
                point = faces[component_name]
                if point is not None:
                    _select_component_face(
                        adapter, model, wrapped, component_name, point, index > 0
                    )
                    continue
                feature = adapter._attempt(
                    lambda w=wrapped, e=entity_name: w.FeatureByName(e), default=None
                )
                if feature is None:
                    raise Exception(
                        f"'{entity_name}' not found on {component_name}. "
                        "Only named tree features (reference planes and axes) "
                        "can be selected here."
                    )
                flagged = _as_com(adapter, feature, "IFeature")
                if flagged is None or not adapter._attempt(
                    lambda f=flagged, a=index > 0: f.Select2(a, 0), default=False
                ):
                    raise Exception(
                        f"Failed to select '{entity_name}' on {component_name}"
                    )

            selected = adapter._attempt(
                lambda: model.SelectionManager.GetSelectedObjectCount2(-1), default=0
            )
            if selected != 2:
                raise Exception(
                    f"Expected 2 selected entities for the mate, got {selected}"
                )

            transforms_before = _component_transforms(adapter, assembly)
            status = _byref_int()
            mate = adapter._attempt(
                lambda: assembly.AddMate5(
                    _MATE_TYPES[mate_key],
                    _MATE_ALIGNMENTS[align_key],
                    False,  # Flip
                    distance / 1000.0,  # Distance (m)
                    distance / 1000.0,  # upper limit
                    distance / 1000.0,  # lower limit
                    0.0,  # gear ratio numerator
                    0.0,  # gear ratio denominator
                    math.radians(float(angle)),
                    math.radians(float(angle)),
                    math.radians(float(angle)),
                    False,  # ForPositioningOnly
                    False,  # LockRotation
                    0,  # WidthMateOption
                    status,
                ),
                default=None,
            )
            adapter._attempt(lambda: model.EditRebuild3(), default=None)

            error_status = getattr(status, "value", None)
            # swAddMateError_e reports 1 for success on this build (measured:
            # a mate that demonstrably moved a component returned 1).
            if mate is None or (error_status not in (None, 1)):
                raise Exception(
                    f"SolidWorks rejected the {mate_key} mate "
                    f"(error status {error_status!r}). Check the two entities "
                    "can actually satisfy this mate type."
                )

            flipped = None
            # The mate just added: its tree name, for suppress_feature, and a
            # distance or angle mate's dimension, for set_dimension.
            newest = _newest_mate(adapter, model)
            if mate_key in ("distance", "angle"):
                flipped = False
                if flip:
                    flipped = newest is not None and _flip_mate(adapter, model, newest)
                    adapter._attempt(lambda: model.EditRebuild3(), default=None)

            transforms_after = _component_transforms(adapter, assembly)
            moved = sorted(
                name
                for name, matrix in transforms_after.items()
                if name in transforms_before and transforms_before[name] != matrix
            )
            # An empty snapshot means no transform could be read, which is
            # not the same as "nothing moved" - report it as unknown rather
            # than as a negative result the caller would read as fact.
            comparable = bool(transforms_before and transforms_after)
            named = _mate_names(adapter, newest, mate_key)
            return {
                **named,
                "mate_type": mate_key,
                "alignment": align_key,
                "components": [component_a, component_b],
                "entities": [
                    mate_entity_label(entity_a, face_a),
                    mate_entity_label(entity_b, face_b),
                ],
                "distance": distance or None,
                "angle": angle or None,
                "flipped": flipped,
                "moved_components": moved,
                "geometry_moved": bool(moved) if comparable else None,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("add_mate", _mate),
        )

    async def set_component_transform(
        self,
        component: str,
        origin_mm: list[float] | None = None,
        rotation_rows: list[list[float]] | None = None,
        fixed: bool | None = None,
        turn_axis: list[float] | None = None,
        turn_pivot_mm: list[float] | None = None,
        turn_deg: float = 0.0,
    ) -> AdapterResult[dict[str, Any]]:
        """Place a component of the active assembly: origin, axes and fixed state.

        Puts ``IComponent2.Transform2`` through ``placement.place`` and reads
        it back. A component held by mates may not move: the reply then has
        ``placed`` False and ``mates``, its mate count, for the tool's warning.
        A turn is applied after the origin and axes: the placement is turned
        about ``turn_axis`` through ``turn_pivot_mm`` (``placement.turned``).

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            origin_mm (list[float] | None): Where its origin goes; None keeps it.
            rotation_rows (list[list[float]] | None): Its axes in assembly
                coordinates (checked by the tool); None keeps them.
            fixed (bool | None): Fix or float it afterwards; None keeps it.
            turn_axis (list[float] | None): The direction of the axis to turn
                it about, in assembly coordinates.
            turn_pivot_mm (list[float] | None): A point on that axis, mm; the
                origin when None.
            turn_deg (float): The turn, degrees (right-hand rule); 0 for none.

        Returns:
            AdapterResult[dict[str, Any]]: ``component``, ``placed``,
            ``moved``, ``fixed``, ``origin_mm``, ``rotation`` and ``mates``.
        """
        adapter = self._adapter(self)
        if _doc_type(adapter) != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="set_component_transform requires an assembly document",
            )

        def _place() -> dict[str, Any]:
            model = adapter.currentModel
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
            target = _find_components(adapter, assembly, [component])[component]
            origin_m = (
                None if origin_mm is None else [float(c) / 1000.0 for c in origin_mm]
            )
            rows = rotation_rows
            if turn_axis is not None and turn_deg:
                origin_m, rows = _placement.turned_placement(
                    adapter,
                    target,
                    origin_m,
                    rotation_rows,
                    turn_axis,
                    [float(c) / 1000.0 for c in (turn_pivot_mm or (0.0, 0.0, 0.0))],
                    turn_deg,
                )
            placed = _placement.place(
                adapter, model, assembly, target, origin_m, rows, fixed
            )
            mates = adapter._attempt(
                lambda: _sw_type_info.flagged(target, "IComponent2").GetMates(),
                default=None,
            )
            return {
                "component": component,
                **placed,
                "mates": len(mates) if isinstance(mates, (list, tuple)) else 0,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_component_transform", _place),
        )

    async def set_component_state(
        self,
        component: str,
        fixed: bool | None = None,
        flexible: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Fix or float a component, and make a sub-assembly rigid or flexible.

        Fixing selects the component and calls ``IAssemblyDoc::FixComponent``
        or ``UnfixComponent``. Solving goes through
        ``IAssemblyDoc::CompConfigProperties5``, which also sets suppression,
        visibility, configuration, BOM and envelope for the selected
        component: each is read from the component first and passed back, so
        only solving changes.

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            fixed (bool | None): True fixes it, False floats it.
            flexible (bool | None): True flexible, False rigid (sub-assemblies).

        Returns:
            AdapterResult[dict[str, Any]]: The state before and after.
        """
        adapter = self._adapter(self)
        if _doc_type(adapter) != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="set_component_state requires an assembly document",
            )
        if fixed is None and flexible is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="Nothing to change: give fixed, flexible or both.",
            )

        def _state() -> dict[str, Any]:
            model = adapter.currentModel
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
            target = _find_components(adapter, assembly, [component])[component]
            before = _component_state(adapter, target)
            sel_mgr = _sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")

            def select() -> None:
                adapter._attempt(lambda: model.ClearSelection2(True), default=None)
                data = adapter._attempt(
                    lambda: sel_mgr.CreateSelectData(), default=None
                )
                if not adapter._attempt(
                    lambda: target.Select4(False, data, False), default=False
                ):
                    raise Exception(f"Failed to select {component}")

            if fixed is not None:
                select()
                call = assembly.FixComponent if fixed else assembly.UnfixComponent
                adapter._attempt(call, default=None)
            if flexible is not None:
                select()
                config = before["referenced_configuration"] or ""
                applied = adapter._attempt(
                    lambda: assembly.CompConfigProperties5(
                        before["suppression"],
                        1 if flexible else 0,  # swComponentSolvingOption_e
                        bool(before["visible"]),
                        bool(config),
                        config,
                        bool(before["exclude_from_bom"]),
                        bool(before["envelope"]),
                    ),
                    default=False,
                )
                if not applied:
                    raise Exception(
                        f"SolidWorks refused to make {component} "
                        f"{'flexible' if flexible else 'rigid'}; only a "
                        "sub-assembly can be flexible."
                    )
            adapter._attempt(lambda: model.ClearSelection2(True), default=None)
            adapter._attempt(lambda: model.EditRebuild3(), default=None)
            after = _component_state(adapter, target)
            if fixed is not None and after["fixed"] is not fixed:
                raise Exception(
                    f"{component} is still {'floating' if fixed else 'fixed'} "
                    "after the change."
                )
            return {"component": component, "before": before, "after": after}

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_component_state", _state),
        )

    async def list_components(self) -> AdapterResult[list[str]]:
        """List the top-level components of the active assembly.

        Returns:
            AdapterResult[list[str]]: Component names, or an error when the
            active document is not an assembly.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        doc_type = _doc_type(adapter)
        if doc_type != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "list_components requires an assembly document "
                    f"(active document type is {doc_type!r}, expected 2)"
                ),
            )

        def _list() -> list[str]:
            assembly = _sw_type_info.flagged(adapter.currentModel, "IAssemblyDoc")
            return _component_names(adapter, assembly)

        return cast(
            AdapterResult[list[str]],
            adapter._handle_com_operation("list_components", _list),
        )

    def _require_drawing(self) -> AdapterResult[Any] | None:
        """Return an error result unless the active document is a drawing.

        Returns:
            AdapterResult[Any] | None: ``None`` when the active document is a
            drawing, otherwise the error to hand back.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        doc_type = _doc_type(adapter)
        if doc_type != 3:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "This operation requires a drawing document "
                    f"(active document type is {doc_type!r}, expected 3). "
                    "Call create_drawing first."
                ),
            )
        return None

    def _place_view(self, payload: Any) -> AdapterResult[dict[str, Any]]:
        """Place one named view of a model on the active drawing sheet.

        Shared by ``create_drawing_view`` and ``add_drawing_view``, which are
        two registered tools reaching the same operation through different
        input schemas.

        Wraps ``IDrawingDoc::CreateDrawViewFromModelView3(ModelName, ViewName,
        LocX, LocY, LocZ)``. Position is accepted in millimetres and converted
        to metres. Success is confirmed by the sheet's view count going up:
        the call returns ``None`` for a model SolidWorks could not resolve, so
        its return value proves nothing on its own.

        Args:
            payload: Tool payload. Reads ``model_path``/``model_file``,
                ``orientation``/``view_type``, ``position_x``/``position_y``
                (or a two-element ``position``), and ``scale``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        model_path = _first(data, "model_path", "model_file", "path")
        if not model_path:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="A model path is required (model_path or model_file)",
            )

        path = os.path.abspath(str(model_path))
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Model file not found: {model_path}",
            )

        position = data.get("position")
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            x, y = float(position[0]), float(position[1])
        else:
            x = float(_first(data, "position_x", "x", default=100.0))
            y = float(_first(data, "position_y", "y", default=150.0))

        requested = str(_first(data, "orientation", "view_type", default="front"))
        view_name = _NAMED_VIEWS.get(requested.strip().lower())
        if view_name is None and requested.startswith("*"):
            view_name = requested
        if view_name is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown orientation '{requested}'. Use one of: "
                    f"{', '.join(sorted(_NAMED_VIEWS))}, or a raw '*Name'."
                ),
            )

        try:
            scale = float(_first(data, "scale", default=0.0) or 0.0)
        except (TypeError, ValueError):
            # The DrawingCreationInput schema types scale as a string ratio
            # ("1:1"), which is not a view scale factor. Ignore it rather than
            # failing the whole call over a display preference.
            scale = 0.0

        def _add() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            before = _view_names(adapter, drawing)

            # The model has to be loaded before a view of it can be placed,
            # and OpenDoc6's errors/warnings out-params must be byref VARIANTs
            # - with pythoncom.Missing it returns None, the model stays
            # unloaded, and CreateDrawViewFromModelView3 then silently makes
            # no view.
            app = adapter.swApp
            doc_type = 2 if path.lower().endswith(".sldasm") else 1
            opened = adapter._attempt(
                lambda: app.OpenDoc6(path, doc_type, 1, "", _byref_int(), _byref_int()),
                default=None,
            )
            if not opened:
                raise Exception(
                    f"Could not load '{model_path}' - OpenDoc6 returned nothing."
                )

            # Opening the model made it active; the drawing has to be active
            # again before a view can be added to it.
            drawing_title = adapter._attempt(
                lambda: _sw_type_info.flagged(
                    adapter.currentModel, "IModelDoc2"
                ).GetTitle(),
                default=None,
            )
            if drawing_title:
                activate_doc(adapter, app, drawing_title, document=adapter.currentModel)

            view = adapter._attempt(
                lambda: drawing.CreateDrawViewFromModelView3(
                    path, view_name, x / 1000.0, y / 1000.0, 0.0
                ),
                default=None,
            )

            after = _view_names(adapter, drawing)
            if len(after) <= len(before):
                raise Exception(
                    f"View was not created - the sheet still has {len(after)} "
                    f"view(s). Check that '{model_path}' opens on its own and "
                    f"that '{view_name}' is a valid named view for it."
                )

            added = [n for n in after if n not in before]
            new_view = added[-1] if added else after[-1]

            scale_applied = False
            if scale and view is not None:
                wrapped = _as_com(adapter, view, "IView")
                if wrapped is not None:
                    scale_applied = (
                        adapter._attempt(
                            lambda: setattr(wrapped, "ScaleRatio", [scale, 1.0]),
                            default=None,
                        )
                        is not None
                    )

            return {
                "name": new_view,
                "model_path": path,
                "orientation": view_name,
                "position": {"x": x, "y": y},
                "scale": scale or None,
                "scale_applied": scale_applied if scale else None,
                "views_before": len(before),
                "views_after": len(after),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("create_drawing_view", _add),
        )

    async def create_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Place a view of a model on the active drawing sheet.

        Args:
            payload: Tool payload; see ``_place_view``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.

        Example::

            await adapter.create_drawing_view(
                {"model_path": r"C:\\parts\\bracket.sldprt", "orientation": "front"}
            )
        """
        return self._place_view(payload)

    async def add_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add a view of a model to the active drawing sheet.

        The same operation as ``create_drawing_view``; both tool entry points
        exist upstream and reach this one implementation.

        Args:
            payload: Tool payload; see ``_place_view``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.
        """
        return self._place_view(payload)

    async def create_technical_drawing(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Lay out the three standard views of a model on the active sheet.

        Wraps ``IDrawingDoc::Create3rdAngleViews2`` (or
        ``Create1stAngleViews2``), which places front, top and side in one
        call. Both return a bare boolean, so the view list before and after is
        what actually confirms the views exist.

        Args:
            payload: Tool payload. Reads ``model_path``/``model_file`` and
                ``third_angle`` (default ``True``; ``projection`` set to
                ``"first_angle"`` selects the other).

        Returns:
            AdapterResult[dict[str, Any]]: The view names that appeared.

        Example::

            await adapter.create_technical_drawing(
                {"model_file": r"C:\\parts\\bracket.sldprt"}
            )
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        model_path = _first(data, "model_path", "model_file", "path")
        if not model_path:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="A model path is required (model_path or model_file)",
            )

        path = os.path.abspath(str(model_path))
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Model file not found: {model_path}",
            )

        third_angle = bool(data.get("third_angle", True))
        if str(data.get("projection", "")).lower() in {"first", "first_angle"}:
            third_angle = False

        def _standard() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            before = _view_names(adapter, drawing)

            created = adapter._attempt(
                lambda: (
                    drawing.Create3rdAngleViews2(path)
                    if third_angle
                    else drawing.Create1stAngleViews2(path)
                ),
                default=False,
            )

            after = _view_names(adapter, drawing)
            added = [n for n in after if n not in before]
            if not added:
                raise Exception(
                    f"No views were created from '{model_path}' (the call "
                    f"returned {created!r}). Check the model has solid "
                    "geometry and opens on its own."
                )

            return {
                "views": added,
                "model_path": path,
                "projection": "third_angle" if third_angle else "first_angle",
                "views_before": len(before),
                "views_after": len(after),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("create_technical_drawing", _standard),
        )

    async def add_note(self, payload: Any = None) -> AdapterResult[dict[str, Any]]:
        """Place a text note on the active drawing sheet.

        Wraps ``IModelDoc2::InsertNote(Text)`` and then positions the returned
        annotation: ``InsertNote`` places the note wherever SolidWorks likes,
        so the position is applied afterwards via ``IAnnotation::SetPosition``.

        Args:
            payload: Tool payload. Reads ``text``, ``position_x``/``position_y``
                (or a two-element ``position``) in millimetres, and
                ``font_size`` in **points**, matching the tool schema.

        Returns:
            AdapterResult[dict[str, Any]]: The note text and where it landed.

        Example::

            await adapter.add_note(
                {"text": "MATERIAL: AISI 1018", "position_x": 200.0,
                 "position_y": 50.0}
            )
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        text = _first(data, "text", "note", default="")
        if not text:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="add_note requires text",
            )

        position = data.get("position")
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            x, y = float(position[0]), float(position[1])
        else:
            x = float(_first(data, "position_x", "x", default=100.0))
            y = float(_first(data, "position_y", "y", default=50.0))

        # The schema expresses font size in points, not millimetres.
        font_points = float(_first(data, "font_size", default=0.0) or 0.0)
        font_mm = font_points * _POINTS_TO_MM

        def _add_note() -> dict[str, Any]:
            model = adapter.currentModel
            adapter._attempt(lambda: model.ClearSelection2(True), default=None)

            note = adapter._attempt(lambda: model.InsertNote(str(text)), default=None)
            if note is None:
                raise Exception(
                    "InsertNote returned nothing - the note was not created."
                )

            positioned = False
            annotation = adapter._attempt(
                lambda: _sw_type_info.flagged(note, "INote").GetAnnotation(),
                default=None,
            )
            if annotation is not None:
                positioned = bool(
                    adapter._attempt(
                        lambda: _sw_type_info.flagged(
                            annotation, "IAnnotation"
                        ).SetPosition(x / 1000.0, y / 1000.0, 0.0),
                        default=False,
                    )
                )

            if font_mm:
                adapter._attempt(
                    lambda: _sw_type_info.flagged(note, "INote").SetTextFormat(
                        0, False, font_mm / 1000.0
                    ),
                    default=None,
                )

            adapter._attempt(lambda: model.EditRebuild3(), default=None)
            return {
                "text": text,
                "position": {"x": x, "y": y},
                "positioned": positioned,
                "font_size_points": font_points or None,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("add_note", _add_note),
        )

    async def list_drawing_views(self) -> AdapterResult[list[str]]:
        """List the views on the active drawing.

        Returns:
            AdapterResult[list[str]]: View names, sheet formats excluded.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[list[str]]", guard)

        def _list_views() -> list[str]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            return _view_names(adapter, drawing)

        return cast(
            AdapterResult[list[str]],
            adapter._handle_com_operation("list_drawing_views", _list_views),
        )

    async def auto_center_marks(
        self,
        view_name: str,
        mark_holes: bool = True,
        mark_fillets: bool = False,
        mark_slots: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Auto-insert centre marks on circular features in a drawing view.

        Wraps ``IView::AutoInsertCenterMarks2`` (falling back to
        ``AutoInsertCenterMarks`` on older builds) using the document's
        default size/gap/font. ``IView::GetCenterMarkCount()`` returns 0
        regardless of marks actually present on SW 3DEXPERIENCE R2026x, so
        the count is derived instead from ``IView::GetAnnotations()``: the
        view's annotations are enumerated and those flagged as
        ``swCenterMarkSym`` (``swAnnotationType_e``) are counted.
        ``center_marks_before == center_marks_after == 0`` is reported when
        the annotation enumeration cannot be performed (COM unavailable or
        older builds).

        Adding nothing is still a success - the view may simply have no
        un-marked circular features.

        Args:
            view_name: Name of a view on the active drawing.
            mark_holes: Mark holes / bores. Defaults to ``True``.
            mark_fillets: Mark fillets. Defaults to ``False``.
            mark_slots: Mark slots. Defaults to ``True``.

        Returns:
            AdapterResult[dict[str, Any]]: The view, the feature types acted
            on, and ``center_marks_before`` / ``center_marks_after`` /
            ``center_marks_added``. ``ERROR`` when the active document is not
            a drawing, no feature type is selected, or the view is not found.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        insert_type = (
            (_SW_CM_TYPE_HOLE if mark_holes else 0)
            | (_SW_CM_TYPE_FILLET if mark_fillets else 0)
            | (_SW_CM_TYPE_SLOT if mark_slots else 0)
        )
        if insert_type == 0:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "Select at least one feature type: mark_holes, "
                    "mark_fillets or mark_slots."
                ),
            )

        def _auto_marks() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            view = _resolve_drawing_view(adapter, drawing, view_name)
            if view is None:
                raise Exception(
                    f"No view named {view_name!r} on the active drawing. "
                    f"Views: {', '.join(_view_names(adapter, drawing)) or 'none'}"
                )

            def _center_mark_count() -> int:
                """Count annotations on the view flagged as swCenterMarkSym.

                Enumerates ``IView::GetAnnotations()`` and inspects each
                annotation's type via ``IAnnotation::GetType()``. Returns 0 when
                the enumeration cannot be performed (COM unavailable, older
                builds, or the annotation type is unknown). This is the count
                source for both ``center_marks_before`` and ``center_marks_after``.
                """
                raw_annos = adapter._attempt(
                    lambda: view.GetAnnotations(), default=None
                )
                if not isinstance(raw_annos, (list, tuple)):
                    return 0
                count = 0
                for raw in raw_annos:
                    anno = _as_com(adapter, raw, "IAnnotation")
                    if anno is None:
                        continue
                    anno_type = adapter._attempt(
                        lambda anno=anno: anno.GetType(), default=None
                    )
                    if (
                        isinstance(anno_type, (int, float))
                        and anno_type == _SW_ANNOTATION_CENTER_MARK
                    ):
                        count += 1
                return count

            before = _center_mark_count()

            ran = adapter._attempt(
                lambda: view.AutoInsertCenterMarks2(
                    insert_type,
                    _SW_CM_STYLE_SINGLE,
                    True,  # LinearSlotCenter
                    True,  # ArcSlotCenter
                    True,  # UseDocumentDefaults
                    0.0,  # Size (ignored when UseDocumentDefaults)
                    0.0,  # Gap
                    True,  # ExtendedLines
                    False,  # CenterLineFont
                    0.0,  # Angle
                ),
                default=None,
            )
            if ran is None:
                ran = adapter._attempt(
                    lambda: view.AutoInsertCenterMarks(
                        insert_type,
                        _SW_CM_STYLE_SINGLE,
                        True,
                        True,
                        True,
                        0.0,
                        True,
                        False,
                        0.0,
                    ),
                    default=None,
                )

            adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

            after = _center_mark_count()

            return {
                "view": view_name,
                "feature_types": [
                    label
                    for label, on in (
                        ("holes", mark_holes),
                        ("fillets", mark_fillets),
                        ("slots", mark_slots),
                    )
                    if on
                ],
                "center_marks_before": before,
                "center_marks_after": after,
                "center_marks_added": after - before,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("auto_center_marks", _auto_marks),
        )

    async def check_interference(
        self, params: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Find the active assembly's interferences, without SolidWorks' UI where it can.

        The components' solid bodies are intersected in the geometry kernel
        (:mod:`.interference`, ``method: body_intersection``), and nothing
        shows on screen. SolidWorks' own detection,
        ``IAssemblyDoc::InterferenceDetectionManager``
        (:func:`_manager_interferences`), runs instead when ``coincident``
        asks for touching faces, which only it counts, or when the kernel
        can't answer for certain (a lightweight component, a body that
        doesn't read): ``method: interference_detection``, and a ``note``
        says why. It puts the assembly into the interference display until
        ``Done()``, so it may show briefly.

        Neither uses the older ``ToolsCheckInterference2``. That call is
        declared ``Sub`` with two ``ByRef`` out-parameters, and on SW 2025
        through pywin32 late binding it could not be made to report anything:
        ``pythoncom.Missing`` raises ``PyOleMissing can not be converted to a
        COM VARIANT``, a plain ``None`` or a typed array VARIANT raises ``Type
        mismatch``, passing a component array throws server-side, and a byref
        ``VT_VARIANT`` pair is accepted but leaves both out-parameters
        ``None`` for an assembly that demonstrably interferes. An inspection
        tool that always answers "no interference" is worse than one that
        refuses.

        Args:
            params (Any): Optional settings. ``coincident`` (bool, default
                ``False``) treats touching faces as interference;
                ``include_multibody`` (bool, default ``True``);
                ``ignore_hidden`` (bool, default ``False``). A ``components``
                list limits the interferences to those
                :func:`interferences_among` keeps. ``tolerance`` is accepted
                and ignored - SolidWorks' interference detection has no
                tolerance setting - and the payload says so.

        Returns:
            AdapterResult[dict[str, Any]]: ``interference_found``,
            ``interference_count``, per-interference component pairs with
            overlap volumes in mm^3, ``scope`` and ``method``; ``note`` when
            SolidWorks' detection ran. ``ERROR`` when there is no active
            model or the active document is not an assembly.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.check_interference({"coincident": False})
        """
        adapter = self._adapter(self)
        options = _payload_dict(params)

        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        doc_type = _doc_type(adapter)
        if doc_type != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "Interference detection requires an assembly document "
                    f"(active document type is {doc_type!r}, expected 2)"
                ),
            )

        coincident = bool(options.get("coincident", False))
        include_multibody = bool(options.get("include_multibody", True))
        ignore_hidden = bool(options.get("ignore_hidden", False))
        wanted = options.get("components") or []
        wanted_names = {str(name) for name in wanted} if wanted else set()

        def _check() -> dict[str, Any]:
            from . import interference

            assembly = _sw_type_info.flagged(adapter.currentModel, "IAssemblyDoc")
            reason = interference.COINCIDENT_REASON if coincident else None
            if reason is None:
                try:
                    details = interference.body_interferences(
                        adapter,
                        assembly,
                        include_multibody=include_multibody,
                        ignore_hidden=ignore_hidden,
                        asked=wanted_names,
                    )
                except interference.Unreadable as exc:
                    reason = str(exc)
                else:
                    return interference.found_reply(details, wanted_names)
            return {
                **_manager_interferences(
                    adapter,
                    assembly,
                    coincident,
                    include_multibody,
                    ignore_hidden,
                    wanted_names,
                ),
                "method": interference.INTERFERENCE_DETECTION,
                "note": interference.fallback_note(reason),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("check_interference", _check),
        )
