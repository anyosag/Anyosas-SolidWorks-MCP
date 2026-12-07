"""Measure where ``select_edges`` spends its time, on a light part and a heavy one.

On the TubeRack build (2026-11-27) ``select_edges`` took 6.5 s for 329 edges
early in the build and 300 s for 946 edges later, with any_of rules of
``feature`` sources and a 0.1 mm ``inside_box`` slab at one face. Two days
earlier it ran at 0.4 to 1.1 s an edge. Other steps slowed with the part
(a cut 0.5 s early, 4.6 s late), so this probe times the pieces of the call
separately, on both kinds of part, to show which ones grow:

* a bare round trip (``GetUpdateStamp`` through ``IDispatch.Invoke``);
* a ``GetIDsOfNames`` (what flagging one name costs, ``flag_members``);
* wrapping a fresh dispatch (``win32com.client.dynamic.Dispatch``, which
  reads its type information);
* ``face_selection.describe_edge`` (through wrappers, each name flagged,
  until ``raw_dispatch``; through ``Invoke`` since), the same reads through
  the probe's own raw ``Invoke`` with DISPIDs read once, and
  ``IEdge.GetCurveParams2`` alone;
* a face box (``flag_members`` + ``GetBox``) and the same through ``Invoke``;
* ``IFace2.GetEdges`` returning wrapped edges and raw ones;
* selecting the kept edges: ``Select4`` one by one as ``FaceEdgeSelector``
  does, ``Select4`` through ``Invoke``, and one ``IModelDocExtension.MultiSelect2``;
* the ``select_edges`` tool itself, with the time and calls of the index's
  reads (``PartIndex.face_box``, ``read_edges``, ``describe``,
  ``edges_in_reach``), the candidates, the selection and the flags.

It is the speed probe's machinery, loaded from ``probe_speed_plan.py``: the
warm-up, the ``PyWin32Adapter`` connect and disconnect, the tools called in
the probe's own process, ``Probe`` and ``Outcome``, the report, the log, the
table, ``--only``, ``--dry-run`` and ``--keep-scratch``, with checks of its
own (:data:`SELECT_SPEED`).

Checks, in order (``--only`` takes these names, comma-separated):

``light_plate``
    The speed probe's 692-edge plate (200 x 100 x 4, 40 square holes and
    100 round ones). The pieces above on 200 of its edges, then
    ``select_edges`` of the cut's top rims (``feature`` Cut-Extrude1 with a
    slab at z 4: 260 edges) and the three ways of selecting them.
``heavy_copy``
    Only with ``--part``: that part is copied into the run folder as
    ``SelectSpeedProbe_Copy.SLDPRT`` (the original is only read) and opened;
    ``--rollback-before`` puts the copy's rollback bar above that feature,
    so the copy is as it was before it; ``--query`` (JSON) or
    ``--query-file`` (a JSON file; PowerShell 5.1 strips the quotes of a JSON
    argument) is the ``select_edges`` query run on it. Then the same pieces
    and selections.
    The copy is closed without saving and deleted at the end.

Safety, as the speed probe's. It attaches to the SolidWorks that is running
and never starts one. Every document it makes or opens is under the run
folder with the ``SelectSpeedProbe_`` prefix; after each check, and at the
end, it closes only those (``CloseDoc``, nothing saved) and never one open
before. It changes no SolidWorks setting. Its raw COM work is reads and
selections in its own documents, run inside ``_handle_com_operation`` so
the settle gap stays (pitfall #26); each selection is cleared after it is
timed. It drives SolidWorks only with ``--live``; without ``--live`` or
``--dry-run`` it says so and stops.

Output, under ``<out>/<YYYYmmdd-HHMMSS>/``
(``tests/.generated/select_speed_probe/`` by default): ``report.json`` and
``server.log``, as the speed probe's.

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_select_edges_speed.py --live --only light_plate
    .venv\\Scripts\\python.exe tests/scripts/probe_select_edges_speed.py --live --part <file.SLDPRT> --rollback-before <feature> --query-file <query.json>
    .venv\\Scripts\\python.exe tests/scripts/probe_select_edges_speed.py --dry-run

``--dry-run`` never touches SolidWorks: it runs the checks on
``MockSolidWorksAdapter`` with the raw COM parts skipped. The light plate
takes about 2 minutes live; the heavy copy as long as its ``select_edges``
takes (5 minutes for the TubeRack slab), plus opening and rolling back.

Results, SOLIDWORKS 2026 SP4.1, 2026-12-07, before ``raw_dispatch`` and with
Blender rendering alongside (``tests/.generated/select_speed_probe/20261207-104149``),
plate / TubeRack_v9 copy (4,283 faces, 10,055 edges): a round trip 4.2 /
4.4 ms, a ``GetIDsOfNames`` 4.1 / 4.7 ms, a wrap 8.7 / 8.9 ms;
``describe_edge`` 87.4 / 102.5 ms against 36.6 / 44.7 ms through ``Invoke``
(the same values); a face box 8.4 / 8.9 ms against 4.1 / 4.3 ms; ``GetEdges``
11.8 / 13.6 ms a wrapped edge against 3.1 / 4.2 ms raw. Selecting 260 / 946
edges: ``Select4`` 4.2 / 23.5 s, through ``Invoke`` 2.8 / 17.9 s,
``MultiSelect2`` 0.44 / 3.86 s, every edge selected each way. The tool took
69.6 s for the plate's 260 rims and 421 s for the slab's 946 edges: 1,906
edges described (189 s), 8 face lists read (112 s), 5,229 face boxes (48 s),
15,876 ``flag_members`` calls (92 s, within those).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters import sw_type_info
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks import edge_index, edge_rules
from solidworks_mcp.adapters.solidworks.com_utils import as_list, selection_count
from solidworks_mcp.adapters.solidworks.face_selection import describe_edge


def _load_speed_probe() -> Any:
    """``probe_speed_plan.py``, loaded from its file beside this one.

    It goes into ``sys.modules`` before it runs: its dataclasses look their
    module up there (``load_readiness`` does the same for ``readiness.py``).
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
Skip = speed.Skip

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "select_speed_probe"
#: Every scratch file the probe writes starts with this.
PREFIX = "SelectSpeedProbe_"
TAG = "select-speed-probe"
#: How many edges and faces each piece is timed on.
SAMPLE = 200
#: The plate's cut rims at its top face (z 4): 40 squares x 4 + 100 circles.
PLATE_QUERY = {
    "feature": "Cut-Extrude1",
    "inside_box": [[-1, -1, 3.95], [201, 101, 4.05]],
}
PLATE_RIMS = 260

#: ``--part``, ``--rollback-before`` and ``--query``, set by :func:`main`.
TARGET: dict[str, Any] = {"part": None, "rollback_before": None, "query": None}

#: ``DISPATCH_METHOD | DISPATCH_PROPERTYGET``: how pywin32 reads a zero-argument member.
READ = 3
DISPATCH_METHOD = 1


# ---- raw dispatch -------------------------------------------------------------------


def _raw(obj: Any) -> Any:
    """The ``PyIDispatch`` behind a wrapper (or the object itself)."""
    return getattr(obj, "_oleobj_", obj)


class Ids:
    """DISPIDs of one interface, each read once (``GetIDsOfNames``) and kept."""

    def __init__(self) -> None:
        self.ids: dict[str, int] = {}

    def of(self, disp: Any, name: str) -> int:
        if name not in self.ids:
            self.ids[name] = int(disp.GetIDsOfNames(name))
        return self.ids[name]


def _read(ids: Ids, disp: Any, name: str) -> Any:
    """A zero-argument member through ``Invoke``: one round trip, nothing wrapped."""
    return disp.Invoke(ids.of(disp, name), 0, READ, True)


def _per_ms(seconds: float, count: int) -> float | None:
    return round(seconds / count * 1000.0, 4) if count else None


def _timed(fn: Any) -> tuple[Any, float]:
    started = time.perf_counter()
    value = fn()
    return value, time.perf_counter() - started


# ---- the pieces ----------------------------------------------------------------------


def _bodies(adapter: Any) -> list[Any]:
    model = adapter.currentModel
    sw_type_info.flag_members(model, "GetBodies2")
    return as_list(model.GetBodies2(0, False))


def _counts(adapter: Any) -> dict[str, int]:
    """Faces and edges of the part's solid bodies (one call each a body)."""
    faces = edges = 0
    for body in _bodies(adapter):
        sw_type_info.flag_members(body, "GetFaceCount", "GetEdgeCount")
        faces += int(body.GetFaceCount())
        edges += int(body.GetEdgeCount())
    return {"faces": faces, "edges": edges}


def _sample_faces(adapter: Any, count: int) -> dict[str, Any]:
    """``count`` faces spread over the part, wrapped; the raw read of them all, timed.

    Wrapping every face of a heavy part would take minutes, so the bodies'
    faces are read raw (``Invoke``) and only the sample is wrapped.
    """
    from win32com.client import dynamic

    ids = Ids()
    faces: list[Any] = []
    started = time.perf_counter()
    for body in _bodies(adapter):
        faces.extend(as_list(_read(ids, _raw(body), "GetFaces")))
    seconds = time.perf_counter() - started
    return {
        "faces": [dynamic.Dispatch(face) for face in speed._sample(faces, count)],
        "raw_get_faces_s": round(seconds, 4),
        "all_faces": len(faces),
    }


def _sample_edges(faces: list[Any], count: int) -> list[Any]:
    edges: list[Any] = []
    for face in faces:
        sw_type_info.flag_members(face, "GetEdges")
        edges.extend(as_list(face.GetEdges()))
        if len(edges) >= 4 * count:
            break
    return speed._sample(edges, count)


def _raw_describe(ids: dict[str, Ids], edge: Any) -> dict[str, Any]:
    """``describe_edge``'s reads through ``Invoke``: no flags, nothing wrapped."""
    e = _raw(edge)
    entry: dict[str, Any] = {"curve": "other"}
    curve = _read(ids["IEdge"], e, "GetCurve")
    if curve is not None:
        if _read(ids["ICurve"], curve, "IsCircle"):
            entry["curve"] = "circular"
            params = _read(ids["ICurve"], curve, "CircleParams")
            if params and len(params) >= 7:
                entry["radius_mm"] = params[6] * 1000
        elif _read(ids["ICurve"], curve, "IsLine"):
            entry["curve"] = "linear"
    for getter, key in (("GetStartVertex", "start_mm"), ("GetEndVertex", "end_mm")):
        vertex = _read(ids["IEdge"], e, getter)
        if vertex is not None:
            point = _read(ids["IVertex"], vertex, "GetPoint")
            if point:
                entry[key] = [c * 1000 for c in point]
    return entry


def pieces(adapter: Any, faces: list[Any], edges: list[Any]) -> dict[str, Any]:
    """Each piece timed on ``faces`` and ``edges`` (fresh wrappers each time)."""
    from win32com.client import dynamic

    model = adapter.currentModel
    raw_model = _raw(model)
    out: dict[str, Any] = {"faces": len(faces), "edges": len(edges)}
    stamp = Ids()
    _, s = _timed(
        lambda: [_read(stamp, raw_model, "GetUpdateStamp") for _ in range(SAMPLE)]
    )
    out["round_trip_ms"] = _per_ms(s, SAMPLE)
    _, s = _timed(
        lambda: [raw_model.GetIDsOfNames("GetUpdateStamp") for _ in range(SAMPLE)]
    )
    out["get_ids_of_names_ms"] = _per_ms(s, SAMPLE)
    raws = [_raw(edge) for edge in edges]
    _, s = _timed(lambda: [dynamic.Dispatch(r) for r in raws])
    out["wrap_dispatch_ms"] = _per_ms(s, len(raws))

    fresh = [dynamic.Dispatch(r) for r in raws]
    _, s = _timed(lambda: [describe_edge(adapter, edge) for edge in fresh])
    out["describe_edge_ms"] = _per_ms(s, len(fresh))
    ids = {name: Ids() for name in ("IEdge", "ICurve", "IVertex", "IFace2", "IEntity")}
    described, s = _timed(lambda: [_raw_describe(ids, edge) for edge in raws])
    out["raw_describe_ms"] = _per_ms(s, len(raws))
    wrapped = [describe_edge(adapter, edge) for edge in fresh[:20]]
    out["raw_describe_agrees"] = all(
        a.get("curve") == b.get("curve")
        and all(
            abs(x - y) < 1e-6
            for k in ("start_mm", "end_mm")
            for x, y in zip(a.get(k) or [], b.get(k) or [], strict=False)
        )
        for a, b in zip(wrapped, described[:20], strict=True)
    )
    _, s = _timed(lambda: [_read(ids["IEdge"], r, "GetCurveParams2") for r in raws])
    out["curve_params2_ms"] = _per_ms(s, len(raws))

    fresh_faces = [dynamic.Dispatch(_raw(face)) for face in faces]

    def boxes_wrapped() -> None:
        for face in fresh_faces:
            sw_type_info.flag_members(face, "GetBox")
            face.GetBox()

    _, s = _timed(boxes_wrapped)
    out["face_box_ms"] = _per_ms(s, len(fresh_faces))
    raw_faces = [_raw(face) for face in faces]
    _, s = _timed(lambda: [_read(ids["IFace2"], r, "GetBox") for r in raw_faces])
    out["raw_face_box_ms"] = _per_ms(s, len(raw_faces))

    few = fresh_faces[:50]

    def edges_wrapped() -> int:
        total = 0
        for face in few:
            sw_type_info.flag_members(face, "GetEdges")
            total += len(as_list(face.GetEdges()))
        return total

    listed, s = _timed(edges_wrapped)
    out["get_edges_wrapped_ms_per_edge"] = _per_ms(s, listed)
    listed, s = _timed(
        lambda: sum(
            len(as_list(_read(ids["IFace2"], _raw(f), "GetEdges"))) for f in few
        )
    )
    out["get_edges_raw_ms_per_edge"] = _per_ms(s, listed)
    return out


def selections(adapter: Any, edges: list[Any]) -> dict[str, Any]:
    """Select ``edges`` three ways, each timed, counted and cleared."""
    import pythoncom
    from win32com.client import VARIANT, dynamic

    model = adapter.currentModel
    manager = model.SelectionManager
    sw_type_info.flag_members(manager, "CreateSelectData")
    data = manager.CreateSelectData()
    out: dict[str, Any] = {"edges": len(edges)}

    def clear() -> float:
        _, seconds = _timed(lambda: model.ClearSelection2(True))
        return round(seconds, 4)

    out["clear_before_s"] = clear()
    fresh = [dynamic.Dispatch(_raw(edge)) for edge in edges]

    def one_by_one() -> None:
        for edge in fresh:
            sw_type_info.flag_members(edge, "Select4")
            edge.Select4(True, data)

    _, s = _timed(one_by_one)
    out["select4_s"] = round(s, 4)
    out["select4_ms"] = _per_ms(s, len(edges))
    out["select4_count"] = selection_count(adapter, model)
    out["clear_select4_s"] = clear()

    ids = Ids()
    raw_data = _raw(data)
    raws = [_raw(edge) for edge in edges]
    _, s = _timed(
        lambda: [
            r.Invoke(ids.of(r, "Select4"), 0, DISPATCH_METHOD, True, True, raw_data)
            for r in raws
        ]
    )
    out["raw_select4_s"] = round(s, 4)
    out["raw_select4_ms"] = _per_ms(s, len(edges))
    out["raw_select4_count"] = selection_count(adapter, model)
    out["clear_raw_select4_s"] = clear()

    extension = model.Extension
    sw_type_info.flag_members(extension, "MultiSelect2")
    array = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, raws)
    try:
        returned, s = _timed(lambda: extension.MultiSelect2(array, True, data))
        out["multiselect2_s"] = round(s, 4)
        out["multiselect2_returned"] = returned
        out["multiselect2_count"] = selection_count(adapter, model)
    except Exception as exc:  # noqa: BLE001 - what it raised is the finding
        out["multiselect2_error"] = f"{type(exc).__name__}: {exc}"
    out["clear_multiselect2_s"] = clear()
    return out


# ---- the tool, instrumented -----------------------------------------------------------------

#: What the tool call times and counts: (owner, attribute, label).
SPIED = (
    (edge_index.PartIndex, "face_box", "index.face_box"),
    (edge_index.PartIndex, "read_edges", "index.read_edges"),
    (edge_index.PartIndex, "describe", "index.describe"),
    (edge_index.PartIndex, "edges_in_reach", "index.edges_in_reach"),
    (edge_rules.EdgeRuleSelector, "candidates", "selector.candidates"),
    (edge_rules.EdgeRuleSelector, "select", "selector.select"),
    (sw_type_info, "flag_members", "flag_members"),
    (PyWin32Adapter, "_attempt", "adapter._attempt"),
)


@contextmanager
def spied(
    targets: tuple[tuple[Any, str, str], ...] = SPIED,
) -> Iterator[dict[str, Any]]:
    """Wrap each target to count its calls and add up their time; put them back after."""
    stats: dict[str, dict[str, float]] = {}
    saved = []
    for owner, name, label in targets:
        original = getattr(owner, name)
        stats[label] = {"calls": 0, "s": 0.0}

        def wrapper(
            *args: Any, _fn: Any = original, _label: str = label, **kwargs: Any
        ) -> Any:
            started = time.perf_counter()
            try:
                return _fn(*args, **kwargs)
            finally:
                entry = stats[_label]
                entry["calls"] += 1
                entry["s"] += time.perf_counter() - started

        setattr(owner, name, wrapper)
        saved.append((owner, name, original))
    try:
        yield stats
    finally:
        for owner, name, original in reversed(saved):
            setattr(owner, name, original)
        for entry in stats.values():
            entry["s"] = round(entry["s"], 3)


async def tool_call(p: Any, query: dict[str, Any]) -> dict[str, Any]:
    """``select_edges`` on a part read afresh, its reply's numbers and the spies'."""
    edge_index.forget(p.adapter)
    with spied() as stats:
        reply = await p.ok("select_edges", dict(query))
    data = reply.get("data") or reply
    return {
        "wall_s": round(p.last_wall, 3),
        "execution_time": reply.get("execution_time"),
        "selected_edges": data.get("selected_edges"),
        "selection_count": data.get("selection_count"),
        "read": data.get("read"),
        "spied": stats,
        "timing": reply.get("timing"),
    }


def kept_edges(adapter: Any, query: dict[str, Any]) -> list[Any]:
    """The edges the query keeps, from the index the tool call left (nothing read again)."""
    selector = edge_rules.EdgeRuleSelector(adapter)
    kept, _counts = edge_rules.match_rules(
        edge_rules.expand_query(query),
        selector.candidates,
        selector.convexity,
        selector.arc_middle,
    )
    return [edge for edge, _info in kept]


async def measure_open_part(p: Any, r: Any, query: dict[str, Any], label: str) -> None:
    """Every piece and selection on the active part, then the tool on ``query``."""
    r.measure(f"{label}.counts", p.raw("counts", lambda: _counts(p.adapter)))
    sampled = p.raw("sample_faces", lambda: _sample_faces(p.adapter, SAMPLE))
    faces = sampled.pop("faces")
    r.measure(f"{label}.get_faces", sampled)
    edges = p.raw("sample_edges", lambda: _sample_edges(faces, SAMPLE))
    measured = r.measure(
        f"{label}.pieces", p.raw("pieces", lambda: pieces(p.adapter, faces, edges))
    )
    for key in ("round_trip_ms", "describe_edge_ms", "raw_describe_ms", "face_box_ms"):
        r.time(f"{label}.{key}", measured.get(key))
    r.expect(
        f"{label}: raw describe reads what describe_edge reads",
        measured.get("raw_describe_agrees"),
        measured.get("raw_describe_agrees"),
    )
    called = r.measure(f"{label}.tool", await tool_call(p, query))
    r.time(f"{label}.select_edges_s", called.get("execution_time"))
    kept = p.raw("kept", lambda: kept_edges(p.adapter, query))
    r.expect(
        f"{label}: the kept edges are the ones the tool selected",
        len(kept) == called.get("selected_edges"),
        len(kept),
        called.get("selected_edges"),
    )
    chosen = r.measure(
        f"{label}.selections", p.raw("selections", lambda: selections(p.adapter, kept))
    )
    for key in ("select4_s", "raw_select4_s", "multiselect2_s"):
        r.time(f"{label}.{key}", chosen.get(key))
    r.expect(
        f"{label}: MultiSelect2 selects every kept edge",
        chosen.get("multiselect2_count") == len(kept),
        chosen.get("multiselect2_count", chosen.get("multiselect2_error")),
        len(kept),
    )


# ---- checks -------------------------------------------------------------------------


async def check_light_plate(p: Any, r: Any) -> None:
    edges = await speed.edges_part(p)
    if edges is not None:
        r.expect("the plate has its 692 edges", edges == speed.EDGE_COUNT, edges)
    p.require_live("light_plate's pieces")
    await measure_open_part(p, r, PLATE_QUERY, "plate")
    selected = r.measurements["plate.tool"].get("selected_edges")
    r.expect(
        "the slab holds the plate's 260 top rims", selected == PLATE_RIMS, selected
    )


async def check_heavy_copy(p: Any, r: Any) -> None:
    source, query = TARGET["part"], TARGET["query"]
    if not source:
        raise Skip("no --part given")
    if not query:
        raise Skip("no --query given")
    p.require_live("heavy_copy")
    copy = p.file("Copy", ".SLDPRT")
    _, seconds = _timed(lambda: shutil.copy2(source, copy))
    r.measure(
        "copy", {"from": str(source), "to": str(copy), "seconds": round(seconds, 1)}
    )
    opened = await p.ok("open_model", {"file_path": str(copy)})
    r.time("open_s", p.last_wall)
    title = (opened.get("model") or opened.get("data") or {}).get("title")
    if title:
        p.created.add(str(title))
    if TARGET["rollback_before"]:
        await p.ok("set_rollback", {"before": TARGET["rollback_before"]})
        r.time("rollback_s", p.last_wall)
    await measure_open_part(p, r, query, "heavy")


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "light_plate",
            check_light_plate,
            "what each piece of select_edges costs on a light plate",
            (
                *speed._BUILD,
                "add_sketch_geometry",
                "create_cut_extrude",
                "open_model",
                "select_edges",
            ),
            ("SelectSpeedProbe_edges.SLDPRT",),
            2.0,
            raw_com="round trips, flags, wrappers, describes, face boxes, selections",
        ),
        Check(
            "heavy_copy",
            check_heavy_copy,
            "the same pieces on a copy of a heavy part, and the slow query",
            ("open_model", "set_rollback", "select_edges"),
            ("SelectSpeedProbe_Copy.SLDPRT (a copy of --part)",),
            8.0,
            raw_com="as light_plate",
        ),
    )
}

MEMBERS = (
    (PyWin32Adapter, "_handle_com_operation"),
    (PyWin32Adapter, "_attempt"),
    (edge_index, "forget"),
    (edge_index.PartIndex, "face_box"),
    (edge_index.PartIndex, "read_edges"),
    (edge_index.PartIndex, "describe"),
    (edge_index.PartIndex, "edges_in_reach"),
    (edge_rules.EdgeRuleSelector, "candidates"),
    (edge_rules.EdgeRuleSelector, "select"),
    (edge_rules, "match_rules"),
    (edge_rules, "expand_query"),
    (sw_type_info, "flag_members"),
)
COM_MEMBERS = {
    "IModelDoc2": ("GetUpdateStamp", "ClearSelection2"),
    "IModelDocExtension": ("MultiSelect2",),
    "IEdge": ("GetCurve", "GetCurveParams2", "GetStartVertex", "GetEndVertex"),
    "ICurve": ("IsCircle", "IsLine"),
    "IVertex": ("GetPoint",),
    "IFace2": ("GetBox", "GetEdges"),
    "IBody2": ("GetFaces", "GetFaceCount", "GetEdgeCount"),
    "IEntity": ("Select4",),
}

SELECT_SPEED = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="where select_edges spends its time",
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
    parser.add_argument("--part", default=None)
    parser.add_argument("--rollback-before", default=None)
    parser.add_argument("--query", default=None)
    parser.add_argument("--query-file", default=None)
    known, rest = parser.parse_known_args(args)
    if known.part:
        part = Path(known.part)
        if not part.is_file():
            raise SystemExit(f"--part {part} is not a file")
        TARGET["part"] = part
    TARGET["rollback_before"] = known.rollback_before
    text = known.query
    if known.query_file:
        # PowerShell 5.1 drops the double quotes inside a JSON argument.
        text = Path(known.query_file).read_text(encoding="utf-8")
    if text:
        TARGET["query"] = json.loads(text)
        problem = edge_rules.validate_edge_query(TARGET["query"])
        if problem:
            raise SystemExit(f"--query: {problem}")
    return speed.main(rest, SELECT_SPEED)


if __name__ == "__main__":
    raise SystemExit(main())
