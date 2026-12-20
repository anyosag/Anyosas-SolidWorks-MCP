"""The mock's ``get_appearance`` and ``set_appearance``: a table kept like SolidWorks' colours."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.adapters.solidworks import appearance


@pytest.fixture
async def mock() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    return adapter


async def test_a_part_starts_grey_and_keeps_what_is_left_out(
    mock: MockSolidWorksAdapter,
) -> None:
    await mock.create_part()

    first = await mock.get_appearance()
    red = await mock.set_appearance(rgb=[200, 30, 30])
    clear = await mock.set_appearance(transparency=0.5)
    read = await mock.get_appearance()

    assert first.data["source"] == "own" and first.data["hex"] == "#CCCCCC"
    assert red.data["method"] == "IModelDoc2.MaterialPropertyValues"
    assert red.data["before"]["rgb"] == [204, 204, 204]
    assert clear.data["rgb"] == [200, 30, 30]
    assert read.data["transparency"] == 0.5
    assert read.data["scope"] == "part"


async def test_a_body_shows_the_part_until_it_has_its_own(
    mock: MockSolidWorksAdapter,
) -> None:
    await mock.create_part()
    await mock.set_appearance(preset="blue")

    before = await mock.get_appearance(body="Boss-Extrude1")
    steel = await mock.set_appearance(preset="steel", body="Boss-Extrude1")
    part = await mock.get_appearance()

    assert before.data["source"] == "part" and before.data["rgb"] == [30, 90, 200]
    assert steel.data["body"] == "Boss-Extrude1"
    assert steel.data["rgb"] == [160, 165, 170]
    assert steel.data["method"] == "IBody2.MaterialPropertyValues2"
    assert part.data["rgb"] == [30, 90, 200]
    missing = await mock.get_appearance(body="Lid")
    assert "Lid" in (missing.error or "")


async def test_a_body_of_a_part_never_coloured_shows_its_grey(
    mock: MockSolidWorksAdapter,
) -> None:
    await mock.create_part()

    shown = await mock.get_appearance(body="Boss-Extrude1")

    assert shown.data["source"] == "part" and shown.data["hex"] == "#CCCCCC"


async def test_a_component_is_coloured_in_its_assembly(
    mock: MockSolidWorksAdapter,
) -> None:
    await mock.create_assembly()
    await mock.insert_component("C:/valve.sldprt")
    await mock.insert_component("C:/valve.sldprt")

    blue = await mock.set_appearance(rgb=[30, 90, 200], component="component-1")
    listed = await mock.get_appearance()
    one = await mock.get_appearance(component="component-2")

    assert blue.data["component"] == "component-1"
    assert blue.data["before"]["source"] == "default"
    assert [(r["name"], r["source"]) for r in listed.data["components"]] == [
        ("component-1", "own"),
        ("component-2", "default"),
    ]
    assert one.data["source"] == "default"


async def test_a_component_inherits_its_coloured_part(
    mock: MockSolidWorksAdapter,
) -> None:
    await mock.create_part(name="spring")
    await mock.set_appearance(preset="steel")
    await mock.create_assembly()
    await mock.insert_component("Mock://spring.sldprt")

    shown = await mock.get_appearance(component="component-1")

    assert shown.data["source"] == "part"
    assert shown.data["rgb"] == [160, 165, 170]


async def test_colours_are_kept_in_steps_of_255(mock: MockSolidWorksAdapter) -> None:
    await mock.create_part()

    await mock.set_appearance(rgb=[1, 2, 3])
    key = (mock._mock_doc_key(), "part", "")

    assert mock._appearances[key][0:3] == [1 / 255, 2 / 255, 3 / 255]


async def test_refusals(mock: MockSolidWorksAdapter) -> None:
    nothing = await mock.set_appearance(rgb=[1, 2, 3])
    assert nothing.error == "No active model"
    assert (await mock.get_appearance()).error == "No active model"
    await mock.create_part()
    empty = await mock.set_appearance()
    assert "give a color" in (empty.error or "")
    in_part = await mock.set_appearance(rgb=[1, 2, 3], component="a-1")
    assert "active document is a part" in (in_part.error or "")
    await mock.create_assembly()
    no_component = await mock.set_appearance(rgb=[1, 2, 3])
    assert "give component" in (no_component.error or "")
    unknown = await mock.set_appearance(rgb=[1, 2, 3], component="lid-1")
    assert (unknown.error or "").startswith("Component(s) not found: lid-1")
    body = await mock.get_appearance(body="Boss-Extrude1")
    assert "body names a body of a part" in (body.error or "")
    unknown_read = await mock.get_appearance(component="lid-1")
    assert (unknown_read.error or "").startswith("Component(s) not found")
    await mock.create_drawing()
    drawing = await mock.get_appearance()
    assert "needs an active part or assembly document" in (drawing.error or "")


async def test_every_preset_reads_back_as_written(mock: MockSolidWorksAdapter) -> None:
    await mock.create_part()

    for name, values in appearance.PRESETS.items():
        result = await mock.set_appearance(preset=name)
        assert result.data["rgb"] == appearance.rgb_of(values), name
