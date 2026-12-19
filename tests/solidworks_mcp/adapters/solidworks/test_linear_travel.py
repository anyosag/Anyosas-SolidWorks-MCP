"""The straight-line search on boxes: contacts, jumps across free space, what is left out.

A pin 10 mm tall stands with its base on z = 0, a stop 15 mm above its top
and another 8 mm below its base: it hits them at +15 and -8 mm.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import linear_travel as lt
from solidworks_mcp.adapters.solidworks.clearance import InvalidRequest

PIN = [-2.0, -2.0, 0.0, 2.0, 2.0, 10.0]
TOP = [-5.0, -5.0, 25.0, 5.0, 5.0, 30.0]
BOTTOM = [-5.0, -5.0, -12.0, 5.0, 5.0, -8.0]
Z = [0.0, 0.0, 1.0]


def _travel(others: dict[str, list[float]], **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "direction": Z,
        "range_mm": [-50.0, 50.0],
        "step_mm": 1.0,
        "tolerance_mm": 0.01,
        **kw,
    }
    return lt.box_travel(PIN, others, **args)


def test_a_pin_between_two_stops() -> None:
    found = _travel({"top": TOP, "bottom": BOTTOM})

    up, down = found["positive"], found["negative"]
    assert up["first_contact_mm"] == pytest.approx(15.0, abs=0.01)
    assert 14.99 <= up["free_to_mm"] <= 15.0 < up["first_contact_mm"]
    assert up["hit"]["other"] == "top" and up["hit"]["overlap_mm3"] > 0
    assert up["hit"]["face"]["kind"] == "plane"
    assert up["hit"]["face"]["box_mm"] == [-5.0, -5.0, 25.0, 5.0, 5.0, 25.0]
    assert down["first_contact_mm"] == pytest.approx(-8.0, abs=0.01)
    assert down["hit"]["other"] == "bottom"
    assert down["hit"]["face"]["box_mm"][2] == -8.0
    assert found["free_travel_mm"] == pytest.approx(23.0, abs=0.02)
    assert found["start_clearance_mm"] == 8.0 and found["start_nearest"] == "bottom"
    assert found["direction"] == Z and found["others"] == ["top", "bottom"]
    assert found["step_mm"] == 1.0 and found["tolerance_mm"] == 0.01
    assert found["interfering_at_start"] is False and found["left_out"] == []
    assert found["clearance_measured"] is True


def test_free_space_is_crossed_in_one_jump() -> None:
    found = _travel({"top": TOP}, range_mm=[0.0, 50.0], step_mm=0.5)

    positions = [s["at_mm"] for s in found["samples"]]
    # 0, then 15 (touching, by the gap), 15.5 (in), then the bisection.
    assert 15.0 in positions
    assert not any(0.0 < p < 15.0 for p in positions)
    assert found["evaluations"] == len(positions) < 12


def test_one_way_only() -> None:
    found = _travel({"top": TOP, "bottom": BOTTOM}, range_mm=[0.0, 30.0])

    assert found["negative"] == {
        "to_mm": 0.0,
        "first_contact_mm": None,
        "free_to_mm": 0.0,
        "hit": None,
    }
    assert found["free_travel_mm"] == pytest.approx(15.0, abs=0.01)


def test_free_to_the_end_of_the_range() -> None:
    found = _travel({"top": [-5, -5, 100, 5, 5, 105]}, range_mm=[-20.0, 50.0])

    assert found["positive"]["first_contact_mm"] is None
    assert found["positive"]["free_to_mm"] == 50.0
    assert found["negative"]["free_to_mm"] == -20.0
    assert found["free_travel_mm"] == 70.0


def test_resting_on_a_stop_is_not_a_contact() -> None:
    found = _travel({"floor": [-5.0, -5.0, -4.0, 5.0, 5.0, 0.0]})

    assert found["start_clearance_mm"] == 0.0
    assert found["negative"]["free_to_mm"] == 0.0
    assert -0.01 <= found["negative"]["first_contact_mm"] < 0.0
    assert found["positive"]["first_contact_mm"] is None


def test_a_slanted_direction() -> None:
    wall = [11.0, -100.0, -100.0, 20.0, 100.0, 100.0]

    found = lt.box_travel(
        [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
        {"wall": wall},
        [1.0, 1.0, 0.0],
        [0, 30],
        1,
        0.001,
    )

    assert found["direction"] == pytest.approx([math.sqrt(0.5)] * 2 + [0.0])
    assert found["positive"]["first_contact_mm"] == pytest.approx(
        10.0 * math.sqrt(2), abs=0.002
    )
    assert found["positive"]["hit"]["face"]["box_mm"][0] == 11.0


def test_a_part_it_already_overlaps_is_left_out() -> None:
    seal = [-3.0, -3.0, 4.0, 3.0, 3.0, 6.0]

    found = _travel({"seal": seal, "top": TOP})

    assert found["left_out"] == [{"other": "seal", "overlap_mm3": 32.0}]
    assert found["interfering_at_start"] is False
    assert found["positive"]["hit"]["other"] == "top"
    assert found["others"] == ["seal", "top"]


def test_overlapping_everything_slides_nothing() -> None:
    found = _travel({"seal": [-3.0, -3.0, 4.0, 3.0, 3.0, 6.0]})

    assert found["interfering_at_start"] is True
    assert found["positive"]["free_to_mm"] is None
    assert found["positive"]["first_contact_mm"] is None
    assert found["free_travel_mm"] is None
    assert found["start_clearance_mm"] is None and found["start_nearest"] is None
    assert found["samples"] == []


def test_an_overlap_that_only_shows_once_others_are_left_out() -> None:
    """A search whose start overlaps again after leaving the first ones out stops."""
    calls: list[list[str]] = []

    def evaluate(at: float, measure: bool, active: Any) -> lt.Sample:
        calls.append(list(active))
        sample = lt.Sample(at)
        sample.overlaps = {"a": 5.0} if len(active) == 2 else {"b": 3.0}
        return sample

    found = lt.Travel(evaluate, ["a", "b"], -5, 5, 1, 0.1).run()

    assert calls == [["a", "b"], ["b"]]
    assert found["interfering_at_start"] is True
    assert found["left_out"] == [{"other": "a", "overlap_mm3": 5.0}]


def test_two_parts_hit_at_once() -> None:
    left = [-5.0, -5.0, 25.0, 0.0, 5.0, 30.0]
    right = [0.0, -5.0, 25.0, 5.0, 5.0, 30.0]

    found = _travel({"left": left, "right": right}, range_mm=[0.0, 20.0])

    assert found["positive"]["hit"]["other"] == "left"
    assert found["positive"]["hit"]["also"] == ["right"]


def test_without_a_reach_it_steps() -> None:
    positions: list[float] = []

    def evaluate(at: float, measure: bool, active: Any) -> lt.Sample:
        positions.append(at)
        sample = lt.Sample(at)
        if at >= 4.5:
            sample.overlaps = {"wall": 1.0}
        return sample

    found = lt.travel(evaluate, ["wall"], [0.0, 10.0], 1.0, 0.5)

    assert positions[:6] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    assert found["positive"]["first_contact_mm"] == pytest.approx(4.5, abs=0.5)
    assert found["positive"]["hit"]["at_mm"] is None
    assert found["clearance_measured"] is False


def test_the_samples_listed_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lt, "MAX_SAMPLES_LISTED", 3)

    found = _travel({"top": TOP, "bottom": BOTTOM})

    assert len(found["samples"]) == 3 < found["samples_total"]


@pytest.mark.parametrize(
    ("span", "step", "tolerance", "words"),
    [
        ([5.0, 10.0], 1.0, 0.1, "at most 0 to at least 0"),
        ([0.0, 0.0], 1.0, 0.1, "at most 0 to at least 0"),
        ([-1500.0, 1500.0], 1.0, 0.1, "spans at most 2000 mm"),
        ([-5.0, 5.0], 1.0, 2.0, "at most step_mm"),
        ([-5.0, 5.0], 1.0, 1e-6, "at least 0.0001"),
        ([0.0, 2000.0], 0.2, 0.1, "raise step_mm"),
    ],
)
def test_a_range_that_cant_be_searched(
    span: list[float], step: float, tolerance: float, words: str
) -> None:
    assert words in (lt.range_problem(span, step, tolerance) or "")
    with pytest.raises(InvalidRequest, match=words):
        lt.check_range(span, step, tolerance)


def test_nothing_to_hit_is_refused() -> None:
    with pytest.raises(InvalidRequest, match="nothing to slide it against"):
        lt.travel(lambda *_a: lt.Sample(0.0), [], [0.0, 5.0], 1.0, 0.1)
    assert lt.range_problem([-5.0, 5.0], 1.0, 0.1) is None


def test_the_placement_helpers() -> None:
    identity = [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0.01, 0, 0, 1.0, 0, 0, 0]
    quarter = [[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]

    assert lt.slid(identity, Z, 5.0)[9:12] == pytest.approx([0.01, 0.0, 0.005])
    with pytest.raises(ValueError, match="16 values"):
        lt.slid([1.0], Z, 5.0)
    assert lt.shift_data([1.0, 0.0, 0.0], 2.0)[9:12] == [0.002, 0.0, 0.0]
    assert lt.in_frame([1.0, 0.0, 0.0], quarter) == pytest.approx([0.0, 1.0, 0.0])
    assert lt.in_frame([0.0, 0.0, 2.0], quarter) == pytest.approx(Z)


def test_the_face_a_box_meets() -> None:
    box = [0.0, 0.0, 0.0, 10.0, 10.0, 10.0]

    assert lt.box_face(box, [-1.0, 0.0, 0.0], [10.0, 5.0, 5.0]) == {
        "kind": "plane",
        "box_mm": [10.0, 0.0, 0.0, 10.0, 10.0, 10.0],
        "distance_mm": 0.0,
    }
    assert lt.box_face(box, [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]) is None


def test_a_sample_without_a_gap() -> None:
    sample = lt.Sample(2.0, overlaps={"a": lt.OVERLAP_MM3 / 2})

    assert sample.gap == math.inf and not sample.blocked and sample.hits == []
