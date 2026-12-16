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
  ``edges_in_reach``, ``pick_face``, ``face_at``), the convexity reads
  (``ConvexityReader.read``), the candidates, the selection and the flags;
* SolidWorks' own pick at a point on each of 20 sampled faces
  (``PartIndex.pick_face``) against finding the face by box (``face_at``
  with the pick off, which reads every face's box): the face each way, the
  time each way, and the selection kept (each trial pick is taken back);
* each feature's ``IFeature.GetBox`` against the boxes of the faces it owns
  (``IFeature.GetFaces``), and the faces owned against the bodies'
  ``GetFaceCount``: whether a box far from a feature could leave all its
  faces out of a scan unread;
* with ``--try-command-in-progress`` only, face boxes with
  ``ISldWorks.CommandInProgress`` off, on and off again. It made SolidWorks
  2026 crash sooner in its idle-time refresh (pitfall #26), so it is never
  set without the flag, and it is set back to what it was.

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
    .venv\\Scripts\\python.exe tests/scripts/probe_select_edges_speed.py --live --only light_plate --try-command-in-progress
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

Results, 2026-12-15, with ``raw_dispatch``, the convexity reads through
``Invoke`` and the ray picks (``tests/.generated/select_speed_probe/20261215-*``):

* The tool: the plate's 260 rims 19.8 s (was 69.6); the TubeRack_v9 slab's
  946 edges 113 s (was 421): 1,906 described at 39 ms (75 s), face boxes at
  3.9 ms, ``MultiSelect2`` 2.8 s against 18.3 s one by one. On copies of
  MMPLA_Base_v39: its 1,778 well rims (rolled back before
  ``Well_Rim_Rounds_R0p1``) 120.6 s, against 273 s in the MMPLA session on
  the old code; its ear ``between_faces`` query (before
  ``Ear_Top_Rim_Fillets_R0p5``) 2.7 s, against about 80-90 s.
* Picks at points on 20 faces of each part: ``SelectByID2`` alone kept none
  on the plate (the face in front, 2 mm away, or nothing); with the rays
  every point found the face the boxes find, in 0.10-0.14 s a point against
  1.2 s, 16.9 s and 15.3-22.3 s for the boxes.
* ``IFeature.GetBox`` held the faces of every feature with faces on all
  three parts (33, 24 and 29 of them), at 5 ms a feature. The faces the
  features own matched the bodies' on TubeRack_v9 (4,283) and MMPLA's wells
  state (3,854), but came to 5,640 against 5,636 in its ears state: some
  faces are owned twice, so a count can't prove the features cover the body.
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
from solidworks_mcp.adapters.solidworks.edge_convexity import ConvexityReader
from solidworks_mcp.adapters.solidworks.face_selection import describe_edge
from solidworks_mcp.adapters.solidworks.raw_dispatch import call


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
TARGET: dict[str, Any] = {
    "part": None,
    "rollback_before": None,
    "query": None,
    "command_in_progress": False,
}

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


#: How many faces ``face_picks`` tries a point on.
PICK_SAMPLE = 20


def _point_on(face: Any) -> list[float] | None:
    """A point on ``face`` (mm): the closest one to the middle of its box."""
    box = edge_index.box_from_corners(call(face, "IFace2", "GetBox"))
    if box is None:
        return None
    middle = [(a + b) / 2 for a, b in zip(*box, strict=True)]
    on = as_list(call(face, "IFace2", "GetClosestPointOn", *middle))
    return [float(c) * 1000.0 for c in on[:3]] if len(on) >= 3 else None


def face_picks(adapter: Any, faces: list[Any]) -> dict[str, Any]:
    """SolidWorks' pick (``PartIndex.pick_face``) against the boxes (``face_at``).

    For a point on each of :data:`PICK_SAMPLE` faces spread over ``faces``:
    the face each way, the time each way, and the selection before and after
    (every trial pick is taken back). The boxes' index is a fresh one with
    the pick turned off, so its time includes reading every face's box.
    """
    model = adapter.currentModel
    step = max(1, len(faces) // PICK_SAMPLE)
    points = [
        (face, point)
        for face in faces[::step][:PICK_SAMPLE]
        if (point := _point_on(face)) is not None
    ]
    manager = model.SelectionManager
    sw_type_info.flag_members(manager, "GetSelectedObjectCount2")
    before = manager.GetSelectedObjectCount2(-1)
    picker = edge_index.PartIndex(adapter, model, None)
    why = _watch_picks(picker)
    picked, pick_s = _timed(lambda: [picker.pick_face(point) for _f, point in points])
    after = manager.GetSelectedObjectCount2(-1)
    why["pick_is_the_sampled_face"] = sum(
        1
        for (face, _point), found in zip(points, picked, strict=True)
        if found is not None and sw_type_info.same_com_object(found.handle, face)
    )
    boxes = edge_index.PartIndex(adapter, model, None)
    boxes.pick_face = lambda *_args, **_kwargs: None  # type: ignore[method-assign]

    def by_box(point: list[float]) -> Any:
        try:
            return boxes.face_at(point)
        except LookupError:
            return None

    found, box_s = _timed(lambda: [by_box(point) for _f, point in points])
    same = sum(
        1
        for a, b in zip(picked, found, strict=True)
        if a is not None
        and b is not None
        and sw_type_info.same_com_object(a.handle, b.handle)
    )
    both = sum(
        1 for a, b in zip(picked, found, strict=True) if a is not None and b is not None
    )
    return {
        "points": len(points),
        "picked": sum(1 for face in picked if face is not None),
        "pick_ms": _per_ms(pick_s, len(points)),
        "found_by_boxes": sum(1 for face in found if face is not None),
        "boxes_s": round(box_s, 3),
        "boxes_face_boxes": boxes.counts["face_boxes"],
        "found_both_ways": both,
        "same_face_both_ways": same,
        "selection_before": before,
        "selection_after": after,
        "why": why,
    }


def _watch_picks(picker: Any) -> dict[str, Any]:
    """Count where each of ``picker``'s face picks stops: the pick, the body, the distance.

    Wraps the index's own steps (``_pick``, ``_one_pick``, ``_on_bodies``,
    ``distance``) on this one object; nothing else changes. ``kept_on_try``
    counts, for each point, which pick kept its face: 1 the view's
    (``SelectByID2``), 2 to 7 the rays along +X, -X, +Y, -Y, +Z, -Z; 0 none.
    """
    why: dict[str, Any] = {
        "pick_selected_one": 0,
        "pick_selected_none": 0,
        "on_the_bodies": 0,
        "not_on_the_bodies": 0,
        "kept_on_try": {},
        "distances_mm": [],
    }
    pick, one_pick = picker._pick, picker._one_pick
    on_bodies, distance = picker._on_bodies, picker.distance

    def watched_pick(kind: str, point: Any, keep: Any) -> Any:
        tried = picker.counts[f"{kind.lower()}_picks"]
        entity = pick(kind, point, keep)
        used = picker.counts[f"{kind.lower()}_picks"] - tried
        key = str(used if entity is not None else 0)
        why["kept_on_try"][key] = why["kept_on_try"].get(key, 0) + 1
        return entity

    def watched_one_pick(manager: Any, before: int, attempt: Any) -> Any:
        entity = one_pick(manager, before, attempt)
        why["pick_selected_one" if entity is not None else "pick_selected_none"] += 1
        return entity

    def watched_on_bodies(face: Any, bodies: Any) -> bool:
        held = on_bodies(face, bodies)
        why["on_the_bodies" if held else "not_on_the_bodies"] += 1
        if not held and "names_when_not_on_bodies" not in why:
            # Is it the same body by name, but another COM object?
            body = call(face, "IFace2", "GetBody")
            why["names_when_not_on_bodies"] = {
                "face_body": None if body is None else call(body, "IBody2", "Name"),
                "bodies": [picker.body_name(b) for b in picker.bodies()],
            }
        return held

    def watched_distance(entity: Any, point: Any) -> float | None:
        measured = distance(entity, point)
        why["distances_mm"].append(
            None if measured is None else round(measured * 1000.0, 6)
        )
        return measured

    picker._pick = watched_pick
    picker._one_pick = watched_one_pick
    picker._on_bodies = watched_on_bodies
    picker.distance = watched_distance
    return why


def _feature_box(feature: Any) -> edge_index.Box | None:
    """``IFeature.GetBox``: its box through its byref ``VARIANT``, or None.

    ``io._byref_variant`` (``VARIANT(VT_BYREF | VT_VARIANT, None)``), as
    ``GetWhatsWrong`` takes its out-arrays (confirmed live on R2026x);
    ``InvokeTypes`` with ``pythoncom.Empty`` gave "Type mismatch".
    """
    from solidworks_mcp.adapters.solidworks.io import _byref_variant

    box = _byref_variant()
    ok = call(feature, "IFeature", "GetBox", box)
    return edge_index.box_from_corners(getattr(box, "value", None)) if ok else None


def _box_union(boxes: list[edge_index.Box | None]) -> edge_index.Box | None:
    known = [box for box in boxes if box is not None]
    if not known:
        return None
    low = tuple(min(box[0][i] for box in known) for i in range(3))
    high = tuple(max(box[1][i] for box in known) for i in range(3))
    return low, high  # type: ignore[return-value]


def _overshoot_mm(outer: edge_index.Box, inner: edge_index.Box) -> float:
    """How far ``inner`` sticks out of ``outer`` on its worst side, mm."""
    worst = max(
        max(outer[0][i] - inner[0][i], inner[1][i] - outer[1][i]) for i in range(3)
    )
    return round(max(worst, 0.0) * 1000.0, 6)


def feature_boxes(adapter: Any) -> dict[str, Any]:
    """Whether ``IFeature.GetBox`` could rule features out before their faces are read.

    A scan reads every face's box after each rebuild (about 8,800 on
    MMPLA_Base_v38). If each feature's box held the faces it owns
    (``IFeature.GetFaces``), and the features owned every face of the
    bodies, a box far from a feature would leave all its faces out unread.
    This reads, for each top-level feature with faces, its box and its
    faces' boxes, and counts the faces owned against ``IBody2.GetFaceCount``.
    """
    model = adapter.currentModel
    features, rows, feature_box_s = [], [], 0.0
    feature = call(model, "IModelDoc2", "FirstFeature")
    while feature is not None:
        features.append(feature)
        feature = call(feature, "IFeature", "GetNextFeature")
    owned, box_errors = 0, []
    for feature in features:
        faces = as_list(call(feature, "IFeature", "GetFaces"))
        if not faces:
            continue
        owned += len(faces)
        try:
            box, seconds = _timed(lambda f=feature: _feature_box(f))
        except Exception as error:  # noqa: BLE001 - recorded, the rest still read
            box, seconds = None, 0.0
            box_errors.append(f"{type(error).__name__}: {error}")
        feature_box_s += seconds
        union = _box_union(
            [
                edge_index.box_from_corners(call(face, "IFace2", "GetBox"))
                for face in faces
            ]
        )
        holds = box is not None and edge_index.holds(box, union, edge_index.BOX_SLACK_M)
        rows.append(
            {
                "name": call(feature, "IFeature", "Name"),
                "type": call(feature, "IFeature", "GetTypeName2"),
                "faces": len(faces),
                "box_holds_faces": holds,
                "overshoot_mm": None
                if box is None or union is None
                else _overshoot_mm(box, union),
            }
        )
    body_faces = sum(
        int(call(body, "IBody2", "GetFaceCount") or 0) for body in _bodies(adapter)
    )
    return {
        "features": len(features),
        "with_faces": len(rows),
        "boxes_hold_faces": sum(1 for row in rows if row["box_holds_faces"]),
        "faces_owned": owned,
        "body_faces": body_faces,
        "feature_box_ms": _per_ms(feature_box_s, len(rows)),
        "box_errors": len(box_errors),
        "first_box_error": box_errors[0] if box_errors else None,
        "not_held": [row for row in rows if not row["box_holds_faces"]][:15],
    }


def command_in_progress(adapter: Any, faces: list[Any]) -> dict[str, Any]:
    """Face boxes with ``ISldWorks.CommandInProgress`` off, on, then off again.

    Only with ``--try-command-in-progress``: it made SolidWorks 2026 crash
    sooner in its idle-time refresh (pitfall #26). It is set back to what it
    was even when a read fails.
    """
    app = adapter.swApp

    def boxes() -> float:
        _, seconds = _timed(lambda: [call(face, "IFace2", "GetBox") for face in faces])
        return seconds

    was = bool(app.CommandInProgress)
    off = boxes()
    app.CommandInProgress = True
    try:
        on = boxes()
    finally:
        app.CommandInProgress = was
    return {
        "faces": len(faces),
        "off_ms": _per_ms(off, len(faces)),
        "on_ms": _per_ms(on, len(faces)),
        "off_again_ms": _per_ms(boxes(), len(faces)),
        "restored": bool(app.CommandInProgress) == was,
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
    picks = r.measure(
        f"{label}.face_picks",
        p.raw("face_picks", lambda: face_picks(p.adapter, faces)),
    )
    r.time(f"{label}.pick_ms", picks.get("pick_ms"))
    r.expect(
        f"{label}: every trial pick was taken back",
        picks.get("selection_after") == picks.get("selection_before"),
        picks.get("selection_after"),
        picks.get("selection_before"),
    )
    r.expect(
        f"{label}: a face the pick keeps is the face the boxes find",
        picks.get("same_face_both_ways") == picks.get("found_both_ways"),
        picks.get("same_face_both_ways"),
        picks.get("found_both_ways"),
    )
    r.measure(
        f"{label}.feature_boxes",
        p.raw("feature_boxes", lambda: feature_boxes(p.adapter)),
    )
    if TARGET["command_in_progress"]:
        r.measure(
            f"{label}.command_in_progress",
            p.raw("command_in_progress", lambda: command_in_progress(p.adapter, faces)),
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
    (edge_index.PartIndex, "pick_face"),
    (edge_index.PartIndex, "face_at"),
    (ConvexityReader, "read"),
    (edge_rules.EdgeRuleSelector, "candidates"),
    (edge_rules.EdgeRuleSelector, "select"),
    (edge_rules, "match_rules"),
    (edge_rules, "expand_query"),
    (sw_type_info, "flag_members"),
)
COM_MEMBERS = {
    "IModelDoc2": ("GetUpdateStamp", "ClearSelection2", "FirstFeature"),
    "IModelDocExtension": ("MultiSelect2", "SelectByID2"),
    "ISelectionMgr": ("GetSelectedObjectCount2", "GetSelectedObject6", "DeSelect2"),
    "IEdge": (
        "GetCurve",
        "GetCurveParams2",
        "GetStartVertex",
        "GetEndVertex",
        "GetTwoAdjacentFaces2",
    ),
    "ICurve": ("IsCircle", "IsLine"),
    "IVertex": ("GetPoint",),
    "IFace2": ("GetBox", "GetEdges", "GetClosestPointOn", "GetBody"),
    "IBody2": ("GetFaces", "GetFaceCount", "GetEdgeCount"),
    "IFeature": ("GetBox", "GetFaces", "GetNextFeature", "GetTypeName2"),
    "ISurface": ("EvaluateAtPoint",),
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
    parser.add_argument("--try-command-in-progress", action="store_true")
    known, rest = parser.parse_known_args(args)
    TARGET["command_in_progress"] = known.try_command_in_progress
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
