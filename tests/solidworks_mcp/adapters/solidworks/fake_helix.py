"""A fake part for the helix code: ``InsertHelix``, the variable-pitch calls, the curve.

Lengths are in metres, as SolidWorks gives them. A helix the part makes is a
:class:`FakeHelix` whose curve is a real helix on the Top plane (its normal
+Y) about the origin, starting on +X: it advances along +Y, or -Y when
reversed, and is right-handed when ``Clockwise`` equals ``Reversed`` unless
``clockwise_flipped`` (the other reading of SolidWorks' Clockwise) is set.
"""

from __future__ import annotations

import math
from typing import Any

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks.sketch import default_plane_axes

from .fake_equations import FakeAdapter


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


class FakeEdge:
    """A helix edge, parameter 0 to 1; ``backwards`` runs it end to start."""

    def __init__(
        self,
        radius: float,
        height: float,
        turns: float,
        right: bool,
        down: bool = False,
        backwards: bool = False,
    ) -> None:
        self.radius, self.height, self.turns = radius, height, turns
        self.way = [0.0, -1.0, 0.0] if down else [0.0, 1.0, 0.0]
        self.first = [1.0, 0.0, 0.0]
        self.second = _cross(self.way, self.first)
        self.sign = 1.0 if right else -1.0
        self.backwards = backwards
        self.curve_read = False

    def point(self, u: float) -> list[float]:
        t = 1.0 - u if self.backwards else u
        angle = self.sign * 2.0 * math.pi * self.turns * t
        return [
            self.radius * (math.cos(angle) * a + math.sin(angle) * b)
            + self.height * t * w
            for a, b, w in zip(self.first, self.second, self.way, strict=True)
        ]

    def GetCurve(self) -> object:  # noqa: N802 - COM name
        self.curve_read = True
        return object()

    def GetCurveParams2(self) -> list[float]:  # noqa: N802 - COM name
        return [*self.point(0.0), *self.point(1.0), 0.0, 1.0, 0.0, 0.0, 0.0]

    def Evaluate2(self, u: float, _derivatives: int) -> list[float]:  # noqa: N802
        return [*self.point(u), 1.0]


class FakeCurve:
    """``IReferenceCurve``: its edges by ``GetSegments`` or only the first."""

    def __init__(self, edges: list[FakeEdge], segments: bool = True) -> None:
        self.edges = edges
        self.segments = segments

    def GetSegments(self) -> Any:  # noqa: N802 - COM name
        return list(self.edges) if self.segments else None

    def GetFirstSegment(self) -> Any:  # noqa: N802 - COM name
        return self.edges[0] if self.edges else None


class FakeHelix:
    """A Helix/Spiral feature."""

    def __init__(self, name: str, curve: FakeCurve | None, kind: str = "Helix") -> None:
        self.Name = name
        self.kind = kind
        self.curve = curve

    def GetTypeName2(self) -> str:  # noqa: N802 - COM name
        return self.kind

    def GetSpecificFeature2(self) -> Any:  # noqa: N802 - COM name
        return self.curve


class FakeSketch:
    def __init__(self, name: str, part: FakeHelixPart) -> None:
        self.Name = name
        self.part = part

    def GetTypeName2(self) -> str:  # noqa: N802 - COM name
        return "ProfileFeature"

    def Select2(self, _append: bool, _mark: int) -> bool:  # noqa: N802 - COM name
        self.part.selected = self
        return True


class FakeExtension:
    def __init__(self, part: FakeHelixPart) -> None:
        self.part = part

    def GetLastFeatureAdded(self) -> Any:  # noqa: N802 - COM name
        return self.part.last_added

    def DeleteSelection2(self, _options: int) -> bool:  # noqa: N802 - COM name
        self.part.deleted.append(self.part.selected.Name)
        self.part.sketches.pop(self.part.selected.Name, None)
        return True


class FakeManager:
    """``IFeatureManager``'s variable-pitch helix calls, recorded."""

    def __init__(self, part: FakeHelixPart) -> None:
        self.part = part
        self.start: tuple[Any, ...] | None = None
        self.first: tuple[float, float] | None = None
        self.rows: list[tuple[float, float, float]] = []
        self.refuse: set[str] = set()

    def InsertVariablePitchHelix(self, *args: Any) -> bool:  # noqa: N802
        self.start = args
        return "start" not in self.refuse

    def AddVariablePitchHelixFirstPitchAndDiameter(  # noqa: N802
        self, pitch: float, diameter: float
    ) -> bool:
        self.first = (pitch, diameter)
        return "first" not in self.refuse

    def AddVariablePitchHelixSegment(  # noqa: N802
        self, height: float, diameter: float, turns: float
    ) -> bool:
        self.rows.append((height, diameter, turns))
        return "segment" not in self.refuse

    def EndVariablePitchHelix(self) -> Any:  # noqa: N802 - COM name
        assert self.start is not None and self.first is not None
        reverse, clockwise = self.start[0], self.start[1]
        height, diameter, turns = self.rows[-1]
        return self.part.make(reverse, clockwise, diameter / 2.0, height, turns)


class FakeHelixPart:
    """A part that builds helices; ``make_nothing`` makes ``InsertHelix`` a no-op."""

    def __init__(self, doc_type: int = 1) -> None:
        self.doc_type = doc_type
        self.features: list[Any] = []
        self.sketches: dict[str, FakeSketch] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.deleted: list[str] = []
        self.selected: Any = None
        self.last_added: Any = None
        self.make_nothing = False
        self.wrong_kind = False
        self.clockwise_flipped = False
        self.segments = True
        self.backwards = False
        self.diameter_m = 0.02
        self.Extension = FakeExtension(self)
        self.FeatureManager = FakeManager(self)

    def GetType(self) -> int:  # noqa: N802 - COM name
        return self.doc_type

    def ClearSelection2(self, _all: bool) -> bool:  # noqa: N802 - COM name
        self.selected = None
        return True

    def EditRebuild3(self) -> bool:  # noqa: N802 - COM name
        return True

    def FeatureByName(self, name: str) -> Any:  # noqa: N802 - COM name
        return self.sketches.get(name)

    def FeatureByPositionReverse(self, position: int) -> Any:  # noqa: N802
        return self.features[-1 - position] if len(self.features) > position else None

    def make(
        self, reverse: bool, clockwise: bool, radius: float, height: float, turns: float
    ) -> FakeHelix | None:
        if self.make_nothing:
            return None
        right = (bool(clockwise) == bool(reverse)) != self.clockwise_flipped
        edge = FakeEdge(radius, height, turns, right, bool(reverse), self.backwards)
        helix = FakeHelix(
            f"Helix/Spiral{len(self.features) + 1}",
            FakeCurve([edge], self.segments),
            "Sketch" if self.wrong_kind else "Helix",
        )
        self.features.append(helix)
        return helix

    def InsertHelix(self, *args: Any) -> None:  # noqa: N802 - COM name
        self.calls.append(("InsertHelix", *args))
        reverse, clockwise, _tapered, _outward, defined_by = args[:5]
        height, _pitch, turns = args[5], args[6], args[7]
        made = self.make(reverse, clockwise, self.diameter_m / 2.0, height, turns)
        if made is not None:
            self.last_added = made


class FakeSketchManager:
    def __init__(self) -> None:
        self.AddToDB = True


class HelixAdapter(FakeAdapter):
    """The adapter members ``create_helix`` uses, on a :class:`FakeHelixPart`."""

    def __init__(self, part: FakeHelixPart) -> None:
        super().__init__(part)
        self.currentSketch: Any = None
        self.currentSketchManager: Any = None
        self._last_sketch_name: str | None = None
        self.sketch_open = False
        self.refuse_sketch = False
        self.refuse_circle = False
        self.refuse_delete = False
        self.circles: list[tuple[float, float, float]] = []
        self.deleted: list[tuple[str, bool]] = []
        self.registry_resets = 0

    def _reset_sketch_entity_registry(self) -> None:
        self.registry_resets += 1

    async def create_sketch(self, plane: str) -> AdapterResult[str]:
        if self.refuse_sketch:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error=f"Plane '{plane}' not found"
            )
        name = f"Sketch{len(self.currentModel.sketches) + 1}"
        self.currentModel.sketches[name] = FakeSketch(name, self.currentModel)
        self.currentSketchManager = FakeSketchManager()
        self.currentSketch = object()
        self._last_sketch_name = name
        self.sketch_open = True
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=name,
            metadata={"plane": "Top Plane", "axes": default_plane_axes("top")},
        )

    async def add_circle(self, x: float, y: float, radius: float) -> AdapterResult[str]:
        if self.refuse_circle:
            return AdapterResult(status=AdapterResultStatus.ERROR, error="no circle")
        self.circles.append((x, y, radius))
        self.currentModel.diameter_m = 2.0 * radius / 1000.0
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data="Circle_1")

    async def exit_sketch(self) -> AdapterResult[None]:
        if not self.sketch_open:
            return AdapterResult(
                status=AdapterResultStatus.WARNING, error="No active sketch to exit"
            )
        self.sketch_open = False
        return AdapterResult(status=AdapterResultStatus.SUCCESS)

    async def delete_feature(
        self, name: str, delete_absorbed: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        self.deleted.append((name, delete_absorbed))
        if self.refuse_delete:
            return AdapterResult(status=AdapterResultStatus.ERROR, error="locked")
        part = self.currentModel
        part.features = [f for f in part.features if f.Name != name]
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data={"deleted": name})
