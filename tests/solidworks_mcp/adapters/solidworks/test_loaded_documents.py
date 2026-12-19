"""Loaded documents with and without windows, their users, and the leftovers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from solidworks_mcp.adapters.solidworks import loaded_documents as loaded
from solidworks_mcp.adapters.solidworks.loaded_documents import (
    SolidWorksLoadedDocumentsMixin,
)

from .fake_documents import FakeApp, FakeComponent, Harness


class _Adapter(Harness, SolidWorksLoadedDocumentsMixin):
    pass


def _dipper(tmp_path: Path) -> tuple[FakeApp, dict[str, object]]:
    """The master open, an assembly open, and two parts the closed assembly left."""
    app = FakeApp()
    master = app.add("TheDipper.SLDPRT", str(tmp_path / "TheDipper.SLDPRT"))
    used = app.add("Holder.SLDPRT", str(tmp_path / "Holder.SLDPRT"), visible=False)
    assembly = app.add(
        "Rack.SLDASM",
        str(tmp_path / "Rack.SLDASM"),
        2,
        components=[FakeComponent("Holder-1", used)],
    )
    comb = app.add(
        "TheDipper_LoadingComb.SLDPRT",
        str(tmp_path / "TheDipper_LoadingComb.SLDPRT"),
        visible=False,
    )
    stand = app.add(
        "CoverslipStandIns.SLDPRT",
        str(tmp_path / "CoverslipStandIns.SLDPRT"),
        visible=False,
        modified=True,
    )
    drawn = app.add("Drawn.SLDPRT", str(tmp_path / "Drawn.SLDPRT"), visible=False)
    drawing = app.add("Sheet.SLDDRW", str(tmp_path / "Sheet.SLDDRW"), 3)
    app.dependencies[drawing.path] = [drawn.path]
    app.unlisted = {comb.title}  # only the GetFirstDocument walk finds it
    app.active = master
    (tmp_path / "~$TheDipper_LoadingComb.SLDPRT").write_text("lock")
    return app, {
        "master": master,
        "used": used,
        "assembly": assembly,
        "comb": comb,
        "stand": stand,
        "drawn": drawn,
    }


def test_lock_file_is_found_beside_the_file(tmp_path: Path) -> None:
    (tmp_path / "~$a.SLDPRT").write_text("lock")

    assert loaded.lock_file(str(tmp_path / "a.SLDPRT")) == str(tmp_path / "~$a.SLDPRT")
    assert loaded.lock_file(str(tmp_path / "b.SLDPRT")) is None
    assert loaded.lock_file("") is None


async def test_list_loaded_documents_finds_the_leftovers(tmp_path: Path) -> None:
    app, docs = _dipper(tmp_path)

    result = await _Adapter(app).list_loaded_documents()

    assert result.is_success
    by_title = {d["title"]: d for d in result.data["documents"]}
    assert result.data["count"] == 7
    # GetDocuments' order first; the walk adds the one it left out.
    assert result.data["leftovers"] == [
        "CoverslipStandIns.SLDPRT",
        "TheDipper_LoadingComb.SLDPRT",
    ]
    comb = by_title["TheDipper_LoadingComb.SLDPRT"]
    assert comb["visible"] is False
    assert comb["lock_file"] == str(tmp_path / "~$TheDipper_LoadingComb.SLDPRT")
    assert by_title["Holder.SLDPRT"]["used_by"] == ["Rack.SLDASM"]
    assert by_title["Drawn.SLDPRT"]["used_by"] == ["Sheet.SLDDRW"]
    assert by_title["TheDipper.SLDPRT"]["is_active"] is True
    assert by_title["TheDipper.SLDPRT"]["leftover"] is False
    assert by_title["CoverslipStandIns.SLDPRT"]["modified"] is True
    assert by_title["Rack.SLDASM"]["type"] == "Assembly"


async def test_close_leftovers_keeps_modified_ones(tmp_path: Path) -> None:
    app, _docs = _dipper(tmp_path)

    result = await _Adapter(app).close_leftover_documents()

    assert result.is_success
    assert app.closed == ["TheDipper_LoadingComb.SLDPRT"]
    assert result.data["closed"] == [
        {
            "title": "TheDipper_LoadingComb.SLDPRT",
            "path": str(tmp_path / "TheDipper_LoadingComb.SLDPRT"),
            # SolidWorks removes it; the fake doesn't.
            "lock_file": str(tmp_path / "~$TheDipper_LoadingComb.SLDPRT"),
        }
    ]
    assert result.data["kept_modified"] == [
        {
            "title": "CoverslipStandIns.SLDPRT",
            "path": str(tmp_path / "CoverslipStandIns.SLDPRT"),
        }
    ]
    assert result.data["still_loaded"] == []


async def test_a_leftover_sharing_a_title_is_closed_by_its_path() -> None:
    # Windows hides the extensions: the leftover part and the open assembly
    # are both "Tray", and CloseDoc("Tray") would close the assembly too.
    app = FakeApp()
    app.active = app.add("Tray", "C:/work/Tray.SLDASM", 2)
    app.add("Tray", "C:/work/Tray.SLDPRT", visible=False)

    result = await _Adapter(app).close_leftover_documents()

    assert app.closed == ["C:/work/Tray.SLDPRT"]
    assert [d.path for d in app.documents] == ["C:/work/Tray.SLDASM"]
    assert [d["path"] for d in result.data["closed"]] == ["C:/work/Tray.SLDPRT"]


async def test_a_leftover_solidworks_keeps_is_reported(tmp_path: Path) -> None:
    app, _docs = _dipper(tmp_path)
    app.sticky = {"TheDipper_LoadingComb.SLDPRT"}

    result = await _Adapter(app).close_leftover_documents()

    assert result.data["closed"] == []
    assert [d["title"] for d in result.data["still_loaded"]] == [
        "TheDipper_LoadingComb.SLDPRT"
    ]


def _glauco(tmp_path: Path) -> tuple[FakeApp, list[str]]:
    """An assembly just closed; the parts it held, some with windows of their own.

    GlauCO session (2026-12-19): three parts stayed open as windows after
    their assembly closed, and ``close_leftovers`` closed none of them.
    """
    app = FakeApp()

    def part(name: str, **kwargs: object) -> object:
        return app.add(name, str(tmp_path / name), **kwargs)

    lid = part("Lid.SLDPRT")
    blank = part("Blank.SLDPRT", visible=False)
    base = part("Base.SLDPRT", modified=True)
    screw = part("Screw.SLDPRT")
    other = app.add(
        "Other.SLDASM",
        str(tmp_path / "Other.SLDASM"),
        2,
        components=[FakeComponent("Screw-1", screw)],
    )
    part("Mine.SLDPRT")  # the user's own: the closed assembly didn't hold it
    # The lid is derived from the blank: the blank goes only with the lid.
    app.dependencies[lid.path] = [blank.path]
    app.active = lid  # SolidWorks activated a part window after the close
    held = [d.path for d in (lid, blank, base, screw)]
    assert other.path not in held
    return app, held


async def test_the_closed_assemblys_parts_go_even_with_windows(tmp_path: Path) -> None:
    app, held = _glauco(tmp_path)

    result = await _Adapter(app).close_leftover_documents(released=held)

    assert result.is_success, result.error
    assert app.closed == ["Lid.SLDPRT", "Blank.SLDPRT"]
    assert [d["title"] for d in result.data["closed"]] == ["Lid.SLDPRT", "Blank.SLDPRT"]
    assert result.data["kept_modified"] == [
        {"title": "Base.SLDPRT", "path": str(tmp_path / "Base.SLDPRT")}
    ]
    assert result.data["in_use"] == [
        {
            "title": "Screw.SLDPRT",
            "path": str(tmp_path / "Screw.SLDPRT"),
            "used_by": ["Other.SLDASM"],
        }
    ]
    assert [d.title for d in app.documents] == [
        "Base.SLDPRT",
        "Screw.SLDPRT",
        "Other.SLDASM",
        "Mine.SLDPRT",
    ]


async def test_without_the_assemblys_parts_windows_stay(tmp_path: Path) -> None:
    app, _held = _glauco(tmp_path)

    result = await _Adapter(app).close_leftover_documents()

    # The blank is the lid's (a window): nothing is a leftover.
    assert app.closed == []
    assert result.data == {
        "closed": [],
        "still_loaded": [],
        "kept_modified": [],
        "in_use": [],
    }


def test_references_are_read_without_waiting_on_a_dead_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GetDocumentDependencies2 with traverse on opened each file and waited."""
    from solidworks_mcp.utils import share_hosts

    share_hosts.forget()
    monkeypatch.setattr(share_hosts, "_connection", lambda _drive: None)
    monkeypatch.setattr(share_hosts, "_answers", lambda host, _s: host != "oldsrv")
    app = FakeApp()
    sheet = str(tmp_path / "Sheet.SLDDRW")
    sub = str(tmp_path / "Sub.SLDASM")
    (tmp_path / "Sub.SLDASM").write_bytes(b"sw")
    app.dependencies = {
        sheet: [sub, r"\\OldSrv\cad\Dead.SLDASM"],
        sub: [str(tmp_path / "Pin.SLDPRT")],
    }
    asked: list[str] = []
    original = app.GetDocumentDependencies2

    def deps(path: str, *args: object) -> object:
        asked.append(path)
        return original(path, *args)

    app.GetDocumentDependencies2 = deps  # type: ignore[method-assign]
    adapter = Harness(app)

    found = loaded._references(adapter, sheet)
    dead_file = loaded._references(adapter, r"\\OldSrv\cad\Sheet.SLDDRW")

    assert found == [sub, r"\\OldSrv\cad\Dead.SLDASM", str(tmp_path / "Pin.SLDPRT")]
    assert asked == [sheet, sub]  # the sub-assembly, not the dead one
    assert dead_file == []
    share_hosts.forget()


def test_used_paths_are_an_assemblys_components_once_each(tmp_path: Path) -> None:
    app, assembly = _rack(tmp_path)
    adapter = Harness(app)
    part = app.documents[0]

    used = loaded.used_paths(adapter, assembly)

    assert used == [
        str(tmp_path / "Holder.SLDPRT"),
        str(tmp_path / "Peg.SLDPRT"),
        str(tmp_path / "Sub.SLDASM"),
    ]
    assert loaded.used_paths(adapter, part) == []


async def test_not_connected() -> None:
    adapter = _Adapter(None)

    assert (
        await adapter.list_loaded_documents()
    ).error == "Not connected to SolidWorks"
    assert (
        await adapter.close_leftover_documents()
    ).error == "Not connected to SolidWorks"


def test_an_unreadable_document_is_described_as_unknown() -> None:
    adapter = Harness(FakeApp())
    odd = SimpleNamespace(
        GetTitle=lambda: None,
        GetPathName=lambda: 7,
        GetType=lambda: None,
        Visible=1,
        GetSaveFlag=lambda: "yes",
    )

    described = loaded.describe(adapter, odd)

    assert (described.title, described.path, described.type) == ("", "", 0)
    assert (described.visible, described.modified) == (None, None)
    assert described.key == "<>"
    assert described.describe(None)["type"] == "Unknown"


def test_no_active_document_and_an_empty_session() -> None:
    app = FakeApp()
    app.GetDocuments = lambda: (None,)  # type: ignore[method-assign]
    adapter = Harness(app)

    assert loaded.active_key(adapter) is None
    assert loaded.loaded_documents(adapter) == []


def test_a_walk_that_never_ends_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FakeApp()
    doc = app.add("Loop.SLDPRT", "C:/x/Loop.SLDPRT")
    doc.GetNext = lambda: doc  # type: ignore[method-assign]
    monkeypatch.setattr(loaded, "MAX_DOCUMENTS", 3)

    assert len(loaded._walk(Harness(app), app)) == 3


# ---- an assembly's parts --------------------------------------------------------


def _rack(tmp_path: Path) -> tuple[FakeApp, object]:
    app = FakeApp()
    holder = app.add("Holder.SLDPRT", str(tmp_path / "Holder.SLDPRT"), visible=False)
    peg = app.add(
        "Peg.SLDPRT", str(tmp_path / "Peg.SLDPRT"), visible=False, config="Long"
    )
    sub = app.add("Sub.SLDASM", str(tmp_path / "Sub.SLDASM"), 2, visible=False)
    components = [FakeComponent(f"Holder-{i}", holder) for i in range(1, 7)]
    components += [
        FakeComponent("Peg-1", peg, config="Short"),
        FakeComponent("Peg-2", peg, suppressed=True),
        FakeComponent("Sub-1", sub),
        FakeComponent("Ghost-1", None),
        FakeComponent("Virtual-1", peg, config="Long", virtual=True),
    ]
    assembly = app.add(
        "Rack.SLDASM", str(tmp_path / "Rack.SLDASM"), 2, components=components
    )
    app.active = assembly
    return app, assembly


async def test_list_assembly_parts_once_per_file_and_configuration(
    tmp_path: Path,
) -> None:
    app, assembly = _rack(tmp_path)

    result = await _Adapter(app, assembly).list_assembly_parts()

    assert result.is_success
    assert result.data["assembly"] == {
        "title": "Rack.SLDASM",
        "path": str(tmp_path / "Rack.SLDASM"),
    }
    holder, short_peg, long_peg = result.data["parts"]
    assert holder["instances"] == 6
    assert holder["components"] == [f"Holder-{i}" for i in range(1, 6)]
    assert (holder["configuration"], holder["active_configuration"]) == (
        "Default",
        "Default",
    )
    assert (short_peg["configuration"], short_peg["active_configuration"]) == (
        "Short",
        "Long",
    )
    assert long_peg["virtual"] is True


async def test_list_assembly_parts_needs_an_assembly(tmp_path: Path) -> None:
    app = FakeApp()
    part = app.add("Holder.SLDPRT", str(tmp_path / "Holder.SLDPRT"))

    no_model = await _Adapter(app).list_assembly_parts()
    a_part = await _Adapter(app, part).list_assembly_parts()

    assert no_model.error == "No active model"
    assert "requires an active assembly document" in (a_part.error or "")


def test_configuration_names_from_either_accessor() -> None:
    adapter = Harness(FakeApp())
    by_method = SimpleNamespace(
        GetActiveConfiguration=lambda: SimpleNamespace(Name=None, GetName=lambda: "A")
    )
    none = SimpleNamespace(GetActiveConfiguration=lambda: None)
    unreadable = SimpleNamespace(
        GetActiveConfiguration=lambda: SimpleNamespace(Name=None, GetName=lambda: 3)
    )

    assert loaded._configuration_name(adapter, by_method) == "A"
    assert loaded._configuration_name(adapter, none) is None
    assert loaded._configuration_name(adapter, unreadable) is None
