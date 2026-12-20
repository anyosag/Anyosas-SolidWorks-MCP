"""The straight-line search's COM on a fake whose bodies are balls.

A plunger ball (r 5 mm) at the origin slides along Z between a cap ball
(r 5 mm) 30 mm above it and a base ball (r 5 mm) 25 mm below: it touches
the cap at +20 mm and the base at -15 mm, where the balls meet halfway
between their centres.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import bodies as bd
from solidworks_mcp.adapters.solidworks import io as io_module
from solidworks_mcp.adapters.solidworks import limits
from solidworks_mcp.adapters.solidworks import linear_travel as lt
from solidworks_mcp.adapters.solidworks import rotation_clearance as rc
from solidworks_mcp.adapters.solidworks.clearance import InvalidRequest

from .fake_bodies import Com
from .fake_sliding import SlideWorld
from .fake_turning import Adapter

Z = [0.0, 0.0, 1.0]


@pytest.fixture(autouse=True)
def _plain_com(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake objects need no interface flagging or dispatch wrapping."""
    plain = SimpleNamespace(flagged=lambda o, *_: o)
    monkeypatch.setattr(rc, "_sw_type_info", plain)
    monkeypatch.setattr(lt, "_sw_type_info", plain)
    monkeypatch.setattr(io_module, "_as_com", lambda _adapter, obj, _iface: obj)


# ---- bodies of a part --------------------------------------------------------------


def _part() -> SlideWorld:
    world = SlideWorld(doc_type=1)
    world.ball("Plunger", [0.0, 0.0, 0.0], 5.0)
    world.ball("Cap", [0.0, 0.0, 30.0], 5.0)
    world.ball("Base", [0.0, 0.0, -25.0], 5.0)
    return world


def _bodies(world: SlideWorld, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "moving": "Plunger",
        "others": None,
        "direction": Z,
        "range_mm": [-50.0, 50.0],
        "step_mm": 1.0,
        "tolerance_mm": 0.01,
        **kw,
    }
    return lt.body_linear_travel(Adapter(world), **args)


def test_a_body_slides_into_the_cap_and_the_base() -> None:
    world = _part()

    found = _bodies(world)

    up, down = found["positive"], found["negative"]
    assert found["kind"] == "bodies" and found["others"] == ["Cap", "Base"]
    assert up["first_contact_mm"] == pytest.approx(20.0, abs=0.01)
    assert up["hit"]["other"] == "Cap"
    assert up["hit"]["at_mm"] == pytest.approx([0.0, 0.0, 25.0], abs=0.01)
    assert up["hit"]["face"]["kind"] == "other"
    assert up["hit"]["face"]["box_mm"] == [-5.0, -5.0, 25.0, 5.0, 5.0, 35.0]
    assert up["hit"]["face"]["distance_mm"] < 0.01
    assert down["first_contact_mm"] == pytest.approx(-15.0, abs=0.01)
    assert down["hit"]["other"] == "Base"
    assert found["free_travel_mm"] == pytest.approx(35.0, abs=0.02)
    assert found["start_clearance_mm"] == pytest.approx(15.0)
    assert found["start_nearest"] == "Base"
    # Only temporary copies moved: the part's plunger is where it was.
    assert world.bodies[0].centre == [0.0, 0.0, 0.0]
    # The gaps let it jump: far fewer positions than 50 mm in 1 mm steps.
    assert found["evaluations"] < 40


def test_only_the_bodies_named_are_checked() -> None:
    found = _bodies(_part(), others=["Cap"], range_mm=[-30.0, 30.0])

    assert found["others"] == ["Cap"]
    assert found["negative"]["first_contact_mm"] is None
    assert found["negative"]["free_to_mm"] == -30.0


def test_without_distances_the_boxes_still_let_it_jump() -> None:
    world = _part()
    world.distance_fails = True

    found = _bodies(world, range_mm=[0.0, 50.0])

    assert found["clearance_measured"] is False
    assert found["positive"]["first_contact_mm"] == pytest.approx(20.0, abs=0.01)
    # The boxes are 15 mm apart: the first jump is that far.
    assert 15.0 in [s["at_mm"] for s in found["samples"]]


def test_a_face_that_doesnt_read_leaves_the_face_out() -> None:
    world = _part()
    world.closest_fails = True

    found = _bodies(world, range_mm=[0.0, 30.0])

    assert found["positive"]["hit"]["other"] == "Cap"
    assert found["positive"]["hit"]["face"] is None
    assert world.closest_points > 0


def test_a_body_that_slides_or_hits_nothing_is_refused() -> None:
    with pytest.raises(InvalidRequest, match="leave it out of others"):
        _bodies(_part(), others=["Plunger", "Cap"])
    world = SlideWorld(doc_type=1)
    world.ball("Plunger", [0.0, 0.0, 0.0], 5.0)
    with pytest.raises(InvalidRequest, match="no body but 'Plunger'"):
        _bodies(world)
    with pytest.raises(LookupError, match="Body\\(ies\\) not found: Rod"):
        _bodies(_part(), moving="Rod")
    with pytest.raises(InvalidRequest, match="at most 0"):
        _bodies(_part(), range_mm=[5.0, 10.0])


# ---- components of an assembly -------------------------------------------------------


def _assembly(**plunger: Any) -> SlideWorld:
    world = SlideWorld(doc_type=2)
    world.component("plunger-1", [([0.0, 0.0, 0.0], 5.0)], [10.0, 0.0, 0.0], **plunger)
    world.component("cap-1", [([0.0, 0.0, 0.0], 5.0)], [10.0, 0.0, 30.0])
    world.component("base-1", [([0.0, 0.0, 0.0], 5.0)], [10.0, 0.0, -25.0])
    return world


def _components(world: SlideWorld, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "moving": "plunger-1",
        "others": None,
        "direction": Z,
        "axis_frame": "assembly",
        "range_mm": [-50.0, 50.0],
        "step_mm": 1.0,
        "tolerance_mm": 0.01,
        **kw,
    }
    return lt.component_linear_travel(Adapter(world), **args)


def test_a_plunger_slides_between_its_stops_and_is_put_back() -> None:
    world = _assembly()
    plunger = world.components[0]
    start = list(plunger.data)

    found = _components(world)

    up, down = found["positive"], found["negative"]
    assert found["kind"] == "components" and found["others"] == ["cap-1", "base-1"]
    assert up["first_contact_mm"] == pytest.approx(20.0, abs=0.01)
    assert up["hit"]["other"] == "cap-1"
    assert up["hit"]["at_mm"] == pytest.approx([10.0, 0.0, 25.0], abs=0.01)
    # The cap's face, found in its part's coordinates, boxed in the assembly's.
    assert up["hit"]["face"]["box_mm"] == [5.0, -5.0, 25.0, 15.0, 5.0, 35.0]
    assert down["first_contact_mm"] == pytest.approx(-15.0, abs=0.01)
    assert found["start_clearance_mm"] == pytest.approx(15.0)
    assert found["restored"] is True and found["mates"] == 0
    assert found["skipped"] == [] and found["axis_frame"] == "assembly"
    assert plunger.data == start
    assert len(plunger.placements) > 2 and plunger.placements[-1] == start
    assert world.fixes == []


def test_the_direction_in_the_plungers_own_axes() -> None:
    world = SlideWorld(doc_type=2)
    plunger = world.component("plunger-1", [([0.0, 0.0, 0.0], 5.0)])
    # Its part's Z points along the assembly's X.
    plunger.data[0:9] = [0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0]
    world.component("cap-1", [([0.0, 0.0, 0.0], 5.0)], [30.0, 0.0, 0.0])

    found = _components(world, axis_frame="moving", range_mm=[0.0, 40.0])

    assert found["direction"] == pytest.approx([1.0, 0.0, 0.0])
    assert found["positive"]["first_contact_mm"] == pytest.approx(20.0, abs=0.01)


def test_every_shown_component_with_a_body_is_checked() -> None:
    world = _assembly()
    world.component("hidden-1", [([0.0, 0.0, 12.0], 1.0)], visible=0)
    world.component("off-1", [([0.0, 0.0, 12.0], 1.0)], state=0)
    empty = world.component("sketch-1", [])
    empty.balls = []

    found = _components(world, range_mm=[0.0, 40.0])

    assert found["others"] == ["cap-1", "base-1"]
    assert found["skipped"] == [
        {"name": "hidden-1", "why": "hidden"},
        {"name": "off-1", "why": "suppressed"},
        {"name": "sketch-1", "why": "no solid body"},
    ]
    assert found["positive"]["hit"]["other"] == "cap-1"


def test_a_component_named_that_holds_no_body_is_refused() -> None:
    world = _assembly()
    empty = world.component("sketch-1", [])
    empty.balls = []

    with pytest.raises(InvalidRequest, match="holds no solid body"):
        _components(world, others=["sketch-1"])
    with pytest.raises(InvalidRequest, match="leave it out of others"):
        _components(_assembly(), others=["plunger-1"])


def test_nothing_to_slide_against_is_refused() -> None:
    world = SlideWorld(doc_type=2)
    world.component("plunger-1", [([0.0, 0.0, 0.0], 5.0)])
    world.component("hidden-1", [([0.0, 0.0, 30.0], 5.0)], visible=0)

    with pytest.raises(InvalidRequest, match="no shown component with a solid body"):
        _components(world)


def test_a_component_it_already_overlaps_is_left_out() -> None:
    world = _assembly()
    world.component("seal-1", [([0.0, 0.0, 0.0], 3.0)], [10.0, 0.0, 6.0])

    found = _components(world, range_mm=[0.0, 40.0])

    assert [e["other"] for e in found["left_out"]] == ["seal-1"]
    assert found["positive"]["hit"]["other"] == "cap-1"


def test_a_fixed_plunger_is_floated_and_fixed_again() -> None:
    world = _assembly(fixed=True)

    _components(world, range_mm=[0.0, 5.0])

    assert world.fixes == [("float", "plunger-1"), ("fix", "plunger-1")]


def test_mates_that_hold_it_stop_the_search_and_it_is_put_back() -> None:
    world = _assembly(mates=2)
    world.frozen_after = 0
    start = list(world.components[0].data)

    with pytest.raises(RuntimeError, match="when it was slid: its 2 mate\\(s\\)"):
        _components(world)

    assert world.components[0].data == start


def test_something_else_that_holds_it() -> None:
    world = _assembly()
    world.frozen_after = 0

    with pytest.raises(RuntimeError, match="slid; check that a pattern"):
        _components(world)


def test_a_stopped_search_still_puts_it_back(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _assembly()
    start = list(world.components[0].data)
    calls = {"n": 0}

    def check(_what: str) -> None:
        calls["n"] += 1
        if calls["n"] > 4:
            raise limits.OperationStopped("time is up")

    monkeypatch.setattr(lt.limits, "check", check)

    with pytest.raises(limits.OperationStopped):
        _components(world)

    assert world.components[0].data == start


def test_a_placement_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _assembly()
    monkeypatch.setattr(lt, "_transform_data", lambda _adapter, _component: None)

    with pytest.raises(RuntimeError, match="other 'cap-1' could not be read"):
        lt.placed_bodies(
            Adapter(world),
            None,
            "cap-1",
            world.components[1],
            "other 'cap-1'",
        )


def test_an_unread_box_still_measures(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _assembly()
    real = lt._box_m
    monkeypatch.setattr(
        lt, "_box_m", lambda adapter, body: None if body.temp else real(adapter, body)
    )

    found = _components(world, range_mm=[0.0, 40.0])

    assert found["positive"]["first_contact_mm"] == pytest.approx(20.0, abs=0.01)


def test_what_refuses_a_component_in_a_word() -> None:
    assert lt.unusable(InvalidRequest("x is suppressed, so ...")) == "suppressed"
    assert lt.unusable(InvalidRequest("x is lightweight, so ...")) == "lightweight"
    assert lt.unusable(InvalidRequest("x holds no solid body")) == "no solid body"


class _Body(Com):
    """A body whose copies intersect as ``outcome`` says."""

    def __init__(self, outcome: str) -> None:
        super().__init__()
        self.outcome = outcome

    def Copy(self) -> Any:  # noqa: N802
        return None if self.outcome == "no copy" else _Body(self.outcome)

    def Operations2(self, operation: int, tool: Any, code: Any) -> Any:  # noqa: N802
        if self.outcome == "raises":
            raise RuntimeError("the boolean failed")
        code.value = bd.SAME_TOOL_AND_TARGET
        return (_Body("massless"),) if self.outcome == "massless" else None

    def GetMassProperties(self, density: float) -> tuple[float, ...]:  # noqa: N802
        return () if self.outcome == "massless" else (0.001, 0.0, 0.0, 2e-9, 0.0)


def test_what_an_intersection_can_give() -> None:
    adapter = Adapter(SlideWorld())

    assert lt.overlap_at(adapter, _Body("same"), _Body("same")) == (
        2.0,
        pytest.approx([0.001, 0.0, 0.0]),
    )
    assert lt.overlap_at(adapter, _Body("massless"), _Body("massless")) == (0.0, None)
    with pytest.raises(RuntimeError, match="\\(common\\) failed: the boolean failed"):
        lt.overlap_at(adapter, _Body("raises"), _Body("raises"))
    with pytest.raises(RuntimeError, match="Copy gave nothing"):
        lt.overlap_at(adapter, _Body("no copy"), _Body("same"))


def test_a_point_far_from_every_face_finds_none() -> None:
    world = _part()
    other = lt._Other("Cap", [world.bodies[1]], [])

    assert lt.touched_face(Adapter(world), other, [100.0, 100.0, 100.0]) is None


def test_components_that_dont_read(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _assembly()
    unread = SlideWorld(doc_type=2)
    unread.model.GetComponents = lambda top: None  # type: ignore[method-assign]
    monkeypatch.setattr(
        io_module,
        "_as_com",
        lambda _adapter, obj, _iface: None if obj.Name2 == "cap-1" else obj,
    )

    found, skipped = lt.shown_components(Adapter(world), world.model)

    assert list(found) == ["plunger-1", "base-1"] and skipped == []
    with pytest.raises(RuntimeError, match="Could not read the assembly's components"):
        lt.shown_components(Adapter(unread), unread.model)


def test_a_point_back_in_a_components_part() -> None:
    quarter = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.01, 0.0, 0.0]

    assert lt._to_part(quarter, [0.01, 0.002, 0.0]) == pytest.approx([0.002, 0.0, 0.0])
    assert math.isclose(lt._bound(None, [0, 0, 0, 1, 1, 1]), 0.0)
