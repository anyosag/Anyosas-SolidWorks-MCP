"""The ``enclosed_volume`` tool: inputs checked, cavities in words, warnings."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.analysis import EnclosedVolumeInput, register_analysis_tools

_PLATES = [
    [-1.0, -1.0, -1.0, 11.0, 11.0, 0.0],
    [-1.0, -1.0, 10.0, 11.0, 11.0, 11.0],
    [-1.0, -1.0, 0.0, 0.0, 11.0, 10.0],
    [10.0, -1.0, 0.0, 11.0, 11.0, 10.0],
    [0.0, -1.0, 0.0, 10.0, 0.0, 10.0],
    [0.0, 10.0, 0.0, 10.0, 11.0, 10.0],
]


@pytest.fixture
async def tools(mock_config: Any) -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    adapter.part_bodies_mm = {f"P{k}": box for k, box in enumerate(_PLATES)}
    await adapter.create_part()
    mcp = FastMCP("enclosed-volume")
    await register_analysis_tools(mcp, adapter, mock_config)
    return adapter, {tool.name: tool.fn for tool in await mcp.list_tools()}


def _answer(adapter: MockSolidWorksAdapter, **data: Any) -> AsyncMock:
    mock = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)
    )
    adapter.enclosed_volume = mock  # type: ignore[method-assign]
    return mock


async def test_six_plates_close_a_cube(tools) -> None:
    _adapter, tool = tools

    reply = await tool["enclosed_volume"]()

    assert reply["status"] == "success", reply
    assert reply["message"] == (
        "1 closed cavity between P0, P1, P2, P3 and 2 more: 1000 mm³ (1 ml), "
        "centred at [5.0, 5.0, 5.0] mm"
    )
    assert "warning" not in reply


async def test_the_inputs_reach_the_adapter(tools) -> None:
    adapter, tool = tools
    mock = _answer(adapter, closed=False)

    await tool["enclosed_volume"](
        {
            "components": [" cup-1 ", "lid-1"],
            "box_mm": [0, 0, 0, 10, 10, 10],
            "min_volume_mm3": 1,
        }
    )

    mock.assert_awaited_once_with(["cup-1", "lid-1"], [0, 0, 0, 10, 10, 10], 1.0)


async def test_two_cavities_and_slivers(tools) -> None:
    adapter, tool = tools
    _answer(
        adapter,
        components=["cup-1", "lid-1"],
        closed=True,
        cavity_count=2,
        total_mm3=300.0,
        total_ml=0.3,
        cavities=[{"volume_mm3": 200.0, "centre_mm": [1.0, 2.0, 3.0]}],
        ignored={"count": 3, "volume_mm3": 0.004},
    )

    reply = await tool["enclosed_volume"]({})

    assert reply["message"] == (
        "2 closed cavities between cup-1, lid-1: 300 mm³ (0.3 ml); the largest "
        "200 mm³ at [1.0, 2.0, 3.0] mm"
    )
    assert "3 piece(s) under min_volume_mm3, 0.004 mm³ in all" in reply["warning"]


async def test_a_leak(tools) -> None:
    adapter, tool = tools
    _answer(
        adapter,
        components=["cup-1"],
        closed=False,
        skipped=[{"name": "cover-1", "why": "hidden"}],
    )

    reply = await tool["enclosed_volume"]({})

    assert reply["message"] == (
        "No closed cavity between cup-1: the space they bound is open, or they "
        "enclose nothing"
    )
    assert "it leaks" in reply["warning"]
    assert "Not included: cover-1 (hidden)." in reply["warning"]


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"components": ["a", "a "]}, "repeated"),
        ({"components": [""]}, "blank"),
        ({"box_mm": [0, 0, 0, 1, 0, 1]}, "no volume"),
    ],
)
def test_bad_inputs_are_refused(payload: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        EnclosedVolumeInput(**payload)


async def test_an_adapter_without_it(mock_config) -> None:
    class _Bare:
        pass

    mcp = FastMCP("bare")
    await register_analysis_tools(mcp, _Bare(), mock_config)  # type: ignore[arg-type]
    fn = next(t.fn for t in await mcp.list_tools() if t.name == "enclosed_volume")

    reply = await fn({})

    assert reply["status"] == "error"
    assert reply["error_type"] == "not_supported"
