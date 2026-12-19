"""Helical compression springs: the coil ``create_spring`` models and ``calculate_spring``'s numbers.

The formulas are the usual ones (Shigley, *Mechanical Engineering Design*,
chapter 10), with ``d`` the wire diameter, ``D`` the mean coil diameter,
``N_a`` the active coils and ``p`` their pitch:

* spring index ``C = D / d``;
* Wahl factor ``K_W = (4C - 1) / (4C - 4) + 0.615 / C``;
* rate ``k = G d^4 / (8 D^3 N_a)``;
* shear stress ``tau = K_W 8 F D / (pi d^3)``;
* the end types (Shigley's Table 10-1):

  ==============  ===========  ==============  ============
  ends            total coils  free length     solid height
  ==============  ===========  ==============  ============
  plain           N_a          p N_a + d       d (N_a + 1)
  closed          N_a + 2      p N_a + 3 d     d (N_a + 3)
  closed_ground   N_a + 2      p N_a + 2 d     d (N_a + 2)
  ==============  ===========  ==============  ============

The coil :func:`coil_rows` describes is the wire's centreline: a helix that
starts on the sketch plane. A plain spring is ``N_a`` turns at ``p``. A
closed end is one dead coil at pitch ``d``: three quarters of a turn at ``d``,
then half a turn over which the pitch goes from ``d`` to ``p`` (the same at
the other end). With the pitch changing evenly over that half turn, the
centreline is ``p N_a + 2 d`` long along the axis and the coil, with the
wire's thickness at each end, ``p N_a + 3 d``: the table's free length. A
ground spring has both ends cut flat at the centreline's ends, so its free
length is ``p N_a + 2 d``, again the table's.
"""

from __future__ import annotations

import math
from typing import Any

#: The end types ``create_spring`` and ``calculate_spring`` take.
ENDS = ("plain", "closed", "closed_ground")

#: Shear modulus of stainless steel 302 (ASTM A313), GPa (Shigley Table 10-5).
STAINLESS_302_G_GPA = 69.0

#: A closed end's turns at pitch ``d`` before its pitch starts to change.
END_FLAT_TURNS = 0.75

#: The turns over which a closed end's pitch goes from ``d`` to ``p``.
END_TRANSITION_TURNS = 0.5

#: Index range where springs are easy to make, and active coils that behave.
GOOD_INDEX = (4.0, 12.0)
GOOD_ACTIVE_COILS = (3.0, 15.0)

#: Free length over mean diameter past which a spring between flat, parallel
#: ends can buckle (Shigley eq. 10-11, alpha 0.5).
BUCKLING_RATIO = 2.63 / 0.5


def _invalid(text: str) -> ValueError:
    return ValueError(f"Invalid request: {text}")


def check_ends(ends: str) -> str:
    """``ends`` when it is one of :data:`ENDS`.

    Raises:
        ValueError: ``Invalid request`` naming the end types.
    """
    if ends not in ENDS:
        raise _invalid(f"ends {ends!r} is not one of {', '.join(ENDS)}")
    return ends


def check_coil(wire: float, mean: float, active: float) -> None:
    """Refuse a coil that can't exist: no hole in it, or under one coil.

    Raises:
        ValueError: ``Invalid request`` saying which.
    """
    if wire <= 0 or mean <= 0:
        raise _invalid("the wire and coil diameters must be positive")
    if mean <= wire:
        raise _invalid(
            f"the mean coil diameter {mean:g} mm must exceed the wire diameter "
            f"{wire:g} mm (the outer diameter, more than twice the wire)"
        )
    if active < 1:
        raise _invalid(f"active_coils {active:g} is under one coil")


def total_coils(active: float, ends: str) -> float:
    """Every turn of the wire: the active coils and a dead coil at each closed end."""
    return active + (0.0 if check_ends(ends) == "plain" else 2.0)


def free_length(pitch: float, active: float, wire: float, ends: str) -> float:
    """Free length, mm, from the active coils' pitch (Table 10-1)."""
    extra = {"plain": 1.0, "closed": 3.0, "closed_ground": 2.0}[check_ends(ends)]
    return pitch * active + extra * wire


def pitch_for(length: float, active: float, wire: float, ends: str) -> float:
    """The active coils' pitch, mm, for a free length (Table 10-1)."""
    extra = {"plain": 1.0, "closed": 3.0, "closed_ground": 2.0}[check_ends(ends)]
    return (length - extra * wire) / active


def solid_height(active: float, wire: float, ends: str) -> float:
    """Height with every coil touching, mm (Table 10-1)."""
    extra = {"plain": 1.0, "closed": 3.0, "closed_ground": 2.0}[check_ends(ends)]
    return wire * (active + extra)


def wahl_factor(index: float) -> float:
    """The Wahl factor: direct shear and coil curvature on the inner fibre."""
    return (4.0 * index - 1.0) / (4.0 * index - 4.0) + 0.615 / index


def spring_rate(
    shear_modulus_gpa: float, wire: float, mean: float, active: float
) -> float:
    """Rate, N/mm: ``G d^4 / (8 D^3 N_a)`` with ``G`` in N/mm^2."""
    return shear_modulus_gpa * 1000.0 * wire**4 / (8.0 * mean**3 * active)


def shear_stress(force: float, wire: float, mean: float) -> float:
    """Wahl-corrected shear stress at ``force`` N, MPa."""
    return wahl_factor(mean / wire) * 8.0 * force * mean / (math.pi * wire**3)


def coil_rows(wire: float, pitch: float, active: float, ends: str) -> list[list[float]]:
    """The centreline helix as [turns, height mm] rows from its start.

    A plain spring is one region at ``pitch``. A closed spring's rows (see
    the module notes) are a variable-pitch helix's regions; its first pitch
    is ``wire``.

    Returns:
        list[list[float]]: [0, 0] first; turns and heights only grow.
    """
    if check_ends(ends) == "plain":
        return [[0.0, 0.0], [active, pitch * active]]
    flat, change = END_FLAT_TURNS, END_TRANSITION_TURNS
    ramp = change * (wire + pitch) / 2.0
    marks = [
        (flat, flat * wire),
        (change, ramp),
        (active - change, (active - change) * pitch),
        (change, ramp),
        (flat, flat * wire),
    ]
    rows = [[0.0, 0.0]]
    for turns, height in marks:
        if turns <= 0:
            continue
        last = rows[-1]
        rows.append([last[0] + turns, last[1] + height])
    return [[round(t, 9) + 0.0, round(h, 9) + 0.0] for t, h in rows]


def row_pitches(rows: list[list[float]], first_pitch: float) -> list[float]:
    """The pitch at each row, the pitch changing evenly with the turns between rows."""
    pitches = [first_pitch]
    for (t0, h0), (t1, h1) in zip(rows, rows[1:], strict=False):
        pitches.append(2.0 * (h1 - h0) / (t1 - t0) - pitches[-1])
    return pitches


def centreline_length(
    rows: list[list[float]], first_pitch: float, mean: float
) -> float:
    """The wire's length along its centreline, mm (Simpson's rule per region)."""
    pitches = row_pitches(rows, first_pitch)
    around = math.pi * mean
    total = 0.0
    for index in range(len(rows) - 1):
        t0, t1 = rows[index][0], rows[index + 1][0]
        p0, p1 = pitches[index], pitches[index + 1]
        steps = 40
        width = (t1 - t0) / steps
        values = [
            math.hypot(around, p0 + (p1 - p0) * k / steps) for k in range(steps + 1)
        ]
        odd = sum(values[1:-1:2])
        even = sum(values[2:-1:2])
        total += width / 3.0 * (values[0] + values[-1] + 4.0 * odd + 2.0 * even)
    return total


def _round(value: float, places: int = 4) -> float:
    return round(float(value), places) + 0.0


def design(
    wire: float,
    mean: float,
    active: float,
    ends: str,
    shear_modulus_gpa: float = STAINLESS_302_G_GPA,
    pitch: float | None = None,
    length: float | None = None,
    deflection: float | None = None,
    working_length: float | None = None,
    force: float | None = None,
) -> dict[str, Any]:
    """A compression spring's rate, lengths, and force and stress at a working point.

    Args:
        wire: Wire diameter, mm.
        mean: Mean coil diameter, mm.
        active: Active coils.
        ends: One of :data:`ENDS`.
        shear_modulus_gpa: The wire's shear modulus, GPa.
        pitch: Active coils' pitch, mm; or give ``length``.
        length: Free length, mm.
        deflection: The working point as a deflection from free, mm.
        working_length: The working point as a compressed length, mm.
        force: The working point as a force, N.

    Returns:
        dict[str, Any]: The geometry, ``rate_n_per_mm``, ``wahl_factor``,
        ``solid_height_mm``, ``free_length_mm`` and ``at_solid`` when the
        free length is known, ``at_load`` for a working point, and
        ``warnings``.

    Raises:
        ValueError: ``Invalid request``: the coil can't exist, both or
            neither of a pair was given, or a working length with no free
            length.
    """
    check_coil(wire, mean, active)
    check_ends(ends)
    if shear_modulus_gpa <= 0:
        raise _invalid("shear_modulus_gpa must be positive")
    if pitch is not None and length is not None:
        raise _invalid("give pitch_mm or free_length_mm, not both")
    points = [v for v in (deflection, working_length, force) if v is not None]
    if len(points) > 1:
        raise _invalid("give one of deflection_mm, length_mm and force_n")
    if length is not None:
        pitch = pitch_for(length, active, wire, ends)
        if pitch <= 0:
            raise _invalid(
                f"free_length_mm {length:g} is shorter than the ends alone take"
            )
    elif pitch is not None:
        length = free_length(pitch, active, wire, ends)
    if working_length is not None and length is None:
        raise _invalid(
            "length_mm needs the free length: give pitch_mm or free_length_mm"
        )

    index = mean / wire
    rate = spring_rate(shear_modulus_gpa, wire, mean, active)
    solid = solid_height(active, wire, ends)
    reply: dict[str, Any] = {
        "wire_diameter_mm": _round(wire),
        "mean_diameter_mm": _round(mean),
        "outer_diameter_mm": _round(mean + wire),
        "inner_diameter_mm": _round(mean - wire),
        "active_coils": _round(active),
        "total_coils": _round(total_coils(active, ends)),
        "ends": ends,
        "shear_modulus_gpa": _round(shear_modulus_gpa),
        "spring_index": _round(index),
        "wahl_factor": _round(wahl_factor(index)),
        "rate_n_per_mm": _round(rate),
        "solid_height_mm": _round(solid),
    }
    warnings: list[str] = []
    if length is not None and pitch is not None:
        travel = length - solid
        reply["pitch_mm"] = _round(pitch)
        reply["free_length_mm"] = _round(length)
        reply["at_solid"] = _point(rate, wire, mean, travel, length)
        if pitch <= wire:
            warnings.append(
                f"The pitch {pitch:g} mm is not more than the wire {wire:g} mm: "
                "the active coils touch when free."
            )
        if length / mean > BUCKLING_RATIO:
            warnings.append(
                f"Free length over mean diameter is {length / mean:.2f}, over "
                f"{BUCKLING_RATIO:.2f}: it can buckle unless a rod or bore guides it."
            )
    if points:
        if force is not None:
            deflection = force / rate
        elif working_length is not None:
            deflection = float(length or 0.0) - working_length
        reply["at_load"] = _point(rate, wire, mean, float(deflection or 0.0), length)
        if length is not None and float(deflection or 0.0) > length - solid:
            warnings.append(
                f"The working point compresses it {deflection:g} mm, past solid "
                f"({length - solid:g} mm of travel): it can't get there."
            )
    low, high = GOOD_INDEX
    if not low <= index <= high:
        warnings.append(
            f"Spring index {index:.2f} is outside {low:g} to {high:g}, where "
            "springs are easy to coil."
        )
    low, high = GOOD_ACTIVE_COILS
    if not low <= active <= high:
        warnings.append(
            f"{active:g} active coils is outside {low:g} to {high:g}, where the "
            "rate is predictable."
        )
    reply["warnings"] = warnings
    return reply


def _point(
    rate: float, wire: float, mean: float, deflection: float, length: float | None
) -> dict[str, Any]:
    """Deflection, length, force and shear stress at one working point."""
    force = rate * deflection
    point: dict[str, Any] = {
        "deflection_mm": _round(deflection),
        "force_n": _round(force),
        "shear_stress_mpa": _round(shear_stress(force, wire, mean), 2),
    }
    if length is not None:
        point["length_mm"] = _round(length - deflection)
    return point
