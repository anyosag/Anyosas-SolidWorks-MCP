"""The mock's ``replace_component``: the file and name change, the place and state stay."""

from __future__ import annotations

from pathlib import Path

import pytest

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


@pytest.fixture
async def mock() -> MockSolidWorksAdapter:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_assembly()
    await adapter.insert_component("C:/parts/base.sldprt")
    await adapter.insert_component("C:/parts/Part1.sldprt", x=50.0)
    await adapter.add_mate("component-1", "component-2")
    return adapter


def _file(folder: Path, name: str) -> str:
    path = folder / name
    path.write_bytes(b"")
    return str(path)


async def test_a_placeholder_becomes_the_pump(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.set_component_visibility(["component-2"], False)
    pump = _file(tmp_path, "pump.SLDASM")

    result = await mock.replace_component("component-2", pump)

    assert result.is_success, result.error
    data = result.data
    assert data["replaced"] == ["component-2"]
    assert data["new_components"] == ["pump-1"]
    assert data["component"]["file_path"] == pump
    assert data["component"]["placement"]["origin_mm"] == [50.0, 0.0, 0.0]
    assert data["component"]["placement"]["fixed"] is False
    assert data["mate_errors"] == [] and data["saved"] is False
    assert (await mock.list_components()).data == ["component-1", "pump-1"]
    assert mock._component_visibility == {"pump-1": False}
    assert mock._mates[0]["components"] == ["component-1", "pump-1"]


async def test_every_instance_and_a_unique_name(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    await mock.insert_component("C:/parts/Part1.sldprt")
    pump = _file(tmp_path, "pump.SLDASM")
    await mock.replace_component("component-1", pump)

    result = await mock.replace_component(
        "component-2", pump, configuration="Short", all_instances=True
    )

    assert result.data["replaced"] == ["component-2", "component-3"]
    assert result.data["new_components"] == ["pump-2", "pump-3"]
    assert result.data["component"]["configuration"] == "Short"


async def test_injected_mate_errors_say_which_are_new(
    mock: MockSolidWorksAdapter, tmp_path: Path
) -> None:
    mock.injected_mate_errors = [
        {"mate": "Concentric1", "type": "MateConcentric", "code": 43},
        {"mate": "Distance1", "type": "MateDistanceDim", "code": 46, "before": True},
    ]

    result = await mock.replace_component("component-2", _file(tmp_path, "b.SLDPRT"))

    assert [(e["mate"], e["new"]) for e in result.data["mate_errors"]] == [
        ("Concentric1", True),
        ("Distance1", False),
    ]


async def test_refusals(mock: MockSolidWorksAdapter, tmp_path: Path) -> None:
    good = _file(tmp_path, "b.SLDPRT")
    cases = [
        (("a-1/b-1", good), "inside the sub-assembly a-1"),
        (("component-2", str(tmp_path / "b.step")), "must be a .sldprt or .sldasm"),
        (("component-2", str(tmp_path / "none.SLDPRT")), "Component file not found"),
        (("lid-1", good), "Component(s) not found: lid-1"),
        (("component-2", _file(tmp_path, "x__refuse__.SLDPRT")), "did not replace"),
    ]
    for args, words in cases:
        result = await mock.replace_component(*args)
        assert words in (result.error or ""), args
    first = await mock.replace_component("component-2", good)
    again = await mock.replace_component("b-1", good)
    assert first.is_success
    assert "already uses b.SLDPRT" in (again.error or "")
    await mock.create_part()
    part = await mock.replace_component("b-1", good)
    assert "requires an assembly document" in (part.error or "")
