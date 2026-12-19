"""Importing files on a fake SolidWorks: LoadFile4, the options put back, the save."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import importing
from solidworks_mcp.adapters.solidworks.importing import SolidWorksImportMixin
from solidworks_mcp.tools.error_classifier import ErrorClassifier

from .fake_documents import Harness
from .fake_import import (
    BLOCK_M3,
    ImportApp,
    ImportedBody,
    ImportedDocument,
    box_stl,
    step_file,
)

DIALOG = {
    "title": "SOLIDWORKS",
    "texts": ["Do you want to proceed with feature recognition?"],
    "buttons": ["Yes", "No"],
    "closed": True,
    "handed_to_user": False,
}

#: The user's options before every import here.
USER_TOGGLES = {691: True}
USER_INTEGERS = {579: 0, 208: 0, 210: 3}


class _Adapter(Harness, SolidWorksImportMixin):
    pass


def _app(*, solids: int = 1, sheets: int = 0, title: str = "pump") -> ImportApp:
    app = ImportApp()
    app.makes = ImportedDocument(
        app,
        title,
        solids=[ImportedBody(f"Body{i + 1}") for i in range(solids)],
        sheets=[ImportedBody(f"Surface{i + 1}", 0.0038) for i in range(sheets)],
    )
    return app


def _adapter(app: ImportApp, current: Any = None) -> _Adapter:
    return _Adapter(app, current)


async def _import(adapter: _Adapter, source: Path, **kwargs: Any) -> Any:
    return await adapter.import_model(str(source), **kwargs)


def _type(message: Any) -> str:
    return ErrorClassifier().classify(str(message)).error_type


# ---- a new part ------------------------------------------------------------------


async def test_a_step_file_becomes_a_saved_active_part(tmp_path: Path) -> None:
    app = _app()
    adapter = _adapter(app)
    source = step_file(tmp_path / "pump.step")

    result = await _import(adapter, source)

    assert result.is_success, result.error
    assert adapter.operations == ["import_model"]
    path, args, data = app.loads[0]
    assert (path, args) == (str(source), "r")
    assert data is not None  # a VT_DISPATCH null, never None
    data_out = result.data
    target = tmp_path / "pump.SLDPRT"
    assert data_out["file_path"] == str(target) and target.read_bytes() == b"part"
    assert data_out["document"] == "pump.SLDPRT"
    assert data_out["source"]["format"] == "STEP"
    assert data_out["body_counts"] == {"solid": 1, "surface": 0}
    assert data_out["volume_mm3"] == pytest.approx(BLOCK_M3 * 1e9)
    body = data_out["bodies"][0]
    assert body["kind"] == "solid" and body["size_mm"] == [40.0, 30.0, 10.0]
    assert body["face_count"] == 6
    assert data_out["settings"] == [
        "3D Interconnect off",
        "an assembly as one multibody part",
    ]
    assert data_out["settings_restored"] is True
    assert "closed_documents" not in data_out and "stl" not in data_out
    assert adapter.currentModel is app.makes and app.active is app.makes
    assert str(target).lower() in {p.lower() for p in adapter._session_paths}


async def test_the_options_are_set_for_the_load_and_put_back(tmp_path: Path) -> None:
    app = _app()
    adapter = _adapter(app)

    await _import(adapter, step_file(tmp_path / "pump.step"))

    assert app.during == ({691: False}, {579: 2, 208: 0, 210: 3})
    assert (app.toggles, app.integers) == (USER_TOGGLES, USER_INTEGERS)


async def test_an_stl_sets_its_kind_and_units_and_reports_its_mesh(
    tmp_path: Path,
) -> None:
    app = _app()
    adapter = _adapter(app)
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    result = await _import(adapter, source, stl_units="mm", stl_kind="solid")

    assert result.is_success, result.error
    assert app.during == ({691: False}, {579: 0, 208: 2, 210: 0})
    assert app.integers == USER_INTEGERS
    stl = result.data["stl"]
    assert stl["units"] == "mm" and stl["kind"] == "solid"
    assert stl["mesh"]["volume_mm3"] == pytest.approx(12000.0)
    assert result.data["settings"] == [
        "3D Interconnect off",
        "STL as solid bodies",
        "STL read as mm",
    ]


async def test_surfaces_are_reported_by_area(tmp_path: Path) -> None:
    app = _app(solids=0, sheets=2)
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    data = result.data
    assert data["body_counts"] == {"solid": 0, "surface": 2}
    assert data["volume_mm3"] is None
    assert data["bodies"][0]["kind"] == "surface"
    assert data["bodies"][0]["area_mm2"] == pytest.approx(3800.0)


async def test_the_features_come_from_the_tree_walk(tmp_path: Path) -> None:
    app = _app()
    adapter = _adapter(app)
    rows = [{"name": "Origin", "type": "OriginProfileFeature"}]
    rows.append({"name": "Imported1", "type": "BaseBody", "suppressed": False})
    adapter._feature_selector = SimpleNamespace(  # type: ignore[attr-defined]
        _list_document_features=lambda _model, _all: rows
    )

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.data["features"] == [
        {"name": "Origin", "type": "OriginProfileFeature"},
        {"name": "Imported1", "type": "BaseBody"},
    ]


async def test_load_errors_on_a_document_are_kept(tmp_path: Path) -> None:
    app = _app()
    app.load_error = 128
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.is_success
    assert result.data["load_errors"] == ["swNeedsRegenWarn"]


async def test_a_body_without_a_name_is_numbered(tmp_path: Path) -> None:
    app = _app()
    app.makes.solids[0].Name = ""  # type: ignore[union-attr]
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.data["bodies"][0]["name"] == "Body1"


async def test_a_body_that_cant_be_read_has_no_numbers(tmp_path: Path) -> None:
    app = _app()
    body = app.makes.solids[0]  # type: ignore[union-attr]
    body.GetMassProperties = lambda _d: ()  # type: ignore[method-assign]
    body.GetBodyBox = lambda: None  # type: ignore[method-assign]
    body.GetFaceCount = lambda: None  # type: ignore[method-assign]
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    row = result.data["bodies"][0]
    assert row["volume_mm3"] is None and row["box_mm"] is None
    assert row["size_mm"] is None and row["face_count"] is None
    assert result.data["volume_mm3"] is None


async def test_a_surface_that_cant_be_read_has_no_area(tmp_path: Path) -> None:
    app = _app(solids=0, sheets=1)
    app.makes.sheets[0].GetMassProperties = lambda _d: ()  # type: ignore[union-attr,method-assign]
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.data["bodies"][0]["area_mm2"] is None


# ---- into the active document --------------------------------------------------------


async def test_into_a_part_closes_the_new_part_and_reactivates_the_users(
    tmp_path: Path,
) -> None:
    app = _app()
    users = app.add("Housing.SLDPRT", str(tmp_path / "Housing.SLDPRT"), 1)
    app.active = users
    adapter = _adapter(app, users)

    result = await _import(adapter, step_file(tmp_path / "pump.step"), into="part")

    assert result.is_success, result.error
    assert adapter.operations == ["import_for_insert"]
    assert result.data["closed_documents"] == ["pump.SLDPRT"]
    assert result.data["document"] is None
    assert app.makes not in app.documents
    assert app.active is users and adapter.currentModel is users
    assert (tmp_path / "pump.SLDPRT").exists()


async def test_into_an_assembly_needs_an_assembly(tmp_path: Path) -> None:
    app = _app()
    users = app.add("Housing.SLDPRT", str(tmp_path / "Housing.SLDPRT"), 1)
    adapter = _adapter(app, users)

    result = await _import(adapter, step_file(tmp_path / "pump.step"), into="assembly")

    assert result.is_error
    assert "needs an active assembly document (the active document is a part)" in str(
        result.error
    )
    assert _type(result.error) == "wrong_document_type"
    assert app.loads == []


async def test_into_nothing_open_is_no_active_document(tmp_path: Path) -> None:
    app = _app()
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"), into="part")

    assert result.error == "No active document to import into"
    assert _type(result.error) == "no_active_document"


async def test_an_unknown_into_is_refused(tmp_path: Path) -> None:
    adapter = _adapter(_app())

    result = await _import(adapter, step_file(tmp_path / "pump.step"), into="drawing")

    assert _type(result.error) == "invalid_input"
    assert adapter.operations == []


# ---- refusals and failures --------------------------------------------------------------


async def test_a_target_open_in_solidworks_is_refused_before_loading(
    tmp_path: Path,
) -> None:
    app = _app()
    target = tmp_path / "pump.SLDPRT"
    target.write_bytes(b"theirs")
    app.add("pump.SLDPRT", str(target), 1)
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"), overwrite=True)

    assert "is open in SolidWorks as 'pump.SLDPRT'" in str(result.error)
    assert app.loads == [] and target.read_bytes() == b"theirs"
    assert (app.toggles, app.integers) == (USER_TOGGLES, USER_INTEGERS)


async def test_nothing_loaded_names_the_load_errors_and_puts_options_back(
    tmp_path: Path,
) -> None:
    app = _app()
    app.makes = None
    app.load_error = 2097152
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert "SolidWorks imported nothing from" in str(result.error)
    assert "LoadFile4: swFileRequiresRepairError" in str(result.error)
    assert "PDM vault" in str(result.error)
    assert not str(result.error).startswith("Error in")
    assert (app.toggles, app.integers) == (USER_TOGGLES, USER_INTEGERS)


async def test_a_load_that_raises_puts_the_options_back(tmp_path: Path) -> None:
    app = _app()
    app.raises = RuntimeError("COM error")
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.error == "COM error"
    assert (app.toggles, app.integers) == (USER_TOGGLES, USER_INTEGERS)


async def test_an_option_not_taken_loads_nothing(tmp_path: Path) -> None:
    app = _app()
    app.fixed.add(691)
    adapter = _adapter(app)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert "did not take the import option 3D Interconnect off" in str(result.error)
    assert app.loads == []


async def test_an_assembly_is_closed_unsaved(tmp_path: Path) -> None:
    app = _app()
    app.makes.doc_type = 2  # type: ignore[union-attr]
    users = app.add("Housing.SLDPRT", str(tmp_path / "Housing.SLDPRT"), 1)
    adapter = _adapter(app, users)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert "came in as an assembly, not a part; nothing was saved" in str(result.error)
    assert app.makes not in app.documents
    assert not (tmp_path / "pump.SLDPRT").exists()
    assert adapter.currentModel is users


async def test_a_failed_save_closes_the_import_and_reactivates_the_users(
    tmp_path: Path,
) -> None:
    app = _app()
    app.makes.save_error = 1  # type: ignore[union-attr]
    users = app.add("Housing.SLDPRT", str(tmp_path / "Housing.SLDPRT"), 1)
    app.active = users
    adapter = _adapter(app, users)

    result = await _import(adapter, step_file(tmp_path / "pump.step"), into="part")

    assert "Failed to save as" in str(result.error)
    assert app.makes not in app.documents
    assert app.active is users and adapter.currentModel is users


async def test_a_dialog_after_the_work_is_a_warning(tmp_path: Path) -> None:
    app = _app()
    adapter = _adapter(app)
    adapter.dialog = DIALOG

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.is_success
    assert result.data["dialog"] == DIALOG
    assert "feature recognition" in result.metadata["warning"]
    assert "saved as" in result.metadata["warning"]


async def test_a_dialog_before_the_work_stays_an_error(tmp_path: Path) -> None:
    app = _app()
    app.makes = None
    adapter = _adapter(app)
    adapter.dialog = DIALOG

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.is_error
    assert result.data == {"dialog": DIALOG}


async def test_a_bad_plan_runs_no_operation(tmp_path: Path) -> None:
    adapter = _adapter(_app())

    result = await _import(adapter, tmp_path / "missing.step")

    assert "File to import not found" in str(result.error)
    assert adapter.operations == []


async def test_nothing_happens_without_solidworks(tmp_path: Path) -> None:
    adapter = _Adapter(None)

    result = await _import(adapter, step_file(tmp_path / "pump.step"))

    assert result.error == "Not connected to SolidWorks"


# ---- closing the imported document -------------------------------------------------------


def test_an_unsaved_import_sharing_a_title_is_left_when_not_active() -> None:
    app = ImportApp()
    imported = ImportedDocument(app, "pump")
    app.documents.append(imported)
    theirs = app.add("pump", "C:/work/pump.SLDASM", 2)
    app.active = theirs

    assert importing.close_document(_adapter(app), imported) is None
    assert app.closed == []


def test_an_unsaved_import_sharing_a_title_closes_as_the_active_one() -> None:
    app = ImportApp()
    imported = ImportedDocument(app, "pump")
    app.documents.append(imported)
    theirs = app.add("pump", "C:/work/pump.SLDASM", 2)
    app.active = imported

    assert importing.close_document(_adapter(app), imported) == "pump"
    assert app.closed == [""]
    assert theirs in app.documents


def test_an_unsaved_import_of_its_own_title_closes_by_title() -> None:
    app = ImportApp()
    imported = ImportedDocument(app, "pump")
    app.documents.append(imported)

    assert importing.close_document(_adapter(app), imported) == "pump"
    assert app.closed == ["pump"]
