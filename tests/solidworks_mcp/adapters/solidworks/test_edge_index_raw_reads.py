"""``PartIndex`` through ``IDispatch.Invoke`` (``raw_dispatch``).

The pocket plate of ``fake_pocket_plate`` with its bodies handed back as
pywin32 wrappers (``fake_raw_com``): the same edges as through attributes,
every member one ``Invoke``, each DISPID read once, one full wrap for the
first face and the first edge, and no name flagged on a body, face or edge.
"""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.solidworks import edge_rules as er

from .fake_pocket_plate import Model, pocket_box_mm, pocket_plate
from .fake_raw_com import ComLog, FakeWrapper, install, wrapped
from .test_edge_index import _Adapter, _edges_mm

#: What the model itself is asked, through its wrapper (flag and call).
_MODEL_MEMBERS = ("GetBodies2", "GetUpdateStamp")


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch) -> ComLog:
    return install(monkeypatch)


def _as_wrappers(model: Model, com: ComLog) -> Model:
    """``model`` whose ``GetBodies2`` hands back wrappers, as pywin32's does."""
    bodies = list(model.bodies)
    model.GetBodies2 = lambda _kind, _visible: [wrapped(b, com) for b in bodies]  # type: ignore[method-assign]
    return model


def _invoked(com: ComLog) -> dict[str, int]:
    return {
        name.removeprefix("Invoke:"): n
        for name, n in com.calls.items()
        if name.startswith("Invoke:")
    }


def test_a_boxed_rule_reads_the_same_edges_through_invoke(com: ComLog) -> None:
    model, log = pocket_plate()
    rule = {"inside_box": pocket_box_mm(3, 4), "edge_type": "linear"}
    plain = er.EdgeRuleSelector(_Adapter(pocket_plate()[0]))
    expected, expected_counts = er.match_rules([rule], plain.candidates)

    selector = er.EdgeRuleSelector(_Adapter(_as_wrappers(model, com)))
    kept, counts = er.match_rules([rule], selector.candidates)

    assert _edges_mm(kept) == _edges_mm(expected) and len(kept) == 12
    assert counts == expected_counts
    assert selector.index.edge_identity is True
    assert all(isinstance(edge, FakeWrapper) for edge, _info in kept)
    # Every member the fakes saw, the model's aside, came through one Invoke.
    members = {
        name: n
        for name, n in log.calls.items()
        if not name.startswith("flag:") and name not in _MODEL_MEMBERS
    }
    assert _invoked(com) == members
    assert members["GetBox"] == 806 and members["GetCurve"] == 12
    # Each DISPID read once; two full wraps (the first face, the first edge).
    assert {
        n for name, n in com.calls.items() if name.startswith("GetIDsOfNames:")
    } == {1}
    assert com.calls["Dispatch"] == 2
    # 806 faces, and 668 edges listed (the identity check reads one face twice).
    assert com.calls["CDispatch"] == (806 - 1) + (668 - 1)
    # Only the model's own names are flagged.
    assert {name for name in log.calls if name.startswith("flag:")} == {
        f"flag:{name}" for name in _MODEL_MEMBERS
    }


def test_the_kept_wrappers_share_one_member_map_per_interface(com: ComLog) -> None:
    model, _log = pocket_plate()
    selector = er.EdgeRuleSelector(_Adapter(_as_wrappers(model, com)))
    er.match_rules([{"inside_box": pocket_box_mm(0, 0)}], selector.candidates)
    bodies = selector.index.bodies()

    faces = [face.handle for body in bodies for face in body.faces or []]
    edges = [
        edge
        for body in bodies
        for face in body.faces or []
        for edge in face.edges or []
    ]

    assert faces and edges
    assert len({id(face._olerepr_) for face in faces}) == 1
    assert len({id(edge._olerepr_) for edge in edges}) == 1
    assert faces[0]._olerepr_ is not edges[0]._olerepr_


def test_a_bodys_edges_are_read_in_one_invoke(com: ComLog) -> None:
    model, log = pocket_plate()
    selector = er.EdgeRuleSelector(_Adapter(_as_wrappers(model, com)), scan_limit=0)

    kept, _counts = er.match_rules(
        [{"edge_type": "linear", "body": "Block"}], selector.candidates
    )

    assert len(kept) == 12
    assert _invoked(com)["GetEdges"] == 1
    assert _invoked(com)["Name"] == 2  # Plate, then Block
    assert (com.calls["Dispatch"], com.calls["CDispatch"]) == (1, 11)
    assert not any(name.startswith("flag:GetEdges") for name in log.calls)


def test_the_edge_count_is_read_through_invoke(com: ComLog) -> None:
    model, _log = pocket_plate()
    index = er.EdgeRuleSelector(_Adapter(_as_wrappers(model, com))).index

    assert index.edges_to_describe(index.bodies()) == 1_944
    assert _invoked(com) == {"GetEdgeCount": 2}
