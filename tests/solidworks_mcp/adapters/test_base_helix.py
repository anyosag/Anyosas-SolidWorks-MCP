"""The base adapter's ``create_helix`` default reports a missing capability."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.base import (
    HelixParameters,
    SolidWorksAdapter,
    SweepParameters,
)
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


@pytest.mark.asyncio
async def test_base_default_says_the_adapter_lacks_it() -> None:
    result = await SolidWorksAdapter.create_helix(
        MockSolidWorksAdapter({}), HelixParameters(diameter_mm=10.0, pitch_mm=1.0)
    )

    assert not result.is_success
    assert result.error == "create_helix is not implemented by this adapter"


def test_parameter_defaults() -> None:
    helix = HelixParameters(diameter_mm=10.0)

    assert helix.plane == "Top"
    assert helix.center_mm == [0.0, 0.0]
    assert helix.hand is None and helix.regions is None
    assert SweepParameters(path="P").circular_profile_diameter is None
