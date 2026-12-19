"""The mock's section: each body, or placed component, is its box cut exactly."""

from __future__ import annotations

import math

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


async def _part(**bodies: list[float]) -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    if bodies:
        adapter.part_bodies_mm = dict(bodies)
    await adapter.create_part()
    return adapter


async def _assembly() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    await adapter.insert_component("C:/parts/lid.sldprt", 100, 0, 0)
    await adapter.insert_component("C:/parts/base.sldprt")
    adapter.component_boxes_mm["component-2"] = [-10.0, 0.0, -10.0, 10.0, 20.0, 10.0]
    return adapter


async def test_the_default_block_cut_by_top_plane_from_below() -> None:
    adapter = await _part()

    result = await adapter.cross_section(
        None, [0, 4, 0], [0, 1, 0], [0, 1, 0], [20, 0, 20]
    )

    assert result.is_success, result.error
    data = result.data
    assert data["net_area_mm2"] == 1600.0 and data["frame"] == "part"
    (loop,) = data["loops"]
    assert loop["box_mm"] == [0.0, 4.0, 0.0, 40.0, 4.0, 40.0]
    assert (loop["min_radius_mm"], loop["max_radius_mm"]) == pytest.approx(
        (20.0, math.sqrt(800.0)), abs=1e-6
    )
    assert data["plane"] == {
        "name": None,
        "origin_mm": [0.0, 4.0, 0.0],
        "normal": [0.0, 1.0, 0.0],
    }
    assert data["check_ok"] and data["exact"]


async def test_a_default_plane_by_name_and_bodies_by_name() -> None:
    adapter = await _part(
        Low=[0.0, 0.0, 0.0, 10.0, 10.0, 10.0], High=[0.0, 20.0, 0.0, 10.0, 30.0, 10.0]
    )

    on_top = await adapter.cross_section("Top")
    only = await adapter.cross_section(None, [0, 25, 0], [0, 1, 0], include=["High"])

    # Top Plane is the Low block's base: it rests on it from the normal's side.
    assert on_top.data["plane"]["name"] == "Top Plane"
    assert on_top.data["bodies_cut"] == ["Low"] and on_top.data["net_area_mm2"] == 100
    assert only.data["bodies_checked"] == 1 and only.data["bodies_cut"] == ["High"]


async def test_an_assembly_s_components_where_they_are_placed() -> None:
    adapter = await _assembly()

    result = await adapter.cross_section(None, [0, 5, 0], [0, 1, 0])

    assert result.is_success, result.error
    data = result.data
    assert data["frame"] == "assembly" and data["bodies_checked"] == 2
    # The larger section first.
    assert data["bodies_cut"] == ["component-2", "component-1"]
    loops = {loop["id"]: loop for loop in data["loops"]}
    boxes = {r["body"]: loops[r["outer"]]["box_mm"] for r in data["regions"]}
    assert boxes["component-1"][0] == 100.0 and boxes["component-2"][0] == -10.0


async def test_a_component_without_a_body_is_left_out() -> None:
    adapter = await _assembly()
    adapter.component_boxes_mm["component-1"] = None  # type: ignore[assignment]

    result = await adapter.cross_section(None, [0, 5, 0], [0, 1, 0])

    assert result.data["bodies_checked"] == 1


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        (("Nowhere",), "Plane not found: Nowhere"),
        ((None, [0, 0, 0]), "give plane"),
        (("Top", None, None, None, None, ["Lid"]), "Body(ies) not found: Lid"),
        (("Top", None, None, None, None, ["A", "A"]), "names one twice"),
    ],
)
async def test_what_the_mock_part_refuses(args: tuple, fragment: str) -> None:
    adapter = await _part()

    result = await adapter.cross_section(*args)

    assert not result.is_success and fragment in (result.error or "")


async def test_what_the_mock_assembly_refuses() -> None:
    adapter = await _assembly()

    missing = await adapter.cross_section("Top", include=["Pump-1"])
    adapter.component_boxes_mm = {"component-1": None, "component-2": None}  # type: ignore[dict-item]
    empty = await adapter.cross_section("Top")

    assert "Component(s) not found: Pump-1" in (missing.error or "")
    assert "The assembly has no solid body to cut" in (empty.error or "")


async def test_no_model_and_a_drawing() -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()

    none = await adapter.cross_section("Top")
    await adapter.create_drawing()
    drawing = await adapter.cross_section("Top")

    assert none.error == "No active model"
    assert "needs an active part or assembly document (active document is drawing)" in (
        drawing.error or ""
    )
