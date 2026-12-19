"""The space components close between them (``enclosed_volume``).

The GlauCO airless pump session (2026-12-19) needed its dose: the chamber
the cap's bore, the valve and the piston close, at rest and pressed (two
calls, with the piston moved between them by ``set_component_transform``).
``volume_by_plane``'s ``enclosed`` mode works in one part and needs a plane
for the space to open at. This works on the components of an assembly as
they are placed (or on the bodies of a part), and counts only space closed
on every side.

How, on temporary bodies only, so nothing is added to any document:

* each component's solid bodies (``IComponent2.GetBodies2``, in its part's
  coordinates), copied and placed by its ``Transform2`` (``IBody2.Copy``,
  ``ApplyTransform``), as ``check_interference`` places them; in a part,
  its bodies as they are;
* the region searched: the box around those bodies (``GetBodyBox``), or the
  ``box_mm`` given. A cube a little larger than the region, made by
  ``IModeler.CreateBodyFromBox3`` and moved onto its centre as
  ``plane_volume.half_space`` makes its cubes. Its side is the region's
  diagonal plus a margin, so it holds the region whichever way SolidWorks
  turns it about its axis;
* the cube less every body (``Operations2`` cut, on copies:
  ``plane_volume.subtract``) leaves the space around them in pieces;
* a piece that lies within the region is closed on every side: a cavity.
  The space outside the region is all one piece (no body is there), so a
  piece reaching past the region joins it and is open: with ``box_mm``, a
  cavity the box cuts through counts as open. The piece's ``GetBodyBox``
  decides when it lies inside; otherwise its extreme points
  (``IBody2.GetExtremePoint``) do, as that box can be loose. Each cavity's
  volume and centre come from ``GetMassProperties``, its box from its
  extreme points.

No cavity means the space they bound is open somewhere: a gap between two
of them, an opening, or nothing closed at all.

:func:`box_cavities` is the same on boxes: the mock adapter's geometry.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import Any

from .. import sw_type_info as _sw_type_info
from . import limits
from .bodies import (
    _box_m,
    _mass_m,
    _math_utility,
    box_center,
    box_inside,
    box_overlap,
    find_bodies,
    grow_box,
    solid_bodies,
    union_box,
)
from .clearance import InvalidRequest
from .linear_travel import placed_bodies, shown_components, unusable
from .plane_volume import _extreme, _modeler, half_space, subtract

#: Space (mm) the cube leaves around the region on every side.
MARGIN_MM = 2.0
#: How far (m) past the region a cavity may reach (rounding).
_PAD_M = 1e-6
#: The most cavities the reply lists (``cavity_count`` counts them all).
MAX_LISTED = 20
#: The cube's axis: any will do, as its side holds the region turned any way.
_UP = [0.0, 0.0, 1.0]

Box = list[float]


def corner_box(box: Sequence[float]) -> Box:
    """``[x1, y1, z1, x2, y2, z2]``, low corner first, from two opposite corners."""
    values = [float(v) for v in box]
    return [min(values[k], values[k + 3]) for k in range(3)] + [
        max(values[k], values[k + 3]) for k in range(3)
    ]


def box_problem(box_mm: Sequence[float] | None) -> str | None:
    """What is wrong with a region's box, or None."""
    if box_mm is None:
        return None
    if len(box_mm) != 6:
        return "box_mm is six numbers: two opposite corners [x1, y1, z1, x2, y2, z2]."
    box = corner_box(box_mm)
    if any(box[k + 3] - box[k] <= 0.0 for k in range(3)):
        return "box_mm has no volume: its corners must differ along x, y and z."
    return None


def around(boxes: Sequence[Sequence[float]]) -> Box:
    """The box around ``boxes``."""
    found = corner_box(boxes[0])
    for box in boxes[1:]:
        found = union_box(found, box)
    return found


def cube_for(region: Sequence[float], margin: float) -> tuple[list[float], float]:
    """Where a cube holding the region grown by ``margin`` stands, and its side.

    The side is the grown region's diagonal, so the cube holds it however it
    turns about its axis (:data:`_UP`). Returns the centre of its base, as
    ``plane_volume.half_space`` takes it, and the side.
    """
    grown = grow_box(region, margin)
    side = math.dist(grown[:3], grown[3:])
    centre = box_center(region)
    return [centre[0], centre[1], centre[2] - side / 2.0], side


def cavity_reply(
    found: Sequence[dict[str, Any]], open_pieces: int, min_volume_mm3: float
) -> dict[str, Any]:
    """The cavities (``volume_mm3``, ``box_mm``, ``centre_mm``), summed and sorted.

    Returns:
        dict[str, Any]: ``closed``, ``cavity_count``, ``total_mm3``,
        ``total_ml``, ``cavities`` (largest first, at most
        :data:`MAX_LISTED`, each with ``volume_ml``), ``open_pieces``,
        ``ignored`` (``count`` and ``volume_mm3`` under ``min_volume_mm3``)
        and ``min_volume_mm3``.
    """
    kept = sorted(
        (c for c in found if c["volume_mm3"] >= min_volume_mm3),
        key=lambda c: -c["volume_mm3"],
    )
    small = [c["volume_mm3"] for c in found if c["volume_mm3"] < min_volume_mm3]
    total = sum(c["volume_mm3"] for c in kept)
    return {
        "closed": bool(kept),
        "cavity_count": len(kept),
        "total_mm3": round(total, 6) + 0.0,
        "total_ml": round(total / 1000.0, 6) + 0.0,
        "cavities": [
            {**c, "volume_ml": round(c["volume_mm3"] / 1000.0, 6) + 0.0}
            for c in kept[:MAX_LISTED]
        ],
        "open_pieces": open_pieces,
        "ignored": {"count": len(small), "volume_mm3": round(sum(small), 6) + 0.0},
        "min_volume_mm3": float(min_volume_mm3),
    }


# ---- boxes: the mock adapter's geometry -------------------------------------------


def box_cavities(
    solids_mm: Sequence[Sequence[float]], region_mm: Sequence[float] | None = None
) -> tuple[list[dict[str, Any]], int]:
    """The space boxes close between them (mm): the cavities and the open pieces.

    The cube around the region is cut into cells at every box's sides; each
    cell is solid or empty, and the empty ones joined face to face are the
    pieces. A piece within the region is a cavity.

    Args:
        solids_mm: The solid boxes.
        region_mm: Where to look; the box around the solids when None.

    Returns:
        tuple: The cavities (``volume_mm3``, ``box_mm``, ``centre_mm``) and
        how many pieces are open.
    """
    solids = [corner_box(s) for s in solids_mm]
    region = corner_box(region_mm) if region_mm is not None else around(solids)
    outer = grow_box(region, MARGIN_MM)
    clipped = [shared for s in solids if (shared := box_overlap(s, outer)) is not None]
    axes = [
        sorted(
            {outer[k], outer[k + 3]}
            | {c[k] for c in clipped}
            | {c[k + 3] for c in clipped}
        )
        for k in range(3)
    ]
    counts = [len(a) - 1 for a in axes]

    def lower(cell: tuple[int, ...], k: int) -> float:
        return axes[k][cell[k]]

    def upper(cell: tuple[int, ...], k: int) -> float:
        return axes[k][cell[k] + 1]

    def filled(cell: tuple[int, ...]) -> bool:
        middle = [(lower(cell, k) + upper(cell, k)) / 2.0 for k in range(3)]
        return any(all(c[k] < middle[k] < c[k + 3] for k in range(3)) for c in clipped)

    empty = {
        cell
        for cell in itertools.product(*(range(n) for n in counts))
        if not filled(cell)
    }
    seen: set[tuple[int, ...]] = set()
    cavities: list[dict[str, Any]] = []
    open_pieces = 0
    for first in sorted(empty):
        if first in seen:
            continue
        group, stack = [], [first]
        seen.add(first)
        while stack:
            cell = stack.pop()
            group.append(cell)
            for k, step in itertools.product(range(3), (-1, 1)):
                near = tuple(cell[a] + (step if a == k else 0) for a in range(3))
                if near in empty and near not in seen:
                    seen.add(near)
                    stack.append(near)
        box = [min(lower(c, k) for c in group) for k in range(3)] + [
            max(upper(c, k) for c in group) for k in range(3)
        ]
        if not box_inside(box, region, 1e-9):
            open_pieces += 1
            continue
        sizes = [math.prod(upper(c, k) - lower(c, k) for k in range(3)) for c in group]
        volume = sum(sizes)
        centre = [
            sum(
                size * (lower(c, k) + upper(c, k)) / 2.0
                for c, size in zip(group, sizes, strict=True)
            )
            / volume
            for k in range(3)
        ]
        cavities.append(
            {
                "volume_mm3": round(volume, 6) + 0.0,
                "box_mm": [round(v, 4) + 0.0 for v in box],
                "centre_mm": [round(v, 4) + 0.0 for v in centre],
            }
        )
    return cavities, open_pieces


# ---- COM --------------------------------------------------------------------------


def _mm(values: Sequence[float]) -> list[float]:
    return [round(float(v) * 1000.0, 4) + 0.0 for v in values]


def _axis(k: int, sign: float) -> list[float]:
    direction = [0.0, 0.0, 0.0]
    direction[k] = sign
    return direction


def lies_within(adapter: Any, piece: Any, region: Sequence[float]) -> bool:
    """Whether a temporary piece lies within ``region`` (metres).

    Its ``GetBodyBox`` first; when that reaches past the region (it can be
    loose), its extreme point along each axis, stopping at the first past it.
    A point that doesn't read counts as past it.
    """
    loose = _box_m(adapter, piece)
    if loose is not None and box_inside(loose, region, _PAD_M):
        return True
    for k, sign in itertools.product(range(3), (-1.0, 1.0)):
        far = _extreme(adapter, piece, _axis(k, sign))
        limit = region[k] if sign < 0 else region[k + 3]
        if far is None or sign * (far[k] - limit) > _PAD_M:
            return False
    return True


def tight_box(adapter: Any, piece: Any) -> Box | None:
    """A piece's box from its extreme points (metres); ``GetBodyBox`` if one doesn't read."""
    low, high = [], []
    for k in range(3):
        least = _extreme(adapter, piece, _axis(k, -1.0))
        most = _extreme(adapter, piece, _axis(k, 1.0))
        if least is None or most is None:
            return _box_m(adapter, piece)
        low.append(least[k])
        high.append(most[k])
    return low + high


def _measure(
    adapter: Any,
    kind: str,
    names: list[str],
    skipped: list[dict[str, str]],
    pieces: Sequence[tuple[str, Any, Box | None]],
    box_mm: Sequence[float] | None,
    min_volume_mm3: float,
) -> dict[str, Any]:
    """Cut the bodies from a cube around the region; the pieces within it are cavities.

    Raises:
        RuntimeError: A box or a cavity's volume didn't read, or a temporary
            body failed.
    """
    boxes = [box for _name, _body, box in pieces if box is not None]
    if len(boxes) != len(pieces):
        raise RuntimeError("A body's box could not be read (GetBodyBox).")
    if box_mm is not None:
        region = [v / 1000.0 for v in corner_box(box_mm)]
    else:
        region = around(boxes)
    foot, side = cube_for(region, MARGIN_MM / 1000.0)
    modeler, utility = _modeler(adapter), _math_utility(adapter)
    cube = half_space(adapter, modeler, utility, foot, _UP, 1.0, side)
    left = subtract(
        adapter,
        cube,
        [(name, body) for name, body, _box in pieces],
        "cutting the components from the box around them",
    )
    cavities, open_pieces = [], 0
    for piece in left:
        limits.check("sorting the space left into cavities")
        if not lies_within(adapter, piece, region):
            open_pieces += 1
            continue
        props = _mass_m(adapter, piece)
        if not props:
            raise RuntimeError(
                "A cavity's volume could not be read (GetMassProperties)."
            )
        box = tight_box(adapter, piece)
        cavities.append(
            {
                "volume_mm3": round(props[3] * 1e9, 6) + 0.0,
                "box_mm": _mm(box) if box else None,
                "centre_mm": _mm(props[:3]),
            }
        )
    return {
        "kind": kind,
        "components": names,
        "skipped": skipped,
        "region_mm": _mm(region),
        "region": "given" if box_mm is not None else "around",
        **cavity_reply(cavities, open_pieces, min_volume_mm3),
    }


def _check(
    names: Sequence[str] | None, box_mm: Sequence[float] | None, what: str
) -> None:
    problem = box_problem(box_mm)
    if problem:
        raise InvalidRequest(problem)
    if names is not None and len(set(names)) != len(names):
        raise InvalidRequest(f"{what} names one twice.")


def component_enclosed_volume(
    adapter: Any,
    components: Sequence[str] | None = None,
    box_mm: Sequence[float] | None = None,
    min_volume_mm3: float = 0.01,
) -> dict[str, Any]:
    """The cavities components of the active assembly close between them.

    Args:
        adapter: A connected adapter with an assembly as ``currentModel``.
        components: Top-level components, as ``list_components`` names them;
            every shown one when None (those without a solid body are passed
            over: ``skipped``).
        box_mm: Where to look (assembly coordinates, mm); around them when None.
        min_volume_mm3: Smaller cavities are ``ignored``.

    Raises:
        InvalidRequest: A bad box, a component named twice, or one that is
            suppressed or holds no solid body; or no solid body at all.
        Exception: A component isn't in the assembly.
        RuntimeError: A placement, a box or a temporary body failed.
    """
    from .io import _find_components

    _check(components, box_mm, "components")
    model = adapter.currentModel
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    skipped: list[dict[str, str]] = []
    if components:
        found = _find_components(adapter, assembly, list(components))
        names = list(components)
    else:
        found, skipped = shown_components(adapter, assembly)
        names = list(found)
    utility = _math_utility(adapter)
    pieces: list[tuple[str, Any, Box | None]] = []
    used = []
    for name in names:
        try:
            _bodies, placed, _data = placed_bodies(
                adapter, utility, name, found[name], f"component {name!r}"
            )
        except InvalidRequest as exc:
            if components:
                raise
            skipped.append({"name": name, "why": unusable(exc)})
            continue
        used.append(name)
        pieces.extend((name, piece, box) for piece, box in placed)
    if not pieces:
        raise InvalidRequest("no shown component of the assembly holds a solid body.")
    return _measure(
        adapter, "components", used, skipped, pieces, box_mm, min_volume_mm3
    )


def body_enclosed_volume(
    adapter: Any,
    bodies: Sequence[str] | None = None,
    box_mm: Sequence[float] | None = None,
    min_volume_mm3: float = 0.01,
) -> dict[str, Any]:
    """The cavities solid bodies of the active part close between them (or inside one).

    Raises:
        InvalidRequest: A bad box or a body named twice.
        LookupError: A body isn't in the part.
        RuntimeError: The part has no solid body, or a temporary body failed.
    """
    _check(bodies, box_mm, "components")
    model = adapter.currentModel
    if bodies:
        found = find_bodies(adapter, model, list(bodies))
        chosen = [(name, found[name]) for name in bodies]
    else:
        chosen = solid_bodies(adapter, model)
    if not chosen:
        raise RuntimeError("The part has no solid body to measure.")
    pieces = [(name, body, _box_m(adapter, body)) for name, body in chosen]
    return _measure(
        adapter,
        "bodies",
        [name for name, _body in chosen],
        [],
        pieces,
        box_mm,
        min_volume_mm3,
    )
