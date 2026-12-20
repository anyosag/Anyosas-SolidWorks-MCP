"""``create_helix`` passes through ConnectionPoolAdapter."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.base import HelixParameters
from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


@pytest.mark.asyncio
async def test_the_pool_forwards_create_helix() -> None:
    pool = ConnectionPoolAdapter(
        adapter_factory=lambda: MockSolidWorksAdapter({}), pool_size=1
    )
    await pool.connect()
    await pool.create_part()

    made = await pool.create_helix(
        HelixParameters(diameter_mm=20.0, height_mm=30.0, revolutions=3.0)
    )

    assert made.is_success, made.error
    assert made.data["pitch_mm"] == 10.0
    await pool.disconnect()
