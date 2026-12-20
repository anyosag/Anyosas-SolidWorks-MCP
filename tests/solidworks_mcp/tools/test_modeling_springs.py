"""``create_helix``, ``create_spring``, ``calculate_spring`` and the circular ``create_sweep``."""

from __future__ import annotations

import math
from typing import Any
from unittest.mock import AsyncMock

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.tools.modeling import (
    CalculateSpringInput,
    CreateHelixInput,
    CreateSpringInput,
    _spring_warnings,
    register_modeling_tools,
)
from solidworks_mcp.utils import spring_design


async def _tools(mcp_server, adapter) -> dict[str, Any]:
    await register_modeling_tools(mcp_server, adapter, {})
    return {t.name: t.fn for t in await mcp_server.list_tools()}


def _ok(data: Any = None) -> AdapterResult[Any]:
    return AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)


def _volumes(*mm3: float) -> AsyncMock:
    return AsyncMock(
        side_effect=[
            _ok({"volume_mm3": v, "bounding_box_mm": None, "solid_body_count": 1})
            for v in mm3
        ]
    )


SPRING = {
    "wire_diameter_mm": 1,
    "outer_diameter_mm": 10,
    "pitch_mm": 3,
    "active_coils": 6,
}


# ---- inputs ----------------------------------------------------------------------


def test_helix_input_refusals() -> None:
    assert (
        CreateHelixInput(diameter_mm=10, pitch_mm=2, height_mm=8).parameters().plane
        == "Top"
    )
    with pytest.raises(ValueError, match="give two of"):
        CreateHelixInput(diameter_mm=10, pitch_mm=2)
    with pytest.raises(ValueError, match="takes no height_mm"):
        CreateHelixInput(diameter_mm=10, pitch_mm=2, height_mm=3, spiral=True)
    with pytest.raises(ValueError):
        CreateHelixInput(diameter_mm=10, pitch_mm=2, revolutions=2, center=[0, 0, 0])
    with pytest.raises(ValueError):
        CreateHelixInput(diameter_mm=10, pitch_mm=2, revolutions=2, colour="red")


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"mean_diameter_mm": 9}, "one of them"),
        ({"outer_diameter_mm": None}, "one of them"),
        ({"outer_diameter_mm": 2}, "more than twice the wire"),
        ({"pitch_mm": 1}, "must be more than the wire"),
        ({"active_coils": 0.5}, "greater than or equal to 1"),
        ({"ends": "squared"}, "closed_ground"),
    ],
)
def test_spring_input_refusals(fields, words) -> None:
    with pytest.raises(ValueError, match=words):
        CreateSpringInput(**{**SPRING, **fields})


def test_spring_input_mean_from_either_diameter() -> None:
    assert CreateSpringInput(**SPRING).mean == 9.0
    other = {**SPRING, "outer_diameter_mm": None, "mean_diameter_mm": 9.5}
    assert CreateSpringInput(**other).mean == 9.5


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"pitch_mm": 3, "free_length_mm": 20}, "not both"),
        ({"force_n": 3, "deflection_mm": 1}, "give one of"),
        ({"length_mm": 15}, "needs the free length"),
        ({"mean_diameter_mm": 9}, "one of them"),
    ],
)
def test_calculator_input_refusals(fields, words) -> None:
    base = {"wire_diameter_mm": 1, "outer_diameter_mm": 10, "active_coils": 6}
    with pytest.raises(ValueError, match=words):
        CalculateSpringInput(**{**base, **fields})


# ---- create_helix ----------------------------------------------------------------


async def test_a_helix_through_the_mock(mcp_server, mock_adapter) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_helix"](
        {"diameter_mm": 20, "pitch_mm": 5, "revolutions": 4}
    )

    assert reply["status"] == "success", reply
    assert reply["message"] == (
        "Created helix Helix/Spiral1 (4 turns, pitch 5 mm, 20 mm tall), Ø20 mm on "
        "Top Plane"
    )
    assert reply["helix"]["height_mm"] == 20.0
    assert "warning" not in reply


async def test_a_spiral_and_an_adapter_warning(mcp_server, mock_adapter) -> None:
    mock_adapter.create_helix = AsyncMock(
        return_value=_ok(
            {
                "name": "Helix/Spiral2",
                "kind": "spiral",
                "pitch_mm": 2.0,
                "height_mm": None,
                "revolutions": 3.0,
                "plane": "Front Plane",
                "warning": "It came out right-handed",
            }
        )
    )
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_helix"](
        {
            "plane": "Front",
            "diameter_mm": 8,
            "pitch_mm": 2,
            "revolutions": 3,
            "spiral": True,
        }
    )

    assert reply["message"] == (
        "Created spiral Helix/Spiral2 (3 turns, pitch 2 mm), Ø8 mm on Front Plane"
    )
    assert "warning" not in reply["helix"]
    assert reply["warning"].startswith("It came out right-handed")
    params = mock_adapter.create_helix.call_args.args[0]
    assert params.spiral and params.plane == "Front"


async def test_a_refused_helix_is_an_error(mcp_server, mock_adapter) -> None:
    mock_adapter.create_helix = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.ERROR, error="no plane")
    )
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_helix"](
        {"diameter_mm": 8, "pitch_mm": 2, "revolutions": 3}
    )

    assert reply["status"] == "error"
    assert "Failed to create the helix" in reply["message"]


# ---- create_sweep ----------------------------------------------------------------


async def test_a_circular_sweep_reads_the_part_only_when_asked(
    mcp_server, mock_adapter
) -> None:
    await mock_adapter.create_part()
    reader = _volumes(120.5)
    mock_adapter.get_model_geometry_summary = reader
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_sweep"](
        {"path": "Helix/Spiral1", "circular_profile_diameter_mm": 2}
    )

    assert reply["status"] == "success", reply
    assert reply["sweep"]["profile"] == "circle Ø2 mm"
    assert reader.await_count == 0
    assert "measured_change" not in reply


async def test_a_sketch_sweep_names_its_profile(mcp_server, mock_adapter) -> None:
    from solidworks_mcp.adapters.base import SolidWorksFeature

    mock_adapter.create_sweep = AsyncMock(
        return_value=_ok(
            SolidWorksFeature(
                name="Sweep1", type="Sweep", parameters={"profile": "Sketch3"}
            )
        )
    )
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_sweep"]({"path": "Sketch2"})

    assert reply["sweep"]["profile"] == "Sketch3"
    assert mock_adapter.create_sweep.call_args.args[0].circular_profile_diameter is None


# ---- create_spring ---------------------------------------------------------------


async def test_a_closed_spring_through_the_mock(mcp_server, mock_adapter) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    helix = mock_adapter.create_helix
    mock_adapter.create_helix = AsyncMock(side_effect=helix)
    sweep = mock_adapter.create_sweep
    mock_adapter.create_sweep = AsyncMock(side_effect=sweep)

    reply = await tools["create_spring"](dict(SPRING))

    assert reply["status"] == "success", reply
    params = mock_adapter.create_helix.call_args.args[0]
    assert params.diameter_mm == 9.0 and params.hand == "right"
    assert params.regions == spring_design.coil_rows(1, 3, 6, "closed")
    assert params.first_pitch_mm == 1
    swept = mock_adapter.create_sweep.call_args.args[0]
    assert swept.path == "Helix/Spiral1"
    assert swept.circular_profile_diameter == 1
    assert swept.merge_result is False
    spring = reply["spring"]
    assert spring["total_coils"] == 8 and spring["free_length_mm"] == 21.0
    assert spring["outer_diameter_mm"] == 10.0 and spring["inner_diameter_mm"] == 8.0
    length = spring_design.centreline_length(params.regions, 1.0, 9.0)
    assert spring["wire_length_mm"] == round(length, 3)
    assert spring["wire_volume_mm3"] == round(length * math.pi / 4, 3)
    assert spring["helix"] == "Helix/Spiral1"
    assert "grind_features" not in spring
    assert reply["message"] == (
        f"Created a right-hand spring {spring['sweep']}: wire Ø1 mm, OD 10 mm, "
        "6 active of 8 coils, closed ends, free length 21 mm"
    )


async def test_a_plain_left_spring_is_one_constant_pitch_helix(
    mcp_server, mock_adapter
) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    helix = mock_adapter.create_helix
    mock_adapter.create_helix = AsyncMock(side_effect=helix)

    reply = await tools["create_spring"]({**SPRING, "ends": "plain", "hand": "left"})

    params = mock_adapter.create_helix.call_args.args[0]
    assert (params.pitch_mm, params.revolutions, params.regions) == (3, 6, None)
    assert params.hand == "left"
    assert reply["spring"]["free_length_mm"] == 19.0
    assert reply["spring"]["wire_length_mm"] == round(6 * math.hypot(9 * math.pi, 3), 3)


async def test_a_ground_spring_is_cut_flat_at_both_ends(
    mcp_server, mock_adapter
) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    planes = mock_adapter.create_reference_plane
    mock_adapter.create_reference_plane = AsyncMock(side_effect=planes)
    circle = mock_adapter.add_circle
    mock_adapter.add_circle = AsyncMock(side_effect=circle)
    cuts: list[Any] = []

    async def cut(params: Any) -> AdapterResult[Any]:
        cuts.append(params)
        return _ok({"name": f"Cut-Extrude{len(cuts)}"})

    mock_adapter.create_cut_extrude = cut

    reply = await tools["create_spring"]({**SPRING, "ends": "closed_ground"})

    assert reply["status"] == "success", reply
    offsets = [
        c.kwargs["offset"] for c in mock_adapter.create_reference_plane.call_args_list
    ]
    assert offsets == [-1.0, 21.0]
    assert {c.args[0] for c in mock_adapter.create_reference_plane.call_args_list} == {
        "Top Plane"
    }
    assert [c.args for c in mock_adapter.add_circle.call_args_list] == [
        (0.0, 0.0, 6.0)
    ] * 2
    assert [(c.depth, c.end_condition, c.sketch_name) for c in cuts] == [
        (1.0, "Blind", "Sketch2"),
        (1.0, "Blind", "Sketch3"),
    ]
    assert "reverse_direction" not in cuts[0].model_fields_set
    assert reply["spring"]["grind_features"] == [
        "Plane1",
        "Sketch2",
        "Cut-Extrude1",
        "Plane2",
        "Sketch3",
        "Cut-Extrude2",
    ]
    assert reply["spring"]["free_length_mm"] == 20.0


async def test_a_failed_sweep_removes_the_helix(mcp_server, mock_adapter) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    mock_adapter.create_sweep = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.ERROR, error="no sweep")
    )

    reply = await tools["create_spring"](dict(SPRING))

    assert reply["status"] == "error"
    assert "Failed to sweep the wire along the helix" in reply["message"]
    # The mock's own records: list_features seeds canned names on an empty part.
    assert mock_adapter._features == {}
    assert mock_adapter._sketches == {}


async def test_a_failed_grind_removes_everything(mcp_server, mock_adapter) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    deleted = mock_adapter.delete_feature
    mock_adapter.delete_feature = AsyncMock(side_effect=deleted)

    reply = await tools["create_spring"]({**SPRING, "ends": "closed_ground"})

    assert reply["status"] == "error"
    assert "Failed to grind the spring's ends" in reply["message"]
    names = [c.args[0] for c in mock_adapter.delete_feature.call_args_list]
    assert names[0] == "Sketch2" and names[-1] == "Helix/Spiral1"
    assert names[1:3] == [
        "Plane1",
        next(n for n in names if n.startswith("Boss-Sweep")),
    ]


@pytest.mark.parametrize(
    "fault",
    ["plane", "sketch", "circle"],
)
async def test_each_grind_step_can_fail(mcp_server, mock_adapter, fault) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    refused = AdapterResult(status=AdapterResultStatus.ERROR, error=f"no {fault}")
    if fault == "plane":
        mock_adapter.create_reference_plane = AsyncMock(return_value=refused)
    elif fault == "sketch":
        real = mock_adapter.create_sketch
        mock_adapter.create_sketch = AsyncMock(side_effect=[await real("Top"), refused])
        await mock_adapter.exit_sketch()
    else:
        mock_adapter.add_circle = AsyncMock(return_value=refused)

    reply = await tools["create_spring"]({**SPRING, "ends": "closed_ground"})

    assert reply["status"] == "error"
    assert f"no {fault}" in reply["message"]


async def test_spring_warnings_reach_the_reply(mcp_server, mock_adapter) -> None:
    await mock_adapter.create_part()
    tools = await _tools(mcp_server, mock_adapter)
    helix = mock_adapter.create_helix

    async def left_handed(params: Any) -> AdapterResult[Any]:
        made = await helix(params)
        made.data.update(hand="left", warning="could not be deleted")
        return made

    mock_adapter.create_helix = left_handed
    mock_adapter.get_model_geometry_summary = _volumes(0.0, 100.0)

    reply = await tools["create_spring"](dict(SPRING))

    assert reply["status"] == "success", reply
    assert reply["spring"]["hand_built"] == "left"
    assert "could not be deleted" in reply["warning"]
    assert "built the coil left-handed, not right" in reply["warning"]
    assert "The sweep added 100 mm³ but the wire is" in reply["warning"]


def test_spring_warnings_quiet_cases() -> None:
    spring = {
        "hand": "right",
        "hand_built": None,
        "ends": "closed",
        "wire_volume_mm3": 100.0,
    }

    assert _spring_warnings(spring, {}, {"volume_delta_mm3": 101.0}) == []
    assert _spring_warnings(spring, {}, None) == []
    ground = {**spring, "ends": "closed_ground", "hand_built": "right"}
    assert _spring_warnings(ground, {}, {"volume_delta_mm3": 50.0}) == []


# ---- calculate_spring --------------------------------------------------------------


async def test_the_calculator(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["calculate_spring"](
        {
            "wire_diameter_mm": 1,
            "outer_diameter_mm": 10,
            "active_coils": 6,
            "pitch_mm": 3,
            "deflection_mm": 5,
        }
    )

    assert reply["status"] == "success", reply
    spring = reply["spring"]
    assert spring["rate_n_per_mm"] == 1.9719
    assert spring["free_length_mm"] == 21.0
    assert spring["at_load"]["force_n"] == pytest.approx(9.8594, abs=1e-3)
    assert "warnings" not in spring and "warning" not in reply
    assert reply["message"] == (
        "Rate 1.9719 N/mm, free length 21 mm, solid height 9 mm; 9.8594 N and "
        "262.59 MPa at 5 mm deflection"
    )
    assert isinstance(reply["execution_time"], float)


async def test_the_calculator_warns(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["calculate_spring"](
        {"wire_diameter_mm": 1, "mean_diameter_mm": 2.5, "active_coils": 6}
    )

    assert reply["message"] == "Rate 92 N/mm, solid height 9 mm"
    assert "Spring index 2.50" in reply["warning"]
