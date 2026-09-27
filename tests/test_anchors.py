import math

from grenadelab.anchors import pushes, spread


def directions(found):
    return {(kind, round(math.degrees(math.atan2(d[1], d[0])))) for kind, d in found}


def test_a_wall_is_walked_into_against_its_face():
    # A wall to the east: its face points west (180 degrees); walk east.
    assert directions(pushes([180.0, 179.0, -178.0])) == {("wall", 0)}


def test_two_walls_give_a_walk_into_each_and_one_into_the_corner():
    # Walls to the east (face west) and to the north (face south): walk east, north, and north-east.
    assert directions(pushes([180.0, -90.0])) == {("wall", 0), ("wall", 90), ("corner", 45)}


def test_faces_turning_less_than_the_corner_angle_are_not_a_corner():
    # Two faces 40 degrees apart (a slightly bent wall): walked into separately, no corner.
    found = pushes([180.0, 140.0])
    assert {kind for kind, _ in found} == {"wall"} and len(found) == 2


def test_spread_puts_nearby_starts_apart_in_the_order():
    starts = [(float(x), 0.0, 0.0) for x in range(0, 1000, 10)]
    order = spread(starts, key=lambda s: s, apart=150.0)
    assert sorted(order) == starts
    # Within any 16 consecutive items (as many as bots work at once), no two start closer than 150u,
    # as long as the spot list allows it (here: 1000u of line holds 6 such spots per round).
    for i in range(0, len(order) - 5):
        window = order[i:i + 6]
        if all(window[j][0] < window[j + 1][0] for j in range(5)):
            assert all(abs(a[0] - b[0]) > 150 for n, a in enumerate(window) for b in window[n + 1:])
