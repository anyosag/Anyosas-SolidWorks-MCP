"""The compression-spring formulas and the coil ``create_spring`` models."""

from __future__ import annotations

import math

import pytest

from solidworks_mcp.utils import spring_design as sd


@pytest.mark.parametrize(
    ("ends", "total", "free", "solid", "pitch"),
    [
        # d = 1, p = 3, N_a = 6 (Shigley Table 10-1).
        ("plain", 6.0, 19.0, 7.0, 3.0),
        ("closed", 8.0, 21.0, 9.0, 3.0),
        ("closed_ground", 8.0, 20.0, 8.0, 3.0),
    ],
)
def test_end_types_follow_the_table(ends, total, free, solid, pitch) -> None:
    assert sd.total_coils(6.0, ends) == total
    assert sd.free_length(3.0, 6.0, 1.0, ends) == pytest.approx(free)
    assert sd.solid_height(6.0, 1.0, ends) == pytest.approx(solid)
    assert sd.pitch_for(free, 6.0, 1.0, ends) == pytest.approx(pitch)


def test_an_unknown_end_type_is_refused() -> None:
    with pytest.raises(ValueError, match="Invalid request: ends 'squared'"):
        sd.total_coils(6.0, "squared")


def test_rate_index_wahl_and_stress() -> None:
    rate = sd.spring_rate(69.0, 1.0, 9.0, 6.0)
    assert rate == pytest.approx(69000.0 / (8 * 729 * 6))
    assert sd.wahl_factor(9.0) == pytest.approx(35 / 32 + 0.615 / 9)
    stress = sd.shear_stress(10.0, 1.0, 9.0)
    assert stress == pytest.approx(sd.wahl_factor(9.0) * 8 * 10 * 9 / math.pi)


@pytest.mark.parametrize(
    ("wire", "mean", "active", "words"),
    [
        (0.0, 9.0, 6.0, "must be positive"),
        (1.0, 1.0, 6.0, "must exceed the wire"),
        (1.0, 9.0, 0.5, "under one coil"),
    ],
)
def test_a_coil_that_cannot_exist_is_refused(wire, mean, active, words) -> None:
    with pytest.raises(ValueError, match=words):
        sd.check_coil(wire, mean, active)


def test_plain_coil_rows_are_one_region() -> None:
    assert sd.coil_rows(1.0, 3.0, 6.0, "plain") == [[0.0, 0.0], [6.0, 18.0]]


def test_closed_coil_rows_give_the_tables_free_length() -> None:
    rows = sd.coil_rows(1.0, 3.0, 6.0, "closed")

    assert rows == [
        [0.0, 0.0],
        [0.75, 0.75],
        [1.25, 1.75],
        [6.75, 18.25],
        [7.25, 19.25],
        [8.0, 20.0],
    ]
    # Total turns N_a + 2; centreline height p N_a + 2 d, so with the wire's
    # thickness the free length is p N_a + 3 d.
    assert rows[-1][0] == sd.total_coils(6.0, "closed")
    assert rows[-1][1] + 1.0 == sd.free_length(3.0, 6.0, 1.0, "closed")
    # Ground ends are cut at the centreline's ends: p N_a + 2 d.
    assert rows[-1][1] == sd.free_length(3.0, 6.0, 1.0, "closed_ground")


def test_closed_rows_pitch_is_the_wire_then_the_pitch_then_the_wire() -> None:
    rows = sd.coil_rows(1.0, 3.0, 6.0, "closed")

    assert sd.row_pitches(rows, 1.0) == pytest.approx([1, 1, 3, 3, 1, 1])


def test_one_active_coil_keeps_its_rows_climbing() -> None:
    rows = sd.coil_rows(1.0, 3.0, 1.0, "closed")

    turns = [row[0] for row in rows]
    assert turns == sorted(set(turns))
    assert rows[-1] == [3.0, pytest.approx(5.0)]


def test_half_an_active_coil_has_no_constant_pitch_region() -> None:
    rows = sd.coil_rows(1.0, 3.0, 0.5, "closed")

    assert [row[0] for row in rows] == [0.0, 0.75, 1.25, 1.75, 2.5]


def test_centreline_length_of_a_plain_coil_is_exact() -> None:
    rows = sd.coil_rows(1.0, 3.0, 6.0, "plain")

    length = sd.centreline_length(rows, 3.0, 9.0)

    assert length == pytest.approx(6 * math.hypot(math.pi * 9.0, 3.0))


def test_centreline_length_of_a_closed_coil() -> None:
    rows = sd.coil_rows(1.0, 3.0, 6.0, "closed")

    length = sd.centreline_length(rows, 1.0, 9.0)

    # Between eight turns at the wire's pitch and eight at the active pitch.
    assert 8 * math.hypot(math.pi * 9, 1) < length < 8 * math.hypot(math.pi * 9, 3)


def test_design_from_a_pitch_with_a_deflection() -> None:
    spring = sd.design(1.0, 9.0, 6.0, "closed", pitch=3.0, deflection=5.0)

    rate = sd.spring_rate(69.0, 1.0, 9.0, 6.0)
    assert spring["rate_n_per_mm"] == pytest.approx(rate, abs=1e-4)
    assert spring["free_length_mm"] == 21.0
    assert spring["solid_height_mm"] == 9.0
    assert spring["outer_diameter_mm"] == 10.0
    assert spring["inner_diameter_mm"] == 8.0
    assert spring["at_solid"]["deflection_mm"] == 12.0
    assert spring["at_solid"]["length_mm"] == 9.0
    assert spring["at_load"]["force_n"] == pytest.approx(5 * rate, abs=1e-4)
    assert spring["at_load"]["length_mm"] == 16.0
    assert spring["warnings"] == []


def test_design_from_a_free_length_with_a_working_length() -> None:
    spring = sd.design(
        1.0, 9.0, 6.0, "closed_ground", 79.3, length=20.0, working_length=15.0
    )

    assert spring["pitch_mm"] == pytest.approx(3.0)
    assert spring["at_load"]["deflection_mm"] == 5.0
    assert spring["shear_modulus_gpa"] == 79.3


def test_design_from_a_force_without_lengths() -> None:
    spring = sd.design(1.0, 9.0, 6.0, "plain", force=10.0)

    assert "free_length_mm" not in spring and "at_solid" not in spring
    assert spring["at_load"]["deflection_mm"] == pytest.approx(
        10.0 / sd.spring_rate(69.0, 1.0, 9.0, 6.0), abs=1e-4
    )
    assert "length_mm" not in spring["at_load"]


def test_design_warnings() -> None:
    spring = sd.design(1.0, 2.5, 20.0, "plain", pitch=1.0, deflection=30.0)

    text = " ".join(spring["warnings"])
    assert "not more than the wire" in text
    assert "can buckle" in text
    assert "past solid" in text
    assert "Spring index 2.50 is outside 4 to 12" in text
    assert "20 active coils is outside 3 to 15" in text


@pytest.mark.parametrize(
    ("kwargs", "words"),
    [
        ({"pitch": 3.0, "length": 20.0}, "not both"),
        ({"deflection": 1.0, "force": 2.0}, "give one of"),
        ({"working_length": 15.0}, "needs the free length"),
        ({"length": 2.0}, "shorter than the ends"),
        ({"shear_modulus_gpa": 0.0}, "shear_modulus_gpa must be positive"),
    ],
)
def test_design_refuses_contradictions(kwargs, words) -> None:
    with pytest.raises(ValueError, match=words):
        sd.design(1.0, 9.0, 6.0, "closed", **kwargs)
