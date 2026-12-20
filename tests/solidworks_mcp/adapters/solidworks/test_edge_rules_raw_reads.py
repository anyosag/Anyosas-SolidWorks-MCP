"""``EdgeRuleSelector``'s feature source through ``IDispatch.Invoke`` (``raw_dispatch``).

A feature's faces are read in one ``Invoke`` and wrapped without a round
trip, and the body each is on is read without a wrapper or a flag.
"""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.solidworks import edge_rules as er

from .fake_pocket_plate import pocket_plate
from .fake_raw_com import ComLog, FakeWrapper, install, wrapped
from .test_edge_index import _Adapter, _edges_mm


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch) -> ComLog:
    return install(monkeypatch)


def test_a_features_faces_on_a_body_are_read_through_invoke(com: ComLog) -> None:
    query = {"feature": "Cut-Extrude1", "body": "Plate"}
    plain, _log = pocket_plate()
    expected, _ = er.match_rules(
        [query], er.EdgeRuleSelector(_Adapter(plain)).candidates
    )
    model, log = pocket_plate()
    bodies, features = list(model.bodies), dict(model.features)
    model.GetBodies2 = lambda _kind, _visible: [wrapped(b, com) for b in bodies]  # type: ignore[method-assign]
    model.FeatureByName = lambda name: (  # type: ignore[method-assign]
        wrapped(features[name], com) if name in features else None
    )

    kept, _counts = er.match_rules(
        [query], er.EdgeRuleSelector(_Adapter(model)).candidates
    )

    assert _edges_mm(kept) == _edges_mm(expected) and len(kept) == 12
    assert all(isinstance(edge, FakeWrapper) for edge, _info in kept)
    assert com.calls["Invoke:GetFaces"] == 1
    # The body asked for by name, then each of the five faces' bodies.
    assert com.calls["Invoke:GetBody"] == 5 and com.calls["Invoke:Name"] == 6
    # Five faces and 24 edges listed: one full wrap each kind.
    assert (com.calls["Dispatch"], com.calls["CDispatch"]) == (2, 4 + 23)
    assert not any(name in ("flag:GetFaces", "flag:GetBody") for name in log.calls)


def test_a_feature_that_isnt_there_is_named(com: ComLog) -> None:
    model, _log = pocket_plate()
    model.FeatureByName = lambda _name: None  # type: ignore[method-assign]

    with pytest.raises(LookupError, match="Feature 'Nope' not found"):
        er.EdgeRuleSelector(_Adapter(model)).candidates({"feature": "Nope"})
    assert com.calls["Invoke:GetFaces"] == 0
