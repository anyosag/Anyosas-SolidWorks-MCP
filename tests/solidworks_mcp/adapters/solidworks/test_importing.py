"""Importing files, checked before SolidWorks: the plan, the options, the reply pieces."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import importing
from solidworks_mcp.tools.error_classifier import ErrorClassifier
from solidworks_mcp.utils import stl_mesh

from .fake_import import ImportApp, box_stl, step_file


def _type(message: str) -> str:
    return ErrorClassifier().classify(message).error_type


# ---- the formats and the target -----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fmt"),
    [
        ("pump.STEP", "STEP"),
        ("pump.stp", "STEP"),
        ("pump.IGS", "IGES"),
        ("pump.iges", "IGES"),
        ("pump.x_t", "Parasolid"),
        ("pump.X_B", "Parasolid"),
        ("pump.stl", "STL"),
        ("pump.sldprt", None),
        ("pump", None),
    ],
)
def test_the_format_comes_from_the_extension(name: str, fmt: str | None) -> None:
    assert importing.format_of(name) == fmt


def test_the_part_goes_beside_the_file_by_default(tmp_path: Path) -> None:
    source = str(tmp_path / "pump.step")

    assert importing.target_path(source, None) == str(tmp_path / "pump.SLDPRT")
    assert importing.target_path(source, "  ") == str(tmp_path / "pump.SLDPRT")


def test_a_folder_gets_the_part_under_the_files_name(tmp_path: Path) -> None:
    source = str(tmp_path / "pump.step")
    folder = tmp_path / "parts.v2"
    folder.mkdir()

    assert importing.target_path(source, str(folder)) == str(folder / "pump.SLDPRT")
    assert importing.target_path(source, str(tmp_path / "new")) == str(
        tmp_path / "new" / "pump.SLDPRT"
    )


def test_a_part_path_is_used_as_given(tmp_path: Path) -> None:
    wanted = str(tmp_path / "Supplier Pump.sldprt")

    assert importing.target_path(str(tmp_path / "pump.step"), wanted) == wanted


def test_a_save_path_of_another_kind_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be a .SLDPRT file or a folder") as err:
        importing.target_path(str(tmp_path / "pump.step"), str(tmp_path / "x.sldasm"))

    assert _type(str(err.value)) == "invalid_input"


# ---- the plan ------------------------------------------------------------------------


def test_a_step_file_is_planned_with_its_schema(tmp_path: Path) -> None:
    source = step_file(tmp_path / "pump.step")

    plan = importing.plan_import(str(source))

    assert plan.format == "STEP"
    assert plan.target == str(tmp_path / "pump.SLDPRT")
    assert plan.replaces is False
    assert plan.stl_kind is None and plan.stl_units is None
    facts = plan.source_facts()
    assert facts["schema"].startswith("AUTOMOTIVE_DESIGN")
    assert facts["size_bytes"] == source.stat().st_size
    assert plan.stl_facts() is None


def test_a_missing_file_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(LookupError) as err:
        importing.plan_import(str(tmp_path / "gone.step"))

    assert _type(str(err.value)) == "not_found"


def test_a_file_of_another_kind_is_refused(tmp_path: Path) -> None:
    other = tmp_path / "pump.sldprt"
    other.write_bytes(b"x")

    with pytest.raises(ValueError, match="not a file to import") as err:
        importing.plan_import(str(other))

    assert _type(str(err.value)) == "invalid_input"


def test_an_unreadable_file_names_pdm_and_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = step_file(tmp_path / "vault.step")

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(importing, "open", refused, raising=False)

    with pytest.raises(ValueError, match="PDM vault") as err:
        importing.plan_import(str(source))

    assert "Access is denied" in str(err.value)
    assert _type(str(err.value)) == "invalid_input"


def test_a_step_file_that_is_not_step_is_refused(tmp_path: Path) -> None:
    source = step_file(tmp_path / "pump.step", "solid not a step file\n")

    with pytest.raises(ValueError, match="is not a valid STEP file") as err:
        importing.plan_import(str(source))

    assert _type(str(err.value)) == "invalid_input"


def test_a_parasolid_file_is_not_read(tmp_path: Path) -> None:
    source = tmp_path / "pump.x_t"
    source.write_text("**ABCDEFGHIJKLMNOPQRSTUVWXYZ", encoding="ascii")

    plan = importing.plan_import(str(source))

    assert plan.format == "Parasolid"
    assert plan.source_check == {}


def test_an_existing_part_is_kept_unless_overwrite(tmp_path: Path) -> None:
    source = step_file(tmp_path / "pump.step")
    (tmp_path / "pump.SLDPRT").write_bytes(b"theirs")

    with pytest.raises(ValueError, match="already exists and was left untouched"):
        importing.plan_import(str(source))
    plan = importing.plan_import(str(source), overwrite=True)

    assert plan.replaces is True
    assert (tmp_path / "pump.SLDPRT").read_bytes() == b"theirs"


def test_a_name_with_an_at_sign_is_refused(tmp_path: Path) -> None:
    source = step_file(tmp_path / "pump.step")

    with pytest.raises(ValueError, match="'@'"):
        importing.plan_import(str(source), str(tmp_path / "a@b.sldprt"))


def test_a_folder_at_the_target_is_refused(tmp_path: Path) -> None:
    source = step_file(tmp_path / "pump.step")
    (tmp_path / "pump.SLDPRT").mkdir()

    with pytest.raises(ValueError, match="is a folder"):
        importing.plan_import(str(source), overwrite=True)


def test_a_folder_that_cant_be_written_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = step_file(tmp_path / "pump.step")
    monkeypatch.setattr(
        importing.file_access,
        "unwritable_folder",
        lambda folder: "can't be written by this user: access is denied",
    )

    with pytest.raises(ValueError, match="access is denied; give a save_path"):
        importing.plan_import(str(source))


@pytest.mark.parametrize(
    ("field", "value"), [("stl_units", "furlong"), ("stl_kind", "mesh")]
)
def test_unknown_stl_options_are_refused(
    tmp_path: Path, field: str, value: str
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    with pytest.raises(ValueError, match=f"{field} must be one of"):
        importing.plan_import(str(source), **{field: value})


def test_an_stl_is_read_in_its_units(tmp_path: Path) -> None:
    source = box_stl(tmp_path / "pump.stl", 4, 3, 1)

    plan = importing.plan_import(str(source), stl_units="cm", stl_kind="surface")

    facts = plan.stl_facts()
    assert facts is not None
    assert facts["units"] == "cm" and facts["kind"] == "surface"
    assert facts["mesh"]["triangles"] == 12
    assert facts["mesh"]["closed"] is True
    assert facts["mesh"]["volume_mm3"] == pytest.approx(12000.0)
    assert facts["mesh"]["size_mm"] == [40.0, 30.0, 10.0]


def test_a_big_mesh_is_refused_as_a_solid_but_not_as_graphics(tmp_path: Path) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)

    with pytest.raises(ValueError, match="12 triangles, more than max_triangles"):
        importing.plan_import(str(source), max_triangles=11)
    plan = importing.plan_import(str(source), stl_kind="graphics", max_triangles=11)

    assert plan.stl_kind == "graphics"


def test_a_mesh_too_big_to_read_goes_in_only_as_graphics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = box_stl(tmp_path / "pump.stl", 40, 30, 10)
    monkeypatch.setattr(stl_mesh, "MAX_TRIANGLES", 4)

    with pytest.raises(ValueError, match="too many for a solid body"):
        importing.plan_import(str(source))
    plan = importing.plan_import(str(source), stl_kind="graphics")

    assert "too many" in plan.source_check["error"]


def test_a_file_that_is_no_stl_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "pump.stl"
    source.write_bytes(b"\x00\x01 not an stl")

    with pytest.raises(ValueError, match="is not a valid STL file"):
        importing.plan_import(str(source))


def test_an_empty_mesh_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "pump.stl"
    source.write_text("solid empty\nendsolid empty\n", encoding="ascii")

    with pytest.raises(ValueError, match="holds no triangles"):
        importing.plan_import(str(source))


# ---- the options -----------------------------------------------------------------------


def test_an_stl_sets_its_kind_and_units(tmp_path: Path) -> None:
    plan = importing.plan_import(
        str(box_stl(tmp_path / "p.stl", 1, 1, 1)), stl_units="in", stl_kind="graphics"
    )

    assert importing.preference_changes(plan) == [
        ("toggle", 691, False, "3D Interconnect off"),
        ("integer", 208, 0, "STL as graphics bodies"),
        ("integer", 210, 3, "STL read as in"),
    ]


def test_a_step_assembly_becomes_one_multibody_part(tmp_path: Path) -> None:
    plan = importing.plan_import(str(step_file(tmp_path / "p.step")))

    assert importing.preference_changes(plan)[1:] == [
        ("integer", 579, 2, "an assembly as one multibody part")
    ]


def test_options_already_so_are_not_set_or_put_back() -> None:
    app = ImportApp()
    app.toggles[691] = False

    applied = importing.apply_preferences(
        app,
        [
            ("toggle", 691, False, "3D Interconnect off"),
            ("integer", 579, 2, "an assembly as one multibody part"),
        ],
    )

    assert applied.labels == [
        "3D Interconnect off",
        "an assembly as one multibody part",
    ]
    assert applied.previous == [("integer", 579, 0)]
    assert app.integers[579] == 2


def test_an_option_solidworks_wont_take_puts_the_others_back() -> None:
    app = ImportApp()
    app.fixed.add(579)

    with pytest.raises(RuntimeError, match="did not take the import option") as err:
        importing.apply_preferences(
            app,
            [
                ("toggle", 691, False, "3D Interconnect off"),
                ("integer", 579, 2, "an assembly as one multibody part"),
            ],
        )

    assert "your import options are as they were" in str(err.value)
    assert app.toggles[691] is True


def test_an_option_that_cant_be_put_back_is_counted() -> None:
    app = ImportApp()
    app.fixed.add(579)

    def broken(_pref: int, _value: bool) -> bool:
        if app.toggles[691] is False:
            raise RuntimeError("gone")
        app.toggles[691] = False
        return True

    app.SetUserPreferenceToggle = broken  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="1 option\\(s\\) could not be put back"):
        importing.apply_preferences(
            app,
            [("toggle", 691, False, "off"), ("integer", 579, 2, "multibody")],
        )


@pytest.mark.parametrize("read", [None, "not a number"])
def test_an_option_read_as_nothing_is_set(read: Any) -> None:
    app = ImportApp()
    app.GetUserPreferenceIntegerValue = lambda _pref: read  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="did not take"):
        importing.apply_preferences(app, [("integer", 579, 2, "multibody")])


def test_load_errors_are_named() -> None:
    assert importing.load_error_names(1 | 2097152) == [
        "swGenericError",
        "swFileRequiresRepairError",
    ]
    assert importing.load_error_names(0) == []


# ---- the reply pieces --------------------------------------------------------------------


def test_the_summary_adds_the_solids_and_counts_the_surfaces() -> None:
    rows = [
        {"name": "A", "kind": "solid", "volume_mm3": 100.0},
        {"name": "B", "kind": "solid", "volume_mm3": 50.5},
        {"name": "S", "kind": "surface", "area_mm2": 10.0},
    ]

    summary = importing.body_summary(rows)

    assert summary["volume_mm3"] == 150.5
    assert summary["body_counts"] == {"solid": 2, "surface": 1}
    assert "bodies_not_listed" not in summary


def test_the_summary_has_no_volume_when_one_is_unread_or_none_is_solid() -> None:
    unread = [{"kind": "solid", "volume_mm3": None}, {"kind": "solid", "volume_mm3": 1}]

    assert importing.body_summary(unread)["volume_mm3"] is None
    assert importing.body_summary([{"kind": "surface"}])["volume_mm3"] is None


def test_the_summary_lists_the_first_bodies_only() -> None:
    rows = [{"name": f"B{i}", "kind": "solid", "volume_mm3": 1.0} for i in range(60)]

    summary = importing.body_summary(rows)

    assert len(summary["bodies"]) == importing.MAX_LISTED
    assert summary["bodies_not_listed"] == 10
    assert summary["volume_mm3"] == 60.0


def test_the_wrong_document_message_is_a_wrong_document_type() -> None:
    message = importing.wrong_document("assembly", "a part")

    assert _type(message) == "wrong_document_type"
    assert _type(str(importing.InvalidRequest(message))) == "wrong_document_type"


def test_an_open_target_is_an_invalid_request() -> None:
    message = str(importing.InvalidRequest(importing.target_open("C:/p.SLDPRT", "p")))

    assert "is open in SolidWorks as 'p'" in message
    assert _type(message) == "invalid_input"
