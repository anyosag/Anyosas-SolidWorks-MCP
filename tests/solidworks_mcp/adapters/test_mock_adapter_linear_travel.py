"""The mock's linear_travel: the real search, on each body's or component's box."""

from __future__ import annotations

from typing import Any

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter

_PIN = [-2.0, -2.0, 0.0, 2.0, 2.0, 10.0]
_TOP = [-5.0, -5.0, 25.0, 5.0, 5.0, 30.0]
_BOTTOM = [-5.0, -5.0, -12.0, 5.0, 5.0, -8.0]
_Z = [0.0, 0.0, 1.0]


async def _part() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    adapter.part_bodies_mm = {"Pin": _PIN, "Top": _TOP, "Bottom": _BOTTOM}
    await adapter.create_part()
    return adapter


async def _assembly(*boxes: Any) -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    for k, box in enumerate(boxes or (_PIN, _TOP, _BOTTOM)):
        await adapter.insert_component(f"C:/parts/p{k}.sldprt")
        adapter.component_boxes_mm[f"component-{k + 1}"] = box
    return adapter


async def test_a_pin_slides_between_two_bodies() -> None:
    adapter = await _part()

    result = await adapter.linear_travel("Pin", _Z)

    assert result.is_success, result.error
    data = result.data
    assert data["kind"] == "bodies" and data["others"] == ["Top", "Bottom"]
    assert data["positive"]["first_contact_mm"] == pytest.approx(15.0, abs=0.01)
    assert data["negative"]["hit"]["other"] == "Bottom"
    assert "restored" not in data


async def test_a_component_slides_from_where_it_is_placed() -> None:
    adapter = await _assembly()
    adapter._component_transforms["component-1"]["origin_mm"] = [0.0, 0.0, 5.0]

    result = await adapter.linear_travel("component-1", _Z, None, "assembly", [0, 40])

    assert result.is_success, result.error
    data = result.data
    assert data["kind"] == "components"
    assert data["positive"]["first_contact_mm"] == pytest.approx(10.0, abs=0.01)
    assert data["restored"] is True and data["mates"] == 0
    assert data["axis_frame"] == "assembly" and data["skipped"] == []


async def test_the_direction_in_the_components_own_axes() -> None:
    adapter = await _assembly(_PIN, [30.0, -5.0, 0.0, 35.0, 5.0, 10.0])
    # Its part's Z points along the assembly's X.
    adapter._component_transforms["component-1"]["rotation"] = [
        [0.0, 0.0, -1.0],
        [0.0, 1.0, 0.0],
        [1.0, 0.0, 0.0],
    ]

    result = await adapter.linear_travel("component-1", _Z, None, "moving", [0, 50])

    assert result.data["direction"] == pytest.approx([1.0, 0.0, 0.0])
    assert result.data["positive"]["hit"]["other"] == "component-2"


async def test_hidden_and_bodiless_components_are_passed_over() -> None:
    adapter = await _assembly(_PIN, _TOP, _BOTTOM, _TOP)
    await adapter.set_component_visibility(["component-4"], False)
    adapter.component_boxes_mm["component-3"] = None

    result = await adapter.linear_travel("component-1", _Z)

    assert result.data["others"] == ["component-2"]
    assert result.data["skipped"] == [
        {"name": "component-3", "why": "no solid body"},
        {"name": "component-4", "why": "hidden"},
    ]


@pytest.mark.parametrize(
    ("moving", "others", "span", "fragment"),
    [
        ("Pin", ["Pin"], None, "leave it out of others"),
        ("Pin", None, [5, 10], "at most 0"),
        ("Pin", ["Ghost"], None, "Body(ies) not found: Ghost"),
        ("Rod", None, None, "Body(ies) not found: Rod"),
    ],
)
async def test_a_part_slide_that_cannot_run(
    moving: str, others: list[str] | None, span: list[float] | None, fragment: str
) -> None:
    adapter = await _part()

    result = await adapter.linear_travel(moving, _Z, others, "assembly", span)

    assert fragment in (result.error or "")


async def test_an_assembly_slide_that_cannot_run() -> None:
    adapter = await _assembly()
    missing = await adapter.linear_travel("component-1", _Z, ["ghost-1"])
    adapter.component_boxes_mm["component-2"] = None
    empty = await adapter.linear_travel("component-1", _Z, ["component-2"])
    adapter.component_boxes_mm["component-1"] = None
    no_body = await adapter.linear_travel("component-1", _Z, ["component-3"])
    alone = await _assembly(_PIN)
    nothing = await alone.linear_travel("component-1", _Z)

    assert "Component(s) not found: ghost-1" in (missing.error or "")
    assert "other 'component-2' holds no solid body" in (empty.error or "")
    assert "moving 'component-1' holds no solid body" in (no_body.error or "")
    assert "nothing to slide it against" in (nothing.error or "")


async def test_a_slide_needs_a_part_or_an_assembly() -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    nothing = await adapter.linear_travel("a", _Z)
    await adapter.create_drawing()
    drawing = await adapter.linear_travel("a", _Z)

    assert nothing.error == "No active model"
    assert "(active document is drawing)" in (drawing.error or "")
