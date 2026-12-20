"""Opening a document whose references are missing or on hosts that don't answer.

GlauCO session (2026-12-19): references on an unreachable UNC share stalled
``open_model`` about 220 s a call, and an assembly with two missing parts
took 870 s to open while SolidWorks searched. These fakes stand in for
SolidWorks; the API calls themselves are checked live by
``tests/scripts/probe_glauco_findings.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import reference_check as rc
from solidworks_mcp.adapters.solidworks import references as refs
from solidworks_mcp.utils import share_hosts

DEAD = r"\\OldSrv\cad"


@pytest.fixture(autouse=True)
def _network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No drive is mapped; only the host ``oldsrv`` doesn't answer."""
    share_hosts.forget()
    monkeypatch.setattr(share_hosts, "_connection", lambda _drive: None)
    monkeypatch.setattr(share_hosts, "_answers", lambda host, _s: host != "oldsrv")


class _Component:
    def __init__(self, name: str, path: str, selects: bool = True) -> None:
        self.Name2, self.path, self.selects = name, path, selects
        self.selected = False

    def GetPathName(self) -> str:  # noqa: N802
        return self.path

    def Select4(self, append: bool, data: Any, popup: bool) -> bool:  # noqa: N802
        assert append is True and popup is False and data is not None
        self.selected = self.selects
        return self.selects


class _Model:
    def __init__(self, components: list[_Component], opens: Any = True) -> None:
        self.components = components
        self.opens = opens
        self.calls: list[str] = []

    def GetComponents(self, top_only: bool) -> list[_Component]:  # noqa: N802
        assert top_only is False
        return self.components

    def SelectiveOpen(self, selected: bool, lightweight: bool) -> Any:  # noqa: N802
        self.calls.append(f"SelectiveOpen({selected}, {lightweight})")
        if isinstance(self.opens, Exception):
            raise self.opens
        return self.opens

    def ClearSelection2(self, _all: bool) -> None:  # noqa: N802
        self.calls.append("ClearSelection2")


class _Spec:
    """``IDocumentSpecification``: properties set before ``OpenDoc7``."""

    Error = 0
    Warning = 0


class _App:
    def __init__(self, table: dict[str, list[str]], model: Any = None) -> None:
        self.table = {refs.normalize(k): v for k, v in table.items()}
        self.toggle = {rc.SEARCH_FILE_LOCATIONS: True}
        self.integers = {rc.LOAD_EXTERNAL_REFERENCES: 3}  # changed only
        self.folders = ""
        self.model = model
        self.specs: list[_Spec] = []
        self.calls: list[tuple[Any, ...]] = []
        self.refuse_restore = False

    def GetDocumentDependencies2(self, path, _t, _s, _r):  # noqa: N802
        found = self.table.get(refs.normalize(path)) or []
        flat: list[str] = []
        for item in found:
            flat += [Path(item).stem, item]
        return tuple(flat) or None

    def GetUserPreferenceToggle(self, which: int) -> bool:  # noqa: N802
        return self.toggle[which]

    def SetUserPreferenceToggle(self, which: int, on: bool) -> None:  # noqa: N802
        self.calls.append(("toggle", which, on))
        if on and self.refuse_restore:
            raise RuntimeError("SolidWorks is busy")
        self.toggle[which] = on

    def GetUserPreferenceIntegerValue(self, which: int) -> int:  # noqa: N802
        return self.integers[which]

    def SetUserPreferenceIntegerValue(self, which: int, value: int) -> bool:  # noqa: N802
        self.calls.append(("integer", which, value))
        self.integers[which] = value
        return True

    def GetSearchFolders(self, which: int) -> str:  # noqa: N802
        assert which == rc.DOCUMENT_FOLDERS
        return self.folders

    def GetOpenDocSpec(self, path: str) -> _Spec | None:  # noqa: N802
        self.calls.append(("spec", path))
        if self.model is None:
            return None
        spec = _Spec()
        self.specs.append(spec)
        return spec

    def OpenDoc7(self, spec: _Spec) -> Any:  # noqa: N802
        self.calls.append(("OpenDoc7", dict(vars(spec))))
        return self.model if self.model is not False else None


class _Adapter:
    def __init__(self, app: _App) -> None:
        self.swApp = app

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:  # noqa: BLE001
            return default

    def _attempt_with_error(self, operation: Any) -> tuple[Any, Any]:
        try:
            return operation(), None
        except Exception as exc:  # noqa: BLE001
            return None, exc


@pytest.fixture
def box(tmp_path: Path) -> dict[str, str]:
    """An assembly: a part there, one moved away, one on a dead share, a
    sub-assembly holding a missing part, and a part found beside it."""
    paths = {
        "box": str(tmp_path / "Box.SLDASM"),
        "lid": str(tmp_path / "Lid.SLDPRT"),
        "gone": str(tmp_path / "old" / "Gone.SLDPRT"),
        "dead": DEAD + r"\Base.SLDPRT",
        "sub": str(tmp_path / "Sub.SLDASM"),
        "pin": str(tmp_path / "old" / "Pin.SLDPRT"),
        "beside": DEAD + r"\Hinge.SLDPRT",
        "rail": str(tmp_path / "parts" / "Rail.SLDPRT"),
    }
    (tmp_path / "parts").mkdir()
    for key in ("box", "lid", "sub", "rail"):
        Path(paths[key]).write_bytes(b"sw")
    (tmp_path / "Hinge.SLDPRT").write_bytes(b"sw")  # beside the box
    return paths


def _table(p: dict[str, str]) -> dict[str, list[str]]:
    return {
        p["box"]: [p["lid"], p["gone"], p["dead"], p["sub"], p["beside"], p["rail"]],
        p["sub"]: [p["pin"]],
    }


def test_the_check_names_what_is_missing_and_what_is_unreachable(
    box: dict[str, str],
) -> None:
    app = _App(_table(box))
    app.folders = r"C:\library;\\OldSrv\cad\std"

    found = rc.check(_Adapter(app), box["box"])

    assert found["references"] == 7
    assert [e["path"] for e in found["missing"]] == [box["gone"], box["pin"]]
    assert found["missing"][1]["referenced_by"] == box["sub"]
    assert found["unreachable"] == [
        {
            "name": "Base",
            "path": box["dead"],
            "referenced_by": box["box"],
            "host": "oldsrv",
        }
    ]
    assert found["unreachable_hosts"] == ["oldsrv"]
    assert found["holds_missing"] == [box["sub"]]
    assert found["search_folders_unreachable"] == [r"\\OldSrv\cad\std"]
    assert rc.stalls(found)


def test_search_folders_count_only_with_the_search_rule_on(
    box: dict[str, str],
) -> None:
    app = _App({box["sub"]: [box["lid"]]})
    app.folders = r"\\OldSrv\cad\std"
    app.toggle[rc.SEARCH_FILE_LOCATIONS] = False

    found = rc.check(_Adapter(app), box["sub"])
    app.toggle[rc.SEARCH_FILE_LOCATIONS] = True
    alone = rc.check(_Adapter(app), box["lid"])  # references nothing

    assert found["references"] == 1
    assert found["search_folders_unreachable"] == []
    assert not rc.stalls(found)
    assert rc.refusal(found, None) is None
    assert alone["search_folders_unreachable"] == []


def test_an_open_that_would_wait_is_refused_unless_a_choice_is_made(
    box: dict[str, str],
) -> None:
    found = rc.check(_Adapter(_App(_table(box))), box["box"])
    only_folders = {**found, "unreachable": [], "search_folders_unreachable": ["x"]}

    message = rc.refusal(found, None)

    assert message is not None
    assert message.startswith(
        "Nothing was opened: 1 file(s) it references are on \\\\oldsrv, which "
        "didn't answer within 2 s."
    )
    assert "missing_references 'skip'" in message
    assert "searches first for referenced files (x)" in str(
        rc.refusal(only_folders, None)
    )
    assert rc.refusal(found, "skip") is None
    assert rc.refusal(found, "search") is None


def test_an_assembly_opens_in_large_design_review_with_what_is_there(
    box: dict[str, str],
) -> None:
    components = [
        _Component("Lid-1", box["lid"]),
        _Component("Gone-1", box["gone"]),
        _Component("Base-1", box["dead"]),
        _Component("Sub-1", box["sub"]),
        _Component("Pin-1", box["pin"]),
        _Component("Hinge-1", box["beside"]),
        _Component("Virtual-1", ""),
    ]
    model = _Model(components)
    app = _App(_table(box), model)
    adapter = _Adapter(app)
    found = rc.check(adapter, box["box"])

    opened, outcome = rc.open_skipping(
        adapter, box["box"], rc.DOC_ASSEMBLY, True, found, lambda: pytest.fail()
    )

    assert opened is model
    [spec] = [call[1] for call in app.calls if call[0] == "OpenDoc7"]
    assert spec == {
        "DocumentType": 2,
        "Silent": True,
        "ReadOnly": True,
        "ViewOnly": True,
    }
    assert [c.Name2 for c in components if c.selected] == [
        "Lid-1",
        "Hinge-1",
        "Virtual-1",
    ]
    assert model.calls == ["SelectiveOpen(True, False)", "ClearSelection2"]
    assert outcome == {
        "mode": "large_design_review",
        "loaded": 3,
        "selective_open": True,
        "not_loaded": [
            {"component": "Gone-1", "path": box["gone"], "reason": "missing"},
            {"component": "Base-1", "path": box["dead"], "reason": "host_unreachable"},
            {"component": "Sub-1", "path": box["sub"], "reason": "holds_missing"},
            {"component": "Pin-1", "path": box["pin"], "reason": "missing"},
        ],
        "settings_changed": {
            "search_file_locations": True,
            "load_referenced_documents": 3,
        },
    }
    # Both options were turned off for the open and put back after.
    assert [call[0] for call in app.calls] == [
        "toggle",
        "integer",
        "spec",
        "OpenDoc7",
        "toggle",
        "integer",
    ]
    assert app.toggle[rc.SEARCH_FILE_LOCATIONS] is True
    assert app.integers[rc.LOAD_EXTERNAL_REFERENCES] == 3


def test_nothing_selected_loads_nothing(box: dict[str, str]) -> None:
    model = _Model([_Component("Lid-1", box["lid"], selects=False)])
    app = _App(_table(box), model)
    adapter = _Adapter(app)
    found = rc.check(adapter, box["box"])

    _opened, outcome = rc.open_skipping(
        adapter, box["box"], rc.DOC_ASSEMBLY, False, found, lambda: None
    )

    assert outcome["loaded"] == 0 and outcome["selective_open"] is None
    assert model.calls == ["ClearSelection2"]


def test_a_drawing_opens_in_detailing_mode(box: dict[str, str], tmp_path: Path) -> None:
    sheet = str(tmp_path / "Box.SLDDRW")
    Path(sheet).write_bytes(b"sw")
    app = _App({sheet: [box["box"], box["dead"]]}, model="drawing")
    adapter = _Adapter(app)
    found = rc.check(adapter, sheet)

    opened, outcome = rc.open_skipping(
        adapter, sheet, rc.DOC_DRAWING, False, found, lambda: pytest.fail()
    )

    assert opened == "drawing"
    [spec] = [call[1] for call in app.calls if call[0] == "OpenDoc7"]
    assert spec["DetailingMode"] is True
    assert outcome["mode"] == "detailing" and outcome["models_loaded"] is False
    assert outcome["not_loaded"] == [
        {"path": box["dead"], "reason": "host_unreachable"}
    ]


def test_a_part_and_a_search_folder_problem_open_as_usual_with_the_search_off(
    box: dict[str, str],
) -> None:
    app = _App({})
    app.integers[rc.LOAD_EXTERNAL_REFERENCES] = rc.LOAD_NONE  # left alone
    adapter = _Adapter(app)
    found = {**rc.check(adapter, box["lid"]), "search_folders_unreachable": ["x"]}
    seen: dict[str, Any] = {}

    def plain() -> str:
        seen["search"] = app.toggle[rc.SEARCH_FILE_LOCATIONS]
        return "part"

    opened, outcome = rc.open_skipping(
        adapter, box["lid"], rc.DOC_ASSEMBLY, False, found, plain
    )

    assert opened == "part"
    assert seen == {"search": False}
    assert outcome == {
        "mode": "normal",
        "settings_changed": {"search_file_locations": True},
    }
    assert app.toggle[rc.SEARCH_FILE_LOCATIONS] is True
    assert ("integer", rc.LOAD_EXTERNAL_REFERENCES, rc.LOAD_NONE) not in app.calls


def test_the_options_go_back_even_when_the_open_fails(
    box: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _App(_table(box), model=None)  # no specification
    adapter = _Adapter(app)
    found = rc.check(adapter, box["box"])
    warned: list[str] = []
    monkeypatch.setattr(rc.logger, "warning", warned.append)

    with pytest.raises(RuntimeError, match="no document specification"):
        rc.open_skipping(adapter, box["box"], rc.DOC_ASSEMBLY, False, found, list)

    assert app.toggle[rc.SEARCH_FILE_LOCATIONS] is True
    assert app.integers[rc.LOAD_EXTERNAL_REFERENCES] == 3

    app.model = False  # OpenDoc7 opens nothing
    app.refuse_restore = True
    with pytest.raises(RuntimeError, match="OpenDoc7 gave nothing, error 0"):
        rc.open_skipping(adapter, box["box"], rc.DOC_ASSEMBLY, False, found, list)
    assert app.toggle[rc.SEARCH_FILE_LOCATIONS] is False
    assert "Search file locations for external references" in warned[0]


def test_options_that_cannot_be_read_are_left_alone(box: dict[str, str]) -> None:
    app = _App({})
    app.toggle = {}  # GetUserPreferenceToggle raises KeyError
    app.integers = {}
    adapter = _Adapter(app)

    with rc.references_off(adapter) as changed:
        assert changed == {}

    assert app.calls == []
    assert os.path.isfile(box["lid"])


def test_an_option_solidworks_refuses_is_not_put_back() -> None:
    app = _App({})
    app.SetUserPreferenceIntegerValue = lambda *_a: False  # type: ignore[method-assign]
    adapter = _Adapter(app)

    with rc.references_off(adapter) as changed:
        assert changed == {"search_file_locations": True}

    assert app.toggle[rc.SEARCH_FILE_LOCATIONS] is True
