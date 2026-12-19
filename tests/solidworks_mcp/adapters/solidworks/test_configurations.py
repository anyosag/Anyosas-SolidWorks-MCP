"""Configurations and values per configuration (``configurations``) on fakes.

The GlauCO session needed an airless pump's rest and pressed positions in one
assembly: configurations to add and switch, a dimension or a mate's distance
set in one of them, and features and components suppressed in some.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import component_visibility as cv
from solidworks_mcp.adapters.solidworks import configurations as configs

from .fake_configurations import ASSEMBLY, DRAWING, FakeAdapter, FakeModel


@pytest.fixture(autouse=True)
def _plain_com(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fakes take plain lists and objects: no VARIANT, no dynamic dispatch."""
    monkeypatch.setattr(configs, "names_array", list)
    monkeypatch.setattr(cv, "_as_com", lambda _adapter, obj, _iface: obj)


def _model(*names: str, kind: int = 1) -> FakeModel:
    return FakeModel(list(names) or ["Default"], kind)


# ---- scopes ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "scope"),
    [
        (None, None),
        ("this", "this"),
        (" ALL ", "all"),
        ("Pressed", ["Pressed"]),
        (["Rest", "Rest", " Pressed "], ["Rest", "Pressed"]),
        (["All"], "all"),
    ],
)
def test_a_scope_is_read(given: Any, scope: Any) -> None:
    assert configs.read_scope(given) == scope


@pytest.mark.parametrize(
    ("given", "says"),
    [([], "is empty"), ("  ", "is empty"), (["all", "Rest"], '"all" goes alone')],
)
def test_a_bad_scope_is_refused(given: Any, says: str) -> None:
    with pytest.raises(ValueError, match=says):
        configs.read_scope(given)


def test_a_scope_reaches_configurations_as_the_model_spells_them() -> None:
    names = ["Default", "Rest", "Pressed"]

    assert configs.resolve(None, names, "Rest") == ["Rest"]
    assert configs.resolve("this", names, "Rest") == ["Rest"]
    assert configs.resolve("all", names, "Rest") == names
    assert configs.resolve(["pressed", "PRESSED", "rest"], names, None) == [
        "Pressed",
        "Rest",
    ]


def test_a_scope_naming_what_isnt_there_lists_what_is() -> None:
    with pytest.raises(LookupError, match="not found: Open. The model has: Rest"):
        configs.resolve(["Open"], ["Rest"], "Rest")
    with pytest.raises(LookupError, match="has: none"):
        configs.resolve(["Open"], [], None)
    with pytest.raises(LookupError, match="active configuration can't be read"):
        configs.resolve("this", ["Rest"], None)


def test_a_scope_becomes_solidworks_option() -> None:
    assert configs.option(None, ["Rest"]) == (configs.IN_THIS, None)
    assert configs.option("this", ["Rest"]) == (configs.IN_THIS, None)
    assert configs.option("all", ["Rest", "Pressed"]) == (configs.IN_ALL, None)
    assert configs.option(["Pressed"], ["Pressed"]) == (configs.IN_NAMED, ["Pressed"])


@pytest.mark.parametrize(
    ("action", "name", "new_name", "says"),
    [
        ("copy", "Rest", None, "Unknown action 'copy'"),
        ("add", "rest", None, "'Rest' already exists"),
        ("add", "Open", None, None),
        ("activate", "Open", None, "'Open' not found. The model has: Default, Rest"),
        ("activate", "rest", None, None),
        ("rename", "Rest", " ", "rename needs new_name"),
        ("rename", "Rest", "default", "'Default' already exists"),
        ("rename", "Rest", "REST", None),
        ("delete", "Default", None, "'Default' is the active configuration"),
        ("delete", "Rest", None, None),
    ],
)
def test_what_manage_refuses_before_calling_solidworks(
    action: str, name: str, new_name: str | None, says: str | None
) -> None:
    problem = configs.manage_problem(
        action, name, new_name, ["Default", "Rest"], "Default"
    )

    assert (problem is None) if says is None else (says in str(problem))


def test_names_go_to_solidworks_as_a_string_array(monkeypatch) -> None:
    monkeypatch.undo()
    array = configs.names_array(["Rest", "Pressed"])
    assert list(getattr(array, "value", array)) == ["Rest", "Pressed"]

    monkeypatch.setitem(sys.modules, "pythoncom", None)
    assert configs.names_array(["Rest"]) == ["Rest"]


# ---- reads -------------------------------------------------------------------


def test_names_are_read_as_a_method_a_property_or_one_name() -> None:
    adapter = FakeAdapter()

    assert configs.names_of(adapter, _model("Default", "Rest")) == ["Default", "Rest"]
    for raw, names in ((("A", "B"), ["A", "B"]), ("A", ["A"]), (None, [])):
        model = type("Doc", (), {"GetConfigurationNames": raw})()
        assert configs.names_of(adapter, model) == names


def test_the_active_configuration_is_read_through_the_manager() -> None:
    model = _model("Default", "Rest")
    model.active = "Rest"

    assert configs.active_of(FakeAdapter(), model) == "Rest"
    model.no_manager = True
    assert configs.active_of(FakeAdapter(), model) is None


def test_show_activates_only_what_isnt_active_and_checks_it_took() -> None:
    model = _model("Default", "Rest")
    adapter = FakeAdapter(model)

    configs.show(adapter, model, "Default")
    assert model.calls == []
    configs.show(adapter, model, "Rest")
    assert model.active == "Rest"

    model.shows = False
    with pytest.raises(RuntimeError, match="didn't activate configuration 'Default'"):
        configs.show(adapter, model, "Default")


# ---- dimensions --------------------------------------------------------------


def test_a_dimension_is_read_in_each_configuration() -> None:
    model = _model("Rest", "Pressed")
    dimension = model.add_dimension("D1@Distance1", 0.010)
    dimension.values["Pressed"] = 0.004
    adapter = FakeAdapter(model)

    assert configs.read_dimension(adapter, model, dimension, "all") == {
        "Rest": 0.010,
        "Pressed": 0.004,
    }
    dimension.reads3 = False
    assert configs.dimension_values(adapter, dimension, ["Pressed"]) == {
        "Pressed": 0.004
    }
    dimension.values["Pressed"] = "?"
    assert configs.dimension_values(adapter, dimension, ["Pressed"]) == {
        "Pressed": None
    }


@pytest.mark.parametrize(
    ("scope", "which", "named", "rest", "pressed"),
    [
        ("this", 1, None, 0.006, 0.010),
        ("all", 2, None, 0.006, 0.006),
        (["Pressed"], 3, ["Pressed"], 0.010, 0.006),
    ],
)
def test_a_dimension_is_set_where_the_scope_says(
    scope: Any, which: int, named: Any, rest: float, pressed: float
) -> None:
    model = _model("Rest", "Pressed")
    dimension = model.add_dimension("D1@Distance1", 0.010)

    after = configs.set_dimension(
        FakeAdapter(model), model, dimension, "D1@Distance1", 0.006, scope
    )

    assert dimension.calls == [("SetSystemValue3", 0.006, which, named)]
    assert dimension.values == {"Rest": rest, "Pressed": pressed}
    assert after == {
        name: dimension.values[name]
        for name in (["Rest", "Pressed"] if scope == "all" else after)
    }
    assert model.rebuilds == 1


def test_all_reaches_a_configuration_holding_its_own_value() -> None:
    """Live (2026-12-19): 6 mm set in Pressed by name, then 8 mm in "all" with
    option 2 left Pressed at 6; Pressed is now written again by name."""
    model = _model("Rest", "Pressed")
    dimension = model.add_dimension("D1@Boss-Extrude1", 0.010)
    adapter = FakeAdapter(model)
    configs.set_dimension(
        adapter, model, dimension, "D1@Boss-Extrude1", 0.006, ["Pressed"]
    )

    after = configs.set_dimension(
        adapter, model, dimension, "D1@Boss-Extrude1", 0.008, "all"
    )

    assert after == {"Rest": 0.008, "Pressed": 0.008}
    assert dimension.calls == [
        ("SetSystemValue3", 0.006, 3, ["Pressed"]),
        ("SetSystemValue3", 0.008, 2, None),
        ("SetSystemValue3", 0.008, 3, ["Pressed"]),
    ]
    assert model.rebuilds == 3


def test_a_value_kept_in_some_configurations_names_them_without_blame() -> None:
    model = _model("Rest", "Pressed")
    dimension = model.add_dimension("D1@Boss-Extrude1", 0.010)
    dimension.stuck = {"Pressed"}

    with pytest.raises(RuntimeError) as raised:
        configs.set_dimension(
            FakeAdapter(model), model, dimension, "D1@Boss-Extrude1", 0.008, "all"
        )

    assert str(raised.value) == (
        "SolidWorks set dimension 'D1@Boss-Extrude1' in Rest but kept it as it "
        "was in Pressed, also when set there by name."
    )
    assert dimension.calls[-1] == ("SetSystemValue3", 0.008, 3, ["Pressed"])


def test_solidworks_status_says_why_a_dimension_wasnt_set() -> None:
    model = _model("Rest")
    dimension = model.add_dimension("D1@Sketch1", 0.01)
    dimension.status = 3

    with pytest.raises(ValueError, match="driven \\(reference\\) dimension"):
        configs.set_dimension(
            FakeAdapter(model), model, dimension, "D1@Sketch1", 1, None
        )


def test_a_refused_call_and_a_kept_value_are_errors() -> None:
    model = _model("Rest", "Pressed")
    dimension = model.add_dimension("D1@Sketch1", 0.01)
    dimension.status = RuntimeError("Type mismatch")
    with pytest.raises(RuntimeError, match="refused to set dimension 'D1@Sketch1'"):
        configs.set_dimension(
            FakeAdapter(model), model, dimension, "D1@Sketch1", 0.02, ["Pressed"]
        )

    dimension.status = True  # a bool is no swSetValueReturnStatus_e
    dimension.keeps = True
    with pytest.raises(
        RuntimeError, match="kept dimension 'D1@Sketch1' as it was in Pressed"
    ):
        configs.set_dimension(
            FakeAdapter(model), model, dimension, "D1@Sketch1", 0.02, ["Pressed"]
        )


# ---- features and mates ------------------------------------------------------


def test_a_feature_is_suppressed_in_the_named_configurations() -> None:
    model = _model("Rest", "Pressed")
    feature = model.add_feature("Distance1")

    done = configs.suppress_feature(
        FakeAdapter(model), model, "Distance1@Pump", True, ["Pressed"]
    )

    assert feature.calls == [(0, 3, ["Pressed"])]
    assert feature.suppressed == {"Pressed"}
    assert done == {
        "feature": "Distance1@Pump",
        "kind": "feature",
        "requested": True,
        "suppressed": None,
        "was_suppressed": None,
        "configurations": ["Pressed"],
        "by_configuration": {"Pressed": True},
    }


def test_a_feature_is_unsuppressed_in_all_and_read_in_the_active_one() -> None:
    model = _model("Rest", "Pressed")
    feature = model.add_feature("Fillet1")
    feature.suppressed = {"Rest", "Pressed"}

    done = configs.suppress_feature(FakeAdapter(model), model, "Fillet1", False, "all")

    assert feature.calls == [(1, 2, None)]
    assert done["was_suppressed"] is True
    assert done["suppressed"] is False
    assert done["by_configuration"] == {"Rest": False, "Pressed": False}


def test_a_missing_or_unchanged_feature_is_an_error() -> None:
    model = _model("Rest")
    adapter = FakeAdapter(model)
    with pytest.raises(LookupError, match="Feature not found: Cut9"):
        configs.suppress_feature(adapter, model, "Cut9", True, "this")

    feature = model.add_feature("Cut1")
    feature.takes = False
    with pytest.raises(RuntimeError, match="left Cut1 unsuppressed in Rest"):
        configs.suppress_feature(adapter, model, "Cut1", True, "this")

    feature.reads = False
    feature.answers = False
    with pytest.raises(RuntimeError, match="left Cut1 unsuppressed in Rest"):
        configs.suppress_feature(adapter, model, "Cut1", True, "this")

    feature.answers = True
    done = configs.suppress_feature(adapter, model, "Cut1", True, "this")
    assert done["by_configuration"] == {"Rest": None}


def test_suppression_reads_as_bools_ints_or_unknown() -> None:
    feature = type("F", (), {"IsSuppressed2": lambda self, *_a: (True, 1, 0, "x")})()

    states = configs.feature_states(FakeAdapter(), feature, ["A", "B", "C", "D"])

    assert states == {"A": True, "B": True, "C": False, "D": None}


# ---- components --------------------------------------------------------------


def test_a_component_is_suppressed_configuration_by_configuration() -> None:
    model = _model("Rest", "Pressed", "Open", kind=ASSEMBLY)
    trigger = model.add_component("trigger-1")
    model.add_component("body-1")
    adapter = FakeAdapter(model)

    done = configs.suppress_component(
        adapter, model, "trigger-1", True, ["Pressed", "Open"]
    )

    assert trigger.suppressed == {"Pressed", "Open"}
    assert model.active == "Rest"  # put back
    assert [c for c in model.calls if c[0] == "ShowConfiguration2"] == [
        ("ShowConfiguration2", "Pressed"),
        ("ShowConfiguration2", "Open"),
        ("ShowConfiguration2", "Rest"),
    ]
    assert done["kind"] == "component"
    assert done["by_configuration"] == {"Pressed": True, "Open": True}
    assert done["suppressed"] is None and done["was_suppressed"] is None
    assert "warning" not in done


def test_a_component_already_so_is_left_alone() -> None:
    model = _model("Rest", kind=ASSEMBLY)
    trigger = model.add_component("trigger-1")
    trigger.suppressed = {"Rest"}

    done = configs.suppress_component(
        FakeAdapter(model), model, "trigger-1", True, None
    )

    assert not [c for c in model.calls if c[0] == "SetSuppression2"]
    assert done["was_suppressed"] is True and done["suppressed"] is True


def test_a_component_resolved_in_the_active_configuration() -> None:
    model = _model("Rest", kind=ASSEMBLY)
    trigger = model.add_component("trigger-1")
    trigger.suppressed = {"Rest"}

    done = configs.suppress_component(
        FakeAdapter(model), model, "trigger-1", False, "this"
    )

    assert ("SetSuppression2", "trigger-1", configs.COMPONENT_RESOLVED) in model.calls
    assert done["was_suppressed"] is True and done["suppressed"] is False


def test_a_component_solidworks_keeps_is_an_error_and_the_active_one_comes_back() -> (
    None
):
    model = _model("Rest", "Pressed", kind=ASSEMBLY)
    model.add_component("trigger-1").takes = False

    with pytest.raises(RuntimeError, match="unsuppressed in Rest, Pressed"):
        configs.suppress_component(FakeAdapter(model), model, "trigger-1", True, "all")
    assert model.active == "Rest"


def test_a_configuration_left_active_is_a_warning() -> None:
    model = _model("Rest", "Pressed", kind=ASSEMBLY)
    model.add_component("trigger-1")
    original = model.ShowConfiguration2

    def show_once(name: str) -> bool:
        if name == "Rest":
            return False
        return original(name)

    model.ShowConfiguration2 = show_once  # type: ignore[method-assign]
    done = configs.suppress_component(
        FakeAdapter(model), model, "trigger-1", True, ["Pressed"]
    )

    assert done["warning"].startswith("SolidWorks stayed in configuration 'Pressed'")


def test_components_are_found_only_when_there() -> None:
    model = _model("Rest", kind=ASSEMBLY)
    model.add_component("trigger-1")

    assert configs.find_component(FakeAdapter(model), model, "trigger-1") is not None
    assert configs.find_component(FakeAdapter(model), model, "Distance1") is None


def test_component_state_reads_only_a_suppression_state() -> None:
    adapter = FakeAdapter()
    for state, read in ((0, True), (2, False), (True, None), ("x", None)):
        component = type("C", (), {"GetSuppression2": lambda self, s=state: s})()
        assert configs.component_suppressed(adapter, component) is read


def test_set_suppression_picks_a_component_a_feature_or_the_old_way() -> None:
    model = _model("Rest", kind=ASSEMBLY)
    model.add_component("trigger-1")
    model.add_feature("Distance1")
    adapter = FakeAdapter(model)
    old = {"feature": "Distance1", "old": True}

    by_component = configs.set_suppression(
        adapter, model, "trigger-1", True, None, True, lambda: old
    )
    by_old_way = configs.set_suppression(
        adapter, model, "Distance1", True, None, True, lambda: old
    )
    by_feature = configs.set_suppression(
        adapter, model, "Distance1", True, "all", True, lambda: old
    )
    in_part = configs.set_suppression(
        adapter, model, "trigger-1", True, None, False, lambda: old
    )

    assert by_component["kind"] == "component"
    assert by_old_way is old and in_part is old
    assert by_feature["kind"] == "feature"


# ---- managing ----------------------------------------------------------------


def test_add_copies_the_active_configuration_and_activates_it() -> None:
    model = _model("Rest")
    model.add_dimension("D1@Distance1", 0.010)

    done = configs.manage(FakeAdapter(model), model, "add", " Pressed ")

    assert ("AddConfiguration3", "Pressed", 0) in model.calls
    assert not [c for c in model.calls if c[0] == "ShowConfiguration2"]
    assert done == {
        "action": "add",
        "configuration": "Pressed",
        "active": "Pressed",
        "previously_active": "Rest",
        "configurations": ["Rest", "Pressed"],
    }
    assert model.dimensions["D1@Distance1"].values["Pressed"] == 0.010


def test_activate_rename_and_delete() -> None:
    model = _model("Rest", "Pressed")
    adapter = FakeAdapter(model)

    assert configs.manage(adapter, model, "activate", "pressed")["active"] == "Pressed"
    renamed = configs.manage(adapter, model, "rename", "Rest", " At rest ")
    assert renamed["configuration"] == "At rest"
    assert renamed["configurations"] == ["At rest", "Pressed"]
    deleted = configs.manage(adapter, model, "delete", "at rest")
    assert deleted["configurations"] == ["Pressed"]
    assert deleted["configuration"] == "At rest"


def test_manage_refuses_first_and_reads_back() -> None:
    model = _model("Rest", "Pressed")
    adapter = FakeAdapter(model)

    with pytest.raises(ValueError, match="'Rest' is the active configuration"):
        configs.manage(adapter, model, "delete", "Rest")
    assert model.calls == []

    model.adds = False
    with pytest.raises(RuntimeError, match="didn't add configuration 'Open'."):
        configs.manage(adapter, model, "add", "Open")
    model.renames = False
    with pytest.raises(
        RuntimeError, match="kept the name 'Pressed': Name is read-only"
    ):
        configs.manage(adapter, model, "rename", "Pressed", "Down")
    model.deletes = False
    with pytest.raises(RuntimeError, match="kept configuration 'Pressed'"):
        configs.manage(adapter, model, "delete", "Pressed")


def test_a_failed_add_says_what_solidworks_raised() -> None:
    model = _model("Rest")

    def refuse(*_args: Any) -> Any:
        raise RuntimeError("Member not found")

    model.AddConfiguration3 = refuse  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="'Open': Member not found"):
        configs.manage(FakeAdapter(model), model, "add", "Open")


class _Adapter(FakeAdapter, configs.SolidWorksConfigurationsMixin):
    """The mixin on the fake adapter."""


@pytest.mark.asyncio
async def test_the_mixin_checks_then_runs_one_operation() -> None:
    assert (await _Adapter().manage_configurations("add", "Pressed")).error == (
        "No active model"
    )
    adapter = _Adapter(_model("Rest"))
    bad = await adapter.manage_configurations("copy", "Pressed")
    assert bad.error and "Unknown action 'copy'" in bad.error

    drawing = _Adapter(_model("Sheet1", kind=DRAWING))
    refused = await drawing.manage_configurations("add", "Pressed")
    assert refused.error == "manage_configurations needs an active part or assembly."

    done = await adapter.manage_configurations("add", "Pressed")
    assert done.is_success and done.data["active"] == "Pressed"
    assert adapter.operations == ["manage_configurations"]

    failed = await adapter.manage_configurations("delete", "Pressed")
    assert failed.error == (
        "'Pressed' is the active configuration, which SolidWorks can't delete; "
        "activate another first."
    )
