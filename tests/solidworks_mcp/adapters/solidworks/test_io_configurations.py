"""``get_dimension``, ``set_dimension`` and ``list_configurations`` with configurations, and a mate's names.

A pump's rest and pressed positions are one dimension (a distance mate's)
with a value in each configuration; ``list_configurations`` says which is
active; ``add_mate`` names the mate and its dimension so both can be changed.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from solidworks_mcp.adapters.solidworks import configurations as configs
from solidworks_mcp.adapters.solidworks import io
from solidworks_mcp.adapters.solidworks.io import SolidWorksIOMixin

from .fake_configurations import FakeAdapter, FakeModel


@pytest.fixture(autouse=True)
def _plain_arrays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(configs, "names_array", list)


class _Harness(FakeAdapter, SolidWorksIOMixin):
    """The IO mixin on the fake adapter."""


def _pump() -> tuple[_Harness, FakeModel]:
    model = FakeModel(["Rest", "Pressed"])
    model.add_dimension("D1@Distance1", 0.010)
    model.add_dimension("D2@Angle1", math.pi / 6, kind=1)
    return _Harness(model), model


async def test_a_dimension_is_set_in_one_configuration() -> None:
    adapter, model = _pump()

    result = await adapter.set_dimension("D1@Distance1", 4.0, ["pressed"])

    assert result.is_success, result.error
    assert result.data == {
        "old_value": 10.0,
        "new_value": 4.0,
        "units": "mm",
        "kind": "length",
        "configurations": ["Pressed"],
        "by_configuration": {"Pressed": 4.0},
    }
    assert model.dimensions["D1@Distance1"].values == {"Rest": 0.010, "Pressed": 0.004}


async def test_an_angle_is_set_in_all_configurations() -> None:
    adapter, model = _pump()

    result = await adapter.set_dimension("D2@Angle1", 45.0, "all")

    assert result.data["by_configuration"] == {"Rest": 45.0, "Pressed": 45.0}
    assert result.data["units"] == "deg"


async def test_the_live_probe_sequence_sets_all_after_one() -> None:
    """The live probe's part check: 6 mm in Pressed, then 8 mm in all."""
    adapter, model = _pump()
    await adapter.set_dimension("D1@Distance1", 6.0, ["Pressed"])

    result = await adapter.set_dimension("D1@Distance1", 8.0, "all")

    assert result.is_success, result.error
    assert result.data["by_configuration"] == {"Rest": 8.0, "Pressed": 8.0}


async def test_an_unread_value_keeps_the_value_given() -> None:
    adapter, model = _pump()
    dimension = model.dimensions["D1@Distance1"]
    dimension.reads3 = False
    dimension.GetSystemValue2 = lambda _name: None  # type: ignore[method-assign]

    result = await adapter.set_dimension("D1@Distance1", 4.0, "this")

    assert result.data["new_value"] == 4.0
    assert result.data["by_configuration"] == {"Rest": None}


async def test_configurations_set_nowhere_are_refused() -> None:
    adapter, _ = _pump()

    empty = await adapter.set_dimension("D1@Distance1", 4.0, [])
    assert empty.error == 'configurations is empty: give "this", "all" or names.'
    unknown = await adapter.set_dimension("D1@Distance1", 4.0, ["Open"])
    assert "Configuration(s) not found: Open" in unknown.error
    assert (await adapter.get_dimension("D1@Distance1", [" "])).error


async def test_without_a_model_nothing_is_read() -> None:
    adapter = _Harness(None)

    assert (await adapter.get_dimension("D1@Sketch1", "all")).error == "No active model"
    assert (await adapter.set_dimension("D1@Sketch1", 1, "all")).error == (
        "No active model"
    )


async def test_a_dimension_is_read_in_each_configuration() -> None:
    adapter, model = _pump()
    model.active = "Pressed"
    model.dimensions["D1@Distance1"].values["Pressed"] = 0.004
    model.dimensions["D1@Distance1"].values["Rest"] = "?"

    result = await adapter.get_dimension("D1@Distance1", "all")

    assert result.data["value"] == 4.0
    assert result.data["by_configuration"] == {"Rest": None, "Pressed": 4.0}
    plain = await adapter.get_dimension("D1@Distance1")
    assert "by_configuration" not in plain.data


async def test_list_configurations_says_which_is_active() -> None:
    adapter, model = _pump()
    model.active = "Pressed"

    result = await adapter.list_configurations()

    assert result.data == ["Rest", "Pressed"]
    assert result.metadata == {"active": "Pressed"}


class _Display:
    def __init__(self, dimension: Any) -> None:
        self.dimension = dimension

    def GetDimension2(self, _index: int) -> Any:  # noqa: N802 - COM name
        return self.dimension


def _mate(name: Any, full_name: str | None) -> SimpleNamespace:
    dimension = SimpleNamespace(GetType=lambda: 0, SystemValue=0.01, FullName=full_name)
    display = _Display(dimension) if full_name else None
    return SimpleNamespace(
        Name=name,
        GetFirstDisplayDimension=lambda: display,
        GetNextDisplayDimension=lambda _d: None,
    )


def test_the_mate_walk_stops_where_the_type_isnt_text() -> None:
    """``add_mate`` walks the tree on every call: a model that answers anything
    (a ``MagicMock``) once grew 65 GB walking 10,000 ``GetNextFeature`` levels."""
    model = MagicMock()

    assert io._newest_mate(FakeAdapter(), model) is None
    assert model.FirstFeature.return_value.GetNextFeature.call_count == 0


def test_a_mate_is_named_with_its_dimension() -> None:
    adapter = FakeAdapter()

    distance = io._mate_names(
        adapter, _mate("Distance1", "D1@Distance1@Pump.SLDASM"), "distance"
    )
    plain = io._mate_names(adapter, _mate("Coincident3", None), "coincident")
    unreadable = io._mate_names(adapter, _mate(None, None), "angle")
    missing = io._mate_names(adapter, None, "distance")

    assert distance == {"name": "Distance1", "dimension": "D1@Distance1"}
    assert plain == {"name": "Coincident3"}
    assert unreadable == {"name": None, "dimension": None}
    assert missing == {"name": None, "dimension": None}
