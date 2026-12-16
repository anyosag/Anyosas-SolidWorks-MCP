"""``ConvexityReader`` through ``IDispatch.Invoke`` (``raw_dispatch``).

The edge's two faces come back from one ``Invoke`` and are never wrapped;
nothing is flagged, and each member's DISPID is read once for every edge.
The geometry is ``test_edge_convexity``'s: a hole in a plate, a boss with a
dome, an arc of a rim.
"""

from __future__ import annotations

import math

import pytest

from solidworks_mcp.adapters.solidworks import edge_convexity as ec

from .fake_raw_com import ComLog, install, wrapped
from .test_edge_convexity import (
    _TOP,
    _Adapter,
    _arc_closest,
    _Cap,
    _circle,
    _Cylinder,
    _Edge,
)


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch) -> ComLog:
    return install(monkeypatch)


def _no_wraps(com: ComLog) -> bool:
    return com.calls["Dispatch"] == 0 and com.calls["CDispatch"] == 0


def test_a_holes_rim_is_read_in_six_invokes_with_its_faces_unwrapped(
    com: ComLog,
) -> None:
    hole = _Cylinder(10, 10, 2, 5, 10, inside=False)
    edge = wrapped(_Edge([_TOP, hole]), com)
    reader = ec.ConvexityReader(_Adapter())

    assert reader.read(edge, _circle((10, 10, 10), 2)) == "convex"
    # The faces, the flat face's normal, then four points on the hole's wall.
    assert [name for name, _flags, _args in com.invoked] == [
        "GetTwoAdjacentFaces2",
        "Normal",
        *["GetClosestPointOn"] * 4,
    ]
    assert _no_wraps(com)


def test_a_curved_first_face_costs_one_more_normal(com: ComLog) -> None:
    hole = _Cylinder(10, 10, 2, 5, 10, inside=False)
    edge = wrapped(_Edge([hole, _TOP]), com)

    assert ec.ConvexityReader(_Adapter()).read(edge, _circle((10, 10, 10), 2)) == (
        "convex"
    )
    assert com.calls["Invoke:Normal"] == 2
    assert com.calls["Invoke:GetClosestPointOn"] == 4
    assert _no_wraps(com)


def test_many_edges_read_each_dispid_once(com: ComLog) -> None:
    reader = ec.ConvexityReader(_Adapter())
    rims = [
        wrapped(_Edge([_TOP, _Cylinder(x, 10, 0.25, 5, 10, inside=False)]), com)
        for x in (2, 4, 6, 8, 12)
    ]

    kinds = [
        reader.read(edge, _circle((x, 10, 10), 0.25))
        for edge, x in zip(rims, (2, 4, 6, 8, 12), strict=True)
    ]

    assert kinds == ["convex"] * 5
    assert com.calls["Invoke:GetTwoAdjacentFaces2"] == 5
    assert com.calls["GetIDsOfNames:GetTwoAdjacentFaces2"] == 1
    assert com.calls["GetIDsOfNames:Normal"] == 1
    assert com.calls["GetIDsOfNames:GetClosestPointOn"] == 1
    assert _no_wraps(com)


def test_two_curved_faces_read_the_surface_through_invoke(com: ComLog) -> None:
    boss = _Cylinder(0, 0, 3, 0, 5, inside=True)
    edge = wrapped(_Edge([boss, _Cap()]), com)

    assert ec.ConvexityReader(_Adapter()).read(edge, _circle((0, 0, 5), 3)) == (
        "convex"
    )
    for name in ("GetSurface", "EvaluateAtPoint", "FaceInSurfaceSense"):
        assert com.calls[f"Invoke:{name}"] == 1, name
    assert _no_wraps(com)


def test_an_arcs_middle_is_read_off_the_edge_through_invoke(com: ComLog) -> None:
    hole = _Cylinder(10, 10, 2, 5, 10, inside=False)
    closest = _arc_closest((10, 10, 10), 2, 0.0, math.pi / 2)
    edge = wrapped(_Edge([_TOP, hole], closest), com)
    info = _circle((10, 10, 10), 2, start_mm=[12, 10, 10], end_mm=[10, 12, 10])

    assert ec.ConvexityReader(_Adapter()).read(edge, info) == "convex"
    # One point on the edge (the arc's middle), four on the hole's wall.
    edge_reads = [
        args
        for name, _flags, args in com.invoked
        if name == "GetClosestPointOn" and len(args) == 3
    ]
    assert len(edge_reads) == 5
    # DISPIDs are kept per interface: the edge's and the face's are read apart.
    assert com.calls["GetIDsOfNames:GetClosestPointOn"] == 2
    assert _no_wraps(com)


def test_an_edge_whose_faces_dont_read_is_none(com: ComLog) -> None:
    edge = wrapped(_Edge([_TOP]), com)

    assert ec.ConvexityReader(_Adapter()).read(edge, _circle((0, 0, 10), 2)) is None
    assert com.calls["Invoke:GetTwoAdjacentFaces2"] == 1
    assert com.calls["Invoke:Normal"] == 0
