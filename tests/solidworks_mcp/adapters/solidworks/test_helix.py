"""Helices and spirals (``create_helix``): the checks, the COM order and the curve reads."""

from __future__ import annotations

import math
from typing import Any

import pytest

from solidworks_mcp.adapters.base import HelixParameters
from solidworks_mcp.adapters.solidworks import helix as hx
from solidworks_mcp.adapters.solidworks.helix import SolidWorksHelixMixin
from solidworks_mcp.adapters.solidworks.sketch import default_plane_axes

from .fake_helix import FakeEdge, FakeHelix, FakeHelixPart, HelixAdapter

TOP = default_plane_axes("top")


class _Harness(SolidWorksHelixMixin, HelixAdapter):
    pass


def _adapter(part: FakeHelixPart | None = None) -> _Harness:
    return _Harness(part or FakeHelixPart())


def _params(**fields: Any) -> HelixParameters:
    fields.setdefault("diameter_mm", 20.0)
    if not {"pitch_mm", "height_mm", "revolutions", "regions"} & set(fields):
        fields.update(pitch_mm=5.0, revolutions=4.0)
    return HelixParameters(**fields)


# ---- pure checks -------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "numbers"),
    [
        ({"pitch": 5.0, "revolutions": 4.0}, (5.0, 20.0, 4.0)),
        ({"height": 20.0, "revolutions": 4.0}, (5.0, 20.0, 4.0)),
        ({"pitch": 5.0, "height": 22.5}, (5.0, 22.5, 4.5)),
    ],
)
def test_any_two_numbers_give_the_third(given, numbers) -> None:
    args = {"pitch": None, "height": None, "revolutions": None, **given}

    assert hx.helix_numbers(**args) == pytest.approx(numbers)


@pytest.mark.parametrize(
    ("given", "words"),
    [
        (
            {"pitch": 5.0},
            "give two of pitch_mm, height_mm and revolutions \\(got pitch_mm\\)",
        ),
        ({}, "give two of pitch_mm, height_mm and revolutions$"),
        ({"pitch": 5.0, "height": 1.0, "revolutions": 2.0}, "give two"),
        ({"pitch": -1.0, "revolutions": 2.0}, "pitch_mm must be positive"),
    ],
)
def test_not_two_numbers_is_refused(given, words) -> None:
    args = {"pitch": None, "height": None, "revolutions": None, **given}

    with pytest.raises(ValueError, match=f"Invalid request: {words}"):
        hx.helix_numbers(**args)


def test_check_helix_kinds() -> None:
    assert hx.check_helix(_params()) == {
        "kind": "helix",
        "pitch_mm": 5.0,
        "height_mm": 20.0,
        "revolutions": 4.0,
    }
    assert hx.check_helix(_params(spiral=True)) == {
        "kind": "spiral",
        "pitch_mm": 5.0,
        "height_mm": None,
        "revolutions": 4.0,
    }
    rows = [[0, 0], [1, 1.0], [5, 13.0]]
    assert hx.check_helix(_params(regions=rows, first_pitch_mm=1.0)) == {
        "kind": "variable",
        "pitch_mm": None,
        "height_mm": 13.0,
        "revolutions": 5.0,
    }


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"diameter_mm": 0.0}, "diameter_mm must be positive"),
        ({"hand": "up"}, "hand 'up' is not right or left"),
        ({"taper_angle_deg": 90.0}, "steeper than 89"),
        ({"spiral": True, "height_mm": 3.0, "pitch_mm": 1.0}, "takes no height_mm"),
        ({"spiral": True, "pitch_mm": 1.0, "revolutions": None}, "a spiral needs"),
        ({"spiral": True, "pitch_mm": 1.0, "revolutions": -2.0}, "revolutions must be"),
        ({"pitch_mm": 1.0, "revolutions": 600.0}, "600 turns is more than 500"),
        (
            {"pitch_mm": 10.0, "revolutions": 10.0, "taper_angle_deg": -30.0},
            "narrows the Ø20 mm helix to nothing",
        ),
        ({"regions": [[0, 0], [1, 1]], "spiral": True}, "takes no spiral or taper"),
        ({"regions": [[0, 0]], "first_pitch_mm": 1.0}, "two or more"),
        ({"regions": [[1, 0], [2, 1]], "first_pitch_mm": 1.0}, "must be \\[0, 0\\]"),
        ({"regions": [[0, 0], [2, 1], [2, 3]], "first_pitch_mm": 1.0}, "must climb"),
        ({"regions": [[0, 0], [2, 1]]}, "needs a positive first_pitch_mm"),
    ],
)
def test_check_helix_refusals(fields, words) -> None:
    with pytest.raises(ValueError, match=words):
        hx.check_helix(_params(**fields))


def test_a_gentle_inward_taper_is_allowed() -> None:
    numbers = hx.check_helix(_params(taper_angle_deg=-5.0))

    assert numbers["kind"] == "helix"


def test_clockwise_for_each_hand() -> None:
    assert hx.clockwise_for("right", False) is False
    assert hx.clockwise_for("left", False) is True
    assert hx.clockwise_for("right", True) is True
    assert hx.clockwise_for("left", True) is False


def test_axis_of_a_plane_and_a_centre() -> None:
    assert hx.axis_of(TOP, [3.0, 4.0]) == {
        "point_mm": [3.0, 0.0, -4.0],
        "normal": [0.0, 1.0, 0.0],
    }
    assert hx.axis_of(None, [0, 0]) is None
    assert hx.axis_of({"x": [1, 0, 0]}, [0, 0]) is None
    assert hx.axis_of({**TOP, "normal": [0, 0, 0]}, [0, 0]) is None


@pytest.mark.parametrize(
    ("right", "down", "hand"),
    [(True, False, "right"), (False, False, "left"), (True, True, "right")],
)
def test_hand_of_a_helix(right, down, hand) -> None:
    edge = FakeEdge(10.0, 20.0, 4.0, right, down)
    axis = {"point_mm": [0.0, 0.0, 0.0], "normal": [0.0, 1.0, 0.0]}

    assert hx.hand_of(edge.point(0), edge.point(0.01), edge.point(1), axis) == hand


def test_a_flat_or_straight_curve_has_no_hand() -> None:
    axis = {"point_mm": [0.0, 0.0, 0.0], "normal": [0.0, 1.0, 0.0]}

    assert hx.hand_of([10, 0, 0], [9, 0, 1], [20, 0, 0], axis) is None
    assert hx.hand_of([10, 0, 0], [10, 1, 0], [10, 5, 0], axis) is None


# ---- the curve reads -----------------------------------------------------------


def _helix(edges: list[FakeEdge], segments: bool = True) -> FakeHelix:
    from .fake_helix import FakeCurve

    return FakeHelix("Helix/Spiral1", FakeCurve(edges, segments))


AXIS = {"point_mm": [0.0, 0.0, 0.0], "normal": [0.0, 1.0, 0.0]}


@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("segments", [True, False])
def test_curve_reads_find_the_start_whichever_way_the_edge_runs(
    backwards, segments
) -> None:
    edge = FakeEdge(0.01, 0.02, 4.0, True, backwards=backwards)

    found = hx.curve_reads(_adapter(), _helix([edge], segments), AXIS, 20.0)

    assert found == {
        "start_mm": [10.0, 0.0, 0.0],
        "end_mm": [10.0, 20.0, 0.0],
        "hand": "right",
    }
    assert edge.curve_read


def test_curve_reads_join_segments() -> None:
    first = FakeEdge(0.01, 0.01, 2.0, False)
    second = FakeEdge(0.01, 0.01, 2.0, False)
    second.point = lambda u: [  # type: ignore[method-assign]
        c + (10.0 * 0.001 if i == 1 else 0.0) for i, c in enumerate(first.point(u))
    ]

    found = hx.curve_reads(_adapter(), _helix([first, second]), AXIS, 20.0)

    assert found["start_mm"] == [10.0, 0.0, 0.0]
    assert found["end_mm"] == pytest.approx([10.0, 20.0, 0.0])
    assert found["hand"] == "left"


def test_curve_reads_leave_none_when_nothing_reads() -> None:
    nothing = {"start_mm": None, "end_mm": None, "hand": None}
    helix = _helix([FakeEdge(0.01, 0.02, 4.0, True)])

    assert hx.curve_reads(_adapter(), helix, None, 20.0) == nothing
    assert hx.curve_reads(_adapter(), FakeHelix("H", None), AXIS, 20.0) == nothing
    assert hx.curve_reads(_adapter(), _helix([]), AXIS, 20.0) == nothing

    class _NoParams(FakeEdge):
        def GetCurveParams2(self) -> list[float]:  # noqa: N802 - COM name
            return [0.0]

    flat = _helix([_NoParams(0.01, 0.02, 4.0, True)])
    assert hx.curve_reads(_adapter(), flat, AXIS, 20.0) == nothing

    class _NoPoints(FakeEdge):
        def Evaluate2(self, u: float, _d: int) -> list[float]:  # noqa: N802
            return []

    pointless = _helix([_NoPoints(0.01, 0.02, 4.0, True)])
    assert hx.curve_reads(_adapter(), pointless, AXIS, 20.0) == nothing


# ---- building ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_helix_by_pitch_and_turns() -> None:
    part = FakeHelixPart()
    adapter = _adapter(part)

    result = await adapter.create_helix(_params(start_angle_deg=90.0))

    assert result.is_success, result.error
    call = part.calls[0]
    assert call[0] == "InsertHelix"
    assert call[1:6] == (False, False, False, False, hx.DEFINED_BY_HEIGHT_AND_PITCH)
    assert call[6:9] == pytest.approx((0.02, 0.005, 4.0))
    assert call[9] == 0.0
    assert call[10] == pytest.approx(math.pi / 2)
    assert adapter.circles == [(0.0, 0.0, 10.0)]
    data = result.data
    assert data["name"] == "Helix/Spiral1"
    assert data["sketch"] == "Sketch1"
    assert data["plane"] == "Top Plane"
    assert data["kind"] == "helix"
    assert (data["pitch_mm"], data["height_mm"], data["revolutions"]) == (5, 20, 4)
    assert data["hand"] == "right"
    assert data["start_mm"] == [10.0, 0.0, 0.0]
    assert data["end_mm"] == [10.0, 20.0, 0.0]
    assert data["axis"] == {"point_mm": [0.0, 0.0, 0.0], "normal": [0.0, 1.0, 0.0]}
    # SolidWorks took the open sketch: the adapter has none open now.
    assert adapter.currentSketch is None
    assert adapter.currentSketchManager is None
    assert adapter._last_sketch_name is None
    assert adapter.registry_resets == 1


@pytest.mark.asyncio
async def test_a_tapered_reversed_clockwise_helix() -> None:
    part = FakeHelixPart()

    result = await _adapter(part).create_helix(
        _params(taper_angle_deg=10.0, reverse_direction=True, clockwise=True)
    )

    assert result.is_success, result.error
    assert part.calls[0][1:5] == (True, True, True, True)
    assert part.calls[0][9] == pytest.approx(math.radians(10.0))
    assert result.data["end_mm"] == [10.0, -20.0, 0.0]
    assert result.data["hand"] == "right"


@pytest.mark.asyncio
async def test_an_inward_taper_and_a_spiral() -> None:
    part = FakeHelixPart()
    adapter = _adapter(part)

    inward = await adapter.create_helix(_params(taper_angle_deg=-5.0))
    spiral = await adapter.create_helix(_params(spiral=True))

    assert inward.is_success and spiral.is_success
    assert part.calls[0][3:5] == (True, False)
    assert part.calls[1][5] == hx.DEFINED_BY_SPIRAL
    assert part.calls[1][6] == 0.0
    assert spiral.data["hand"] is None


@pytest.mark.asyncio
async def test_a_variable_pitch_helix() -> None:
    part = FakeHelixPart()
    rows = [[0, 0], [0.75, 0.75], [1.25, 1.75], [3.0, 7.0]]

    result = await _adapter(part).create_helix(
        _params(regions=rows, first_pitch_mm=1.0, start_angle_deg=180.0)
    )

    assert result.is_success, result.error
    manager = part.FeatureManager
    assert manager.start[:3] == (False, False, hx.DEFINED_BY_HEIGHT_AND_REVOLUTION)
    assert manager.start[3] == pytest.approx(math.pi)
    assert manager.first == pytest.approx((0.001, 0.02))
    assert manager.rows == pytest.approx(
        [(0.00075, 0.02, 0.75), (0.00175, 0.02, 1.25), (0.007, 0.02, 3.0)]
    )
    assert result.data["kind"] == "variable"
    assert result.data["regions"] == rows
    assert result.data["first_pitch_mm"] == 1.0
    assert result.data["end_mm"] == [10.0, 7.0, 0.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["start", "first", "segment"])
async def test_a_refused_variable_pitch_call_leaves_nothing(step) -> None:
    part = FakeHelixPart()
    part.FeatureManager.refuse.add(step)
    adapter = _adapter(part)

    result = await adapter.create_helix(
        _params(regions=[[0, 0], [2, 4.0]], first_pitch_mm=2.0)
    )

    assert not result.is_success
    assert "SolidWorks" in result.error
    assert part.deleted == ["Sketch1"]
    assert not adapter.sketch_open


@pytest.mark.asyncio
async def test_no_feature_manager_is_an_error() -> None:
    part = FakeHelixPart()
    part.FeatureManager = None
    result = await _adapter(part).create_helix(
        _params(regions=[[0, 0], [2, 4.0]], first_pitch_mm=2.0)
    )

    assert "FeatureManager could not be read" in result.error


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["make_nothing", "wrong_kind"])
async def test_no_helix_made_deletes_the_sketch(fault) -> None:
    part = FakeHelixPart()
    setattr(part, fault, True)
    adapter = _adapter(part)

    result = await adapter.create_helix(_params())

    assert not result.is_success
    assert "SolidWorks made no helix from the Ø20 mm circle on Top" in result.error
    assert part.deleted == ["Sketch1"]


@pytest.mark.asyncio
async def test_a_helix_found_only_last_in_the_tree() -> None:
    part = FakeHelixPart()
    part.Extension.GetLastFeatureAdded = lambda: None  # type: ignore[method-assign]

    result = await _adapter(part).create_helix(_params())

    assert result.is_success, result.error


@pytest.mark.asyncio
async def test_no_sketch_or_no_circle() -> None:
    adapter = _adapter()
    adapter.refuse_sketch = True
    refused = await adapter.create_helix(_params())
    assert "Could not open a sketch on Top for the helix" in refused.error

    adapter = _adapter()
    adapter.refuse_circle = True
    no_circle = await adapter.create_helix(_params())
    assert "Could not draw the helix's circle: no circle" in no_circle.error
    assert adapter.currentModel.deleted == ["Sketch1"]


@pytest.mark.asyncio
async def test_bad_numbers_and_documents_are_refused_first() -> None:
    adapter = _adapter()
    bad = await adapter.create_helix(
        _params(pitch_mm=None, revolutions=None, height_mm=3)
    )
    assert bad.error.startswith("Invalid request: give two")

    drawing = _adapter(FakeHelixPart(doc_type=3))
    refused = await drawing.create_helix(_params())
    assert (
        "create_helix takes a part; the active document is a drawing" in refused.error
    )
    assert drawing.circles == []


# ---- the hand --------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("hand", ["right", "left"])
async def test_a_hand_comes_out_as_asked(hand) -> None:
    part = FakeHelixPart()
    adapter = _adapter(part)

    result = await adapter.create_helix(_params(hand=hand, clockwise=True))

    assert result.data["hand"] == hand
    assert result.data["clockwise"] is (hand == "left")
    assert "clockwise_turned" not in result.data
    assert adapter.deleted == []


@pytest.mark.asyncio
async def test_a_wrong_hand_is_built_again_the_other_way() -> None:
    part = FakeHelixPart()
    part.clockwise_flipped = True
    adapter = _adapter(part)

    result = await adapter.create_helix(_params(hand="right"))

    assert result.is_success
    assert result.data["hand"] == "right"
    assert result.data["clockwise"] is True
    assert result.data["clockwise_turned"] is True
    assert adapter.deleted == [("Helix/Spiral1", True)]
    assert [c[2] for c in part.calls] == [False, True]


@pytest.mark.asyncio
async def test_a_wrong_hand_that_cannot_be_deleted_says_so() -> None:
    part = FakeHelixPart()
    part.clockwise_flipped = True
    adapter = _adapter(part)
    adapter.refuse_delete = True

    result = await adapter.create_helix(_params(hand="left"))

    assert result.data["hand"] == "right"
    assert result.data["warning"] == (
        "It came out right-handed, not left, and could not be deleted to build "
        "again: locked"
    )


@pytest.mark.asyncio
async def test_an_unread_hand_is_left_as_built() -> None:
    part = FakeHelixPart()
    part.clockwise_flipped = True
    adapter = _adapter(part)
    original = part.make

    def unreadable(*args: Any) -> Any:
        helix = original(*args)
        helix.curve = None
        return helix

    part.make = unreadable  # type: ignore[method-assign]

    result = await adapter.create_helix(_params(hand="right"))

    assert result.data["hand"] is None
    assert adapter.deleted == []
