"""The ``linear_travel`` tool: inputs checked, findings in words, warnings."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.analysis import LinearTravelInput, register_analysis_tools

_PIN = [-2.0, -2.0, 0.0, 2.0, 2.0, 10.0]
_TOP = [-5.0, -5.0, 25.0, 5.0, 5.0, 30.0]


@pytest.fixture
async def tools(mock_config: Any) -> tuple[MockSolidWorksAdapter, dict[str, Any]]:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    adapter.part_bodies_mm = {"Pin": _PIN, "Top": _TOP}
    await adapter.create_part()
    mcp = FastMCP("linear-travel")
    await register_analysis_tools(mcp, adapter, mock_config)
    return adapter, {tool.name: tool.fn for tool in await mcp.list_tools()}


def _answer(adapter: MockSolidWorksAdapter, **data: Any) -> AsyncMock:
    mock = AsyncMock(
        return_value=AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)
    )
    adapter.linear_travel = mock  # type: ignore[method-assign]
    return mock


async def test_a_pin_slid_into_a_stop(tools) -> None:
    _adapter, tool = tools

    reply = await tool["linear_travel"]({"moving": "Pin", "axis": "z"})

    assert reply["status"] == "success", reply
    assert reply["message"] == (
        "Sliding Pin along [0.0, 0.0, 1.0]: + way hits Top at 15.0078 mm, - way "
        "free to -50 mm; free travel 65 mm; at the start 15 mm from Top"
    )
    assert reply["data"]["positive"]["hit"]["face"]["kind"] == "plane"
    assert "warning" not in reply


async def test_the_inputs_reach_the_adapter(tools) -> None:
    adapter, tool = tools
    mock = _answer(adapter, positive={"to_mm": 30.0}, negative={"to_mm": 0.0})

    await tool["linear_travel"](
        {
            "moving": " plunger-1 ",
            "axis": [0, 0, 2],
            "axis_frame": "moving",
            "others": [" cap-1 ", "base-1"],
            "range_mm": [0, 30],
            "step_mm": 0.5,
            "tolerance_mm": 0.005,
        }
    )

    mock.assert_awaited_once_with(
        "plunger-1", [0.0, 0.0, 1.0], ["cap-1", "base-1"], "moving", [0, 30], 0.5, 0.005
    )


async def test_overlaps_skips_and_what_was_not_put_back(tools) -> None:
    adapter, tool = tools
    _answer(
        adapter,
        direction=[0.0, 0.0, 1.0],
        positive={"to_mm": 20.0, "first_contact_mm": None},
        negative={"to_mm": 0.0},
        free_travel_mm=20.0,
        left_out=[{"other": "seal-1", "overlap_mm3": 12.5}],
        clearance_measured=False,
        skipped=[{"name": "sketch-1", "why": "no solid body"}],
        restored=False,
        mates=2,
    )

    reply = await tool["linear_travel"]({"moving": "a", "axis": "z", "step_mm": 2})

    assert reply["message"] == (
        "Sliding a along [0.0, 0.0, 1.0]: + way free to 20 mm; free travel 20 mm"
    )
    warning = reply["warning"]
    assert "Left out, as a already overlaps them where it is: seal-1 (12.5 mm³)" in (
        warning
    )
    assert "found only contacts (overlaps)" in warning
    assert "Not checked: sketch-1 (no solid body)." in warning
    assert "a could not be put back where it was" in warning
    assert "a has 2 mate(s), and it was slid regardless" in warning
    assert "A wall thinner than step_mm (2 mm)" in warning


async def test_a_part_that_overlaps_everything(tools) -> None:
    adapter, tool = tools
    _answer(
        adapter,
        interfering_at_start=True,
        left_out=[{"other": "b", "overlap_mm3": 3.0}],
        restored=True,
    )

    reply = await tool["linear_travel"]({"moving": "a", "axis": "y"})

    assert reply["message"] == (
        "a already overlaps b (3.0 mm³) where it is, so nothing was slid"
    )
    assert "Clear the overlap first" in reply["warning"]


async def test_many_skipped_are_counted(tools) -> None:
    adapter, tool = tools
    _answer(
        adapter,
        interfering_at_start=True,
        skipped=[{"name": f"c-{k}", "why": "hidden"} for k in range(6)],
    )

    reply = await tool["linear_travel"]({"moving": "a", "axis": "y"})

    assert "a already overlaps everything named" in reply["message"]
    assert "c-3 (hidden) and 2 more." in reply["warning"]


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"moving": " ", "axis": "z"}, "required"),
        ({"moving": "a", "axis": "w"}, "not 'w'"),
        ({"moving": "a", "axis": "z", "others": ["b", " b"]}, "repeated"),
        ({"moving": "a", "axis": "z", "others": ["a"]}, "must not hold moving"),
        ({"moving": "a", "axis": "z", "range_mm": [5, 9]}, "at most 0"),
        ({"moving": "a", "axis": "z", "tolerance_mm": 2}, "tolerance_mm"),
    ],
)
def test_bad_inputs_are_refused(payload: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        LinearTravelInput(**payload)


async def test_an_adapter_without_it(mock_config) -> None:
    class _Bare:
        pass

    mcp = FastMCP("bare")
    await register_analysis_tools(mcp, _Bare(), mock_config)  # type: ignore[arg-type]
    fn = next(t.fn for t in await mcp.list_tools() if t.name == "linear_travel")

    reply = await fn({"moving": "a", "axis": "z"})

    assert reply["status"] == "error"
    assert reply["error_type"] == "not_supported"
