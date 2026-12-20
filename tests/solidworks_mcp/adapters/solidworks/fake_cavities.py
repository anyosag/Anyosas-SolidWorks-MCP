"""A fake SolidWorks for ``enclosed_volume``: bodies made of 1 mm cubes.

Every body is a set of 1 mm cells (``(i, j, k)`` is the cell from ``i`` to
``i + 1`` mm along X, and so on), so a cut is exact: the cells of the target
not in the tool, split into the pieces that touch face to face, as
``IBody2.Operations2`` gives a body per lump.

* ``IModeler.CreateBodyFromBox3`` (flagged first) makes the cells whose
  centres lie in the box; the centre it is given is the base's (as
  ``plane_volume.half_space`` allows for), so the code must move it;
* ``ApplyTransform`` moves a temporary body by its translation, rounded to
  whole millimetres (the cube's place only has to hold the region);
* ``GetBodyBox`` is loose by ``box_pad`` mm, as a real one can be;
  ``GetExtremePoint`` is exact, through byref doubles;
* components hold bodies in their part's coordinates and a ``Transform2``
  (a translation).

The zero-argument methods refuse to run unflagged, as late binding does.
"""

from __future__ import annotations

import math
from typing import Any

from solidworks_mcp.adapters.solidworks import bodies as bd

from .fake_bodies import Com, MathUtility, Transform, unwrap

M = 1000.0
Cell = tuple[int, int, int]


def cells_of(box: list[float]) -> set[Cell]:
    """The cells whose centres lie in ``box`` (mm)."""
    ranges = [
        range(math.ceil(box[k] - 0.5), math.floor(box[k + 3] - 0.5) + 1)
        for k in range(3)
    ]
    return {(i, j, k) for i in ranges[0] for j in ranges[1] for k in ranges[2]}


def lumps(cells: set[Cell]) -> list[frozenset[Cell]]:
    """The cells split into pieces joined face to face."""
    left, found = set(cells), []
    while left:
        seed = left.pop()
        group, stack = {seed}, [seed]
        while stack:
            i, j, k = stack.pop()
            for near in (
                (i + 1, j, k),
                (i - 1, j, k),
                (i, j + 1, k),
                (i, j - 1, k),
                (i, j, k + 1),
                (i, j, k - 1),
            ):
                if near in left:
                    left.remove(near)
                    group.add(near)
                    stack.append(near)
        found.append(frozenset(group))
    return found


class Cells(Com):
    """A solid body of cells."""

    def __init__(
        self, world: CavityWorld, name: str, cells: set[Cell], temp: bool = False
    ) -> None:
        super().__init__()
        self.world, self.Name = world, name
        self.cells, self.temp, self.consumed = set(cells), temp, False
        self.Visible = True

    def GetBodyBox(self) -> Any:  # noqa: N802
        self.need("GetBodyBox")
        if self.world.box_fails:
            return None
        pad = self.world.box_pad
        low = [min(c[k] for c in self.cells) - pad for k in range(3)]
        high = [max(c[k] for c in self.cells) + 1 + pad for k in range(3)]
        return tuple(v / M for v in low + high)

    def GetMassProperties(self, density: float) -> tuple[float, ...]:  # noqa: N802
        if self.world.piece_mass_fails and self in self.world.made:
            return ()
        count = len(self.cells)
        centre = [sum(c[k] + 0.5 for c in self.cells) / count for k in range(3)]
        return (*(v / M for v in centre), count / 1e9, 0.0, 0.0)

    def GetExtremePoint(self, *args: Any) -> bool:  # noqa: N802
        self.need("GetExtremePoint")
        if self.world.extreme_fails:
            return False
        direction, out = args[:3], args[3:]
        best = max(
            (
                [c[k] + (1 if direction[k] > 0 else 0) for k in range(3)]
                for c in self.cells
            ),
            key=lambda p: sum(p[k] * direction[k] for k in range(3)),
        )
        for k in range(3):
            out[k].value = best[k] / M
        return True

    def Copy(self) -> Cells:  # noqa: N802
        self.need("Copy")
        self.world.copies += 1
        return Cells(self.world, self.Name, self.cells, temp=True)

    def ApplyTransform(self, xform: Any) -> bool:  # noqa: N802
        assert self.temp, "ApplyTransform on a part's own body"
        data = list(xform.ArrayData)
        assert data[0:9] == [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0], "a turn, not a shift"
        shift = [round(v * M) for v in data[9:12]]
        self.cells = {
            (c[0] + shift[0], c[1] + shift[1], c[2] + shift[2]) for c in self.cells
        }
        return True

    def Operations2(self, operation: int, tool: Cells, code: Any) -> Any:  # noqa: N802
        assert self.temp and tool.temp, "Operations2 on a part's own body"
        assert not self.consumed and not tool.consumed, "a consumed body reused"
        assert operation == bd.BODY_CUT
        self.consumed = tool.consumed = True
        self.world.cuts += 1
        if self.world.cut_raises:
            raise RuntimeError("the cut failed")
        if not self.cells & tool.cells:
            code.value = bd.NO_INTERSECT
            return None
        code.value = bd.NO_ERROR
        pieces = [
            Cells(self.world, "", set(g), temp=True)
            for g in lumps(self.cells - tool.cells)
        ]
        self.world.made.extend(pieces)
        return tuple(pieces) or None


class Modeler(Com):
    def __init__(self, world: CavityWorld) -> None:
        super().__init__()
        self.world = world

    def CreateBodyFromBox3(self, data: Any) -> Any:  # noqa: N802
        self.need("CreateBodyFromBox3")
        values = [float(v) for v in unwrap(data)]
        base = [v * M for v in values[0:3]]
        assert values[3:6] == [0.0, 0.0, 1.0]
        side = values[6] * M
        assert values[7] * M == side == values[8] * M, "a cube"
        box = [base[0] - side / 2, base[1] - side / 2, base[2]]
        box += [base[0] + side / 2, base[1] + side / 2, base[2] + side]
        self.world.cubes.append(box)
        return Cells(self.world, "", cells_of(box), temp=True)


class App(Com):
    def __init__(self, world: CavityWorld) -> None:
        super().__init__()
        self.modeler = Modeler(world)
        self.utility = MathUtility()

    def GetModeler(self) -> Modeler:  # noqa: N802
        self.need("GetModeler")
        return self.modeler

    def GetMathUtility(self) -> MathUtility:  # noqa: N802
        return self.utility


class Component(Com):
    """A component: bodies of cells in its part's coordinates, moved by an origin."""

    def __init__(
        self,
        world: CavityWorld,
        name: str,
        shapes: list[set[Cell]],
        origin_mm: list[float],
        visible: int = 1,
    ) -> None:
        super().__init__()
        self.world, self.Name2, self.Visible = world, name, visible
        self.bodies = [Cells(world, f"{name}-{k}", s) for k, s in enumerate(shapes)]
        self.data = [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0] + [v / M for v in origin_mm]
        self.data += [1.0, 0.0, 0.0, 0.0]

    @property
    def Transform2(self) -> Transform:  # noqa: N802
        return Transform(list(self.data))

    def GetSuppression2(self) -> int:  # noqa: N802
        return 2

    def GetBodies2(self, kind: int) -> Any:  # noqa: N802
        assert kind == bd.SOLID_BODY
        return tuple(self.bodies) or None


class Model(Com):
    def __init__(self, world: CavityWorld) -> None:
        super().__init__()
        self.world = world

    def GetType(self) -> int:  # noqa: N802
        return self.world.doc_type

    def GetBodies2(self, kind: int, visible_only: bool) -> Any:  # noqa: N802
        return tuple(self.world.bodies) or None

    def GetComponents(self, top_level: bool) -> list[Component]:  # noqa: N802
        return list(self.world.components)


class CavityWorld:
    """A part's bodies or an assembly's components, all of cells."""

    def __init__(self, doc_type: int = 2) -> None:
        self.doc_type = doc_type
        self.bodies: list[Cells] = []
        self.components: list[Component] = []
        self.cubes: list[list[float]] = []
        self.made: list[Cells] = []
        self.copies = 0
        self.cuts = 0
        self.box_pad = 0.0
        self.box_fails = False
        self.extreme_fails = False
        self.cut_raises = False
        self.piece_mass_fails = False
        self.model = Model(self)
        self.app = App(self)

    def body(self, name: str, cells: set[Cell]) -> Cells:
        made = Cells(self, name, cells)
        self.bodies.append(made)
        return made

    def component(
        self,
        name: str,
        shapes: list[set[Cell]],
        origin_mm: list[float] = (0.0, 0.0, 0.0),  # type: ignore[assignment]
        **kwargs: Any,
    ) -> Component:
        made = Component(self, name, shapes, list(origin_mm), **kwargs)
        self.components.append(made)
        return made
