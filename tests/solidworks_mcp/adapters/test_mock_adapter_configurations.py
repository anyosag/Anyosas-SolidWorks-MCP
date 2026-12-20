"""The mock's configurations: managed, and holding their own values and suppression."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


@pytest.fixture
async def part() -> MockSolidWorksAdapter:
    mock = MockSolidWorksAdapter({})
    await mock.connect()
    await mock.create_part()
    await mock.set_dimension("D1@Sketch1", 10.0)
    return mock


async def test_a_new_part_has_default_active(part: MockSolidWorksAdapter) -> None:
    listed = await part.list_configurations()

    assert listed.data == ["Default"]
    assert listed.metadata == {"active": "Default"}
    again = await part.manage_configurations("activate", "Default")
    assert again.data["active"] == "Default"
    assert (await part.get_dimension("D1@Sketch1")).data["value"] == 10.0


async def test_a_document_named_for_another_configuration_lists_default_too() -> None:
    mock = MockSolidWorksAdapter({})
    await mock.connect()
    await mock.create_part()
    mock._current_model.configuration = "Alt"

    listed = await mock.list_configurations()

    assert listed.data == ["Default", "Alt"]
    assert listed.metadata == {"active": "Alt"}


async def test_add_copies_the_active_one_and_activates_it(
    part: MockSolidWorksAdapter,
) -> None:
    added = await part.manage_configurations("add", "Pressed")

    assert added.data == {
        "action": "add",
        "configuration": "Pressed",
        "active": "Pressed",
        "previously_active": "Default",
        "configurations": ["Default", "Pressed"],
    }
    read = await part.get_dimension("D1@Sketch1", "all")
    assert read.data["by_configuration"] == {"Default": 10.0, "Pressed": 10.0}
    info = await part.get_model_info()
    assert info.data["configuration"] == "Pressed"


async def test_values_stay_with_their_configuration(
    part: MockSolidWorksAdapter,
) -> None:
    await part.manage_configurations("add", "Pressed")
    await part.manage_configurations("activate", "default")

    pressed = await part.set_dimension("D1@Sketch1", 4.0, ["Pressed"])
    assert pressed.data["configurations"] == ["Pressed"]
    assert pressed.data["by_configuration"] == {"Pressed": 4.0}
    assert (await part.get_dimension("D1@Sketch1")).data["value"] == 10.0

    await part.manage_configurations("activate", "Pressed")
    assert (await part.get_dimension("D1@Sketch1")).data["value"] == 4.0
    both = await part.set_dimension("D1@Sketch1", 6.0, "all")
    assert both.data["by_configuration"] == {"Default": 6.0, "Pressed": 6.0}
    this = await part.set_dimension("D1@Sketch1", 7.0, "this")
    assert this.data["by_configuration"] == {"Pressed": 7.0}
    read = await part.get_dimension("D1@Sketch1", ["Default", "Pressed"])
    assert read.data["by_configuration"] == {"Default": 6.0, "Pressed": 7.0}


async def test_a_dimension_in_a_configuration_not_there_is_refused(
    part: MockSolidWorksAdapter,
) -> None:
    refused = await part.set_dimension("D1@Sketch1", 4.0, ["Open"])
    assert refused.error.startswith("Configuration(s) not found: Open")
    unread = await part.get_dimension("D1@Sketch1", ["Open"])
    assert unread.error.startswith("Configuration(s) not found: Open")
    missing = await part.get_dimension("D9@Sketch1", "all")
    assert missing.error == "Dimension 'D9@Sketch1' not found"


async def test_rename_and_delete(part: MockSolidWorksAdapter) -> None:
    await part.manage_configurations("add", "Pressed")
    await part.set_dimension("D1@Sketch1", 4.0)

    renamed = await part.manage_configurations("rename", "Pressed", "Down")
    assert renamed.data["active"] == "Down"
    await part.manage_configurations("activate", "Default")
    renamed_back = await part.manage_configurations("rename", "Down", "Pressed")
    assert renamed_back.data["configurations"] == ["Default", "Pressed"]
    read = await part.get_dimension("D1@Sketch1", "all")
    assert read.data["by_configuration"] == {"Default": 10.0, "Pressed": 4.0}

    deleted = await part.manage_configurations("delete", "Pressed")
    assert deleted.data["configurations"] == ["Default"]


async def test_manage_refuses_as_the_real_adapter_does(
    part: MockSolidWorksAdapter,
) -> None:
    active = await part.manage_configurations("delete", "Default")
    assert "is the active configuration" in active.error
    twice = await part.manage_configurations("add", "default")
    assert "'Default' already exists" in twice.error

    await part.create_drawing()
    drawing = await part.manage_configurations("add", "Sheet")
    assert drawing.error == "manage_configurations needs an active part or assembly."

    empty = MockSolidWorksAdapter({})
    nothing = await empty.manage_configurations("add", "Pressed")
    assert nothing.error == "No active model"
    assert (await empty.list_configurations()).error == "No active model"


@pytest.fixture
async def pump() -> MockSolidWorksAdapter:
    mock = MockSolidWorksAdapter({})
    await mock.connect()
    await mock.create_assembly()
    await mock.insert_component("body.sldprt")
    await mock.insert_component("trigger.sldprt")
    return mock


async def test_a_distance_mate_is_named_and_set_per_configuration(
    pump: MockSolidWorksAdapter,
) -> None:
    mate = await pump.add_mate(
        "component-1", "component-2", mate_type="distance", distance=10.0
    )
    angle = await pump.add_mate(
        "component-1", "component-2", mate_type="angle", angle=30
    )
    plain = await pump.add_mate("component-1", "component-2")

    assert (mate.data["name"], mate.data["dimension"]) == ("Distance1", "D1@Distance1")
    assert plain.data["name"] == "Coincident1" and "dimension" not in plain.data
    read_angle = await pump.get_dimension(angle.data["dimension"])
    assert (read_angle.data["value"], read_angle.data["units"]) == (30, "deg")

    await pump.manage_configurations("add", "Pressed")
    await pump.set_dimension("D1@Distance1", 4.0, "this")
    read = await pump.get_dimension("D1@Distance1", "all")
    assert read.data["by_configuration"] == {"Default": 10.0, "Pressed": 4.0}


async def test_components_and_mates_are_suppressed_per_configuration(
    pump: MockSolidWorksAdapter,
) -> None:
    await pump.add_mate("component-1", "component-2", mate_type="distance", distance=5)
    await pump.manage_configurations("add", "Pressed")

    component = await pump.suppress_feature("component-2", True)
    assert component.data["kind"] == "component"
    assert component.data["by_configuration"] == {"Pressed": True}
    assert component.data["was_suppressed"] is False

    mate = await pump.suppress_feature("Distance1", True, ["Default"])
    assert mate.data["kind"] == "feature"
    assert mate.data["suppressed"] is None and mate.data["was_suppressed"] is None
    assert mate.data["by_configuration"] == {"Default": True}

    back = await pump.suppress_feature("component-2", False, "all")
    assert back.data["by_configuration"] == {"Default": False, "Pressed": False}

    await pump.manage_configurations("activate", "Default")
    again = await pump.suppress_feature("Distance1", False, "this")
    assert again.data["was_suppressed"] is True

    refused = await pump.suppress_feature("Distance1", True, ["Open"])
    assert refused.error.startswith("Configuration(s) not found: Open")
    missing = await pump.suppress_feature("Distance9", True)
    assert missing.error == "Feature not found: Distance9"
