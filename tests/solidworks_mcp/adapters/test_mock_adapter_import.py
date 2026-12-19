"""The mock adapter's import_model: the real checks, a placeholder part, mesh numbers."""

from __future__ import annotations

from pathlib import Path

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.error_classifier import ErrorClassifier

from .solidworks.fake_import import box_stl, step_file

_FAST = {"mock_model_delay": 0, "mock_feature_delay": 0}


@pytest.fixture
async def mock() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter(_FAST)
    await adapter.connect()
    return adapter


def _type(message: object) -> str:
    return ErrorClassifier().classify(str(message)).error_type


async def test_an_stl_becomes_the_active_part_with_its_mesh(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = box_stl(tmp_path / "pump.stl", 4, 3, 1)

    result = await mock.import_model(str(source), stl_units="cm")

    assert result.is_success, result.error
    data = result.data
    target = tmp_path / "pump.SLDPRT"
    assert data["file_path"] == str(target) and target.exists()
    assert data["volume_mm3"] == pytest.approx(12000.0)
    assert data["bodies"][0]["size_mm"] == [40.0, 30.0, 10.0]
    assert data["stl"]["units"] == "cm"
    assert data["settings"][-1] == "STL read as cm"
    assert mock._current_model is not None
    assert mock._current_model.path == str(target)
    listed = await mock.list_bodies()
    assert [b["name"] for b in listed.data["bodies"]] == ["Imported1"]


async def test_a_graphics_stl_has_no_body(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    result = await mock.import_model(str(source), stl_kind="graphics")

    assert result.data["body_counts"] == {"solid": 0, "surface": 0}
    assert result.data["features"] == [{"name": "Graphics1", "type": "BaseBody"}]


async def test_a_surface_stl_has_an_area_and_no_solid(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    result = await mock.import_model(str(source), stl_kind="surface")

    body = result.data["bodies"][0]
    assert body["kind"] == "surface" and body["area_mm2"] == pytest.approx(3800.0)
    assert (await mock.list_bodies()).data["bodies"] == []


async def test_a_step_file_holds_the_canned_bodies(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    mock.inserted_part_bodies_mm["pump"] = {"Shell": [0, 0, 0, 20, 10, 5]}
    mock.hide_extensions = True

    result = await mock.import_model(str(step_file(tmp_path / "pump.step")))

    assert result.data["bodies"][0]["name"] == "Shell"
    assert result.data["volume_mm3"] == 1000.0
    assert result.data["document"] == "pump"


async def test_into_the_active_part_leaves_it_active(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_part()
    before = mock._current_model

    result = await mock.import_model(
        str(step_file(tmp_path / "pump.step")), into="part"
    )

    assert result.is_success, result.error
    assert mock._current_model is before
    assert result.data["closed_documents"] == ["pump.SLDPRT"]
    assert result.data["document"] is None
    assert mock.inserted_part_bodies_mm["pump"] == {"Imported1": [0, 0, 0, 10, 10, 10]}


async def test_into_an_assembly_needs_one(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_part()

    result = await mock.import_model(
        str(step_file(tmp_path / "pump.step")), into="assembly"
    )

    assert "(the active document is a part)" in str(result.error)
    assert _type(result.error) == "wrong_document_type"
    assert not (tmp_path / "pump.SLDPRT").exists()


async def test_into_a_part_from_an_assembly_says_an_assembly(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_assembly()

    result = await mock.import_model(
        str(step_file(tmp_path / "pump.step")), into="part"
    )

    assert "(the active document is an assembly)" in str(result.error)


async def test_into_nothing_open_is_refused(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    result = await mock.import_model(
        str(step_file(tmp_path / "pump.step")), into="part"
    )

    assert result.error == "No active document to import into"


async def test_an_open_target_is_refused(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = step_file(tmp_path / "pump.step")
    await mock.import_model(str(source))

    result = await mock.import_model(str(source), overwrite=True)

    assert "is open in SolidWorks as 'pump.SLDPRT'" in str(result.error)


async def test_the_plan_refusals_come_back(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    result = await mock.import_model(str(tmp_path / "gone.stl"))

    assert _type(result.error) == "not_found"


async def test_an_unknown_into_and_no_connection_are_refused(tmp_path: Path) -> None:
    mock = MockSolidWorksAdapter(_FAST)
    source = str(step_file(tmp_path / "pump.step"))

    assert _type((await mock.import_model(source, into="x")).error) == "invalid_input"
    assert (await mock.import_model(source)).error == "Not connected to SolidWorks"
