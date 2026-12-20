"""The import_model tool: its input, its reply and warnings, and the inserts after it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.file_management import (
    ImportModelInput,
    import_warnings,
    imported_features,
    register_file_management_tools,
)

from ..adapters.solidworks.fake_import import box_stl, step_file

_FAST = {"mock_model_delay": 0, "mock_feature_delay": 0}


async def _tools(adapter: Any) -> dict[str, Any]:
    mcp = FastMCP("import-test")
    await register_file_management_tools(mcp, adapter, {})
    return {tool.name: tool.fn for tool in await mcp.list_tools()}


@pytest.fixture
async def mock() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter(_FAST)
    await adapter.connect()
    return adapter


async def _import(adapter: Any, **arguments: Any) -> dict[str, Any]:
    return await (await _tools(adapter))["import_model"](arguments)


# ---- input ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        ({"file_path": "  "}, "file_path is required"),
        ({"file_path": "C:/p.sldprt"}, "file_path must end in one of"),
        (
            {"file_path": "C:/p.step", "at_mm": [1, 2, 3]},
            "at_mm is for into active_part",
        ),
        ({"file_path": "C:/p.stl", "max_triangles": 0}, "max_triangles"),
        ({"file_path": "C:/p.stl", "stl_units": "yd"}, "stl_units"),
    ],
)
async def test_bad_input_is_refused_before_the_adapter(
    arguments: dict[str, Any], words: str
) -> None:
    adapter = SimpleNamespace(import_model=AsyncMock())

    reply = await _import(adapter, **arguments)

    assert reply["status"] == "error" and reply["error_type"] == "invalid_input"
    assert words in reply["message"]
    adapter.import_model.assert_not_awaited()


def test_the_path_is_stripped() -> None:
    assert ImportModelInput(file_path=" C:/p.STL ").file_path == "C:/p.STL"


async def test_an_adapter_that_cant_import_says_so() -> None:
    reply = await _import(SimpleNamespace(), file_path="C:/p.step")

    assert reply["error_type"] == "not_supported"


# ---- a new part ---------------------------------------------------------------------


async def test_an_stl_comes_in_as_a_part_read_in_its_units(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    reply = await _import(mock, file_path=str(source))

    assert reply["status"] == "success", reply
    assert reply["message"].startswith("Imported pump.stl as ")
    assert reply["message"].endswith("1 solid and 0 surface bodies, read as mm")
    data = reply["data"]
    assert data["volume_mm3"] == pytest.approx(12000.0)
    assert data["stl"]["mesh"]["triangles"] == 12
    assert data["features"] == [{"name": "Imported1", "type": "BaseBody"}]
    assert "warning" not in reply


async def test_an_existing_part_is_kept(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = step_file(tmp_path / "pump.step")
    (tmp_path / "pump.SLDPRT").write_bytes(b"theirs")

    reply = await _import(mock, file_path=str(source))

    assert reply["error_type"] == "invalid_input"
    assert "already exists and was left untouched" in reply["message"]
    assert (tmp_path / "pump.SLDPRT").read_bytes() == b"theirs"


async def test_a_graphics_stl_warns_it_has_no_volume(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    reply = await _import(mock, file_path=str(source), stl_kind="graphics")

    assert "graphics body has no faces or volume" in reply["warning"]


async def test_a_dialog_warning_is_passed_on(tmp_path: Path) -> None:
    result = AdapterResult(
        status=AdapterResultStatus.SUCCESS,
        data={"file_path": str(tmp_path / "p.SLDPRT"), "body_counts": {"solid": 1}},
        metadata={"warning": "SolidWorks showed a dialog during the call."},
    )
    adapter = SimpleNamespace(import_model=AsyncMock(return_value=result))

    reply = await _import(adapter, file_path=str(tmp_path / "p.step"))

    assert reply["warning"] == "SolidWorks showed a dialog during the call."
    assert adapter.import_model.await_args.kwargs["into"] is None


# ---- into the active part or assembly ------------------------------------------------


async def test_into_the_active_part_inserts_its_bodies_where_asked(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_part()
    source = step_file(tmp_path / "pump.step")

    reply = await _import(
        mock, file_path=str(source), into="active_part", at_mm=[100, 0, 0]
    )

    assert reply["status"] == "success", reply
    inserted = reply["data"]["inserted"]
    assert inserted["file_path"] == str(tmp_path / "pump.SLDPRT")
    assert inserted["bodies"][0]["box_mm"][:3] == [100.0, 0.0, 0.0]
    assert reply["data"]["closed_documents"] == ["pump.SLDPRT"]


async def test_into_the_active_assembly_adds_a_component_there(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_assembly()
    source = step_file(tmp_path / "pump.step")

    reply = await _import(
        mock, file_path=str(source), into="active_assembly", at_mm=[1, 2, 3]
    )

    assert reply["status"] == "success", reply
    component = reply["data"]["component"]
    assert component["component"] == "component-1"
    assert component["position"] == {"x": 1.0, "y": 2.0, "z": 3.0}
    assert "warning" not in reply


@pytest.mark.parametrize(
    ("data", "warned"),
    [({"placement": {"placed": False}}, True), (["not", "a", "dict"], False)],
)
async def test_a_component_off_its_place_is_a_warning(
    mock: MockSolidWorksAdapter, tmp_path: Path, data: Any, warned: bool
) -> None:
    await mock.create_assembly()
    mock.insert_component = AsyncMock(  # type: ignore[method-assign]
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)
    )

    reply = await _import(
        mock, file_path=str(step_file(tmp_path / "p.step")), into="active_assembly"
    )

    assert ("mate it into place" in reply.get("warning", "")) is warned
    mock.insert_component.assert_awaited_once_with(
        str(tmp_path / "p.SLDPRT"), 0.0, 0.0, 0.0
    )


async def test_into_the_wrong_document_is_refused(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_part()

    reply = await _import(
        mock, file_path=str(step_file(tmp_path / "p.step")), into="active_assembly"
    )

    assert reply["error_type"] == "wrong_document_type"


async def test_a_failed_insert_names_the_part_written(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.create_part()
    mock.insert_part = AsyncMock(  # type: ignore[method-assign]
        return_value=AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="InsertPart3 inserted nothing",
            execution_time=0.5,
        )
    )
    source = step_file(tmp_path / "pump.step")

    reply = await _import(mock, file_path=str(source), into="active_part")

    assert reply["status"] == "error"
    assert (
        "but inserting its bodies failed: InsertPart3 inserted nothing"
        in (reply["message"])
    )
    assert reply["data"]["import"]["file_path"] == str(tmp_path / "pump.SLDPRT")
    mock.insert_part.assert_awaited_once_with(str(tmp_path / "pump.SLDPRT"), None, None)


# ---- the pure pieces ----------------------------------------------------------------


def test_the_features_drop_the_standard_items() -> None:
    rows = [
        {"name": "Sensors", "type": "SensorFolder"},
        {"name": "Front Plane", "type": "RefPlane"},
        {"name": "Top Plane", "type": "RefPlane"},
        {"name": "Right Plane", "type": "RefPlane"},
        {"name": "Origin", "type": "OriginProfileFeature"},
        {"name": "Imported1", "type": "BaseBody", "suppressed": False},
        "junk",
    ]

    assert imported_features(rows) == [{"name": "Imported1", "type": "BaseBody"}]
    assert imported_features(None) == []


def _stl(**mesh: Any) -> dict[str, Any]:
    return {"units": "mm", "kind": "solid", "mesh": mesh}


@pytest.mark.parametrize(
    ("data", "kind", "words"),
    [
        ({"body_counts": {"solid": 0, "surface": 3}}, "solid", "did not knit"),
        (
            {"body_counts": {"solid": 0, "surface": 2}, "stl": _stl()},
            "surface",
            "came in as 2 surface bodies.",
        ),
        ({"body_counts": {"solid": 0, "surface": 0}}, "solid", "no solid or surface"),
        (
            {
                "body_counts": {"solid": 1},
                "volume_mm3": 12.0,
                "stl": _stl(volume_mm3=12000.0, closed=True),
            },
            "solid",
            "check the units",
        ),
        (
            {
                "body_counts": {"solid": 1},
                "volume_mm3": 100.0,
                "stl": _stl(volume_mm3=100.0, closed=False, open_edges=3),
            },
            "solid",
            "3 open edges",
        ),
        (
            {"body_counts": {"solid": 1}, "settings_restored": False},
            "solid",
            "could not be put back",
        ),
    ],
)
def test_the_warnings_say_what_to_check(
    data: dict[str, Any], kind: str, words: str
) -> None:
    assert words in " ".join(import_warnings(data, kind))


def test_a_good_import_has_no_warning() -> None:
    data = {
        "body_counts": {"solid": 1, "surface": 0},
        "volume_mm3": 12000.5,
        "stl": _stl(volume_mm3=12000.0, closed=True),
        "settings_restored": True,
    }

    assert import_warnings(data, "solid") == []
    assert import_warnings({"body_counts": {"solid": 2}}, "solid") == []
