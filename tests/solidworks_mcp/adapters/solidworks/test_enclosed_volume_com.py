"""The cavity search's COM on a fake whose bodies are 1 mm cells.

A cup 10 x 10 x 8 mm with a 6 mm pocket open at its top, and a 2 mm lid on
it: they close the pocket, 216 mm3 at (5, 5, 5).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import enclosed_volume as ev
from solidworks_mcp.adapters.solidworks import io as io_module
from solidworks_mcp.adapters.solidworks.clearance import InvalidRequest

from .fake_cavities import CavityWorld, cells_of
from .fake_turning import Adapter

CUP = cells_of([0, 0, 0, 10, 10, 8]) - cells_of([2, 2, 2, 8, 8, 8])
LID = cells_of([0, 0, 8, 10, 10, 10])
POCKET = {
    "volume_mm3": 216.0,
    "box_mm": [2.0, 2.0, 2.0, 8.0, 8.0, 8.0],
    "centre_mm": [5.0, 5.0, 5.0],
    "volume_ml": 0.216,
}


@pytest.fixture(autouse=True)
def _plain_com(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake objects need no interface flagging or dispatch wrapping."""
    monkeypatch.setattr(ev, "_sw_type_info", SimpleNamespace(flagged=lambda o, *_: o))
    monkeypatch.setattr(io_module, "_as_com", lambda _adapter, obj, _iface: obj)


def _assembly(lid: set[Any] = LID, origin: list[float] = (0, 0, 0)) -> CavityWorld:  # type: ignore[assignment]
    world = CavityWorld(doc_type=2)
    world.component("cup-1", [CUP], list(origin))
    world.component("lid-1", [lid], list(origin))
    return world


def _measure(world: CavityWorld, **kw: Any) -> dict[str, Any]:
    return ev.component_enclosed_volume(Adapter(world), **kw)


def test_a_cup_and_its_lid_close_the_pocket() -> None:
    world = _assembly()

    found = _measure(world)

    assert found["closed"] is True and found["cavities"] == [POCKET]
    assert found["cavity_count"] == 1 and found["total_mm3"] == 216.0
    assert found["components"] == ["cup-1", "lid-1"] and found["skipped"] == []
    assert found["region"] == "around"
    assert found["region_mm"] == [0.0, 0.0, 0.0, 10.0, 10.0, 10.0]
    assert found["open_pieces"] == 1 and found["kind"] == "components"
    # The documents' own bodies are untouched: only copies were cut.
    assert world.components[0].bodies[0].cells == CUP
    assert len(world.cubes) == 1 and world.cuts >= 2


def test_placed_components_close_it_where_they_are() -> None:
    found = _measure(_assembly(origin=[20, 0, 0]))

    assert found["cavities"][0]["box_mm"] == [22.0, 2.0, 2.0, 28.0, 8.0, 8.0]


@pytest.mark.parametrize(
    "lid",
    [
        cells_of([0, 0, 9, 10, 10, 11]),  # lifted 1 mm off the cup
        LID - cells_of([4, 4, 8, 5, 5, 10]),  # a 1 mm hole through it
    ],
)
def test_a_lid_that_leaks(lid: set[Any]) -> None:
    found = _measure(_assembly(lid))

    assert found["closed"] is False and found["cavities"] == []
    assert found["total_mm3"] == 0.0


def test_the_cup_alone_closes_nothing() -> None:
    found = _measure(_assembly(), components=["cup-1"])

    assert found["closed"] is False and found["components"] == ["cup-1"]


def test_a_box_given() -> None:
    cut = _measure(_assembly(), box_mm=[0, 0, 0, 10, 10, 5])
    around = _measure(_assembly(), box_mm=[15, 15, 15, -5, -5, -5])

    assert cut["closed"] is False and cut["region"] == "given"
    assert around["cavities"] == [POCKET]
    assert around["region_mm"] == [-5.0, -5.0, -5.0, 15.0, 15.0, 15.0]


def test_a_loose_box_is_settled_by_the_extreme_points() -> None:
    world = _assembly()
    world.box_pad = 0.5

    found = _measure(world, box_mm=[-1, -1, -1, 11, 11, 8.2])

    assert found["cavities"] == [POCKET]


def test_extreme_points_that_dont_read() -> None:
    near = _assembly()
    near.box_pad, near.extreme_fails = 0.5, True
    loose = _assembly()
    loose.box_pad, loose.extreme_fails = 0.5, True

    assert _measure(near, box_mm=[-1, -1, -1, 11, 11, 8.2])["closed"] is False
    # Inside by its loose box; the box reported is then that one.
    cavity = _measure(loose)["cavities"][0]
    assert cavity["box_mm"] == [1.5, 1.5, 1.5, 8.5, 8.5, 8.5]


def test_small_cavities_are_ignored() -> None:
    found = _measure(_assembly(), min_volume_mm3=300.0)

    assert found["closed"] is False
    assert found["ignored"] == {"count": 1, "volume_mm3": 216.0}


def test_hidden_and_empty_components_are_passed_over() -> None:
    world = _assembly()
    world.component("cover-1", [cells_of([-5, -5, -5, 15, 15, 15])], visible=0)
    world.component("sketch-1", [])

    found = _measure(world)

    assert found["components"] == ["cup-1", "lid-1"]
    assert found["skipped"] == [
        {"name": "cover-1", "why": "hidden"},
        {"name": "sketch-1", "why": "no solid body"},
    ]
    assert found["cavities"] == [POCKET]


def test_what_is_refused() -> None:
    world = _assembly()
    world.component("sketch-1", [])
    with pytest.raises(InvalidRequest, match="holds no solid body"):
        _measure(world, components=["cup-1", "sketch-1"])
    with pytest.raises(InvalidRequest, match="names one twice"):
        _measure(_assembly(), components=["cup-1", "cup-1"])
    with pytest.raises(InvalidRequest, match="no volume"):
        _measure(_assembly(), box_mm=[0, 0, 0, 0, 1, 1])
    empty = CavityWorld(doc_type=2)
    empty.component("sketch-1", [])
    with pytest.raises(InvalidRequest, match="no shown component"):
        _measure(empty)


def test_what_fails() -> None:
    unboxed, weightless, uncut = _assembly(), _assembly(), _assembly()
    unboxed.box_fails = True
    weightless.piece_mass_fails = True
    uncut.cut_raises = True

    with pytest.raises(RuntimeError, match="box could not be read"):
        _measure(unboxed)
    with pytest.raises(RuntimeError, match="cavity's volume could not be read"):
        _measure(weightless)
    with pytest.raises(RuntimeError, match="Operations2 \\(cut\\) failed on cup-1"):
        _measure(uncut)


# ---- bodies of a part -------------------------------------------------------------


def test_the_bodies_of_a_part() -> None:
    world = CavityWorld(doc_type=1)
    world.body("Cup", CUP)
    world.body("Lid", LID)
    world.body("Far", cells_of([30, 30, 30, 31, 31, 31]))

    every = ev.body_enclosed_volume(Adapter(world))
    named = ev.body_enclosed_volume(Adapter(world), ["Cup", "Lid"])

    assert every["kind"] == "bodies" and every["cavities"] == [POCKET]
    assert every["components"] == ["Cup", "Lid", "Far"]
    assert named["cavities"] == [POCKET] and named["skipped"] == []


def test_a_sealed_void_inside_one_body() -> None:
    world = CavityWorld(doc_type=1)
    world.body("Shell", cells_of([0, 0, 0, 6, 6, 6]) - cells_of([2, 2, 2, 4, 4, 4]))

    found = ev.body_enclosed_volume(Adapter(world))

    assert found["total_mm3"] == 8.0


def test_a_part_without_bodies_or_named_twice() -> None:
    with pytest.raises(RuntimeError, match="no solid body"):
        ev.body_enclosed_volume(Adapter(CavityWorld(doc_type=1)))
    world = CavityWorld(doc_type=1)
    world.body("Cup", CUP)
    with pytest.raises(InvalidRequest, match="names one twice"):
        ev.body_enclosed_volume(Adapter(world), ["Cup", "Cup"])
    with pytest.raises(LookupError, match="Body\\(ies\\) not found: Lid"):
        ev.body_enclosed_volume(Adapter(world), ["Lid"])
