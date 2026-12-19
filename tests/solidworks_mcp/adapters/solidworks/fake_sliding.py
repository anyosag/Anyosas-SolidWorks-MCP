"""A fake SolidWorks for ``linear_travel``: balls that slide, built on ``fake_turning``.

Added to the turning fake:

* an intersection piece whose centre of mass is the centre of the two balls'
  intersection circle, so the contact point is where the balls meet;
* ball faces that answer ``GetClosestPointOn`` (metres, the body's own
  coordinates) and give their box unflagged, as ``raw_dispatch.call`` reads
  them;
* components of one ball that ``ClosestDistance`` measures whole, with a
  suppression state, a ``Visible`` flag and, optionally, no body at all.
"""

from __future__ import annotations

import math
from typing import Any

from solidworks_mcp.adapters.solidworks import bodies as bd

from . import fake_turning as ft

M = ft.M


class LensPiece(ft.Piece):
    """An intersection: its volume, and its centre where the two balls meet."""

    def __init__(self, volume_mm3: float, centre_mm: list[float]) -> None:
        super().__init__(volume_mm3)
        self.centre = centre_mm

    def GetMassProperties(self, density: float) -> tuple[float, ...]:  # noqa: N802
        return (*(c / M for c in self.centre), self.volume / 1e9, 0.0, 0.0)


class Surface(ft.Com):
    def IsPlane(self) -> bool:  # noqa: N802
        return False

    def IsCylinder(self) -> bool:  # noqa: N802
        return False


class SlideFace(ft.BallFace):
    """A ball's face; reads its box and closest point without being flagged."""

    def GetBox(self) -> tuple[float, ...]:  # noqa: N802
        r, c = self.ball.radius, self.ball.centre
        return tuple([(v - r) / M for v in c] + [(v + r) / M for v in c])

    def GetClosestPointOn(self, x: float, y: float, z: float) -> Any:  # noqa: N802
        world = self.ball.world
        world.closest_points += 1
        if world.closest_fails:
            return None
        c, r = self.ball.centre, self.ball.radius
        point = [x * M, y * M, z * M]
        d = math.dist(point, c) or 1.0
        on = [c[k] + (point[k] - c[k]) * r / d for k in range(3)]
        return tuple(v / M for v in on) + (0.0, 0.0)

    def GetSurface(self) -> Surface:  # noqa: N802
        self.need("GetSurface")
        return Surface()


class SlideBall(ft.Ball):
    """A ball whose copies are slide balls, intersections lens pieces."""

    def Copy(self) -> SlideBall:  # noqa: N802
        self.need("Copy")
        self.world.copies += 1
        return SlideBall(self.world, self.Name, self.centre, self.radius, temp=True)

    def Operations2(self, operation: int, tool: Any, code: Any) -> Any:  # noqa: N802
        assert self.temp and tool.temp, "Operations2 on a part's own body"
        assert not self.consumed and not tool.consumed, "a consumed body reused"
        assert operation == bd.BODY_INTERSECT
        self.consumed = tool.consumed = True
        self.world.booleans += 1
        d = math.dist(self.centre, tool.centre)
        shared = ft.lens_mm3(d, self.radius, tool.radius)
        code.value = bd.NO_ERROR if shared > 0 else bd.NO_INTERSECT
        if shared <= 0:
            return None
        along = (d * d + self.radius**2 - tool.radius**2) / (2 * d) if d else 0.0
        towards = [
            (tool.centre[k] - self.centre[k]) / d if d else 0.0 for k in range(3)
        ]
        centre = [self.centre[k] + along * towards[k] for k in range(3)]
        return (LensPiece(shared, centre),)

    def GetFaces(self) -> tuple[SlideFace, ...]:  # noqa: N802
        return (SlideFace(self),)


class SlideComponent(ft.Component):
    """A component of balls; ``ClosestDistance`` measures it by its first ball."""

    def __init__(
        self,
        world: SlideWorld,
        name: str,
        balls: list[tuple[list[float], float]],
        origin_mm: list[float] = (0.0, 0.0, 0.0),  # type: ignore[assignment]
        state: int = 2,
        visible: int = 1,
        **kwargs: Any,
    ) -> None:
        super().__init__(world, name, balls, origin_mm, **kwargs)
        self.balls = [SlideBall(world, b.Name, b.centre, b.radius) for b in self.balls]
        self.state, self.Visible = state, visible

    def GetSuppression2(self) -> int:  # noqa: N802
        return self.state

    def centre(self) -> list[float]:
        return ft.place(self.data, self.balls[0].centre)

    @property
    def ball(self) -> SlideBall:
        return self.balls[0]


class SlideWorld(ft.World):
    """The turning fake's world, with slide balls and slide components."""

    def __init__(self, doc_type: int = 1) -> None:
        super().__init__(doc_type)
        self.closest_points = 0
        self.closest_fails = False

    def ball(self, name: str, centre: list[float], radius: float) -> SlideBall:
        made = SlideBall(self, name, centre, radius)
        self.bodies.append(made)
        return made

    def component(self, name: str, *args: Any, **kwargs: Any) -> SlideComponent:
        made = SlideComponent(self, name, *args, **kwargs)
        self.components.append(made)
        return made
