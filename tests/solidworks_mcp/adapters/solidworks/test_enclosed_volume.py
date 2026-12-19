"""The cavity search on boxes, and the pieces it is built from.

Six plates 1 mm thick around a 10 mm cube close 1000 mm3 between them.
"""

from __future__ import annotations

import math

import pytest

from solidworks_mcp.adapters.solidworks import enclosed_volume as ev

PLATES = [
    [-1, -1, -1, 11, 11, 0],
    [-1, -1, 10, 11, 11, 11],
    [-1, -1, 0, 0, 11, 10],
    [10, -1, 0, 11, 11, 10],
    [0, -1, 0, 10, 0, 10],
    [0, 10, 0, 10, 11, 10],
]


def test_six_plates_close_a_cube() -> None:
    cavities, open_pieces = ev.box_cavities(PLATES)

    assert cavities == [
        {
            "volume_mm3": 1000.0,
            "box_mm": [0.0, 0.0, 0.0, 10.0, 10.0, 10.0],
            "centre_mm": [5.0, 5.0, 5.0],
        }
    ]
    assert open_pieces == 1


def test_a_missing_plate_leaks() -> None:
    cavities, open_pieces = ev.box_cavities(PLATES[:-1])

    assert cavities == [] and open_pieces == 1


def test_a_region_that_cuts_through_the_cavity_opens_it() -> None:
    cavities, open_pieces = ev.box_cavities(PLATES, [0, 0, 0, 10, 10, 5])

    # The outside, and the closed cube reaching past the region.
    assert cavities == [] and open_pieces == 2


def test_a_region_around_it_keeps_it() -> None:
    cavities, _open = ev.box_cavities(PLATES, [20, 20, 20, -5, -5, -5])

    assert [c["volume_mm3"] for c in cavities] == [1000.0]


def test_two_cavities_side_by_side() -> None:
    wall = [5, 0, 0, 6, 10, 10]

    cavities, _open = ev.box_cavities([*PLATES, wall])

    assert sorted(c["volume_mm3"] for c in cavities) == [400.0, 500.0]


def test_the_reply_sums_sorts_and_ignores_slivers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ev, "MAX_LISTED", 2)
    found = [
        {"volume_mm3": 5.0, "box_mm": None, "centre_mm": [0, 0, 0]},
        {"volume_mm3": 0.001, "box_mm": None, "centre_mm": [1, 1, 1]},
        {"volume_mm3": 700.0, "box_mm": None, "centre_mm": [2, 2, 2]},
        {"volume_mm3": 20.0, "box_mm": None, "centre_mm": [3, 3, 3]},
    ]

    reply = ev.cavity_reply(found, 1, 0.01)

    assert reply["closed"] is True and reply["cavity_count"] == 3
    assert [c["volume_mm3"] for c in reply["cavities"]] == [700.0, 20.0]
    assert reply["cavities"][0]["volume_ml"] == 0.7
    assert reply["total_mm3"] == 725.0 and reply["total_ml"] == 0.725
    assert reply["ignored"] == {"count": 1, "volume_mm3": 0.001}
    assert reply["open_pieces"] == 1 and reply["min_volume_mm3"] == 0.01
    assert ev.cavity_reply([], 1, 0.01)["closed"] is False


@pytest.mark.parametrize(
    ("box", "words"),
    [
        ([0, 0, 0, 1, 1], "six numbers"),
        ([0, 0, 0, 1, 1, 0], "no volume"),
    ],
)
def test_a_box_that_cant_be_searched(box: list[float], words: str) -> None:
    assert words in (ev.box_problem(box) or "")


def test_a_good_box_and_its_corners() -> None:
    assert ev.box_problem(None) is None
    assert ev.box_problem([1, 1, 1, 0, 0, 0]) is None
    assert ev.corner_box([1, 0, 5, 0, 2, 3]) == [0.0, 0.0, 3.0, 1.0, 2.0, 5.0]
    assert ev.around([[0, 0, 0, 1, 1, 1], [2, -1, 0, 3, 0, 4]]) == [0, -1, 0, 3, 1, 4]


def test_the_cube_holds_the_region_turned_any_way() -> None:
    foot, side = ev.cube_for([0.0, 0.0, 0.0, 0.01, 0.02, 0.03], 0.002)

    assert side == pytest.approx(math.dist([-0.002] * 3, [0.012, 0.022, 0.032]))
    assert foot == pytest.approx([0.005, 0.01, 0.015 - side / 2])
