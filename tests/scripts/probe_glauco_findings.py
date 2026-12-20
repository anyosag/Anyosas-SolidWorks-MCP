"""Check the GlauCO session's findings live: units, depth 0, terse pictures, references.

The GlauCO session's read-only pass over 63 old files (2026-12-19) found:

* a Thread feature's (``SweepThread``) D5, 3 revolutions, read as 3000 "mm"
  (``io.dimension_kind``);
* ``list_features`` with ``max_assembly_depth: 0`` walking the components;
* ``export_image`` steps of ``execute_workflow`` summaries about 250 tokens
  each, the path and sizes twice;
* ``close_model`` with ``close_leftovers`` leaving an assembly's parts open
  when they had windows of their own;
* references on an unreachable UNC share stalling ``list_references`` and
  ``open_model`` about 220 s a call, and an assembly with two missing parts
  taking 870 s to open (``utils.share_hosts``, ``reference_check``).

Checks, in order (``--only`` takes these names, comma-separated):

``thread_units``
    A rod (radius 5, 20 long) with an M10x1.5 thread 6 mm long. Every
    dimension ``get_feature_definition`` gives for the thread is read raw too
    (``IDimension.GetType``, ``IDisplayDimension.GetType``, ``Value``,
    ``SystemValue``): none reads 1000 mm or more, and a nonzero one whose
    ``Value`` is its ``SystemValue`` (a type ``GetType`` doesn't call an angle
    or a count) has no unit. ``create_thread`` makes a blind thread, which has
    no revolutions dimension, so the probe then sets the thread to end after
    2.25 revolutions (raw ``IThreadFeatureData.EndCondition`` and
    ``Revolutions``) and expects 2.25 back with no unit. With
    ``--thread-part``, a copy of that file (an old part with a SweepThread
    whose D5 is its revolutions) is opened read-only and each SweepThread's D5
    must come back with no unit.
``depth_zero``
    An assembly of two blocks: ``list_features`` with depth 0 lists the
    assembly's own tree only, depth 1 its components' features too.
``image_summary``
    Two ``export_image`` steps (``inline: false``) in one ``execute_workflow``:
    each summary step holds its message, the check's verdict and its time.
``close_leftovers``
    An assembly of two blocks; one part activated by itself (so it gets a
    window), the assembly activated again and closed with ``close_leftovers``:
    both parts close with it.
``unc_precheck``
    No SolidWorks: 192.0.2.1 (TEST-NET-1, RFC 5737, where nothing answers)
    doesn't answer on its SMB port within 1 s.
``missing_reference``
    An assembly of Lid and Base, closed; Lid moved into a subfolder under
    another name, so the reference is missing. ``list_references`` names it;
    ``open_model`` (no choice) opens it, SolidWorks searching, with
    ``references.missing``; ``open_model`` with ``missing_references: "skip"``
    opens it in Large Design Review, loads Base, lists Lid as not loaded, and
    leaves the two SolidWorks options it turned off as they were. Both opens
    are timed.
``unc_reference``
    Only with ``--unc``: the same assembly's Lid reference repointed (on the
    closed file, ``ReplaceReferencedDocument``) to
    ``\\\\192.0.2.1\\glauco-probe\\Lid.SLDPRT``. ``list_references`` and
    ``open_model`` answer in seconds (the open refused, ``host_unreachable``);
    ``open_model`` with ``skip`` opens it without waiting. If the skip
    doesn't keep SolidWorks off that path, this open waits minutes.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes or opens is under the run folder with
the ``GlaucoProbe_`` prefix, and only those are closed (nothing of the
user's is saved) and deleted. ``--thread-part`` is only read: a copy is
opened. It drives SolidWorks only with ``--live``; ``--dry-run`` runs the
checks on ``MockSolidWorksAdapter``.

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_findings.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_findings.py --live --only thread_units --thread-part <old part with a SweepThread>
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_findings.py --live --only unc_reference --unc
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_findings.py --dry-run
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import (
    equations,
    features,
    loaded_documents,
    reference_check,
    references,
)
from solidworks_mcp.adapters.solidworks import io as sw_io
from solidworks_mcp.tools import automation
from solidworks_mcp.utils import share_hosts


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
Skip = speed.Skip

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_probe"
PREFIX = "GlaucoProbe_"
TAG = "glauco-probe"

#: ``--thread-part`` and ``--unc``, set by :func:`main`.
TARGET: dict[str, Any] = {"thread_part": None, "unc": False}

#: TEST-NET-1 (RFC 5737): an address where nothing answers.
DEAD_HOST = "192.0.2.1"
DEAD_LID = rf"\\{DEAD_HOST}\glauco-probe\Lid.SLDPRT"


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
        for k in (
            "status",
            "message",
            "error_type",
            "warning",
            "server_time_s",
            "execution_time",
        )
        if k in reply
    }


# ---- thread_units -------------------------------------------------------------------


def _raw_dimensions(adapter: Any, feature_name: str) -> list[dict[str, Any]]:
    """Each display dimension of a feature, read raw: types and both values."""
    model = adapter.currentModel
    feature = model.FeatureByName(feature_name)
    if feature is None:
        return []
    found = []
    sw_io._sw_type_info.flag_members(
        feature, "GetFirstDisplayDimension", "GetNextDisplayDimension"
    )
    display = feature.GetFirstDisplayDimension()
    while display is not None and len(found) < 50:
        sw_io._sw_type_info.flag_members(display, "GetDimension2", "GetType")
        dimension = display.GetDimension2(0)
        row: dict[str, Any] = {"display_type": adapter._attempt(display.GetType)}
        if dimension is not None:
            dimension = sw_io._sw_type_info.flagged(dimension, "IDimension")
            row.update(
                name=adapter._attempt(lambda d=dimension: d.FullName),
                param_type=adapter._attempt(dimension.GetType),
                value=adapter._attempt(lambda d=dimension: d.Value),
                system_value=adapter._attempt(lambda d=dimension: d.SystemValue),
                kind=sw_io.dimension_kind(adapter, dimension, display),
            )
        found.append(row)
        display = feature.GetNextDisplayDimension(display)
    return found


def _plain_number(row: dict[str, Any]) -> bool:
    """Whether a raw row is one the rule makes a ``number``: a type GetType
    doesn't call an angle or a count, and a nonzero Value equal to its
    SystemValue. A zero is no evidence: an angle and a length of 0 read 0 in
    both (D1 and D8 of the first live run, 2026-12-19, angles at 0).
    """
    a, b = row.get("value"), row.get("system_value")
    return (
        row.get("param_type") not in (1, 2)
        and speed._number(a)
        and speed._number(b)
        and b != 0
        and abs(a - b) <= 1e-9 * max(abs(b), 1)
    )


#: ``swThreadEndCondition_e.swThreadEndCondition_Revolutions``.
THREAD_END_REVOLUTIONS = 1
#: The turns the thread is set to: GlauCO's threads had 2, 2.25 and 3.
TURNS = 2.25


def _thread_by_revolutions(adapter: Any, name: str, turns: float) -> dict[str, Any]:
    """Make a thread end after ``turns`` revolutions; what SolidWorks read back.

    ``create_thread`` makes a blind thread (``BlindDepth``), which has no
    revolutions dimension (the first live run: D8, D7, D6, D4, D1); GlauCO's
    D5 belonged to threads ended by revolutions. Raw COM on the probe's own
    thread: ``IThreadFeatureData.EndCondition`` and ``Revolutions`` inside
    ``AccessSelections`` / ``ModifyDefinition``.
    """
    null = features._null_callout()
    model = adapter.currentModel
    feature = model.FeatureByName(name)
    sw_io._sw_type_info.flag_members(feature, "GetDefinition", "ModifyDefinition")
    data = feature.GetDefinition()
    sw_io._sw_type_info.flag_members(data, "AccessSelections", "ReleaseSelectionAccess")
    accessed = data.AccessSelections(model, null)
    data.EndCondition = THREAD_END_REVOLUTIONS
    data.Revolutions = float(turns)
    modified = feature.ModifyDefinition(data, model, null)
    if not modified:
        adapter._attempt(data.ReleaseSelectionAccess)
    adapter._attempt(model.EditRebuild3)
    after = model.FeatureByName(name)
    sw_io._sw_type_info.flag_members(after, "GetDefinition")
    read = after.GetDefinition()
    return {
        "accessed": accessed,
        "modified": modified,
        "end_condition": adapter._attempt(lambda: read.EndCondition),
        "revolutions": adapter._attempt(lambda: read.Revolutions),
    }


def _document_unit(adapter: Any) -> Any:
    return equations.document_units(adapter, adapter.currentModel)


async def _thread_dimensions(p: Any, r: Any, name: str, label: str) -> list[Any]:
    """The thread's dimensions as the tool gives them, checked; the raw rows live."""
    definition = await p.ok("get_feature_definition", {"name": name})
    dims = (definition.get("data") or definition).get("dimensions") or []
    r.measure(f"{label}.type", _find(definition, "type"))
    r.measure(f"{label}.dimensions", dims)
    r.expect(
        f"{label}: no dimension reads 1000 mm or more",
        all(
            not (d.get("units") == "mm" and speed._number(d.get("value")))
            or abs(d["value"]) < 1000
            for d in dims
        ),
        dims,
    )
    if not p.live:
        return dims
    raw = p.raw(f"{label}_dimensions", lambda: _raw_dimensions(p.adapter, name))
    r.measure(f"{label}.raw", raw)
    plain = [row for row in raw if _plain_number(row)]
    r.expect(
        f"{label}: a nonzero dimension whose Value is its SystemValue has no unit",
        all(row["kind"][1] is None for row in plain) if plain else None,
        plain,
    )
    return dims


async def check_thread_units(p: Any, r: Any) -> None:
    await p.new_part("thread")
    await speed._cylinder(p, 0.0, 0.0, 5.0, 20.0)
    made = await p.ok(
        "create_thread",
        {"size": "M10x1.5", "edge_point": [5.0, 0.0, 20.0], "length_mm": 6.0},
    )
    name = str(_find(made, "feature") or _find(made, "name"))
    r.measure("thread", _brief(made))
    if p.live:
        r.measure(
            "document_unit", p.raw("document_unit", lambda: _document_unit(p.adapter))
        )
    await _thread_dimensions(p, r, name, "blind")
    if p.live:
        changed = p.adapter._handle_com_operation(
            "probe_thread_by_revolutions",
            lambda: _thread_by_revolutions(p.adapter, name, TURNS),
        )
        r.measure(
            "by_revolutions", changed.data if changed.is_success else changed.error
        )
        made_by_turns = changed.is_success and (changed.data or {}).get("modified")
        r.expect(
            f"the thread was set to end after {TURNS} revolutions",
            bool(made_by_turns),
            changed.data if changed.is_success else changed.error,
        )
        if made_by_turns:
            dims = await _thread_dimensions(p, r, name, "turns")
            turns = [
                d
                for d in dims
                if speed._number(d.get("value")) and abs(d["value"] - TURNS) < 1e-6
            ]
            r.expect(
                f"the {TURNS} revolutions come back as {TURNS} with no unit",
                bool(turns) and all(d.get("units") is None for d in turns),
                turns or dims,
            )
    source = TARGET["thread_part"]
    if source is None:
        r.note("no --thread-part: the old SweepThread's D5 wasn't read")
        return
    p.require_live("thread_units --thread-part")
    copy = p.file("ThreadCopy", Path(source).suffix)
    shutil.copy2(source, copy)
    opened = await p.ok(
        "open_model",
        {"file_path": str(copy), "read_only": True, "missing_references": "skip"},
    )
    title = (opened.get("model") or {}).get("title")
    if title:
        p.created.add(str(title))
    listed = await p.ok("list_features", {"types": ["SweepThread"]})
    threads = [str(row.get("name")) for row in listed.get("features") or []]
    r.measure("old_threads", threads)
    for thread in threads:
        read = await p.ok("get_feature_definition", {"name": thread})
        found = (read.get("data") or read).get("dimensions") or []
        d5 = [d for d in found if str(d.get("name", "")).startswith("D5@")]
        r.measure(f"old.{thread}", found)
        r.expect(
            f"{thread}: D5 is a number with no unit",
            bool(d5) and all(d.get("units") is None for d in d5),
            d5,
        )
        raw = p.raw(f"raw_{thread}", lambda t=thread: _raw_dimensions(p.adapter, t))
        r.measure(f"old.{thread}.raw", raw)


# ---- depth_zero, close_leftovers ----------------------------------------------------


async def _two_blocks(p: Any, names: tuple[str, str] = ("Lid", "Base")) -> list[Path]:
    """Two blocks, each saved and closed; their files."""
    paths = []
    for index, label in enumerate(names):
        paths.append(await p.new_part(label))
        await speed.block(p, 0.0, 0.0, 30.0, 20.0, 5.0 + index)
        await p.save_in_place()
        await p.ok("close_model", {})
    return paths


async def _assembly_of(p: Any, label: str, parts: list[Path]) -> tuple[Path, list[str]]:
    """An assembly of ``parts`` side by side, saved; its file and components."""
    path = await p.new_assembly(label)
    names = []
    for index, part in enumerate(parts):
        placed = await p.ok(
            "insert_component",
            {"file_path": str(part), "x": 50.0 * index, "y": 0.0, "z": 0.0},
        )
        names.append(str(_find(placed, "component") or part.stem))
    await p.save_in_place()
    return path, names


async def check_depth_zero(p: Any, r: Any) -> None:
    parts = await _two_blocks(p, ("DepthA", "DepthB"))
    await _assembly_of(p, "Depth", parts)
    own = await p.ok("list_features", {"max_assembly_depth": 0, "limit": 500})
    deep = await p.ok("list_features", {"max_assembly_depth": 1, "limit": 500})
    r.measure("depth0", {"total": own.get("total"), "count": own.get("count")})
    r.measure("depth1", {"total": deep.get("total"), "count": deep.get("count")})
    rows = own.get("features") or []
    r.expect(
        "depth 0: every row is the assembly's own",
        bool(rows) and all(row.get("component") is None for row in rows),
        sorted({str(row.get("component")) for row in rows}),
    )
    r.expect("depth 0: no assembly_tree", "assembly_tree" not in own)
    r.expect(
        "depth 1 lists the components' features too",
        any(row.get("component") for row in deep.get("features") or []),
        deep.get("total"),
    )


async def check_close_leftovers(p: Any, r: Any) -> None:
    parts = await _two_blocks(p, ("LeftA", "LeftB"))
    assembly, _names = await _assembly_of(p, "Left", parts)
    # The mock opens no part an assembly holds; live, this gives it a window.
    windowed = await p.call("activate_document", {"title_or_path": str(parts[0])})
    r.measure("activated_part", _brief(windowed))
    r.expect(
        "the part was activated by itself",
        windowed.get("status") == "success",
        windowed.get("message"),
    )
    await p.call("activate_document", {"title_or_path": str(assembly)})
    closed = await p.ok("close_model", {"close_leftovers": True})
    r.measure("close", {**_brief(closed), "leftovers": closed.get("leftovers")})
    # The reply's own `closed` is the file names the close took.
    gone = {str(name).lower() for name in closed.get("closed") or []}
    left = (closed.get("leftovers") or {}).get("closed") or []
    paths = {Path(str(d.get("path"))).name.lower() for d in left}
    r.expect(
        "the part activated by itself (a window) closed with its assembly",
        parts[0].name.lower() in paths,
        sorted(paths | gone),
    )
    after = await p.ok("list_open_documents", {"check_hidden": True})
    still = [
        d.get("title")
        for d in after.get("documents") or []
        if Path(str(d.get("path") or "")).name.lower()
        in {part.name.lower() for part in parts}
    ]
    r.expect("no part of it is left loaded", not still, still)


# ---- image_summary ------------------------------------------------------------------


async def check_image_summary(p: Any, r: Any) -> None:
    await p.new_part("image")
    await speed.block(p, 0.0, 0.0, 30.0, 20.0, 5.0)
    shots = [p.file(f"shot{i}", ".png") for i in (1, 2)]
    steps = [
        {"export_image": {"file_path": str(shot), "inline": False, "width": 640}}
        for shot in shots
    ]
    summary = await p.ok("execute_workflow", {"steps": steps})
    full = await p.ok("execute_workflow", {"steps": steps, "detail": "full"})
    first = (summary.get("steps") or [{}])[0]
    whole = (full.get("steps") or [{}])[0].get("result") or {}
    r.measure("summary_step", first)
    entry = {key: first.get(key) for key in ("index", "tool", "status", "message")}
    before = automation._summary(entry, whole) if whole else {}
    r.measure("chars", {"summary": len(str(first)), "before": len(str(before))})
    r.expect(
        "a summary step is the message, the verdict and the time",
        set(first) <= {*entry, "file_check", "execution_time", "warning"},
        sorted(first),
    )
    r.expect(
        "its check says the picture is good",
        (first.get("file_check") or {}).get("format_ok") is True,
        first.get("file_check"),
    )
    r.expect(
        "it is under half what it was",
        bool(before) and len(str(first)) * 2 < len(str(before)),
        (len(str(first)), len(str(before))),
    )


# ---- references ---------------------------------------------------------------------


async def check_unc_precheck(p: Any, r: Any) -> None:
    share_hosts.forget()
    started = time.perf_counter()
    answers = share_hosts.check_hosts([DEAD_HOST], 1.0)
    took = time.perf_counter() - started
    r.time("check_s", took)
    r.expect(f"{DEAD_HOST} doesn't answer", answers == {DEAD_HOST: False}, answers)
    r.expect("the check takes under 2 s", took < 2.0, round(took, 3))
    r.expect(
        "the host of a UNC path is read",
        share_hosts.share_host(DEAD_LID) == DEAD_HOST,
        share_hosts.share_host(DEAD_LID),
    )


def _options(adapter: Any) -> dict[str, Any]:
    """The two options a skipping open turns off, as the user has them."""
    app = adapter.swApp
    sw_io._sw_type_info.flag_members(
        app, "GetUserPreferenceToggle", "GetUserPreferenceIntegerValue"
    )
    return {
        "search_file_locations": adapter._attempt(
            lambda: app.GetUserPreferenceToggle(reference_check.SEARCH_FILE_LOCATIONS)
        ),
        "load_referenced_documents": adapter._attempt(
            lambda: app.GetUserPreferenceIntegerValue(
                reference_check.LOAD_EXTERNAL_REFERENCES
            )
        ),
    }


async def _box_with_a_missing_lid(p: Any, r: Any) -> tuple[Path, Path, Path]:
    """Box.SLDASM of Lid and Base, closed, Lid then moved away; their paths."""
    lid, base = await _two_blocks(p, ("Lid", "Base"))
    box, names = await _assembly_of(p, "Box", [lid, base])
    r.measure("components", names)
    await p.ok("close_model", {"close_leftovers": True})
    # Another name, so SolidWorks' search can't find it beside the box.
    moved = p.file("LidMoved", ".SLDPRT")
    if lid.exists():
        try:
            lid.rename(moved)
        except OSError as exc:
            raise CheckFailed(
                f"{lid.name} couldn't be moved (SolidWorks still holds it?): {exc}"
            ) from exc
    if not p.live:  # the mock writes no files: what the live run finds
        for path in (box, base):
            path.write_bytes(b"mock")
        p.adapter.document_references = {str(box): [str(lid), str(base)]}
        p.adapter._reference_checks[str(box)] = {
            "references": 2,
            "missing": [{"name": "Lid", "path": str(lid), "referenced_by": str(box)}],
        }
    return box, lid, base


async def _open_and_close(
    p: Any, r: Any, label: str, args: dict[str, Any]
) -> dict[str, Any]:
    reply = await p.call("open_model", args)
    r.time(f"{label}_open_s", p.last_wall)
    r.measure(label, {**_brief(reply), "references": reply.get("references")})
    title = (reply.get("model") or {}).get("title")
    if title:
        p.created.add(str(title))
    if reply.get("status") == "success":
        await p.call("close_model", {"close_leftovers": True})
    return reply


async def check_missing_reference(p: Any, r: Any) -> None:
    box, lid, _base = await _box_with_a_missing_lid(p, r)
    listed = await p.call("list_references", {"file_path": str(box)})
    r.time("list_references_s", p.last_wall)
    r.measure("list_references", listed.get("data"))
    missing = [Path(m).name.lower() for m in _find(listed, "missing") or []]
    r.expect("list_references names Lid missing", lid.name.lower() in missing, missing)

    plain = await _open_and_close(p, r, "open_search", {"file_path": str(box)})
    r.expect(
        "with no choice it opens (a local file missing), naming Lid",
        plain.get("status") == "success"
        and lid.name.lower()
        in [Path(m).name.lower() for m in _find(plain, "missing") or []],
        _brief(plain),
    )

    before = p.raw("options_before", lambda: _options(p.adapter)) if p.live else None
    skipped = await _open_and_close(
        p, r, "open_skip", {"file_path": str(box), "missing_references": "skip"}
    )
    after = p.raw("options_after", lambda: _options(p.adapter)) if p.live else None
    how = _find(skipped, "skipped") or {}
    not_loaded = [
        Path(str(e.get("path"))).name.lower() for e in how.get("not_loaded") or []
    ]
    r.expect(
        "with skip it opens in Large Design Review",
        skipped.get("status") == "success" and how.get("mode") == "large_design_review",
        how.get("mode"),
    )
    r.expect("Lid is listed as not loaded", lid.name.lower() in not_loaded, not_loaded)
    r.expect(
        "Base was selected and SelectiveOpen said yes",
        how.get("loaded", 0) >= 1 and how.get("selective_open") is True
        if p.live
        else None,
        {k: how.get(k) for k in ("loaded", "selective_open")},
    )
    if p.live:
        r.measure("options", {"before": before, "after": after})
        r.expect("the two options are as the user had them", before == after, after)


async def check_unc_reference(p: Any, r: Any) -> None:
    if not TARGET["unc"]:
        raise Skip("no --unc: the Lid reference wasn't repointed to a dead host")
    p.require_live("unc_reference")
    box, lid, _base = await _box_with_a_missing_lid(p, r)
    repointed = p.raw(
        "repoint_lid",
        lambda: p.adapter.swApp.ReplaceReferencedDocument(str(box), str(lid), DEAD_LID),
    )
    r.measure("repointed", repointed)
    listed = await p.call("list_references", {"file_path": str(box)})
    r.time("list_references_s", p.last_wall)
    r.measure("list_references", {**_brief(listed), "data": listed.get("data")})
    r.expect(
        "list_references answers in under 10 s, Lid unreachable",
        p.last_wall < 10.0 and DEAD_LID in (_find(listed, "unreachable") or []),
        (round(p.last_wall, 2), _find(listed, "unreachable")),
    )
    refused = await _open_and_close(p, r, "open_ask", {"file_path": str(box)})
    r.expect(
        "with no choice the open is refused at once",
        refused.get("error_type") == "host_unreachable" and p.last_wall < 10.0,
        (refused.get("error_type"), round(p.last_wall, 2)),
    )
    skipped = await _open_and_close(
        p, r, "open_skip", {"file_path": str(box), "missing_references": "skip"}
    )
    r.expect(
        "with skip it opens without waiting on the dead host",
        skipped.get("status") == "success" and r.timings["open_skip_open_s"] < 60.0,
        (_brief(skipped), r.timings.get("open_skip_open_s")),
    )


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "thread_units",
            check_thread_units,
            "a thread's dimensions read in their own unit; D5 revolutions have none",
            (
                *speed._BUILD,
                "add_circle",
                "create_thread",
                "get_feature_definition",
                "open_model",
                "list_features",
            ),
            ("GlaucoProbe_thread.SLDPRT", "GlaucoProbe_ThreadCopy (--thread-part)"),
            1.5,
            raw_com=(
                "reads each thread dimension's types and values; sets the "
                "thread to end after 2.25 revolutions"
            ),
        ),
        Check(
            "depth_zero",
            check_depth_zero,
            "list_features max_assembly_depth 0 lists the assembly's own tree only",
            (
                *speed._BUILD,
                "close_model",
                "create_assembly",
                "insert_component",
                "list_features",
            ),
            ("GlaucoProbe_DepthA/B.SLDPRT", "GlaucoProbe_Depth.SLDASM"),
            1.5,
        ),
        Check(
            "image_summary",
            check_image_summary,
            "an export_image step's summary is its message, verdict and time",
            (*speed._BUILD, "execute_workflow", "export_image"),
            ("GlaucoProbe_image.SLDPRT", "GlaucoProbe_shot1/2.png"),
            1.0,
        ),
        Check(
            "close_leftovers",
            check_close_leftovers,
            "close_leftovers closes the closed assembly's parts, windows and all",
            (
                *speed._BUILD,
                "close_model",
                "create_assembly",
                "insert_component",
                "activate_document",
                "list_open_documents",
            ),
            ("GlaucoProbe_LeftA/B.SLDPRT", "GlaucoProbe_Left.SLDASM"),
            1.5,
        ),
        Check(
            "unc_precheck",
            check_unc_precheck,
            "a host that doesn't answer is found in about a second, without SolidWorks",
            (),
            (),
            0.1,
        ),
        Check(
            "missing_reference",
            check_missing_reference,
            "a moved part is named; skip opens without looking for it",
            (
                *speed._BUILD,
                "close_model",
                "create_assembly",
                "insert_component",
                "list_references",
                "open_model",
            ),
            ("GlaucoProbe_Lid/Base.SLDPRT", "GlaucoProbe_Box.SLDASM"),
            2.0,
            raw_com="reads the two reference options before and after",
        ),
        Check(
            "unc_reference",
            check_unc_reference,
            "a reference on a dead host: refused at once, or skipped without waiting",
            (
                *speed._BUILD,
                "close_model",
                "create_assembly",
                "insert_component",
                "list_references",
                "open_model",
            ),
            ("GlaucoProbe_Lid/Base.SLDPRT", "GlaucoProbe_Box.SLDASM"),
            3.0,
            raw_com="ReplaceReferencedDocument on the closed Box.SLDASM (--unc only)",
        ),
    )
}

MEMBERS = (
    (sw_io, "dimension_kind"),
    (equations, "document_units"),
    (features, "_null_callout"),
    (sw_io._sw_type_info, "flag_members"),
    (sw_io._sw_type_info, "flagged"),
    (reference_check, "SEARCH_FILE_LOCATIONS"),
    (reference_check, "LOAD_EXTERNAL_REFERENCES"),
    (references, "walk_references"),
    (loaded_documents, "used_paths"),
    (share_hosts, "check_hosts"),
    (share_hosts, "share_host"),
    (automation, "_summary"),
)

COM_MEMBERS = {
    "ISldWorks": (
        "GetOpenDocSpec",
        "OpenDoc7",
        "GetUserPreferenceToggle",
        "SetUserPreferenceToggle",
        "GetUserPreferenceIntegerValue",
        "SetUserPreferenceIntegerValue",
        "GetSearchFolders",
        "ReplaceReferencedDocument",
    ),
    "IAssemblyDoc": ("SelectiveOpen", "GetComponents"),
    "IComponent2": ("Select4", "GetPathName"),
    "IDisplayDimension": ("GetType", "GetDimension2"),
    "IDimension": ("GetType",),
}


GLAUCO = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the GlauCO session's findings",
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
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--thread-part", default=None)
    parser.add_argument("--unc", action="store_true")
    known, rest = parser.parse_known_args(args)
    if known.thread_part:
        part = Path(known.thread_part)
        if not part.is_file():
            raise SystemExit(f"--thread-part {part} is not a file")
        TARGET["thread_part"] = part
    TARGET["unc"] = known.unc
    return speed.main(rest, GLAUCO)


if __name__ == "__main__":
    raise SystemExit(main())
