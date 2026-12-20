"""Putting another file in a component's place (``component_replace``), on fakes.

The GlauCO pump wanted its placeholder ``Part1`` swapped for the new pump
sub-assembly, keeping its place and its mates, and to hear which mates
didn't survive.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import component_replace as cr
from solidworks_mcp.adapters.solidworks import io as sw_io

IDENTITY_AT = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def _transform(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> Any:
    return SimpleNamespace(ArrayData=(*IDENTITY_AT, x, y, z, 1.0, 0.0, 0.0, 0.0))


class _Comp:
    """An ``IComponent2``: name, file, placement, box and selection."""

    def __init__(
        self,
        name: str,
        path: str,
        fixed: bool = False,
        box: Any = (0.0, 0.0, 0.0, 0.04, 0.02, 0.01),
        selects: bool = True,
    ) -> None:
        self.Name2 = name
        self.path = path
        self.fixed = fixed
        self.box = box
        self.selects = selects
        self.selected = False
        self.Transform2 = _transform()
        self.ReferencedConfiguration = "Default"

    def GetPathName(self) -> str:  # noqa: N802 - COM name
        return self.path

    def IsFixed(self) -> bool:  # noqa: N802
        return self.fixed

    def GetBox(self, _ref: bool, _sketches: bool) -> Any:  # noqa: N802
        return self.box

    def Select4(self, _append: bool, _data: Any, _popup: bool) -> bool:  # noqa: N802
        self.selected = self.selects
        return self.selects


class _Feature:
    """A feature-tree node: a mate, a folder, the mate group or anything else."""

    def __init__(
        self,
        name: str,
        kind: str,
        code: int = 0,
        children: list[_Feature] | None = None,
        warning: bool = False,
        suppressed: bool = False,
    ) -> None:
        self.Name = name
        self.kind = kind
        self.code = code
        self.warning = warning
        self.suppressed = suppressed
        self.children = children or []
        self.sibling: _Feature | None = None
        self.next: _Feature | None = None
        for child in self.children:
            child.sibling = None
        for left, right in zip(self.children, self.children[1:], strict=False):
            left.sibling = right

    def GetTypeName2(self) -> str:  # noqa: N802
        return self.kind

    def GetNextFeature(self) -> Any:  # noqa: N802
        return self.next

    def GetFirstSubFeature(self) -> Any:  # noqa: N802
        return self.children[0] if self.children else None

    def GetNextSubFeature(self) -> Any:  # noqa: N802
        return self.sibling

    def IsSuppressed(self) -> bool:  # noqa: N802
        return self.suppressed

    def GetErrorCode2(self, warning: Any) -> int:  # noqa: N802
        warning.value = self.warning
        return self.code


def _tree(*mates: _Feature) -> _Feature:
    """Origin, then the mate group holding ``mates``."""
    origin = _Feature("Origin", "OriginProfileFeature")
    origin.next = _Feature("Mates", "MateGroup", children=list(mates))
    return origin


class _Assembly:
    """An assembly: components, a mate tree, and a ``ReplaceComponents2`` that swaps."""

    def __init__(self, components: list[_Comp], mates: list[_Feature]) -> None:
        self.components = components
        self.mates = mates
        self.after_codes: dict[str, int] = {}
        self.drop_mates: set[str] = set()
        self.swaps = True
        self.calls: list[Any] = []
        self.SelectionManager = SimpleNamespace(CreateSelectData=lambda: "data")
        self.Extension = SimpleNamespace(NeedsRebuild2=0)

    def GetType(self) -> int:  # noqa: N802
        return 2

    def GetTitle(self) -> str:  # noqa: N802
        return "Pump.SLDASM"

    def GetPathName(self) -> str:  # noqa: N802
        return "C:/work/Pump.SLDASM"

    def GetComponents(self, top_level_only: bool) -> Any:  # noqa: N802
        assert top_level_only is True
        return list(self.components)

    def ClearSelection2(self, _all: bool) -> bool:  # noqa: N802
        self.calls.append("clear")
        for component in self.components:
            component.selected = False
        return True

    def EditRebuild3(self) -> bool:  # noqa: N802
        self.calls.append("rebuild")
        return True

    def FirstFeature(self) -> Any:  # noqa: N802
        return _tree(*self.mates)

    def ReplaceComponents2(  # noqa: N802
        self, path: str, config: str, every: bool, choice: int, reattach: bool
    ) -> bool:
        self.calls.append(("replace", path, config, every, choice, reattach))
        if not self.swaps:
            return False
        stem = Path(path).stem
        chosen = [c for c in self.components if c.selected]
        if every and chosen:
            chosen = [c for c in self.components if c.path == chosen[0].path]
        for number, old in enumerate(chosen, start=1):
            new = _Comp(f"{stem}-{number}", path, fixed=old.fixed)
            new.Transform2 = old.Transform2
            self.components[self.components.index(old)] = new
        for mate in self.mates:
            mate.code = self.after_codes.get(mate.Name, mate.code)
        self.mates = [m for m in self.mates if m.Name not in self.drop_mates]
        return True


class _App:
    def __init__(self, model: Any, opens: bool = True, activates: bool = True) -> None:
        self.model = model
        self.opens = opens
        self.activates = activates
        self.opened: list[tuple[str, int, int]] = []
        self.activated: list[str] = []

    def OpenDoc6(  # noqa: N802
        self,
        path: str,
        kind: int,
        options: int,
        config: str,
        errors: Any,
        warnings: Any,
    ) -> Any:
        self.opened.append((path, kind, options))
        return object() if self.opens else None

    def ActivateDoc3(  # noqa: N802
        self, title: str, _prefs: bool, _option: int, _errors: Any
    ) -> Any:
        self.activated.append(title)
        return self.model if self.activates else None

    def GetDocuments(self) -> list[Any]:  # noqa: N802
        return []


class _Adapter:
    def __init__(self, model: Any, app: Any = None) -> None:
        self.currentModel = model
        self.swApp = app or _App(model)

    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value


@pytest.fixture(autouse=True)
def _plain_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sw_io, "_as_com", lambda _adapter, obj, _iface: obj)


@pytest.fixture
def pump(tmp_path: Path) -> Path:
    path = tmp_path / "pump.SLDASM"
    path.write_bytes(b"")
    return path


def _assembly(**extra: Any) -> _Assembly:
    base = _Comp("base-1", "C:/parts/base.SLDPRT", fixed=True)
    holder = _Comp("Part1-1", "C:/parts/Part1.SLDPRT")
    return _Assembly(
        [base, holder],
        [
            _Feature("Coincident1", "MateCoincident"),
            _Feature("Concentric1", "MateConcentric"),
            _Feature("Distance1", "MateDistanceDim", code=46),
            _Feature("Parallel1", "MateParallel"),
        ],
        **extra,
    )


# ---- pure helpers ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("component", "path", "words"),
    [
        ("", "a.sldprt", "give component"),
        ("frame-1/bolt-1", "a.sldprt", "inside the sub-assembly frame-1"),
        ("bolt-1", "  ", "give file_path"),
        (
            "bolt-1",
            "C:/x/bolt.step",
            "must be a .sldprt or .sldasm file, not 'bolt.step'",
        ),
    ],
)
def test_requests_refused_before_solidworks(
    component: str, path: str, words: str
) -> None:
    problem = cr.request_problem(component, path)

    assert problem is not None and problem.startswith("Invalid request:")
    assert words in problem


def test_a_good_request_passes() -> None:
    assert cr.request_problem(" Part1-1 ", "C:/x/Pump.SLDASM") is None


def test_paths_compare_by_file() -> None:
    assert cr.same_path("C:/x/Pump.SLDASM", os.path.normpath("C:/x/sub/../Pump.SLDASM"))
    assert not cr.same_path("", "")
    assert not cr.same_path("C:/x/a.sldprt", "C:/x/b.sldprt")


def test_the_new_component_is_the_one_with_the_file_that_wasnt_there() -> None:
    before = [("base-1", "C:/p/base.sldprt"), ("Part1-1", "C:/p/Part1.sldprt")]
    after = [("base-1", "C:/p/base.sldprt"), ("pump-1", "C:/p/sub/../pump.sldasm")]

    assert cr.new_components(before, after, "C:/p/pump.sldasm") == ["pump-1"]
    assert cr.replaced(before, after) == ["Part1-1"]


def test_a_component_that_keeps_its_name_still_counts() -> None:
    before = [("Part1-1", "C:/p/Part1.sldprt")]
    after = [("Part1-1", "C:/p/pump.sldasm")]

    assert cr.new_components(before, after, "C:/p/pump.sldasm") == ["Part1-1"]
    assert cr.replaced(before, after) == ["Part1-1"]


def test_an_instance_of_the_new_file_there_before_is_not_new() -> None:
    before = [("pump-1", "C:/p/pump.sldasm"), ("Part1-1", "C:/p/Part1.sldprt")]
    after = [("pump-1", "C:/p/pump.sldasm"), ("pump-2", "C:/p/pump.sldasm")]

    assert cr.new_components(before, after, "C:/p/pump.sldasm") == ["pump-2"]


def test_mate_errors_say_which_are_new() -> None:
    before = [
        cr.MateState("Coincident1", "MateCoincident"),
        cr.MateState("Distance1", "MateDistanceDim", code=46),
        cr.MateState("Angle1", "MatePlanarAngleDim", code=48, suppressed=True),
    ]
    after = [
        cr.MateState("Coincident1", "MateCoincident", code=43),
        cr.MateState("Distance1", "MateDistanceDim", code=46),
        cr.MateState("Angle1", "MatePlanarAngleDim", code=48, suppressed=True),
        cr.MateState("Width1", "MateWidth", code=47, is_warning=True),
    ]

    errors = cr.mate_errors(before, after)

    assert [(e["mate"], e["new"]) for e in errors] == [
        ("Coincident1", True),
        ("Distance1", False),
        ("Width1", True),
    ]
    assert errors[0]["code_name"] == "swFeatureErrorMateDanglingGeometry"
    assert "no longer exists" in errors[0]["error"]
    assert errors[2]["severity"] == "warning"
    assert cr.removed_mates(after, before) == ["Width1"]


# ---- the replace -------------------------------------------------------------------


def test_a_placeholder_is_replaced_by_a_sub_assembly(pump: Path) -> None:
    model = _assembly()
    model.after_codes = {"Concentric1": 43}
    model.drop_mates = {"Parallel1"}
    adapter = _Adapter(model)

    data = cr.replace(adapter, "Part1-1", str(pump))

    assert data["replaced"] == ["Part1-1"]
    assert data["new_components"] == ["pump-1"]
    assert data["component"] == {
        "name": "pump-1",
        "file_path": str(pump),
        "configuration": "Default",
        "placement": {
            "origin_mm": [0.0, 0.0, 0.0],
            "rotation": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "fixed": False,
        },
        "bounding_box_mm": [0.0, 0.0, 0.0, 40.0, 20.0, 10.0],
    }
    assert data["bounding_box_before_mm"] == [0.0, 0.0, 0.0, 40.0, 20.0, 10.0]
    assert [(e["mate"], e["new"]) for e in data["mate_errors"]] == [
        ("Concentric1", True),
        ("Distance1", False),
    ]
    assert data["mates_removed"] == ["Parallel1"]
    assert data["mates"] == {"before": 4, "after": 3}
    assert data["saved"] is False and "save_assembly" in data["note"]
    # Loaded silently as an assembly, the assembly made active again, the
    # placeholder selected alone, matched by name, mates reattached.
    assert adapter.swApp.opened == [(str(pump), 2, 1)]
    assert adapter.swApp.activated == ["Pump.SLDASM"]
    assert ("replace", str(pump), "", False, cr.MATCH_NAME, True) in model.calls
    assert model.calls[-2:] == ["clear", "rebuild"]


def test_a_configuration_is_chosen_by_hand(pump: Path) -> None:
    model = _assembly()

    cr.replace(_Adapter(model), "Part1-1", str(pump), "Short", False, False)

    assert ("replace", str(pump), "Short", False, cr.MANUALLY_SELECT, False) in (
        model.calls
    )


def test_every_instance_of_the_old_file(tmp_path: Path) -> None:
    bolt = tmp_path / "bolt_m5.SLDPRT"
    bolt.write_bytes(b"")
    model = _Assembly(
        [
            _Comp("bolt-1", "C:/p/bolt.SLDPRT"),
            _Comp("bolt-2", "C:/p/bolt.SLDPRT"),
            _Comp("plate-1", "C:/p/plate.SLDPRT"),
        ],
        [],
    )

    data = cr.replace(_Adapter(model), "bolt-1", str(bolt), all_instances=True)

    assert data["replaced"] == ["bolt-1", "bolt-2"]
    assert data["new_components"] == ["bolt_m5-1", "bolt_m5-2"]
    assert data["mates"] == {"before": 0, "after": 0}


def test_a_missing_component_lists_the_assembly(pump: Path) -> None:
    with pytest.raises(
        LookupError, match=r"not found: lid-1\. The assembly holds: base-1, Part1-1"
    ):
        cr.replace(_Adapter(_assembly()), "lid-1", str(pump))


def test_the_file_it_already_uses_is_refused(tmp_path: Path) -> None:
    model = _assembly()
    model.components[1].path = str(tmp_path / "Part1.SLDPRT")

    with pytest.raises(ValueError, match="Invalid request: Part1-1 already uses"):
        cr.replace(
            _Adapter(model), "Part1-1", str(tmp_path / "sub" / ".." / "Part1.SLDPRT")
        )


def test_a_file_that_wont_load_replaces_nothing(pump: Path) -> None:
    model = _assembly()

    with pytest.raises(RuntimeError, match="could not load"):
        cr.replace(_Adapter(model, _App(model, opens=False)), "Part1-1", str(pump))

    assert not any(isinstance(c, tuple) for c in model.calls)


def test_an_assembly_that_wont_come_back_replaces_nothing(pump: Path) -> None:
    model = _assembly()

    with pytest.raises(RuntimeError, match="could not be made active again"):
        cr.replace(_Adapter(model, _App(model, activates=False)), "Part1-1", str(pump))


def test_a_component_that_wont_select_replaces_nothing(pump: Path) -> None:
    model = _assembly()
    model.components[1].selects = False

    with pytest.raises(RuntimeError, match="Part1-1 could not be selected"):
        cr.replace(_Adapter(model), "Part1-1", str(pump))


def test_a_replace_solidworks_didnt_make_is_an_error(pump: Path) -> None:
    model = _assembly()
    model.swaps = False

    with pytest.raises(RuntimeError) as raised:
        cr.replace(_Adapter(model), "Part1-1", str(pump))

    message = str(raised.value)
    assert "did not replace Part1-1 with pump.SLDASM" in message
    assert "returned False" in message
    assert "holds: base-1, Part1-1" in message


def test_unreadable_components_are_an_error() -> None:
    model = _assembly()
    model.GetComponents = lambda _top: None  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="can't be read"):
        cr.components(_Adapter(model), model)


def test_a_box_that_doesnt_read_is_none() -> None:
    adapter = _Adapter(None)

    assert cr._box_mm(adapter, _Comp("a", "p", box=None)) is None
    assert cr._box_mm(adapter, _Comp("a", "p", box=("x",) * 6)) is None


def test_mates_in_folders_are_read_and_no_mate_group_is_none() -> None:
    folder = _Feature(
        "Pump mates",
        "FtrFolder",
        children=[_Feature("Coincident9", "MateCoincident", code=43)],
    )
    model = SimpleNamespace(
        FirstFeature=lambda: _tree(folder, _Feature("Note", "Comment"))
    )
    plain = SimpleNamespace(FirstFeature=lambda: _Feature("Origin", "Origin"))

    states = cr.mate_states(_Adapter(model), model)

    assert states == [cr.MateState("Coincident9", "MateCoincident", code=43)]
    assert cr.mate_states(_Adapter(plain), plain) == []


# ---- the mixin ---------------------------------------------------------------------


class _Harness(cr.SolidWorksComponentReplaceMixin):
    def __init__(self, model: Any, dialog: bool = False, listed: Any = None) -> None:
        self.currentModel = model
        self.swApp = _App(model)
        self.dialog = dialog
        self.listed = listed
        self.operations: list[str] = []

    def _handle_com_operation(self, name: str, operation: Any) -> Any:
        self.operations.append(name)
        if self.dialog:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Error in {name}: SolidWorks showed a dialog during {name}",
                data={"dialog": {"title": "SOLIDWORKS"}},
            )
        try:
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=operation())
        except Exception as exc:  # noqa: BLE001 - mirror the real adapter
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error=f"Error in {name}: {exc}"
            )

    async def list_components(self) -> Any:
        return self.listed

    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value


class _Part:
    def GetType(self) -> int:  # noqa: N802
        return 1


async def test_the_mixin_replaces(pump: Path) -> None:
    harness = _Harness(_assembly())

    result = await harness.replace_component(" Part1-1 ", str(pump))

    assert result.is_success, result.error
    assert result.data["new_components"] == ["pump-1"]
    assert harness.operations == ["replace_component"]


async def test_the_mixins_errors_read_as_sentences(pump: Path) -> None:
    result = await _Harness(_assembly()).replace_component("lid-1", str(pump))

    assert result.error.startswith("Component(s) not found: lid-1")


@pytest.mark.parametrize(
    ("model", "component", "words"),
    [
        (_assembly(), "frame-1/bolt-1", "inside the sub-assembly frame-1"),
        (None, "Part1-1", "No active model"),
        (
            _Part(),
            "Part1-1",
            "requires an assembly document (the active document is a part)",
        ),
    ],
)
async def test_refusals_never_reach_solidworks(
    pump: Path, model: Any, component: str, words: str
) -> None:
    harness = _Harness(model)

    result = await harness.replace_component(component, str(pump))

    assert words in (result.error or "")
    assert harness.operations == []


async def test_a_file_that_isnt_there_is_not_found(tmp_path: Path) -> None:
    harness = _Harness(_assembly())

    result = await harness.replace_component("Part1-1", str(tmp_path / "none.SLDPRT"))

    assert result.error.startswith("Component file not found:")
    assert harness.operations == []


@pytest.mark.parametrize(
    ("names", "said"),
    [
        (["base-1", "Part1-1"], "Part1-1 is still there, so it was not replaced"),
        (["base-1", "pump-1"], "Part1-1 is gone, so the replace may have happened"),
        ([], "holds nothing: Part1-1 is gone"),
    ],
)
async def test_after_a_dialog_the_error_says_whether_it_happened(
    pump: Path, names: list[str], said: str
) -> None:
    listed = AdapterResult(status=AdapterResultStatus.SUCCESS, data=names)
    harness = _Harness(_assembly(), dialog=True, listed=listed)

    result = await harness.replace_component("Part1-1", str(pump))

    assert result.error.startswith(
        "SolidWorks showed a dialog during replace_component"
    )
    assert said in result.error
    assert result.data == {"dialog": {"title": "SOLIDWORKS"}}


async def test_after_a_dialog_an_unreadable_list_says_nothing_more(pump: Path) -> None:
    listed = AdapterResult(status=AdapterResultStatus.ERROR, error="busy")
    harness = _Harness(_assembly(), dialog=True, listed=listed)

    result = await harness.replace_component("Part1-1", str(pump))

    assert result.error == "SolidWorks showed a dialog during replace_component"
