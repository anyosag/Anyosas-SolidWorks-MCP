"""The mock's enclosed_volume: the space each body's or component's box closes."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter

#: Six plates 1 mm thick around a 10 mm cube.
_PLATES = [
    [-1.0, -1.0, -1.0, 11.0, 11.0, 0.0],
    [-1.0, -1.0, 10.0, 11.0, 11.0, 11.0],
    [-1.0, -1.0, 0.0, 0.0, 11.0, 10.0],
    [10.0, -1.0, 0.0, 11.0, 11.0, 10.0],
    [0.0, -1.0, 0.0, 10.0, 0.0, 10.0],
    [0.0, 10.0, 0.0, 10.0, 11.0, 10.0],
]


async def _assembly() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    for k, box in enumerate(_PLATES):
        await adapter.insert_component(f"C:/parts/plate{k}.sldprt")
        adapter.component_boxes_mm[f"component-{k + 1}"] = box
    return adapter


async def test_six_plates_close_a_cube() -> None:
    adapter = await _assembly()

    result = await adapter.enclosed_volume()

    assert result.is_success, result.error
    data = result.data
    assert data["kind"] == "components" and len(data["components"]) == 6
    assert data["closed"] is True and data["total_mm3"] == 1000.0
    assert data["cavities"][0]["centre_mm"] == [5.0, 5.0, 5.0]
    assert data["region"] == "around"
    assert data["region_mm"] == [-1.0, -1.0, -1.0, 11.0, 11.0, 11.0]


async def test_a_plate_moved_away_opens_it() -> None:
    adapter = await _assembly()
    adapter._component_transforms["component-6"]["origin_mm"] = [0.0, 3.0, 0.0]

    result = await adapter.enclosed_volume()

    assert result.data["closed"] is False


async def test_a_hidden_plate_is_left_out_unless_named() -> None:
    adapter = await _assembly()
    await adapter.set_component_visibility(["component-6"], False)

    shown = await adapter.enclosed_volume()
    named = await adapter.enclosed_volume([f"component-{k}" for k in range(1, 7)])

    assert shown.data["closed"] is False
    assert shown.data["skipped"] == [{"name": "component-6", "why": "hidden"}]
    assert named.data["closed"] is True


async def test_a_box_given_and_small_cavities() -> None:
    adapter = await _assembly()

    cut = await adapter.enclosed_volume(None, [0, 0, 0, 10, 10, 5])
    small = await adapter.enclosed_volume(None, None, 2000.0)

    assert cut.data["closed"] is False and cut.data["region"] == "given"
    assert cut.data["region_mm"] == [0.0, 0.0, 0.0, 10.0, 10.0, 5.0]
    assert small.data["ignored"] == {"count": 1, "volume_mm3": 1000.0}


async def test_the_bodies_of_a_part() -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    adapter.part_bodies_mm = {f"Plate{k}": box for k, box in enumerate(_PLATES)}
    await adapter.create_part()

    result = await adapter.enclosed_volume()

    assert result.data["kind"] == "bodies" and result.data["total_mm3"] == 1000.0


@pytest.mark.parametrize(
    ("components", "box", "fragment"),
    [
        (["component-1", "component-1"], None, "names one twice"),
        (None, [0, 0, 0, 0, 1, 1], "no volume"),
        (["ghost-1"], None, "Component(s) not found: ghost-1"),
    ],
)
async def test_what_is_refused(
    components: list[str] | None, box: list[float] | None, fragment: str
) -> None:
    adapter = await _assembly()

    result = await adapter.enclosed_volume(components, box)

    assert fragment in (result.error or "")


async def test_components_without_bodies() -> None:
    adapter = await _assembly()
    adapter.component_boxes_mm = {f"component-{k}": None for k in range(1, 7)}

    named = await adapter.enclosed_volume(["component-1"])
    every = await adapter.enclosed_volume()

    assert "component 'component-1' holds no solid body" in (named.error or "")
    assert "no shown component of the assembly holds a solid body" in (
        every.error or ""
    )


async def test_it_needs_a_part_or_an_assembly() -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    nothing = await adapter.enclosed_volume()
    await adapter.create_drawing()
    drawing = await adapter.enclosed_volume()

    assert nothing.error == "No active model"
    assert "(active document is drawing)" in (drawing.error or "")
