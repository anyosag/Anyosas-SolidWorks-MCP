"""Put another file in a component's place: ``replace_component``.

Deleting a placeholder and inserting the real part loses its position and
every mate (the GlauCO pump: swap a stand-in ``Part1`` for the new pump
sub-assembly). ``IAssemblyDoc.ReplaceComponents2(FileName, ConfigName,
ReplaceAllInstance, UseConfigChoice, ReAttachMates)`` keeps both, on the
selected components. The order, inside one ``_handle_com_operation``:

1. read the top-level components (name and file) and every mate's error
   state, before anything changes;
2. load the new file silently (``OpenDoc6``, by-ref errors, as
   ``insert_component`` does: ``AddComponent`` placed nothing for a file that
   wasn't loaded, pitfall #16) and make the assembly active again through
   ``io.activate_doc``, which never shows the rebuild prompt (runbook #14);
3. select the component alone (``IComponent2.Select4``) and replace it:
   ``UseConfigChoice`` is ``swReplaceComponentsConfiguration_MatchName`` (0)
   with no configuration, ``ManuallySelect`` (1) with one; clear the
   selection and ``EditRebuild3``;
4. read the components again. Success is a component whose file is the new
   one and which wasn't there before (hjbaard's ``solidworks-mcp``: the
   return value isn't trusted); the components whose name and file pair went
   are the replaced ones;
5. read the mates again: those in error now (``IFeature.GetErrorCode2`` under
   the ``MateGroup``, folders one level deep) are ``mate_errors``, each
   marked ``new`` unless it was in error before; mates that went are
   ``mates_removed``.

SolidWorks replaces top-level components only
(``swReplaceComponent_NotTopLevelComponent``), so a name with ``/`` is refused
before it is called, as is the file the component already uses. Nothing is
saved. None of this has been run on real SolidWorks yet
(``tests/scripts/probe_glauco_appearance.py`` checks it).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .. import sw_type_info as _sw_type_info
from . import raw_dispatch
from .com_utils import attempt as _attempt
from .com_utils import clear_selection, strip_op_prefix
from .com_utils import flag as _flag
from .rebuild_diagnostics import RawRebuildIssue, explain

#: ``swReplaceComponentsConfiguration_e``.
MATCH_NAME = 0
MANUALLY_SELECT = 1

#: The files a component can be.
COMPONENT_SUFFIXES = (".sldprt", ".sldasm")

#: ``swOpenDocOptions_Silent``.
_OPEN_SILENT = 1

_FEATURE_MEMBERS = (
    "GetTypeName2",
    "GetNextFeature",
    "GetFirstSubFeature",
    "GetNextSubFeature",
    "IsSuppressed",
    "GetErrorCode2",
)
_MAX_FEATURES = 10000

#: What the reply says about saving.
NOT_SAVED_NOTE = (
    "The assembly is changed in SolidWorks, not on disk: save_assembly keeps it. "
    "list_references and pack_and_go_assembly read the saved file."
)


# ---- pure helpers ------------------------------------------------------------------


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(str(path).strip())) if path else ""


def same_path(a: str, b: str) -> bool:
    """Whether two paths name one file (case and ``..`` aside)."""
    return bool(a) and bool(b) and _norm(a) == _norm(b)


def request_problem(component: str, file_path: str) -> str | None:
    """What makes a replace impossible before SolidWorks is called, or None."""
    name = (component or "").strip()
    if not name:
        return (
            "Invalid request: give component, the instance to replace "
            "(list_components names them)."
        )
    if "/" in name:
        parent = name.split("/", 1)[0]
        return (
            f"Invalid request: {name} is inside the sub-assembly {parent}, and "
            "SolidWorks replaces top-level components only. Replace it in "
            f"{parent}'s own file (open_model), or replace {parent} itself."
        )
    path = (file_path or "").strip()
    if not path:
        return "Invalid request: give file_path, the .sldprt or .sldasm to put in."
    if os.path.splitext(path)[1].lower() not in COMPONENT_SUFFIXES:
        return (
            "Invalid request: file_path must be a .sldprt or .sldasm file, not "
            f"{os.path.basename(path)!r}."
        )
    return None


def new_components(
    before: Sequence[tuple[str, str]], after: Sequence[tuple[str, str]], path: str
) -> list[str]:
    """The components after the call that hold ``path`` and weren't there before."""
    seen = {(name, _norm(file)) for name, file in before}
    return [
        name
        for name, file in after
        if same_path(file, path) and (name, _norm(file)) not in seen
    ]


def replaced(
    before: Sequence[tuple[str, str]], after: Sequence[tuple[str, str]]
) -> list[str]:
    """The components whose name and file pair is gone after the call."""
    now = {(name, _norm(file)) for name, file in after}
    return [name for name, file in before if (name, _norm(file)) not in now]


@dataclass(frozen=True)
class MateState:
    """One mate as read: name, type, ``swFeatureError_e`` code, warning, suppressed."""

    name: str
    type: str
    code: int = 0
    is_warning: bool = False
    suppressed: bool = False

    @property
    def failing(self) -> bool:
        """In error or warning, and not suppressed."""
        return bool(self.code) and not self.suppressed


def mate_errors(
    before: Sequence[MateState], after: Sequence[MateState]
) -> list[dict[str, Any]]:
    """The mates failing after the call, each marked ``new`` unless it failed before.

    Returns:
        list[dict[str, Any]]: ``mate``, ``type``, ``code_name``,
        ``severity``, ``error`` (the cause, from ``rebuild_diagnostics``) and
        ``new``.
    """
    was = {m.name for m in before if m.failing}
    errors = []
    for mate in after:
        if not mate.failing:
            continue
        said = explain(
            RawRebuildIssue(
                feature=mate.name,
                type=mate.type,
                code=mate.code,
                is_warning=mate.is_warning,
            )
        )
        errors.append(
            {
                "mate": mate.name,
                "type": mate.type,
                "code_name": said["code_name"],
                "severity": said["severity"],
                "error": said["description"],
                "new": mate.name not in was,
            }
        )
    return errors


def removed_mates(before: Sequence[MateState], after: Sequence[MateState]) -> list[str]:
    """The mates there before the call and gone after it."""
    names = {m.name for m in after}
    return [m.name for m in before if m.name not in names]


# ---- COM ---------------------------------------------------------------------------


def components(adapter: Any, assembly: Any) -> list[tuple[str, str, Any]]:
    """The assembly's top-level components as ``(name, file, IComponent2)``.

    Raises:
        RuntimeError: The components can't be read.
    """
    raw = _attempt(adapter, lambda: assembly.GetComponents(True))
    if not isinstance(raw, (list, tuple)):
        raise RuntimeError("The assembly's components can't be read.")
    rows = []
    for item in raw:
        name = _attempt(
            adapter, lambda c=item: raw_dispatch.call(c, "IComponent2", "Name2")
        )
        path = _attempt(
            adapter, lambda c=item: raw_dispatch.call(c, "IComponent2", "GetPathName")
        )
        if name:
            rows.append((str(name), str(path or ""), item))
    return rows


def _children(adapter: Any, feature: Any) -> list[Any]:
    found: list[Any] = []
    child = _attempt(adapter, lambda: feature.GetFirstSubFeature())
    while child is not None and len(found) < _MAX_FEATURES:
        _flag(adapter, child, *_FEATURE_MEMBERS)
        found.append(child)
        child = _attempt(adapter, lambda c=child: c.GetNextSubFeature())
    return found


def _mate_state(adapter: Any, mate: Any, kind: str) -> MateState:
    from .io import _byref_bool

    warning = _byref_bool()
    code = _attempt(adapter, lambda: mate.GetErrorCode2(warning), 0)
    return MateState(
        name=str(_attempt(adapter, lambda: mate.Name, "") or ""),
        type=kind,
        code=int(code) if isinstance(code, int | float) else 0,
        is_warning=bool(getattr(warning, "value", False)),
        suppressed=bool(_attempt(adapter, lambda: mate.IsSuppressed(), False)),
    )


def mate_states(adapter: Any, model: Any) -> list[MateState]:
    """Every mate under the assembly's ``MateGroup``, with its error state."""
    feature = _attempt(adapter, lambda: model.FirstFeature())
    guard = 0
    while feature is not None and guard < _MAX_FEATURES:
        guard += 1
        _flag(adapter, feature, *_FEATURE_MEMBERS)
        if _attempt(adapter, lambda f=feature: f.GetTypeName2(), "") == "MateGroup":
            states = []
            for child in _children(adapter, feature):
                kind = str(
                    _attempt(adapter, lambda c=child: c.GetTypeName2(), "") or ""
                )
                members = (
                    _children(adapter, child) if kind.endswith("Folder") else [child]
                )
                for mate in members:
                    mate_kind = str(
                        _attempt(adapter, lambda m=mate: m.GetTypeName2(), "") or ""
                    )
                    if mate_kind.startswith("Mate"):
                        states.append(_mate_state(adapter, mate, mate_kind))
            return states
        feature = _attempt(adapter, lambda f=feature: f.GetNextFeature())
    return []


def _box_mm(adapter: Any, component: Any) -> list[float] | None:
    """``IComponent2.GetBox(False, False)`` in mm, as SolidWorks reports it."""
    box = _attempt(adapter, lambda: component.GetBox(False, False))
    if not isinstance(box, (list, tuple)) or len(box) != 6:
        return None
    try:
        return [round(float(v) * 1000.0, 4) + 0.0 for v in box]
    except (TypeError, ValueError):
        return None


def describe_component(adapter: Any, name: str, path: str, item: Any) -> dict[str, Any]:
    """A component's ``name``, ``file_path``, ``configuration``, ``placement`` and ``bounding_box_mm``."""
    from . import placement
    from .io import _as_com

    component = _as_com(adapter, item, "IComponent2") or item
    configuration = _attempt(adapter, lambda: component.ReferencedConfiguration)
    return {
        "name": name,
        "file_path": path,
        "configuration": str(configuration) if configuration else None,
        "placement": placement.read(adapter, component),
        "bounding_box_mm": _box_mm(adapter, component),
    }


def _load(adapter: Any, path: str) -> None:
    """Load the new file silently (``OpenDoc6``), as ``insert_component`` does."""
    from .io import _byref_int

    app = adapter.swApp
    kind = 2 if path.lower().endswith(".sldasm") else 1
    opened = _attempt(
        adapter,
        lambda: app.OpenDoc6(path, kind, _OPEN_SILENT, "", _byref_int(), _byref_int()),
    )
    if not opened:
        raise RuntimeError(
            f"SolidWorks could not load {path} (OpenDoc6 returned nothing), so "
            "nothing was replaced."
        )


def _back_to(adapter: Any, model: Any) -> None:
    """Make the assembly the active document again, with no rebuild prompt."""
    from .io import activate_doc

    title = _attempt(
        adapter, lambda: _sw_type_info.flagged(model, "IModelDoc2").GetTitle()
    )
    if (
        not title
        or activate_doc(adapter, adapter.swApp, str(title), document=model) is None
    ):
        raise RuntimeError(
            "The assembly could not be made active again after loading the new "
            "file, so nothing was replaced; call activate_document with the "
            "assembly, then retry."
        )


def _select_alone(adapter: Any, model: Any, component: Any, name: str) -> None:
    clear_selection(adapter, model)
    data = _attempt(
        adapter,
        lambda: _sw_type_info.flagged(
            model.SelectionManager, "ISelectionMgr"
        ).CreateSelectData(),
    )
    if not _attempt(adapter, lambda: component.Select4(False, data, False), False):
        raise RuntimeError(f"{name} could not be selected, so nothing was replaced.")


def replace(
    adapter: Any,
    component: str,
    path: str,
    configuration: str | None = None,
    all_instances: bool = False,
    reattach_mates: bool = True,
) -> dict[str, Any]:
    """Replace ``component`` of the active assembly with the file at ``path``.

    Returns:
        dict[str, Any]: ``replaced``, ``component`` (the first new one, see
        :func:`describe_component`), ``new_components``,
        ``bounding_box_before_mm``, ``mate_errors``, ``mates_removed``,
        ``mates`` (counts before and after), ``saved`` (False) and ``note``.

    Raises:
        LookupError: ``component`` isn't a top-level component.
        ValueError: It already uses ``path``.
        RuntimeError: The file won't load, the assembly won't come back, the
            component won't select, or no new component holds ``path``.
    """
    from .io import _as_com

    model = adapter.currentModel
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    before = components(adapter, assembly)
    target = next((row for row in before if row[0] == component), None)
    if target is None:
        raise LookupError(
            f"Component(s) not found: {component}. The assembly holds: "
            f"{', '.join(n for n, _p, _c in before) or 'nothing'} (list_components "
            "names them)."
        )
    if same_path(target[1], path):
        raise ValueError(
            f"Invalid request: {component} already uses {os.path.basename(path)}; "
            "give another file."
        )
    old = _as_com(adapter, target[2], "IComponent2") or target[2]
    box_before = _box_mm(adapter, old)
    mates_before = mate_states(adapter, model)

    _load(adapter, path)
    _back_to(adapter, model)
    _select_alone(adapter, model, old, component)
    answer = assembly.ReplaceComponents2(
        path,
        configuration or "",
        bool(all_instances),
        MANUALLY_SELECT if configuration else MATCH_NAME,
        bool(reattach_mates),
    )
    clear_selection(adapter, model)
    _attempt(adapter, lambda: model.EditRebuild3())

    after = components(adapter, assembly)
    pairs_before = [(n, p) for n, p, _c in before]
    pairs_after = [(n, p) for n, p, _c in after]
    made = new_components(pairs_before, pairs_after, path)
    if not made:
        raise RuntimeError(
            f"SolidWorks did not replace {component} with {os.path.basename(path)} "
            f"(ReplaceComponents2 returned {answer!r}); the assembly holds: "
            f"{', '.join(n for n, _p in pairs_after) or 'nothing'}."
        )
    by_name = {n: (p, c) for n, p, c in after}
    described = [describe_component(adapter, n, *by_name[n]) for n in made]
    mates_after = mate_states(adapter, model)
    return {
        "replaced": replaced(pairs_before, pairs_after),
        "component": described[0],
        "new_components": made,
        "bounding_box_before_mm": box_before,
        "mate_errors": mate_errors(mates_before, mates_after),
        "mates_removed": removed_mates(mates_before, mates_after),
        "mates": {"before": len(mates_before), "after": len(mates_after)},
        "saved": False,
        "note": NOT_SAVED_NOTE,
    }


class SolidWorksComponentReplaceMixin:
    """``replace_component`` on ``PyWin32Adapter``."""

    async def replace_component(
        self,
        component: str,
        file_path: str,
        configuration: str | None = None,
        all_instances: bool = False,
        reattach_mates: bool = True,
    ) -> Any:
        """Replace a top-level component of the active assembly with another file.

        Refuses before SolidWorks is called: a name with ``/``, a file that
        isn't a part or assembly or isn't there, a document that isn't an
        assembly. When SolidWorks showed a dialog (the watchdog cancelled
        it), the error says whether the component is still there.

        Returns:
            AdapterResult[dict[str, Any]]: See :func:`replace`.
        """
        from ..base import AdapterResult, AdapterResultStatus
        from .io import _dialog_of, _doc_type

        def refused(error: str) -> Any:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=error)

        problem = request_problem(component, file_path)
        if problem is not None:
            return refused(problem)
        if not getattr(self, "currentModel", None):
            return refused("No active model")
        doc_type = _doc_type(self)
        if doc_type != 2:
            kind = {1: "a part", 3: "a drawing"}.get(doc_type or 0, "not one")
            return refused(
                f"replace_component requires an assembly document (the active "
                f"document is {kind})."
            )
        path = os.path.abspath(file_path.strip())
        if not os.path.isfile(path):
            return refused(f"Component file not found: {file_path}")
        name = component.strip()
        result = self._handle_com_operation(  # type: ignore[attr-defined]
            "replace_component",
            lambda: replace(
                self, name, path, configuration, all_instances, reattach_mates
            ),
        )
        if result.is_success:
            return result
        result.error = strip_op_prefix(result.error, "replace_component")
        if _dialog_of(result) is not None:
            listed = await self.list_components()  # type: ignore[attr-defined]
            if listed.is_success:
                names = [str(n) for n in listed.data or []]
                state = (
                    "is still there, so it was not replaced"
                    if name in names
                    else "is gone, so the replace may have happened"
                )
                result.error = (
                    f"{result.error} After the dialog the assembly holds "
                    f"{', '.join(names) or 'nothing'}: {name} {state}."
                )
        return result
