"""The outlines of a section measured: exact for lines and arcs, close for curves.

Known answers: a 10 x 10 square (100 mm2, perimeter 40), a slot of two
half circles r 3 joined by 8 mm lines (2 x 3 x 8 + 9 pi mm2), a rounded
square (20 x 20 less (4 - pi) r^2 at its corners), an ellipse 6 x 2
(12 pi mm2), and a 10 mm cube cut through its centre square to the
diagonal: a regular hexagon of 3 sqrt(3) / 4 x 100 mm2.
"""

from __future__ import annotations

import math

import pytest

from solidworks_mcp.adapters.solidworks import section_geometry as sg

Z_PLANE = sg.Plane.through((0.0, 0.0, 0.0), (0.0, 0.0, 1.0))
TAU = 2.0 * math.pi


def _square(size: float = 10.0) -> list[sg.Piece]:
    c = [(0.0, 0.0), (size, 0.0), (size, size), (0.0, size)]
    return [sg.line(a, b) for a, b in zip(c, c[1:] + c[:1], strict=True)]


def _slot(length: float = 8.0, r: float = 3.0) -> list[sg.Piece]:
    h = length / 2
    return [
        sg.line((-h, -r), (h, -r)),
        sg.arc((h, 0.0), r, (h, -r), (h, r), math.pi),
        sg.line((h, r), (-h, r)),
        sg.arc((-h, 0.0), r, (-h, r), (-h, -r), math.pi),
    ]


def _ellipse(a: float, b: float, steps: int = 128) -> sg.Piece:
    points = [
        (a * math.cos(TAU * i / steps), b * math.sin(TAU * i / steps))
        for i in range(steps + 1)
    ]
    return sg.curve(points)


# ---- the plane and the axis -----------------------------------------------------------


@pytest.mark.parametrize(
    "normal", [(0, 0, 1), (0, 1, 0), (1, 0, 0), (0, -1, 0), (1, 2, 3)]
)
def test_a_plane_has_two_square_axes_turning_about_its_normal(normal) -> None:
    plane = sg.Plane.through((1.0, 2.0, 3.0), normal)

    assert sg._dot(plane.u, plane.v) == pytest.approx(0.0, abs=1e-12)
    assert sg._cross(plane.u, plane.v) == pytest.approx(plane.normal)
    point = plane.solid((4.0, -5.0))
    assert plane.flat(point) == pytest.approx((4.0, -5.0))
    assert plane.height(point) == pytest.approx(0.0, abs=1e-12)
    assert plane.height(sg._add(point, plane.normal)) == pytest.approx(1.0)


def test_a_direction_must_be_three_numbers_and_not_zero() -> None:
    with pytest.raises(ValueError, match="three numbers"):
        sg.unit((1.0, 2.0))
    with pytest.raises(ValueError, match="zero vector"):
        sg.unit((0.0, 0.0, 0.0))


def test_the_distance_from_an_axis() -> None:
    axis = sg.Axis.through((0, 0, 0), (0, 0, 2))

    assert axis.distance((3.0, 4.0, 17.0)) == pytest.approx(5.0)
    assert axis.distance((0.0, 0.0, -5.0)) == 0.0


# ---- arcs ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "span", "want"),
    [
        ((1, 0), (0, 1), math.pi / 2, math.pi / 2),
        ((0, 1), (1, 0), math.pi / 2, -math.pi / 2),
        ((1, 0), (0, 1), 3 * math.pi / 2, -3 * math.pi / 2),
        ((0, 1), (1, 0), 3 * math.pi / 2, 3 * math.pi / 2),
        ((1, 0), (1, 0), TAU, TAU),
    ],
)
def test_the_span_picks_the_way_round(start, end, span, want) -> None:
    assert sg.arc_sweep((0.0, 0.0), start, end, span) == pytest.approx(want)


def test_a_half_circle_needs_a_point_on_it() -> None:
    centre, start, end = (0.0, 0.0), (1.0, 0.0), (-1.0, 0.0)

    assert sg.arc_sweep(centre, start, end, math.pi) is None
    assert sg.arc_sweep(centre, start, end, math.pi, (0.0, 1.0)) == pytest.approx(
        math.pi
    )
    assert sg.arc_sweep(centre, start, end, None, (0.0, -1.0)) == pytest.approx(
        -math.pi
    )


@pytest.mark.parametrize(
    ("middle", "want"),
    [((0.6, 0.8), math.pi / 2), ((-0.8, -0.6), -3 * math.pi / 2), ((1.0, 0.0), None)],
)
def test_a_point_decides_when_the_span_fits_neither_way(middle, want) -> None:
    found = sg.arc_sweep((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), 2.0, middle)

    assert found == (None if want is None else pytest.approx(want))


def test_a_piece_turned_round() -> None:
    piece = sg.arc((0.0, 0.0), 2.0, (2.0, 0.0), (0.0, 2.0), math.pi / 2)
    back = piece.reversed()

    assert back.start == (0.0, 2.0) and back.end == (2.0, 0.0)
    assert back.sweep == pytest.approx(-math.pi / 2)
    assert back.start_angle == pytest.approx(math.pi / 2)
    assert back.middle() == pytest.approx(piece.middle())
    assert sg.line((0, 0), (2, 2)).middle() == (1.0, 1.0)
    assert _ellipse(3, 1, 8).middle() == pytest.approx((-3.0, 0.0))


@pytest.mark.parametrize(
    ("start", "end", "want"),
    [
        (
            (1.0, 0.0),
            (0.0, 1.0),
            [(0.70710678, 0.70710678), (-0.70710678, -0.70710678)],
        ),
        # A half circle: the middle left of the chord (running -X: -Y) first.
        ((1.0, 0.0), (-1.0, 0.0), [(0.0, -1.0), (0.0, 1.0)]),
    ],
)
def test_the_middles_of_the_two_arcs_between_two_points(start, end, want) -> None:
    found = sg.middles((0.0, 0.0), 1.0, start, end)

    assert [list(p) for p in found] == [pytest.approx(list(p)) for p in want]


def _round(centre: tuple[float, float], r: float, a0: float, a1: float, n: int = 129):
    return [
        (
            centre[0] + r * math.cos(a0 + (a1 - a0) * i / (n - 1)),
            centre[1] + r * math.sin(a0 + (a1 - a0) * i / (n - 1)),
        )
        for i in range(n)
    ]


@pytest.mark.parametrize(("a0", "a1"), [(0.5, 2.0), (2.0, 0.5), (-1.0, 4.0)])
def test_points_on_one_circle_make_that_arc(a0: float, a1: float) -> None:
    points = _round((100.0, -50.0), 3.0, a0, a1)

    piece = sg.as_arc(points)

    assert piece is not None and piece.kind == "arc"
    assert piece.center == pytest.approx((100.0, -50.0))
    assert piece.radius == pytest.approx(3.0)
    assert piece.sweep == pytest.approx(a1 - a0)


def test_points_round_a_whole_circle_make_it() -> None:
    piece = sg.as_arc(_round((0.0, 0.0), 2.0, 0.0, TAU))

    assert piece is not None and piece.sweep == pytest.approx(TAU)
    assert sg.piece_area(piece) == pytest.approx(4.0 * math.pi, rel=1e-12)


@pytest.mark.parametrize(
    "points",
    [
        [(float(i), 0.0) for i in range(9)],
        [(1.0, 1.0)],
        list(_ellipse(6.0, 2.0).points),
        _round((0.0, 0.0), 3.0, 0.0, 2.0)[:-1] + [(10.0, 10.0)],
    ],
    ids=["line", "one point", "ellipse", "one point off"],
)
def test_points_not_on_one_circle_make_none(points) -> None:
    assert sg.as_arc(points) is None


# ---- loops -------------------------------------------------------------------------------


def test_pieces_in_any_order_and_way_are_joined() -> None:
    square = _square()
    shuffled = [square[2], square[0].reversed(), square[3], square[1].reversed()]

    ordered, gap = sg.chain(shuffled)

    assert gap == pytest.approx(0.0)
    assert all(
        math.dist(a.end, b.start) < 1e-12
        for a, b in zip(ordered, ordered[1:] + ordered[:1], strict=True)
    )
    assert sg.chain([]) == ([], 0.0)


def test_a_square_measured() -> None:
    facts = sg.measure_loop(_square(), Z_PLANE, None)

    assert facts.area == pytest.approx(100.0)
    assert facts.perimeter == pytest.approx(40.0)
    assert facts.box == pytest.approx([0, 0, 0, 10, 10, 0])
    assert facts.exact is True and facts.radii is None
    assert facts.kinds == {"line": 4}


def test_a_slot_of_half_circles_exactly() -> None:
    pieces = [p.reversed() if k % 2 else p for k, p in enumerate(_slot())]
    axis = sg.Axis.through((0, 0, 0), (0, 0, 1))

    facts = sg.measure_loop(pieces[::-1], Z_PLANE, axis)

    assert facts.area == pytest.approx(48.0 + 9.0 * math.pi, rel=1e-13)
    assert facts.perimeter == pytest.approx(16.0 + 6.0 * math.pi, rel=1e-13)
    assert facts.box == pytest.approx([-7, -3, 0, 7, 3, 0], abs=1e-12)
    assert facts.radii == pytest.approx((3.0, 7.0), abs=1e-9)
    assert facts.kinds == {"line": 2, "arc": 2} and facts.exact


def test_a_rounded_square_with_quarter_arcs() -> None:
    r, s = 2.0, 20.0
    pieces = [
        sg.line((r, 0), (s - r, 0)),
        sg.arc((s - r, r), r, (s - r, 0), (s, r), math.pi / 2),
        sg.line((s, r), (s, s - r)),
        sg.arc((s - r, s - r), r, (s, s - r), (s - r, s), math.pi / 2),
        sg.line((s - r, s), (r, s)),
        sg.arc((r, s - r), r, (r, s), (0, s - r), math.pi / 2),
        sg.line((0, s - r), (0, r)),
        sg.arc((r, r), r, (0, r), (r, 0), math.pi / 2),
    ]

    facts = sg.measure_loop(pieces, Z_PLANE, None)

    assert facts.area == pytest.approx(s * s - (4 - math.pi) * r * r, rel=1e-13)
    assert facts.box == pytest.approx([0, 0, 0, s, s, 0], abs=1e-12)


@pytest.mark.parametrize(
    ("offset", "want"), [((0.0, 0.0), (10.0, 10.0)), ((3.0, 0.0), (7.0, 13.0))]
)
def test_a_circle_from_an_axis_square_to_its_plane(offset, want) -> None:
    piece = sg.circle(offset, 10.0, (offset[0] + 10.0, offset[1]))
    axis = sg.Axis.through((0, 0, -5), (0, 0, 1))

    facts = sg.measure_loop([piece], Z_PLANE, axis)

    assert facts.area == pytest.approx(100.0 * math.pi, rel=1e-14)
    assert facts.perimeter == pytest.approx(20.0 * math.pi)
    assert facts.radii == pytest.approx(want, abs=1e-9)


def test_a_circle_from_an_axis_in_its_plane() -> None:
    piece = sg.circle((0.0, 5.0), 2.0, (2.0, 5.0))
    axis = sg.Axis.through((0, 0, 0), (1, 0, 0))

    facts = sg.measure_loop([piece], Z_PLANE, axis)

    assert facts.radii == pytest.approx((3.0, 7.0), abs=1e-9)
    assert facts.box == pytest.approx([-2, 3, 0, 2, 7, 0], abs=1e-12)


def test_a_line_s_nearest_point_to_an_axis() -> None:
    axis = sg.Axis.through((0, 0, 0), (0, 0, 1))

    near = sg.radius_range(sg.line((-5.0, 2.0), (5.0, 2.0)), Z_PLANE, axis)
    end = sg.radius_range(sg.line((1.0, 1.0), (4.0, 1.0)), Z_PLANE, axis)
    still = sg.radius_range(sg.line((1.0, 1.0), (1.0, 1.0)), Z_PLANE, axis)

    assert near == pytest.approx((2.0, math.sqrt(29.0)))
    assert end == pytest.approx((math.sqrt(2.0), math.sqrt(17.0)))
    assert still == pytest.approx((math.sqrt(2.0), math.sqrt(2.0)))


def test_a_rectangle_across_an_axis_in_the_plane() -> None:
    c = [(0.0, -10.0), (20.0, -10.0), (20.0, 10.0), (0.0, 10.0)]
    pieces = [sg.line(a, b) for a, b in zip(c, c[1:] + c[:1], strict=True)]
    axis = sg.Axis.through((0, 0, 0), (1, 0, 0))

    assert sg.measure_loop(pieces, Z_PLANE, axis).radii == pytest.approx((0.0, 10.0))


@pytest.mark.parametrize(
    ("sweep", "x", "y"),
    [
        (math.pi / 2, (0.0, 10.0), (0.0, 10.0)),
        (3 * math.pi / 2, (-10.0, 10.0), (-10.0, 10.0)),
        (-math.pi / 2, (0.0, 10.0), (-10.0, 0.0)),
    ],
)
def test_an_arc_s_box_holds_its_peaks_only_when_on_it(sweep, x, y) -> None:
    end = (10.0 * math.cos(sweep), 10.0 * math.sin(sweep))
    piece = sg.arc((0.0, 0.0), 10.0, (10.0, 0.0), end, sweep)

    assert sg.coordinate_range(piece, Z_PLANE, 0) == pytest.approx(x, abs=1e-12)
    assert sg.coordinate_range(piece, Z_PLANE, 1) == pytest.approx(y, abs=1e-12)


def test_an_ellipse_from_points_comes_close() -> None:
    axis = sg.Axis.through((0, 0, 0), (0, 0, 1))

    facts = sg.measure_loop([_ellipse(6.0, 2.0)], Z_PLANE, axis)

    # 128 points: Richardson's error is (2 pi / 128)^4 / 30, about 2e-7.
    assert facts.area == pytest.approx(12.0 * math.pi, rel=1e-6)
    # Ramanujan's second approximation, good to about 1e-9 here.
    h = ((6.0 - 2.0) / (6.0 + 2.0)) ** 2
    perimeter = math.pi * 8.0 * (1 + 3 * h / (10 + math.sqrt(4 - 3 * h)))
    assert facts.perimeter == pytest.approx(perimeter, rel=1e-6)
    assert facts.radii == pytest.approx((2.0, 6.0), rel=1e-6)
    assert facts.box == pytest.approx([-6, -2, 0, 6, 2, 0], rel=1e-6)
    assert facts.exact is False and facts.kinds == {"curve": 1}


def test_a_curve_s_length_from_solidworks_is_kept() -> None:
    piece = sg.curve([(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)], length=2.5)

    assert sg.piece_length(piece) == 2.5
    assert sg.piece_length(sg.curve([(0.0, 0.0), (3.0, 4.0)])) == 5.0


def test_a_loop_that_doesn_t_close_is_not_exact() -> None:
    pieces = _square()[:3]

    assert sg.measure_loop(pieces, Z_PLANE, None).exact is False
    assert sg.measure_loop(_square(), Z_PLANE, None, exact=False).exact is False


@pytest.mark.parametrize(
    ("values", "pick", "want"),
    [
        ([3.0, 1.0, 3.0], min, 1.0),
        ([4.0, 1.0, 2.0], min, 0.875),
        ([1.0, 2.0, 3.0], max, 3.0),
        ([2.0, 2.0, 2.0], max, 2.0),
        ([1.0, 3.0, 1.0], min, 1.0),
        ([1.0, 3.0, 2.0], max, 3.0 + 1.0 / 24.0),
        ([5.0, 2.0, 2.0, 5.0], min, 1.625),
    ],
)
def test_a_parabola_through_the_best_sample(values, pick, want) -> None:
    assert sg._fitted(values, pick) == pytest.approx(want)


# ---- nesting ---------------------------------------------------------------------------------


def test_holes_and_islands_nest_in_the_smallest_loop_round_them() -> None:
    outer = sg.measure_loop(_square(100.0), Z_PLANE, None)
    hole = sg.measure_loop([sg.circle((50.0, 50.0), 30.0, (80.0, 50.0))], Z_PLANE, None)
    island = sg.measure_loop(
        [sg.circle((50.0, 50.0), 10.0, (60.0, 50.0))], Z_PLANE, None
    )
    apart = sg.measure_loop([sg.circle((500.0, 0.0), 1.0, (501.0, 0.0))], Z_PLANE, None)
    filled = sg.measure_loop(
        [sg.circle((50.0, 50.0), 30.0, (80.0, 50.0))], Z_PLANE, None
    )

    assert sg.nest([island, hole, outer, apart, filled]) == [1, 2, None, None, 2]


def test_a_point_inside_a_polygon() -> None:
    ring = sg.polygon(_square())

    assert sg.inside((5.0, 5.0), ring) and not sg.inside((15.0, 5.0), ring)
    assert len(sg.polygon([sg.circle((0, 0), 1.0, (1, 0))])) == 180


# ---- a box cut ----------------------------------------------------------------------------------


def _area(pieces: list[sg.Piece] | None) -> float:
    assert pieces is not None
    return sg.measure_loop(pieces, sg.Plane.through((0, 0, 0), (0, 0, 1)), None).area


def test_a_box_cut_square_and_on_its_diagonal() -> None:
    box = [0.0, 0.0, 0.0, 40.0, 10.0, 40.0]
    square = sg.box_section(box, sg.Plane.through((0, 4, 0), (0, 1, 0)))
    cube = [0.0, 0.0, 0.0, 10.0, 10.0, 10.0]
    plane = sg.Plane.through((5, 5, 5), (1, 1, 1))
    hexagon = sg.box_section(cube, plane)

    assert square is not None and len(square) == 4
    assert sg.measure_loop(
        square, sg.Plane.through((0, 4, 0), (0, 1, 0)), None
    ).area == (pytest.approx(1600.0))
    assert hexagon is not None and len(hexagon) == 6
    assert sg.measure_loop(hexagon, plane, None).area == pytest.approx(
        3 * math.sqrt(3) / 4 * 100.0
    )


@pytest.mark.parametrize(
    ("y", "normal", "cut"),
    [
        (0.0, (0, 1, 0), True),  # resting on the plane from the normal's side
        (10.0, (0, 1, 0), False),  # touching it from the other side
        (10.0, (0, -1, 0), True),
        (20.0, (0, 1, 0), False),
        (-5.0, (0, 1, 0), False),
    ],
)
def test_a_box_touching_the_plane(y, normal, cut) -> None:
    box = [0.0, 0.0, 0.0, 40.0, 10.0, 40.0]
    plane = sg.Plane.through((0, y, 0), normal)

    assert sg.crosses(box, plane) is cut
    found = sg.box_section(box, plane)
    assert (found is not None) is cut
    if found:
        assert sg.measure_loop(found, plane, None).area == pytest.approx(1600.0)


def test_a_plane_along_a_box_edge_cuts_nothing() -> None:
    box = [0.0, 0.0, 0.0, 10.0, 10.0, 10.0]
    plane = sg.Plane.through((0, 0, 0), (1, 1, 0))

    assert sg.box_section(box, plane) is None
