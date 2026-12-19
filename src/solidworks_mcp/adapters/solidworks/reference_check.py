"""Opening a document whose references are missing or on hosts that don't answer.

In the GlauCO session (2026-12-19) references on an unreachable UNC share
made ``open_model`` stall about 220 s per call, and an assembly with two such
parts took 870 s to open while SolidWorks searched for them. So
``open_model`` first reads what the file references and asks each network
host whether it answers (:func:`check`), before SolidWorks touches anything:

* :func:`check` walks the saved references (``references.walk_references``:
  ``GetDocumentDependencies2`` a document at a time, down through
  sub-assemblies, never looking at a file on a host that doesn't answer). A
  reference is *missing* when its file isn't there, *unreachable* when its
  host didn't answer; one whose file name sits beside the document that
  references it is neither (SolidWorks' search finds it there). The folders
  SolidWorks searches first (``GetSearchFolders``, when "Search file
  locations for external references", ``swUseFolderSearchRules``, is on)
  are asked too: SolidWorks looks in them for every reference.
* :func:`refusal`: with unreachable references or search folders and no
  choice made, nothing is opened; the error lists them and names the two
  choices, ``missing_references: "skip"`` or ``"search"`` (wait for it).
* :func:`open_skipping` (``"skip"``) opens it without looking for them. For
  that open, "Search file locations for external references" is off and
  "Load referenced documents" (``swLoadExternalReferences``) is None; both
  are put back after, whatever happens (:func:`references_off`). Then:

  - an assembly opens in Large Design Review (``OpenDoc7`` with
    ``IDocumentSpecification.ViewOnly``: nothing loaded), its components
    whose files are there are selected (``IComponent2.Select4``) and loaded
    (``IAssemblyDoc.SelectiveOpen(True, False)``); the others stay unloaded
    and are listed (``not_loaded``, each with why);
  - a drawing opens in detailing mode (``IDocumentSpecification.DetailingMode``:
    its views without their models);
  - a part opens as usual, its external references not loaded.

The API calls of :func:`open_skipping` are from the SolidWorks 2026 API help
and the type library; they are not yet checked live
(``tests/scripts/probe_glauco_findings.py``).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from loguru import logger

from ...utils import share_hosts
from .com_utils import as_list
from .com_utils import attempt as _attempt
from .com_utils import flag as _flag
from .references import normalize, walk_references

#: ``swUserPreferenceToggle_e.swUseFolderSearchRules``: "Search file locations
#: for external references".
SEARCH_FILE_LOCATIONS = 0
#: ``swUserPreferenceIntegerValue_e.swLoadExternalReferences`` and its
#: ``swLoadExternalReferences_e.swLoadExternalReferences_None``.
LOAD_EXTERNAL_REFERENCES = 82
LOAD_NONE = 2
#: ``swSearchFolderTypes_e.swDocumentType``.
DOCUMENT_FOLDERS = 0
#: ``swDocumentTypes_e``.
DOC_ASSEMBLY = 2
DOC_DRAWING = 3

#: ``open_model``'s ``missing_references`` choices.
CHOICES = ("skip", "search")


def _assembly(path: str) -> bool:
    return path.lower().endswith(".sldasm")


def _found_beside(path: str, referencing: str) -> bool:
    """Whether ``path``'s file name is in the referencing document's folder."""
    beside = os.path.join(
        os.path.dirname(os.path.abspath(referencing)), os.path.basename(path)
    )
    return os.path.isfile(beside)


def _dead_search_folders(adapter: Any) -> list[str]:
    """The folders SolidWorks searches first whose host doesn't answer.

    Only when "Search file locations for external references" is on: off,
    SolidWorks ignores them (``GetSearchFolders`` API help).
    """
    app = adapter.swApp
    _flag(adapter, app, "GetUserPreferenceToggle", "GetSearchFolders")
    if (
        _attempt(adapter, lambda: app.GetUserPreferenceToggle(SEARCH_FILE_LOCATIONS))
        is not True
    ):
        return []
    raw = _attempt(adapter, lambda: app.GetSearchFolders(DOCUMENT_FOLDERS))
    folders = [f.strip() for f in str(raw or "").split(";") if f.strip()]
    dead = share_hosts.unreachable(folders)
    return [folder for folder in folders if folder in dead]


def check(adapter: Any, path: str) -> dict[str, Any]:
    """What opening ``path`` would make SolidWorks look for, and fail to find.

    Args:
        adapter: A connected adapter, on the COM thread.
        path: The document (on a host that answers).

    Returns:
        dict[str, Any]: ``references`` (how many were read), ``missing``
        and ``unreachable`` (each ``name``, ``path``, ``referenced_by``; an
        unreachable one its ``host`` too), ``unreachable_hosts``,
        ``holds_missing`` (the sub-assemblies that hold one of those, at any
        depth), ``search_folders_unreachable`` and ``seconds``.
    """
    started = time.monotonic()
    walked = walk_references(adapter, path, _assembly)
    dead: dict[str, str] = walked["unreachable"]
    missing: list[dict[str, Any]] = []
    unreachable: list[dict[str, Any]] = []
    for name, ref, parent in walked["references"]:
        if _found_beside(ref, parent):
            continue
        entry = {"name": name, "path": ref, "referenced_by": parent}
        if ref in dead:
            unreachable.append({**entry, "host": dead[ref]})
        elif not os.path.isfile(ref):
            missing.append(entry)
    parent_of = {normalize(ref): parent for _n, ref, parent in walked["references"]}
    root = normalize(path)
    holders: list[str] = []
    for entry in [*missing, *unreachable]:
        holder = entry["referenced_by"]
        while normalize(holder) != root and holder not in holders:
            holders.append(holder)
            holder = parent_of.get(normalize(holder), path)
    return {
        "references": len(walked["references"]),
        "missing": missing,
        "unreachable": unreachable,
        "unreachable_hosts": sorted({e["host"] for e in unreachable}),
        "holds_missing": holders,
        # Searched only for references: a file with none waits on nothing.
        "search_folders_unreachable": (
            _dead_search_folders(adapter) if walked["references"] else []
        ),
        "seconds": round(time.monotonic() - started, 3),
    }


def stalls(found: dict[str, Any]) -> bool:
    """Whether SolidWorks would wait on a host that doesn't answer."""
    return bool(found["unreachable"] or found["search_folders_unreachable"])


def refusal(found: dict[str, Any], choice: str | None) -> str | None:
    """Why the open is refused (nothing done), or None when it goes ahead.

    It is refused only when no choice was made and SolidWorks would wait on
    a host that doesn't answer.
    """
    if choice is not None or not stalls(found):
        return None
    parts = []
    if found["unreachable"]:
        hosts = ", ".join(f"\\\\{h}" for h in found["unreachable_hosts"])
        parts.append(
            f"{len(found['unreachable'])} file(s) it references are on {hosts}"
        )
    if found["search_folders_unreachable"]:
        parts.append(
            "the folders SolidWorks searches first for referenced files "
            f"({'; '.join(found['search_folders_unreachable'])}) are on hosts"
        )
    return (
        f"Nothing was opened: {' and '.join(parts)}, which didn't answer within "
        f"{share_hosts.timeout():g} s. SolidWorks would wait on each one, about "
        "220 s a file (data.reference_check lists them). Call again with "
        "missing_references 'skip' to open it without them, or 'search' to "
        "let SolidWorks look and wait."
    )


@dataclass(frozen=True)
class Refused:
    """An open :func:`refusal` stopped, with what :func:`check` found."""

    message: str
    found: dict[str, Any]


@contextmanager
def references_off(adapter: Any) -> Iterator[dict[str, Any]]:
    """SolidWorks' reference search and loading off for one open, the user's after.

    "Search file locations for external references" off and "Load
    referenced documents" None while the block runs, each put back in the
    ``finally`` when it was changed. A setting that can't be read is left
    alone.

    Yields:
        dict[str, Any]: What was changed: ``search_file_locations`` and
        ``load_referenced_documents``, each the user's value.
    """
    app = adapter.swApp
    _flag(
        adapter,
        app,
        "GetUserPreferenceToggle",
        "SetUserPreferenceToggle",
        "GetUserPreferenceIntegerValue",
        "SetUserPreferenceIntegerValue",
    )
    changed: dict[str, Any] = {}
    search = _attempt(
        adapter, lambda: app.GetUserPreferenceToggle(SEARCH_FILE_LOCATIONS)
    )
    # SetUserPreferenceToggle returns nothing (VT_VOID): only an exception
    # says it failed. SetUserPreferenceIntegerValue says so with False.
    if search is True and _attempt(
        adapter,
        lambda: app.SetUserPreferenceToggle(SEARCH_FILE_LOCATIONS, False) or True,
        False,
    ):
        changed["search_file_locations"] = True
    load = _attempt(
        adapter, lambda: app.GetUserPreferenceIntegerValue(LOAD_EXTERNAL_REFERENCES)
    )
    if (
        isinstance(load, int)
        and load != LOAD_NONE
        and _attempt(
            adapter,
            lambda: app.SetUserPreferenceIntegerValue(
                LOAD_EXTERNAL_REFERENCES, LOAD_NONE
            ),
            False,
        )
        is not False
    ):
        changed["load_referenced_documents"] = load
    try:
        yield changed
    finally:
        if "search_file_locations" in changed:
            _restore(
                adapter,
                lambda: app.SetUserPreferenceToggle(SEARCH_FILE_LOCATIONS, True),
                "Search file locations for external references",
            )
        if "load_referenced_documents" in changed:
            _restore(
                adapter,
                lambda: app.SetUserPreferenceIntegerValue(
                    LOAD_EXTERNAL_REFERENCES, changed["load_referenced_documents"]
                ),
                "Load referenced documents",
            )


def _restore(adapter: Any, put_back: Callable[[], Any], option: str) -> None:
    """Put one setting back; say so in the log when SolidWorks won't."""
    _, error = adapter._attempt_with_error(put_back)
    if error is not None:
        logger.warning(
            f"Could not put the SolidWorks option '{option}' back after an open "
            f"that skipped missing references: {error}. Tools > Options > System "
            "Options > External References has it."
        )


def _open_specified(
    adapter: Any, path: str, doc_type: int, read_only: bool, **flags: bool
) -> Any:
    """``OpenDoc7`` with an ``IDocumentSpecification``: silent, plus ``flags``.

    Raises:
        RuntimeError: SolidWorks gave no specification, or opened nothing.
    """
    app = adapter.swApp
    _flag(adapter, app, "GetOpenDocSpec", "OpenDoc7")
    spec = app.GetOpenDocSpec(path)
    if spec is None:
        raise RuntimeError(f"SolidWorks gave no document specification for {path}")
    spec.DocumentType = doc_type
    spec.Silent = True
    spec.ReadOnly = bool(read_only)
    for name, value in flags.items():
        setattr(spec, name, value)
    model = app.OpenDoc7(spec)
    if not model:
        error = _attempt(adapter, lambda: spec.Error)
        raise RuntimeError(
            f"Failed to open model: {path} (OpenDoc7 gave nothing, error {error})"
        )
    return model


def _blocked(found: dict[str, Any]) -> dict[str, str]:
    """Normalized path -> why its component isn't loaded.

    A missing file is ``missing``, one on a host that didn't answer
    ``host_unreachable``, and a sub-assembly that holds either, at any
    depth, ``holds_missing`` (loading it would look for them).
    """
    blocked = {normalize(e["path"]): "missing" for e in found["missing"]}
    blocked.update(
        {normalize(e["path"]): "host_unreachable" for e in found["unreachable"]}
    )
    for holder in found["holds_missing"]:
        blocked.setdefault(normalize(holder), "holds_missing")
    return blocked


def _load_present(adapter: Any, model: Any, found: dict[str, Any]) -> dict[str, Any]:
    """Load an assembly's components whose files are there (Large Design Review).

    Returns:
        dict[str, Any]: ``loaded`` (components selected for loading),
        ``selective_open`` (what ``SelectiveOpen`` returned, None when
        nothing was selected) and ``not_loaded`` (``component``, ``path``,
        ``reason``).
    """
    from .features import _null_callout
    from .inspection import _plain_dispatch

    _flag(adapter, model, "GetComponents", "SelectiveOpen", "ClearSelection2")
    blocked = _blocked(found)
    chosen: list[Any] = []
    not_loaded: list[dict[str, Any]] = []
    for raw in as_list(_attempt(adapter, lambda: model.GetComponents(False))):
        # Two members are read: flag those, not all of IComponent2 (~27 ms).
        component = _plain_dispatch(adapter, raw)
        _flag(adapter, component, "GetPathName", "Select4")
        path = str(_attempt(adapter, lambda c=component: c.GetPathName()) or "")
        name = str(_attempt(adapter, lambda c=component: c.Name2) or "")
        reason = blocked.get(normalize(path)) if path else None
        if reason:
            not_loaded.append({"component": name, "path": path, "reason": reason})
            continue
        chosen.append(component)
    selected = [
        c
        for c in chosen
        if _attempt(adapter, lambda c=c: c.Select4(True, _null_callout(), False))
    ]
    opened = (
        _attempt(adapter, lambda: model.SelectiveOpen(True, False))
        if selected
        else None
    )
    _attempt(adapter, lambda: model.ClearSelection2(True))
    return {
        "loaded": len(selected),
        "selective_open": opened,
        "not_loaded": not_loaded,
    }


def open_skipping(
    adapter: Any,
    path: str,
    doc_type: int,
    read_only: bool,
    found: dict[str, Any],
    plain_open: Callable[[], Any],
) -> tuple[Any, dict[str, Any]]:
    """Open ``path`` without SolidWorks looking for what :func:`check` found.

    Args:
        adapter: A connected adapter, on the COM thread.
        path: The document.
        doc_type: Its ``swDocumentTypes_e``.
        read_only: Open it read-only.
        found: :func:`check`'s result.
        plain_open: The usual open (``OpenDoc6``), for a part, or when only
            the search folders were the trouble.

    Returns:
        tuple[Any, dict[str, Any]]: The document, and how it was opened:
        ``mode`` (``normal``, ``large_design_review`` or ``detailing``),
        ``settings_changed`` (the user's values, put back) and, for an
        assembly, :func:`_load_present`'s ``loaded``, ``selective_open``
        and ``not_loaded``; for a drawing, ``not_loaded`` lists every
        model, none being loaded.
    """
    absent = bool(found["missing"] or found["unreachable"])
    with references_off(adapter) as changed:
        if doc_type == DOC_ASSEMBLY and absent:
            model = _open_specified(adapter, path, doc_type, read_only, ViewOnly=True)
            outcome: dict[str, Any] = {
                "mode": "large_design_review",
                **_load_present(adapter, model, found),
            }
        elif doc_type == DOC_DRAWING and absent:
            model = _open_specified(
                adapter, path, doc_type, read_only, DetailingMode=True
            )
            outcome = {
                "mode": "detailing",
                "models_loaded": False,
                "not_loaded": [
                    {"path": e["path"], "reason": reason}
                    for reason, entries in (
                        ("missing", found["missing"]),
                        ("host_unreachable", found["unreachable"]),
                    )
                    for e in entries
                ],
            }
        else:
            model = plain_open()
            outcome = {"mode": "normal"}
    outcome["settings_changed"] = changed
    return model, outcome
