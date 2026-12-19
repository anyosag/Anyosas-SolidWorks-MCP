"""``suppress_feature`` per configuration, and of a component.

The Aggrewell probe found ``suppress_feature`` of a component reporting a
failure while SolidWorks had suppressed it (``IFeature.IsSuppressed`` of a
component's feature reads False); a component now goes through
``IComponent2``, and ``configurations`` changes a feature, mate or component
only where it says.
"""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import component_visibility as cv
from solidworks_mcp.adapters.solidworks import configurations as configs
from solidworks_mcp.adapters.solidworks import features
from solidworks_mcp.adapters.solidworks.features import SolidWorksFeaturesMixin

from .fake_configurations import ASSEMBLY, PART, FakeAdapter, FakeModel


@pytest.fixture(autouse=True)
def _plain_com(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(configs, "names_array", list)
    monkeypatch.setattr(cv, "_as_com", lambda _adapter, obj, _iface: obj)


class _Harness(FakeAdapter, SolidWorksFeaturesMixin):
    """The features mixin on the fake adapter."""


def _pump(kind: int = ASSEMBLY) -> tuple[_Harness, FakeModel]:
    model = FakeModel(["Rest", "Pressed"], kind)
    model.add_component("trigger-1")
    model.add_feature("Distance1")
    return _Harness(model), model


async def test_a_bad_scope_is_refused_before_anything() -> None:
    adapter, model = _pump()

    result = await adapter.suppress_feature("Distance1", True, ["all", "Rest"])

    assert result.error == '"all" goes alone in configurations, not with names.'
    assert adapter.operations == []


async def test_a_part_feature_without_configurations_goes_the_old_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _ = _pump(PART)
    old = AdapterResult(status=AdapterResultStatus.SUCCESS, data={"old": True})
    monkeypatch.setattr(features, "_suppress_feature_impl", lambda *_a: old)

    assert (await adapter.suppress_feature("Distance1", True)) is old


async def test_a_component_is_suppressed_in_the_active_configuration() -> None:
    adapter, model = _pump()

    result = await adapter.suppress_feature("trigger-1", True)

    assert result.is_success, result.error
    assert result.data["kind"] == "component"
    assert result.data["by_configuration"] == {"Rest": True}
    assert model.components[0].suppressed == {"Rest"}
    assert adapter.operations == ["suppress_feature"]


async def test_an_assembly_feature_without_configurations_goes_the_old_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _ = _pump()
    seen: list[Any] = []
    monkeypatch.setattr(
        features,
        "_suppress_in_active",
        lambda _adapter, name, suppress: seen.append((name, suppress)) or {"ok": 1},
    )

    result = await adapter.suppress_feature("Distance1", False)

    assert result.data == {"ok": 1}
    assert seen == [("Distance1", False)]


async def test_a_mate_is_suppressed_in_named_configurations() -> None:
    adapter, model = _pump(PART)

    result = await adapter.suppress_feature("Distance1", True, ["Pressed"])

    assert result.data["by_configuration"] == {"Pressed": True}
    assert model.features["Distance1"].suppressed == {"Pressed"}


async def test_no_model_is_refused() -> None:
    adapter = _Harness(None)

    result = await adapter.suppress_feature("Distance1", True, "all")

    assert result.error == "No active model"
