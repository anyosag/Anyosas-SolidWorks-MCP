"""Check the MMPLA speed request's other fixes live: patterns, workflows, heavy threads.

The MMPLA Base session (2026-12-15, MMPLA_Base_v38: about 27,000 mm3, 1,778
wells) reported, besides ``select_edges``:

* ``pattern_circular`` failing with "produced no geometry" on rings of 0.5 mm
  wells, though SolidWorks built them (``built_check``);
* four ``create_thread`` calls taking 60 to 73 s each (``server_time_s``
  60.2, 72.3, 72.4, 72.8 on 2026-12-16), each ending with a forced rebuild of
  the whole part (now ``EditRebuild3``, ``threads.rebuild_changed``) and
  finding its edge by reading every face's box (now SolidWorks' picks,
  ``threads._picked_circle``);
* ``execute_workflow``'s summary dropping read steps' answers, and repeated
  saves of 1.3 to 2.7 s each (``skip_repeated_saves``).

Checks, in order (``--only`` takes these names, comma-separated):

``patterns``
    A 150 x 150 x 1.2 mm plate on Front (27,000 mm3) and one 0.5 mm well
    0.3 mm deep at (60, 10). A mirror of the well about the Right Plane
    succeeds and removes one well; a mirror about a plane 400 mm away is
    refused; a ring of 24 about the Z axis succeeds with faces and removes 23
    wells; a ring about an axis 500 mm away is refused.
``workflow``
    A 40 x 30 x 10 block built in one ``execute_workflow``, then
    ``get_mass_properties``, ``verify_model``, ``list_features`` and
    ``list_bodies`` steps: each summary keeps its answer. Then two cuts with
    three ``save_part`` steps, with ``skip_repeated_saves`` (two skipped, the
    last one saves) and without (three saves), timed.
``threads_heavy``
    Only with ``--part``: that part is copied into the run folder (the
    original is only read) and opened, ``--rollback-before`` puts the
    rollback bar above that feature, and MMPLA's four ``create_thread`` calls
    (M5x0.8 on the post tops of MMPLA_Base) are made on the copy, each timed
    and checked for failing features; how many edges SolidWorks' picks found
    is counted. Rolled back, the features below the bar don't rebuild, so
    the times are not quite MMPLA's case; the forced rebuild was the whole
    part either way.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes or opens is under the run folder with
the ``MmplaSpeedProbe_`` prefix, and only those are closed (nothing saved)
and deleted. It drives SolidWorks only with ``--live``; ``--dry-run`` runs
the checks on ``MockSolidWorksAdapter``.

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_speed.py --live --only patterns,workflow
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_speed.py --live --only threads_heavy --part <MMPLA_Base_v39.SLDPRT> --rollback-before Post_Thread_M5_L
    .venv\\Scripts\\python.exe tests/scripts/probe_mmpla_speed.py --dry-run
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import edge_index, threads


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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "mmpla_speed_probe"
PREFIX = "MmplaSpeedProbe_"
TAG = "mmpla-speed-probe"

#: ``--part`` and ``--rollback-before``, set by :func:`main`.
TARGET: dict[str, Any] = {"part": None, "rollback_before": None}

#: One 0.5 mm well 0.3 mm deep, mm3.
WELL_MM3 = math.pi * 0.25**2 * 0.3

#: MMPLA Design's four create_thread calls (2026-12-16, MMPLA_Base).
MMPLA_THREADS = tuple(
    {
        "size": "M5x0.8",
        "edge_point": point,
        "length_mm": 4.5,
        "start_offset_mm": 1.3,
        "diameter_offset_mm": -0.2,
    }
    for point in (
        [-31.432725, 21.0, 6.0],
        [54.419259, 31.5, 6.0],
        [19.316363, 71.3, 6.0],
        [19.316363, -8.3, 6.0],
    )
)

#: Their ``server_time_s`` in the MMPLA session, on the old code.
MMPLA_THREAD_S = (60.224, 72.341, 72.407, 72.819)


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


def _refused(reply: dict[str, Any], *words: str) -> bool:
    """Whether ``reply`` is an error whose message holds one of ``words``."""
    message = str(reply.get("message") or "")
    return reply.get("status") == "error" and any(w in message for w in words)


def _brief(reply: dict[str, Any]) -> dict[str, Any]:
    return {
        k: reply.get(k)
        for k in ("status", "message", "error_type", "server_time_s", "execution_time")
        if k in reply
    }


# ---- patterns ----------------------------------------------------------------------


async def check_patterns(p: Any, r: Any) -> None:
    await p.new_part("patterns")
    await speed.block(p, -75.0, -75.0, 75.0, 75.0, 1.2)
    sketch = await p.ok("create_sketch", {"plane": "Front"})
    await p.ok("add_circle", {"center_x": 60.0, "center_y": 10.0, "radius": 0.25})
    await p.ok("exit_sketch")
    cut = await p.ok(
        "create_cut_extrude", {"depth": 0.3, "sketch_name": sketch["sketch"]["name"]}
    )
    seed = str(_find(cut, "name"))

    mirrored = await p.call(
        "mirror_feature",
        {"features": [seed], "mirror_plane": "Right Plane", "mirror_bodies": False},
    )
    r.measure("mirror", _brief(mirrored))
    r.expect(
        "a mirror of one 0.5 mm well on the 27,000 mm3 plate succeeds",
        mirrored.get("status") == "success",
        mirrored.get("message"),
    )
    change = _find(mirrored, "volume_change")
    r.expect(
        "the mirror removes one well",
        change is not None and abs(float(change) + WELL_MM3) < 0.005,
        change,
        round(-WELL_MM3, 4),
    )
    r.measure("mirror.faces_made", _find(mirrored, "faces_made"))

    plane = await p.ok(
        "create_reference_plane", {"reference": "Right Plane", "offset": 400.0}
    )
    far = await p.call(
        "mirror_feature",
        {
            "features": [seed],
            "mirror_plane": str(_find(plane, "name")),
            "mirror_bodies": False,
        },
    )
    r.measure("far_mirror", _brief(far))
    r.expect(
        "a mirror about a plane 400 mm away is refused",
        _refused(far, "no new geometry", "failed to rebuild"),
        far.get("message"),
    )

    axis = await p.ok("create_axis", {"reference": "z"})
    ring = await p.call(
        "pattern_circular",
        {"features": [seed], "axis": str(_find(axis, "name")), "count": 24},
    )
    r.measure("ring", _brief(ring))
    r.time("ring_server_s", ring.get("server_time_s"))
    r.expect(
        "a ring of 24 wells 0.5 mm across succeeds (it failed before)",
        ring.get("status") == "success",
        ring.get("message"),
    )
    faces = _find(ring, "faces_made")
    r.expect("the ring holds faces", isinstance(faces, int) and faces > 0, faces)
    change = _find(ring, "volume_change")
    r.expect(
        "the ring removes 23 wells",
        change is not None and abs(float(change) + 23 * WELL_MM3) < 0.02,
        change,
        round(-23 * WELL_MM3, 4),
    )

    far_ring = await p.call(
        "pattern_circular",
        {
            "features": [seed],
            "axis_point": [500.0, 0.0, 0.0],
            "axis_direction": [0.0, 0.0, 1.0],
            "count": 6,
        },
    )
    r.measure("far_ring", _brief(far_ring))
    r.expect(
        "a ring about an axis 500 mm away is refused",
        _refused(far_ring, "produced no geometry", "failed to rebuild"),
        far_ring.get("message"),
    )


# ---- workflow ----------------------------------------------------------------------

_BLOCK_STEPS = [
    {"create_sketch": {"plane": "Front"}},
    {"add_rectangle": {"x1": 0.0, "y1": 0.0, "x2": 40.0, "y2": 30.0}},
    {"exit_sketch": {}},
    {"create_extrusion": {"depth": 10.0}},
]


def _cut_steps(x: float, y: float) -> list[dict[str, Any]]:
    return [
        {"create_sketch": {"plane": "Front"}},
        {"add_circle": {"center_x": x, "center_y": y, "radius": 2.0}},
        {"exit_sketch": {}},
        {"create_cut_extrude": {"depth": 5.0}},
    ]


def _saves_workflow(skip: bool, x: float) -> dict[str, Any]:
    return {
        "skip_repeated_saves": skip,
        "steps": [
            {"save_part": {}},
            *_cut_steps(x, 10.0),
            {"save_part": {}},
            *_cut_steps(x, 20.0),
            {"save_part": {}},
        ],
    }


async def check_workflow(p: Any, r: Any) -> None:
    path = await p.new_part("workflow")
    reply = await p.ok(
        "execute_workflow",
        {
            "steps": [
                *_BLOCK_STEPS,
                {"get_mass_properties": {}},
                {
                    "verify_model": {
                        "volume_mm3": 12000.0,
                        "bounding_box_mm": [40, 30, 10],
                    }
                },
                {"list_features": {}},
                {"list_bodies": {}},
            ]
        },
    )
    steps = list(reply.get("steps") or [])
    r.measure("read_steps", steps[4:])
    mass, verify, features, bodies = (steps + [{}] * 8)[4:8]
    volume = _find(mass, "volume")
    value = volume.get("value") if isinstance(volume, dict) else volume
    r.expect(
        "the mass-properties step keeps its volume",
        isinstance(value, int | float) and abs(float(value) - 12000.0) < 1.0,
        value,
        12000.0,
    )
    r.expect(
        "the verify_model step keeps its checks and box",
        bool(verify.get("checks")) and _find(verify, "bounding_box_mm") is not None,
        {"checks": bool(verify.get("checks")), "box": _find(verify, "bounding_box_mm")},
    )
    r.expect(
        "the list_features step keeps its list",
        isinstance(features.get("features"), list) and len(features["features"]) > 0,
        len(features.get("features") or []),
    )
    r.expect(
        "the list_bodies step keeps its list",
        isinstance(_find(bodies, "bodies"), list),
        _find(bodies, "bodies"),
    )

    before = path.stat().st_mtime if path.exists() else None  # the mock writes none
    skipping = await p.ok("execute_workflow", _saves_workflow(True, 8.0))
    after = path.stat().st_mtime if path.exists() else None
    done = list(skipping.get("steps") or [])
    skipped = [i for i, step in enumerate(done) if step.get("status") == "skipped"]
    r.measure("skipped_steps", [done[i] for i in skipped])
    r.expect("two of the three saves are skipped", len(skipped) == 2, skipped)
    r.expect(
        "the last save runs",
        bool(done) and done[-1].get("status") == "success",
        done[-1].get("status") if done else None,
    )
    if before is not None and after is not None:
        r.expect("the file was saved", after > before, after - before)
    r.time("skipping_workflow_s", skipping.get("execution_time"))
    saving = await p.ok("execute_workflow", _saves_workflow(False, 32.0))
    r.time("saving_workflow_s", saving.get("execution_time"))
    saves = [
        step.get("execution_time")
        for step in saving.get("steps") or []
        if step.get("tool") == "save_part"
    ]
    r.measure("save_step_s", saves)


# ---- heavy threads -----------------------------------------------------------------


@contextmanager
def _edge_picks() -> Iterator[dict[str, int]]:
    """Count ``PartIndex.pick_edge`` calls and the edges they found, during the block."""
    counts = {"asked": 0, "found": 0}
    original = edge_index.PartIndex.pick_edge

    def counted(self: Any, point_mm: list[float], within_m: float) -> Any:
        counts["asked"] += 1
        edge = original(self, point_mm, within_m)
        counts["found"] += edge is not None
        return edge

    edge_index.PartIndex.pick_edge = counted  # type: ignore[method-assign]
    try:
        yield counts
    finally:
        edge_index.PartIndex.pick_edge = original  # type: ignore[method-assign]


async def check_threads_heavy(p: Any, r: Any) -> None:
    source = TARGET["part"]
    if not source:
        raise Skip("no --part given")
    p.require_live("threads_heavy")
    copy = p.file("Copy", ".SLDPRT")
    shutil.copy2(source, copy)
    opened = await p.ok("open_model", {"file_path": str(copy)})
    title = (opened.get("model") or opened.get("data") or {}).get("title")
    if title:
        p.created.add(str(title))
    r.time("open_s", p.last_wall)
    if TARGET["rollback_before"]:
        await p.ok("set_rollback", {"before": TARGET["rollback_before"]})
        r.time("rollback_s", p.last_wall)
    with _edge_picks() as picks:
        for number, (args, old_s) in enumerate(
            zip(MMPLA_THREADS, MMPLA_THREAD_S, strict=True), start=1
        ):
            reply = await p.call("create_thread", dict(args))
            r.measure(f"thread{number}", _brief(reply))
            r.time(f"thread{number}_server_s", reply.get("server_time_s"))
            r.expect(
                f"thread {number} at {args['edge_point']} is made",
                reply.get("status") == "success",
                reply.get("message"),
            )
            failing = _find(reply, "failing_features")
            r.expect(f"thread {number}: no feature fails", not failing, failing)
            r.note(
                f"thread {number}: {reply.get('server_time_s')} s here, "
                f"{old_s} s in the MMPLA session"
            )
    r.measure("edge_picks", dict(picks))
    r.expect(
        "SolidWorks' picks found each thread's edge",
        picks["found"] == len(MMPLA_THREADS),
        picks,
    )


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "patterns",
            check_patterns,
            "small rings and mirrors on a big part succeed; empty ones are refused",
            (
                *speed._BUILD,
                "add_circle",
                "create_cut_extrude",
                "mirror_feature",
                "create_reference_plane",
                "create_axis",
                "pattern_circular",
            ),
            ("MmplaSpeedProbe_patterns.SLDPRT",),
            1.5,
        ),
        Check(
            "workflow",
            check_workflow,
            "read steps keep their answers; skip_repeated_saves saves once",
            (
                "create_part",
                "execute_workflow",
                "get_mass_properties",
                "verify_model",
                "list_features",
                "list_bodies",
                "save_part",
            ),
            ("MmplaSpeedProbe_workflow.SLDPRT",),
            1.5,
        ),
        Check(
            "threads_heavy",
            check_threads_heavy,
            "MMPLA's four create_thread calls on a copy of the heavy part, timed",
            ("open_model", "set_rollback", "create_thread"),
            ("MmplaSpeedProbe_Copy.SLDPRT (a copy of --part)",),
            6.0,
            raw_com="counts PartIndex.pick_edge",
        ),
    )
}

MEMBERS = (
    (edge_index.PartIndex, "pick_edge"),
    (threads, "find_circular_edge"),
    (threads, "rebuild_changed"),
)

MMPLA_SPEED = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the MMPLA speed request's pattern, workflow and thread fixes",
    checks=CHECKS,
    members=MEMBERS,
    com_members={},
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
    known, rest = parser.parse_known_args(args)
    if known.part:
        part = Path(known.part)
        if not part.is_file():
            raise SystemExit(f"--part {part} is not a file")
        TARGET["part"] = part
    TARGET["rollback_before"] = known.rollback_before
    return speed.main(rest, MMPLA_SPEED)


if __name__ == "__main__":
    raise SystemExit(main())
