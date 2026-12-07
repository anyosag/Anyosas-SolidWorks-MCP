"""``face_selection`` through ``IDispatch.Invoke`` (``raw_dispatch``).

Edges and faces here are the wrappers pywin32 hands back (``fake_raw_com``):
an edge is described in seven calls with nothing flagged or wrapped, faces
and edges read off a body or face are wrapped without a round trip, and
without ``append`` the edges are selected in one ``MultiSelect2`` call,
one by one only when that doesn't select each.
"""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import raw_dispatch
from solidworks_mcp.adapters.solidworks.face_selection import (
    FaceEdgeSelector,
    FaceInfo,
    describe_edge,
)

from .fake_pocket_plate import MM, Body, Edge, Face, Log
from .fake_raw_com import FakeWrapper, install, wrapped


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    return install(monkeypatch)


class _Adapter:
    def __init__(self, model: Any = None) -> None:
        self.currentModel = model

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:  # noqa: BLE001 - as the real adapter
            return default


def _invokes(com: Any) -> int:
    return sum(n for name, n in com.calls.items() if name.startswith("Invoke:"))


# ---- describing an edge -------------------------------------------------------------


class _Circle:
    CircleParams = [0.03, 0.02, 0.01, 0.0, 0.0, 1.0, 0.004]

    def IsCircle(self) -> bool:  # noqa: N802
        return True

    def IsLine(self) -> bool:  # noqa: N802
        return False


class _Rim:
    """A full circle: a curve, and no vertices."""

    def GetCurve(self) -> _Circle:  # noqa: N802
        return _Circle()

    def GetStartVertex(self) -> None:  # noqa: N802
        return None

    def GetEndVertex(self) -> None:  # noqa: N802
        return None


def test_a_line_is_described_in_seven_invokes_with_nothing_flagged(com) -> None:  # noqa: ANN001
    log = Log()
    line = Edge(log, (0.0, 0.0, 10 * MM), (60 * MM, 0.0, 10 * MM))
    adapter = _Adapter()

    by_attributes = describe_edge(adapter, line)
    by_invoke = describe_edge(adapter, wrapped(line, com))

    assert by_invoke == by_attributes
    assert by_invoke["curve"] == "linear"
    assert by_invoke["start_mm"] == pytest.approx([0.0, 0.0, 10.0])
    assert by_invoke["end_mm"] == pytest.approx([60.0, 0.0, 10.0])
    assert by_invoke["length_mm"] == pytest.approx(60.0)
    # GetCurve, IsCircle, IsLine, GetStartVertex, GetPoint, GetEndVertex, GetPoint.
    assert _invokes(com) == 7
    assert log.flags == 0
    assert com.calls["Dispatch"] == com.calls["CDispatch"] == 0


def test_the_next_edge_reads_no_dispid_again(com) -> None:  # noqa: ANN001
    log = Log()
    adapter = _Adapter()
    for k in range(3):
        describe_edge(adapter, wrapped(Edge(log, (0.0, 0.0, 0.0), (k * MM, 0, 0)), com))

    names = {n: c for n, c in com.calls.items() if n.startswith("GetIDsOfNames:")}
    assert names == {
        f"GetIDsOfNames:{n}": 1
        for n in ("GetCurve", "IsCircle", "IsLine", "GetStartVertex", "GetEndVertex")
    } | {"GetIDsOfNames:GetPoint": 1}
    assert _invokes(com) == 21


def test_a_full_circle_reads_its_circle_and_no_ends(com) -> None:  # noqa: ANN001
    adapter = _Adapter()

    by_attributes = describe_edge(adapter, _Rim())
    by_invoke = describe_edge(adapter, wrapped(_Rim(), com))

    assert by_invoke == by_attributes
    assert by_invoke == {
        "curve": "circular",
        "center_mm": pytest.approx([30.0, 20.0, 10.0]),
        "axis": [0.0, 0.0, 1.0],
        "radius_mm": pytest.approx(4.0),
    }
    # GetCurve, IsCircle, CircleParams (a property), GetStartVertex, GetEndVertex.
    assert _invokes(com) == 5


# ---- faces and their edges -----------------------------------------------------------


def _faces(log: Log) -> list[Face]:
    return [
        Face(log, ((0.0, 0.0, 0.0), (0.01, 0.01, 0.0)), (0.0, 0.0, -1.0), []),
        Face(log, ((0.0, 0.0, 0.01), (0.01, 0.01, 0.01)), (0.0, 0.0, 1.0), []),
        Face(log, ((0.0, 0.0, 0.0), (0.0, 0.01, 0.01)), (-1.0, 0.0, 0.0), []),
    ]


def test_a_bodys_faces_cost_three_invokes_each_and_one_full_wrap(com) -> None:  # noqa: ANN001
    log = Log()
    faces = _faces(log)
    body = wrapped(Body(log, "Cube", faces, []), com)

    infos = FaceEdgeSelector(_Adapter())._body_faces([body])

    assert [info.normal for info in infos] == [f._normal for f in faces]
    assert [info.box for info in infos] == [(*f.box[0], *f.box[1]) for f in faces]
    assert [info.area for info in infos] == pytest.approx([1e-4] * 3)
    assert [info.handle._oleobj_.target for info in infos] == faces
    assert all(isinstance(info.handle, FakeWrapper) for info in infos)
    assert com.calls["Invoke:GetFaces"] == 1
    assert com.calls["Invoke:Normal"] == com.calls["Invoke:GetBox"] == 3
    assert com.calls["Invoke:GetArea"] == 3
    assert (com.calls["Dispatch"], com.calls["CDispatch"]) == (1, 2)
    assert log.flags == 0


def test_a_faces_edges_are_wrapped_and_described_through_invoke(com) -> None:  # noqa: ANN001
    log = Log()
    edges = [
        Edge(log, (0.0, 0.0, 0.0), (0.01, 0.0, 0.0)),
        Edge(log, (0.01, 0.0, 0.0), (0.01, 0.01, 0.0)),
    ]
    face = Face(log, ((0.0, 0.0, 0.0), (0.01, 0.01, 0.0)), (0.0, 0.0, -1.0), edges)
    info = FaceInfo(0, (0.0, 0.0, -1.0), (0.0,) * 6, 1e-4, wrapped(face, com))

    out = FaceEdgeSelector(_Adapter()).edges([info], "linear")

    assert [handle._oleobj_.target for handle, _info in out] == edges
    assert [described["face_index"] for _h, described in out] == [0, 0]
    assert com.calls["Invoke:GetEdges"] == 1
    assert (com.calls["Dispatch"], com.calls["CDispatch"]) == (1, 1)
    assert log.flags == 0


def test_the_face_at_a_point_is_measured_through_invoke(com) -> None:  # noqa: ANN001
    log = Log()
    faces = _faces(log)
    infos = [
        FaceInfo(i, face._normal, (0.0,) * 6, 1e-4, wrapped(face, com))
        for i, face in enumerate(faces)
    ]

    found = FaceEdgeSelector(_Adapter()).face_at_point(infos, [5.0, 5.0, 10.0])

    assert found is infos[1]
    assert com.calls["Invoke:GetClosestPointOn"] == 3
    assert {flags for name, flags, _a in com.invoked} == {raw_dispatch.METHOD}
    assert com.invoked[0][2] == pytest.approx((0.005, 0.005, 0.01))


# ---- selecting -----------------------------------------------------------------------


class _Model:
    """What ``select`` reads: the selection, ``Extension.MultiSelect2`` and a clear."""

    def __init__(self) -> None:
        self.selected: list[Any] = []
        self.cleared = 0
        self.select4 = 0
        self.multi: list[tuple[Any, bool, Any]] = []
        self.SelectionManager = _SelectionManager(self)
        self.Extension = _Extension(self)

    def ClearSelection2(self, _all: bool) -> bool:  # noqa: N802
        self.cleared += 1
        self.selected.clear()
        return True


class _SelectionManager:
    def __init__(self, model: _Model) -> None:
        self._model = model

    def CreateSelectData(self) -> str:  # noqa: N802
        return "data"

    def GetSelectedObjectCount2(self, _mark: int) -> int:  # noqa: N802
        return len(self._model.selected)


class _Extension:
    """``MultiSelect2`` selects each edge that doesn't refuse.

    Attributes:
        answer: The count it returns instead of how many it selected.
        error: What it raises instead.
    """

    def __init__(self, model: _Model) -> None:
        self._model = model
        self.answer: int | None = None
        self.error: Exception | None = None

    def MultiSelect2(self, array: Any, append: bool, data: Any) -> int:  # noqa: N802
        self._model.multi.append((array, append, data))
        if self.error is not None:
            raise self.error
        took = [disp.target for disp in array.value if not disp.target.refuse]
        self._model.selected.extend(took)
        return len(took) if self.answer is None else self.answer


class _Edge:
    def __init__(self, model: _Model, refuse: bool = False) -> None:
        self._model, self.refuse = model, refuse

    def Select4(self, _append: bool, _data: Any) -> bool:  # noqa: N802
        self._model.select4 += 1
        if self.refuse:
            return False
        self._model.selected.append(self)
        return True


def _edges(
    model: _Model, com: Any, count: int, refuse: frozenset[int] = frozenset()
) -> list[tuple[Any, dict[str, Any]]]:
    return [
        (wrapped(_Edge(model, i in refuse), com), {"curve": "linear"})
        for i in range(count)
    ]


def test_without_append_every_edge_is_selected_in_one_call(com) -> None:  # noqa: ANN001
    model = _Model()
    edges = _edges(model, com, 3)

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    assert count == 3
    assert model.cleared == 1 and model.select4 == 0
    [(array, append, data)] = model.multi
    assert array.varianttype == 0x2000 | 9
    assert array.value == [handle._oleobj_ for handle, _info in edges]
    assert (append, data) == (True, "data")


def test_a_short_one_call_falls_back_and_names_the_edge_that_refuses(com) -> None:  # noqa: ANN001
    model = _Model()
    edges = _edges(model, com, 3, refuse=frozenset({1}))

    with pytest.raises(RuntimeError, match=r"1 of 3 edge\(s\).*\(indices \[1\]\)"):
        FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    # Cleared first, after the short call, and after the refusal.
    assert model.cleared == 3 and model.selected == []
    assert com.calls["Invoke:Select4"] == 3
    assert {flags for name, flags, _a in com.invoked} == {raw_dispatch.METHOD}


def test_a_short_count_whose_edges_then_select_is_no_error(com) -> None:  # noqa: ANN001
    model = _Model()
    model.Extension.answer = 2  # say, one edge listed twice and counted once
    edges = _edges(model, com, 3)

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    assert count == 3 and model.cleared == 2
    assert len(model.multi) == 1 and com.calls["Invoke:Select4"] == 3


def test_a_one_call_that_fails_falls_back_to_one_by_one(com) -> None:  # noqa: ANN001
    model = _Model()
    model.Extension.error = RuntimeError("MultiSelect2 failed")
    edges = _edges(model, com, 2)

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    assert count == 2 and model.cleared == 2 and com.calls["Invoke:Select4"] == 2


def test_append_selects_one_by_one_and_keeps_what_was_selected(com) -> None:  # noqa: ANN001
    model = _Model()
    held = object()
    model.selected.append(held)
    edges = _edges(model, com, 2)

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=True)

    assert count == 3 and model.selected[0] is held
    assert model.multi == [] and model.cleared == 0
    assert com.calls["Invoke:Select4"] == 2


def test_edges_that_are_not_com_dispatches_are_selected_one_by_one(com) -> None:  # noqa: ANN001
    model = _Model()
    edges = [(_Edge(model), {"curve": "linear"}) for _ in range(2)]

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    assert count == 2 and model.multi == [] and model.select4 == 2
    assert com.calls["Invoke:Select4"] == 0


def test_without_pywin32_edges_are_selected_one_by_one(
    com,  # noqa: ANN001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(raw_dispatch, "VARIANT", None)
    model = _Model()
    edges = _edges(model, com, 2)

    count = FaceEdgeSelector(_Adapter(model)).select(edges, append=False)

    assert count == 2 and model.multi == [] and com.calls["Invoke:Select4"] == 2
