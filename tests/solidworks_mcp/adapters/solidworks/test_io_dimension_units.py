"""``get_dimension`` and ``set_dimension`` use the dimension's own unit.

From the Cellvis dish rack: ``set_dimension`` took every value as millimetres,
so a circular pattern's instance count of 2 was written as 0.002 and its
180-degree spacing as 0.18 rad, and the pattern failed to rebuild. The unit
now follows ``IDimension.GetType()``: mm for a length, degrees for an angle,
the number itself for a count.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import io
from solidworks_mcp.adapters.solidworks.io import SolidWorksIOMixin

LENGTH, ANGLE, COUNT = 0, 1, 2


class _Dimension:
    """An ``IDimension`` whose ``SystemValue`` SolidWorks may refuse to change.

    ``value`` is its ``Value`` in the document's units; None leaves ``Value``
    unreadable, as the fakes before it were.
    """

    def __init__(
        self,
        kind: int | None,
        system_value: float,
        keeps: bool = False,
        value: float | None = None,
    ):
        self.kind = kind
        self._value = system_value
        self._document_value = value
        self.keeps = keeps
        self.written: list[float] = []

    def GetType(self) -> int:  # noqa: N802 - COM name
        if self.kind is None:
            raise AttributeError("GetType")
        return self.kind

    @property
    def Value(self) -> float:  # noqa: N802 - COM name
        if self._document_value is None:
            raise AttributeError("Value")
        return self._document_value

    @property
    def SystemValue(self) -> float:  # noqa: N802 - COM name
        return self._value

    @SystemValue.setter
    def SystemValue(self, value: float) -> None:  # noqa: N802 - COM name
        self.written.append(value)
        if not self.keeps:
            self._value = value


class _Extension:
    """``IModelDocExtension`` with the document's ``swUnitsLinear`` (None: unread)."""

    def __init__(self, length_unit: int | None) -> None:
        self.length_unit = length_unit

    def GetUserPreferenceInteger(self, which: int, _option: int) -> int:  # noqa: N802
        assert which == 47  # swUnitsLinear
        if self.length_unit is None:
            raise AttributeError("GetUserPreferenceInteger")
        return self.length_unit


MM, METRE, INCH = 0, 2, 3  # swLengthUnit_e


class _Model:
    def __init__(self, dimension: Any, length_unit: int | None = MM) -> None:
        self.dimension = dimension
        self.rebuilds = 0
        self.Extension = _Extension(length_unit)

    def Parameter(self, _name: str) -> Any:  # noqa: N802 - COM name
        return self.dimension

    def EditRebuild3(self) -> bool:  # noqa: N802 - COM name
        self.rebuilds += 1
        return True


class _Harness(SolidWorksIOMixin):
    def __init__(self, dimension: Any, length_unit: int | None = MM) -> None:
        self.currentModel = _Model(dimension, length_unit)

    def _attempt(self, callback: Any, default: Any = None) -> Any:
        try:
            return callback()
        except Exception:
            return default

    def _handle_com_operation(self, _name: str, callback: Any) -> AdapterResult[Any]:
        try:
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=callback())
        except Exception as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))


@pytest.mark.parametrize(
    ("kind", "system_value", "expected"),
    [
        (LENGTH, 0.015, {"value": 15.0, "units": "mm", "kind": "length"}),
        (ANGLE, math.pi, {"value": 180.0, "units": "deg", "kind": "angle"}),
        (COUNT, 6.0, {"value": 6.0, "units": "count", "kind": "count"}),
        (7, 0.002, {"value": 2.0, "units": "mm", "kind": "length"}),
        (None, 0.002, {"value": 2.0, "units": "mm", "kind": "length"}),
    ],
)
async def test_a_dimension_is_read_in_its_own_unit(
    kind: int | None, system_value: float, expected: dict[str, Any]
) -> None:
    result = await _Harness(_Dimension(kind, system_value)).get_dimension("D1@X")

    assert result.is_success, result.error
    assert result.data == expected


@pytest.mark.parametrize(
    ("kind", "before", "value", "written", "reply"),
    [
        (COUNT, 6.0, 2, 2.0, (6.0, 2.0, "count", "count")),
        (ANGLE, math.pi / 3, 180, math.pi, (60.0, 180.0, "deg", "angle")),
        (LENGTH, 0.015, 20, 0.02, (15.0, 20.0, "mm", "length")),
    ],
)
async def test_a_dimension_is_written_in_its_own_unit(
    kind: int, before: float, value: float, written: float, reply: tuple
) -> None:
    dimension = _Dimension(kind, before)

    result = await _Harness(dimension).set_dimension("D1@CirPattern1", value)

    assert result.is_success, result.error
    assert dimension.written == [pytest.approx(written)]
    data = result.data or {}
    assert (data["old_value"], data["new_value"], data["units"], data["kind"]) == (
        pytest.approx(reply[0]),
        pytest.approx(reply[1]),
        reply[2],
        reply[3],
    )


async def test_a_count_must_be_a_whole_number() -> None:
    dimension = _Dimension(COUNT, 6.0)
    harness = _Harness(dimension)

    result = await harness.set_dimension("D1@CirPattern1", 2.5)

    assert result.is_error
    assert "'D1@CirPattern1' is a count" in (result.error or "")
    assert "not 2.5" in (result.error or "")
    assert dimension.written == []
    assert harness.currentModel.rebuilds == 0


async def test_a_value_solidworks_does_not_take_is_an_error() -> None:
    """A driven dimension, or one an equation sets, keeps its value."""
    dimension = _Dimension(ANGLE, math.pi / 2, keeps=True)

    result = await _Harness(dimension).set_dimension("D2@CirPattern1", 180)

    assert result.is_error
    assert "SolidWorks kept dimension 'D2@CirPattern1' at 90 deg, not 180" in (
        result.error or ""
    )


class _Unreadable:
    """A dimension whose value can be written but not read back."""

    def __init__(self) -> None:
        self.written: list[float] = []

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "SystemValue":
            self.written.append(value)
        object.__setattr__(self, name, value)

    def __getattribute__(self, name: str) -> Any:
        if name == "SystemValue":
            raise AttributeError(name)
        return object.__getattribute__(self, name)


async def test_a_value_that_cannot_be_read_back_reports_what_was_written() -> None:
    dimension = _Unreadable()

    result = await _Harness(dimension).set_dimension("D1@Sketch1", 12.5)

    assert result.is_success, result.error
    assert dimension.written == [pytest.approx(0.0125)]
    assert result.data == {
        "old_value": None,
        "new_value": pytest.approx(12.5),
        "units": "mm",
        "kind": "length",
    }


def test_system_values_in_the_tools_units() -> None:
    assert io.from_system_value(2.0000000001, "count", 1.0) == 2.0
    assert io.from_system_value(math.pi / 4, "angle", math.pi / 180) == 45.0
    assert io.from_system_value(0.0254, "length", 0.001) == 25.4
    assert io.from_system_value(2.25, "number", 1.0) == 2.25


UNKNOWN = -1  # swDimensionParamTypeUnknown


@pytest.mark.parametrize(
    ("kind", "system_value", "value", "length_unit", "expected"),
    [
        # GlauCO: a SweepThread's D5, 3 revolutions, read as 3000 mm.
        (UNKNOWN, 3.0, 3.0, MM, {"value": 3.0, "units": None, "kind": "number"}),
        (LENGTH, 2.25, 2.25, MM, {"value": 2.25, "units": None, "kind": "number"}),
        (None, 2.0, 2.0, MM, {"value": 2.0, "units": None, "kind": "number"}),
        # A length in a metre part reads the same in both values.
        (LENGTH, 0.5, 0.5, METRE, {"value": 500.0, "units": "mm", "kind": "length"}),
        # The document's unit unread, a zero, or a real length: a length.
        (UNKNOWN, 3.0, 3.0, None, {"value": 3000.0, "units": "mm", "kind": "length"}),
        (LENGTH, 0.003, 3.0, MM, {"value": 3.0, "units": "mm", "kind": "length"}),
        # A zero reads 0 in both, whatever it measures: no evidence, so it
        # keeps its named kind, a length by default (live: two thread angles
        # at 0, 2026-12-19).
        (UNKNOWN, 0.0, 0.0, MM, {"value": 0.0, "units": "mm", "kind": "length"}),
        (LENGTH, 0.0, 0.0, MM, {"value": 0.0, "units": "mm", "kind": "length"}),
        (LENGTH, -0.0, 0.0, INCH, {"value": 0.0, "units": "mm", "kind": "length"}),
        (ANGLE, 0.0, 0.0, MM, {"value": 0.0, "units": "deg", "kind": "angle"}),
        # An inch part (the live probe's): 1.5 mm reads 0.0591 in; a number
        # still reads the same in both.
        (LENGTH, 0.0015, 0.0591, INCH, {"value": 1.5, "units": "mm", "kind": "length"}),
        (UNKNOWN, 2.25, 2.25, INCH, {"value": 2.25, "units": None, "kind": "number"}),
        # An angle or a count is never asked further.
        (ANGLE, 1.0, 1.0, MM, {"value": 57.29578, "units": "deg", "kind": "angle"}),
        (COUNT, 4.0, 4.0, MM, {"value": 4.0, "units": "count", "kind": "count"}),
    ],
)
async def test_a_number_with_no_unit_is_not_read_as_millimetres(
    kind: int | None,
    system_value: float,
    value: float,
    length_unit: int | None,
    expected: dict[str, Any],
) -> None:
    dimension = _Dimension(kind, system_value, value=value)

    result = await _Harness(dimension, length_unit).get_dimension("D5@SweepThread1")

    assert result.is_success, result.error
    assert result.data == pytest.approx(expected) if kind == ANGLE else expected


async def test_a_number_is_written_as_itself_and_named_without_a_unit() -> None:
    turns = _Dimension(UNKNOWN, 3.0, value=3.0)

    result = await _Harness(turns).set_dimension("D5@SweepThread1", 2.25)

    assert result.is_success, result.error
    assert turns.written == [2.25]
    assert result.data == {
        "old_value": 3.0,
        "new_value": 2.25,
        "units": None,
        "kind": "number",
    }

    kept = _Dimension(UNKNOWN, 3.0, keeps=True, value=3.0)
    refused = await _Harness(kept).set_dimension("D5@SweepThread1", 4)
    assert "kept dimension 'D5@SweepThread1' at 3, not 4:" in (refused.error or "")


class _Display:
    """An ``IDisplayDimension`` of a ``swDimensionType_e``."""

    def __init__(self, shape: int) -> None:
        self.shape = shape

    def GetType(self) -> int:  # noqa: N802 - COM name
        return self.shape


@pytest.mark.parametrize(
    ("kind", "shape", "values", "expected"),
    [
        (UNKNOWN, 3, (0.5, 500.0), "angle"),  # swAngularDimension
        (UNKNOWN, 16, (0.5, 500.0), "angle"),  # swAngularOrdinateDimension
        (UNKNOWN, 2, (0.5, 500.0), "length"),  # swLinearDimension
        (LENGTH, 3, (0.5, 500.0), "length"),  # GetType names it: display not asked
        (UNKNOWN, 3, (0.0, 0.0), "angle"),  # an angle at 0 stays an angle
        (UNKNOWN, 13, (0.0, 0.0), "length"),  # a zero says nothing more
    ],
)
def test_an_unnamed_type_takes_an_angle_from_its_display_dimension(
    kind: int, shape: int, values: tuple[float, float], expected: str
) -> None:
    harness = _Harness(None)
    system, value = values

    found = io.dimension_kind(
        harness, _Dimension(kind, system, value=value), _Display(shape)
    )

    assert found[0] == expected
