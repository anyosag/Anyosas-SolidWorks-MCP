"""The mock adapter's helix and circular sweep mirror the live checks and payload."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.base import HelixParameters, SweepParameters
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.error_classifier import ErrorClassifier


@pytest.fixture
async def mock() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    return adapter


async def _names(mock: MockSolidWorksAdapter) -> list[str]:
    return [f["name"] for f in (await mock.list_features()).data]


async def test_a_helix_has_a_sketch_and_no_curve_reads(mock) -> None:
    made = await mock.create_helix(
        HelixParameters(diameter_mm=20.0, pitch_mm=5.0, revolutions=4.0, hand="left")
    )

    assert made.is_success, made.error
    data = made.data
    assert data["name"] == "Helix/Spiral1"
    assert data["plane"] == "Top Plane"
    assert (data["pitch_mm"], data["height_mm"], data["revolutions"]) == (5, 20, 4)
    assert data["clockwise"] is True
    assert data["axis"] == {"point_mm": [0.0, 0.0, 0.0], "normal": [0.0, 1.0, 0.0]}
    assert data["start_mm"] is None and data["end_mm"] is None
    assert data["hand"] is None
    assert "Helix/Spiral1" in await _names(mock)


async def test_a_variable_helix_and_its_deletion(mock) -> None:
    rows = [[0, 0], [1, 1.0], [4, 10.0]]
    made = await mock.create_helix(
        HelixParameters(diameter_mm=9.0, regions=rows, first_pitch_mm=1.0)
    )

    assert made.data["kind"] == "variable"
    assert made.data["regions"] == rows
    assert made.data["first_pitch_mm"] == 1.0
    removed = await mock.delete_feature("Helix/Spiral1", delete_absorbed=True)
    assert removed.data["removed_features"] == ["Helix/Spiral1", made.data["sketch"]]


async def test_mock_helix_refusals(mock) -> None:
    bad = await mock.create_helix(HelixParameters(diameter_mm=20.0, pitch_mm=5.0))
    assert ErrorClassifier().classify(bad.error).error_type == "invalid_input"

    missing = await mock.create_helix(
        HelixParameters(plane="Plane9", diameter_mm=20.0, pitch_mm=5.0, revolutions=1)
    )
    assert "Plane 'Plane9' not found" in missing.error

    await mock.create_assembly()
    assembly = await mock.create_helix(
        HelixParameters(diameter_mm=20.0, pitch_mm=5.0, revolutions=1)
    )
    assert assembly.error == "create_helix needs an active part document"


async def test_a_circular_sweep_records_its_circle(mock) -> None:
    swept = await mock.create_sweep(
        SweepParameters(path="Helix/Spiral1", circular_profile_diameter=1.2)
    )
    plain = await mock.create_sweep(SweepParameters(path="Sketch2"))
    refused = await mock.create_sweep(
        SweepParameters(path="Helix/Spiral1", circular_profile_diameter=-1.0)
    )

    assert swept.data.parameters["circular_profile_diameter"] == 1.2
    assert "circular_profile_diameter" not in plain.data.parameters
    assert refused.error.startswith("Invalid request: circular_profile_diameter")
