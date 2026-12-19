"""Check the GlauCO configuration tools live: configurations, values and suppression per configuration.

The GlauCO session (2026-12-19) needed an airless pump's rest and pressed
positions in one assembly; only ``list_configurations`` existed. These were
written and tested on the mock and on fakes only:

* ``manage_configurations`` (``AddConfiguration3``, ``ShowConfiguration2``,
  ``IConfiguration.Name``, ``DeleteConfiguration2``) and
  ``list_configurations``' ``active`` (``ConfigurationManager.ActiveConfiguration``);
* ``set_dimension`` / ``get_dimension`` ``configurations``
  (``IDimension.SetSystemValue3`` with 1 / 2 / 3 and names,
  ``GetSystemValue3(3, names)``);
* ``suppress_feature`` ``configurations`` for a feature or mate
  (``IFeature.SetSuppression2``, ``IsSuppressed2``) and for a component
  (each configuration activated, ``IComponent2.SetSuppression2``, the active
  one put back), and a component given no configurations (the Aggrewell
  probe saw ``suppress_feature`` report a failure on a component it had
  suppressed);
* ``add_mate``'s ``name`` and ``dimension`` (``D1@Distance1``).

Checks, in order (``--only`` takes these names, comma-separated):

``part``
    A 40 x 30 x 10 mm block. Default renamed Rest, Pressed added (active,
    copied from Rest). The depth set to 6 in Pressed only while Rest is
    active, then 8 in all, then 10 in this (Rest): each read back in both,
    and the volumes in each configuration. What ``set_dimension`` given no
    configurations does with two of them is measured (not judged). A 10 mm
    hole suppressed in Pressed only (volumes in both), unsuppressed in all.
    Pressed renamed Down and deleted; deleting the active one is refused.
``assembly``
    Two copies of a 40 x 30 x 10 block, the second 30 mm up, mated Front
    Plane to Front Plane 20 mm apart (a distance mate: its ``name`` and
    ``dimension``). Default renamed Rest, Pressed added with the mate at
    12 mm (this): the boxes are 40 x 30 x 30 at rest, 40 x 30 x 22 pressed.
    The second block suppressed in Pressed only (Rest still active after,
    and its box unchanged; Pressed's box one block), the mate suppressed in
    Rest only and unsuppressed in all, and the second block suppressed and
    resolved again with no configurations given.

Safety, as the speed probe's: it attaches to the running SolidWorks and never
starts one; every document it makes is under the run folder with the
``GlaucoConfigsProbe_`` prefix, and only those are closed (nothing saved)
and deleted. It drives SolidWorks only with ``--live``; ``--dry-run`` runs
the checks on ``MockSolidWorksAdapter`` (its numbers are made up: only an
``error`` status there means something).

Usage (SolidWorks running, nothing else driving it, the user's OK)::

    $env:PYTHONPATH = "src"
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_configs.py --live
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_configs.py --live --only part
    .venv\\Scripts\\python.exe tests/scripts/probe_glauco_configs.py --dry-run
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

from solidworks_mcp.adapters.solidworks import configurations
from solidworks_mcp.adapters.solidworks import io as sw_io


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

DEFAULT_OUT = speed.REPO / "tests" / ".generated" / "glauco_configs_probe"
PREFIX = "GlaucoConfigsProbe_"
TAG = "glauco-configs-probe"

#: The block: 40 x 30 mm on Front, 10 mm deep.
BLOCK = (0.0, 0.0, 40.0, 30.0)
DEPTH = 10.0
#: The hole cut through it: centre and radius, mm.
HOLE = (20.0, 15.0, 5.0)
#: The distance mate at rest and pressed, mm; the second block starts this high.
REST_MM, PRESSED_MM, SECOND_Z = 20.0, 12.0, 30.0
VOLUME_TOLERANCE = 1.0
BOX_TOLERANCE = 0.05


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
        for k in ("status", "message", "error_type", "data", "server_time_s")
        if k in reply
    }


def _close_values(got: Any, want: dict[str, float], tolerance: float = 1e-6) -> bool:
    return isinstance(got, dict) and all(
        isinstance(got.get(k), int | float) and abs(float(got[k]) - v) <= tolerance
        for k, v in want.items()
    )


async def _manage(p: Any, action: str, name: str, new_name: str | None = None) -> Any:
    args = {"action": action, "name": name}
    if new_name is not None:
        args["new_name"] = new_name
    return (await p.ok("manage_configurations", args)).get("data") or {}


async def _values(p: Any, dimension: str) -> Any:
    read = await p.ok("get_dimension", {"name": dimension, "configurations": "all"})
    return (read.get("dimension") or {}).get("by_configuration")


async def _volume_in(p: Any, r: Any, config: str, label: str) -> float | None:
    await _manage(p, "activate", config)
    volume = await p.volume()
    r.measure(f"{label}.volume_mm3", volume)
    return volume


async def _box_in(p: Any, r: Any, config: str, label: str, want: list[float]) -> None:
    await _manage(p, "activate", config)
    reply = await p.call("verify_model", {"bounding_box_mm": want})
    box = _find(reply, "bounding_box_mm")
    r.measure(f"{label}.box", {"reply": _brief(reply), "measured": box})
    size = box.get("size") if isinstance(box, dict) else box
    r.expect(
        f"{label}: the box in {config} is {want} mm",
        isinstance(size, list)
        and len(size) == 3
        and all(
            abs(float(a) - b) <= BOX_TOLERANCE for a, b in zip(size, want, strict=True)
        ),
        size,
        want,
    )


async def _depth_name(p: Any, extrusion: dict[str, Any]) -> str:
    """The block's depth dimension, as ``set_dimension`` takes it."""
    feature = str(_find(extrusion, "name") or "Boss-Extrude1")
    definition = await p.call("get_feature_definition", {"name": feature})
    names = [
        d.get("name")
        for d in _find(definition, "dimensions") or []
        if isinstance(d, dict)
        and isinstance(d.get("value"), int | float)
        and abs(float(d["value"]) - DEPTH) < 1e-6
    ]
    name = str(names[0]) if names else f"D1@{feature}"
    if not p.live:
        await p.adapter.set_dimension(name, DEPTH)  # the mock knows no depth
    return name


# ---- part -------------------------------------------------------------------------------------


async def check_part(p: Any, r: Any) -> None:
    await p.new_part("part")
    x1, y1, x2, y2 = BLOCK
    depth = await _depth_name(p, await speed.block(p, x1, y1, x2, y2, DEPTH))
    r.measure("depth_dimension", depth)

    listed = await p.ok("list_configurations")
    r.measure("listed", _brief(listed) | {"active": listed.get("active")})
    first = (listed.get("configurations") or [None])[0]
    r.expect(
        "list_configurations names the active one",
        listed.get("active") is not None and listed.get("active") == first,
        listed.get("active"),
        first,
    )
    renamed = await _manage(p, "rename", str(listed.get("active") or "Default"), "Rest")
    r.expect("the active one is renamed Rest", renamed.get("active") == "Rest", renamed)
    added = await _manage(p, "add", "Pressed")
    r.measure("added", added)
    r.expect(
        "add makes Pressed, active, from Rest",
        added.get("active") == "Pressed"
        and added.get("previously_active") == "Rest"
        and added.get("configurations") == ["Rest", "Pressed"],
        added,
    )

    await _manage(p, "activate", "Rest")
    named = await p.ok(
        "set_dimension", {"name": depth, "value": 6.0, "configurations": ["Pressed"]}
    )
    r.measure("set_named", _brief(named))
    r.expect(
        "6 mm set in Pressed only (inactive), read back",
        _close_values(
            (named.get("dimension_update") or {}).get("by_configuration"),
            {"Pressed": 6.0},
        ),
        named.get("dimension_update"),
    )
    both = await _values(p, depth)
    r.expect(
        "get_dimension reads Rest 10, Pressed 6",
        _close_values(both, {"Rest": 10.0, "Pressed": 6.0}),
        both,
    )
    area = (x2 - x1) * (y2 - y1)
    for config, want in (("Pressed", 6.0), ("Rest", 10.0)):
        volume = await _volume_in(p, r, config, f"named.{config}")
        r.expect(
            f"{config} is {want:g} mm deep ({area * want:g} mm3)",
            volume is not None and abs(volume - area * want) <= VOLUME_TOLERANCE,
            volume,
            area * want,
        )

    await p.ok("set_dimension", {"name": depth, "value": 8.0, "configurations": "all"})
    every = await _values(p, depth)
    r.expect("8 mm in all", _close_values(every, {"Rest": 8.0, "Pressed": 8.0}), every)
    await p.ok(
        "set_dimension", {"name": depth, "value": 10.0, "configurations": "this"}
    )
    this = await _values(p, depth)
    r.expect(
        "10 mm in this (Rest) only",
        _close_values(this, {"Rest": 10.0, "Pressed": 8.0}),
        this,
    )

    # Measured, not judged: what the old call does with two configurations.
    await p.ok("set_dimension", {"name": depth, "value": 9.0})
    plain = await _values(p, depth)
    r.measure("no_configurations_given", plain)
    r.note(f"set_dimension with no configurations, in Rest, left {plain}")
    await p.ok(
        "set_dimension", {"name": depth, "value": 10.0, "configurations": "this"}
    )
    await p.ok(
        "set_dimension", {"name": depth, "value": 8.0, "configurations": ["Pressed"]}
    )

    cut = await speed.circle_cut(p, *HOLE)
    hole = str(_find(cut, "name"))
    off = await p.ok("suppress_feature", {"name": hole, "configurations": ["Pressed"]})
    r.measure("suppress_hole", _brief(off))
    r.expect(
        "the hole is suppressed in Pressed only",
        (off.get("data") or {}).get("by_configuration") == {"Pressed": True},
        off.get("data"),
    )
    hole_mm3 = math.pi * HOLE[2] ** 2
    for config, want in (("Pressed", area * 8.0), ("Rest", (area - hole_mm3) * 10.0)):
        volume = await _volume_in(p, r, config, f"hole.{config}")
        r.expect(
            f"{config}: {want:.1f} mm3 (the hole {'off' if config == 'Pressed' else 'on'})",
            volume is not None and abs(volume - want) <= VOLUME_TOLERANCE,
            volume,
            round(want, 1),
        )
    on = await p.ok(
        "suppress_feature", {"name": hole, "suppress": False, "configurations": "all"}
    )
    r.expect(
        "the hole is unsuppressed in all",
        (on.get("data") or {}).get("by_configuration")
        == {"Rest": False, "Pressed": False},
        on.get("data"),
    )

    down = await _manage(p, "rename", "Pressed", "Down")
    r.expect(
        "Pressed renamed Down", down.get("configurations") == ["Rest", "Down"], down
    )
    refused = await p.call(
        "manage_configurations", {"action": "delete", "name": "Rest"}
    )
    r.expect(
        "deleting the active one is refused",
        refused.get("status") == "error"
        and "active configuration" in str(refused.get("message")),
        _brief(refused),
    )
    gone = await _manage(p, "delete", "Down")
    r.expect("Down deleted", gone.get("configurations") == ["Rest"], gone)


# ---- assembly ---------------------------------------------------------------------------------


async def check_assembly(p: Any, r: Any) -> None:
    block_file = await p.new_part("block")
    x1, y1, x2, y2 = BLOCK
    await speed.block(p, x1, y1, x2, y2, DEPTH)
    await p.save_in_place()
    await p.ok("close_model", {})
    await p.new_assembly("pump")
    names = []
    for z in (0.0, SECOND_Z):
        placed = await p.ok(
            "insert_component", {"file_path": str(block_file), "x": 0, "y": 0, "z": z}
        )
        names.append(str((placed.get("component") or {}).get("component")))
    body, trigger = names
    mated = await p.ok(
        "add_mate",
        {
            "component_a": body,
            "component_b": trigger,
            "mate_type": "distance",
            "distance": REST_MM,
        },
    )
    mate = mated.get("mate") or {}
    r.measure("mate", mate)
    mate_name, dimension = str(mate.get("name")), str(mate.get("dimension"))
    r.expect(
        "add_mate names the distance mate and its dimension",
        mate_name.startswith("Distance") and dimension == f"D1@{mate_name}",
        {"name": mate.get("name"), "dimension": mate.get("dimension")},
    )

    listed = await p.ok("list_configurations")
    await _manage(p, "rename", str(listed.get("active") or "Default"), "Rest")
    await _manage(p, "add", "Pressed")
    pressed = await p.ok(
        "set_dimension",
        {"name": dimension, "value": PRESSED_MM, "configurations": "this"},
    )
    r.measure("set_mate", _brief(pressed))
    values = await _values(p, dimension)
    r.expect(
        "the mate reads 20 mm at rest, 12 pressed",
        _close_values(values, {"Rest": REST_MM, "Pressed": PRESSED_MM}),
        values,
    )
    width, height = x2 - x1, y2 - y1
    await _box_in(p, r, "Pressed", "mate", [width, height, PRESSED_MM + DEPTH])
    await _box_in(p, r, "Rest", "mate", [width, height, REST_MM + DEPTH])

    off = await p.ok(
        "suppress_feature", {"name": trigger, "configurations": ["Pressed"]}
    )
    data = off.get("data") or {}
    r.measure("suppress_component", _brief(off))
    r.expect(
        "the second block is suppressed in Pressed only (a component)",
        data.get("kind") == "component"
        and data.get("by_configuration") == {"Pressed": True},
        data,
    )
    after = await p.ok("list_configurations")
    r.expect("Rest is active again", after.get("active") == "Rest", after.get("active"))
    await _box_in(p, r, "Rest", "suppressed", [width, height, REST_MM + DEPTH])
    await _box_in(p, r, "Pressed", "suppressed", [width, height, DEPTH])
    await _manage(p, "activate", "Rest")

    mate_off = await p.ok(
        "suppress_feature", {"name": mate_name, "configurations": ["Rest"]}
    )
    r.measure("suppress_mate", _brief(mate_off))
    r.expect(
        "the mate is suppressed in Rest only",
        (mate_off.get("data") or {}).get("by_configuration") == {"Rest": True},
        mate_off.get("data"),
    )
    mate_on = await p.ok(
        "suppress_feature",
        {"name": mate_name, "suppress": False, "configurations": "all"},
    )
    r.expect(
        "the mate is unsuppressed in all",
        (mate_on.get("data") or {}).get("by_configuration")
        == {"Rest": False, "Pressed": False},
        mate_on.get("data"),
    )

    plain_off = await p.call("suppress_feature", {"name": trigger})
    plain_on = await p.call("suppress_feature", {"name": trigger, "suppress": False})
    r.measure("component_plain", {"off": _brief(plain_off), "on": _brief(plain_on)})
    r.expect(
        "a component with no configurations is suppressed, then resolved",
        plain_off.get("status") == "success"
        and (plain_off.get("data") or {}).get("suppressed") is True
        and plain_on.get("status") == "success"
        and (plain_on.get("data") or {}).get("suppressed") is False,
        (plain_off.get("message"), plain_on.get("message")),
    )


CHECKS: dict[str, Any] = {
    check.name: check
    for check in (
        Check(
            "part",
            check_part,
            "configurations managed; a depth and a hole per configuration",
            (
                *speed._BUILD,
                *speed._CUT,
                "get_feature_definition",
                "list_configurations",
                "manage_configurations",
                "set_dimension",
                "get_dimension",
                "suppress_feature",
            ),
            ("GlaucoConfigsProbe_part.SLDPRT",),
            2.0,
        ),
        Check(
            "assembly",
            check_assembly,
            "a distance mate and a component per configuration",
            (
                *speed._BUILD,
                "close_model",
                "create_assembly",
                "insert_component",
                "add_mate",
                "list_configurations",
                "manage_configurations",
                "set_dimension",
                "get_dimension",
                "suppress_feature",
                "verify_model",
            ),
            ("GlaucoConfigsProbe_block.SLDPRT", "GlaucoConfigsProbe_pump.SLDASM"),
            3.0,
        ),
    )
}

MEMBERS = (
    (configurations, "manage"),
    (configurations, "set_dimension"),
    (configurations, "suppress_feature"),
    (configurations, "suppress_component"),
    (sw_io, "_mate_names"),
)

COM_MEMBERS = {
    "IModelDoc2": (
        "AddConfiguration3",
        "ShowConfiguration2",
        "DeleteConfiguration2",
        "GetConfigurationByName",
        "GetConfigurationNames",
    ),
    "IDimension": ("SetSystemValue3", "GetSystemValue3", "GetSystemValue2"),
    "IFeature": ("SetSuppression2", "IsSuppressed2"),
    "IComponent2": ("SetSuppression2", "GetSuppression2"),
}

GLAUCO_CONFIGS = speed.ProbeKind(
    tag=TAG,
    prefix=PREFIX,
    default_out=DEFAULT_OUT,
    about="the GlauCO configuration tools",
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
    return speed.main(args, GLAUCO_CONFIGS)


if __name__ == "__main__":
    raise SystemExit(main())
