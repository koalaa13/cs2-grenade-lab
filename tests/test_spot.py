import json
import math
from dataclasses import asdict

import numpy as np
import pytest

from grenadelab.geometry import Scene, Textures
from grenadelab.lineups import Lineup
from grenadelab.orienteer import HasOrienteer, Orienteer
from grenadelab.spot import (BY_EYE, SPOT_SCORES, Spot, SpotFindability, assess_spot, crosshair, floor_view, kind_of,
                             measure, read_floor, shifted_feet, spot_kind, spot_tolerances, tolerance_of, touching,
                             towards)
from grenadelab.targets import MIRAGE_WINDOW
from grenadelab.throws import Throw

FEET = (0.0, 0.0, 0.0)


def wall(x0, y0, x1, y1):
    """A vertical wall from (x0, y0) to (x1, y1), from below the floor to well above the player."""
    return [(x0, y0, -10), (x1, y1, -10), (x1, y1, 100), (x0, y0, 100)]


def scene(image=None, centre=(0.0, 0.0), size=64.0, walls=(), floor=(-200.0, -200.0, 200.0, 200.0)) -> Scene:
    """A floor at z = 0 (x0, y0, x1, y1) showing image every size units, the image's centre at centre and its top
    to the north (+y); plain walls. Without an image the floor is plain grey."""
    image = np.full((4, 4, 4), 150, np.uint8) if image is None else image
    x0, y0, x1, y1 = floor
    vertices = [(x0, y1, 0), (x1, y1, 0), (x1, y0, 0), (x0, y0, 0)]
    uv = [((x - centre[0]) / size + 0.5, (centre[1] - y) / size + 0.5) for x, y, _ in vertices]
    triangles, material = [[0, 1, 2], [0, 2, 3]], [0, 0]
    for quad in walls:
        n = len(vertices)
        vertices += quad
        uv += [(0.0, 0.0)] * 4
        triangles += [[n, n + 1, n + 2], [n, n + 2, n + 3]]
        material += [-1, -1]
    textures = Textures(np.array(uv, np.float32), np.array(material, np.int32), [image], np.ones((1, 4), np.float32))
    return Scene(np.array(vertices, np.float32), np.array(triangles, np.int32), np.zeros(len(triangles), np.uint8),
                 textures)


def rgba(grey: np.ndarray) -> np.ndarray:
    return np.dstack([grey, grey, grey, np.full(grey.shape, 255)]).astype(np.uint8)


def corner_image() -> np.ndarray:
    """Light, with a dark quarter whose corner is the image's centre."""
    image = np.full((256, 256), 200)
    image[128:, 128:] = 40
    return rgba(image)


def assess(s: Scene, tolerance: float, yaw: float = 0.0) -> Spot:
    walls = touching(s, FEET)
    return assess_spot(kind_of(FEET, walls, []), walls, read_floor(floor_view(s, FEET)), yaw, [tolerance] * 8)


def test_spot_kinds():
    east, north, far = wall(16, -100, 16, 100), wall(-100, 16, 100, 16), wall(300, -100, 300, 100)
    assert spot_kind(scene(walls=[east, north]), FEET, []) == "corner"
    assert spot_kind(scene(walls=[east]), FEET, []) == "wall"
    assert spot_kind(scene(walls=[far]), FEET, []) == "open"
    assert spot_kind(scene(walls=[far]), FEET, [(1.0, 0.0, 20.0)]) == "spawn"
    assert SPOT_SCORES["corner"] > SPOT_SCORES["wall"] > SPOT_SCORES["open"]


def test_a_corner_is_where_the_player_cant_move_two_ways():
    # Both sides of a narrow passage: can't move east or west.
    assert spot_kind(scene(walls=[wall(17, -100, 17, 100), wall(-17, -100, -17, 100)]), FEET, []) == "corner"
    # The outside edge of a block north-east of the player, just touching the end of the hull's east side: it stops
    # the hull going east only. (Its two faces point 90 degrees apart: that once made it a "corner".)
    block = [wall(18.6, 13, 100, 13), wall(18.6, 13, 18.6, 100)]
    assert spot_kind(scene(walls=block), FEET, []) == "wall"
    assert spot_kind(scene(walls=[wall(22, 22, 100, 22), wall(22, 22, 22, 100)]), FEET, []) == "open"
    # One slanted wall pressing on the hull's north-east corner stops it going east and north, but it's one wall:
    # the player slides along it.
    assert spot_kind(scene(walls=[wall(34, 0, 0, 34)]), FEET, []) == "wall"
    # A pillar's edge poking the middle of the hull's east side: its faces point 90 degrees apart, one side stopped.
    assert spot_kind(scene(walls=[wall(17, 0, 60, 43), wall(17, 0, 60, -43)]), FEET, []) == "wall"
    # Two walls 40 degrees apart, stopping the hull east and south: an obtuse corner still holds the player. The slanted
    # one runs south-west to north-east (facing north-west, 140 degrees) and meets the east wall south-east of the hull.
    a = math.radians(50)
    slanted = wall(15.5 - 80 * math.cos(a), -18 - 80 * math.sin(a), 18.0, -18 + 2.5 * math.tan(a))
    walls = touching(scene(walls=[wall(18, -100, 18, 100), slanted]), FEET)
    assert set(walls) == {"east", "south"}
    assert spot_kind(scene(walls=[wall(18, -100, 18, 100), slanted]), FEET, []) == "corner"
    # A round wall (a tower) just touching the hull's north-east corner stops it east and north, but curves away from
    # both: the player slides round it.
    centre, radius = (90.0, 90.0), 103.0
    ring = [(centre[0] + radius * math.cos(a), centre[1] + radius * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 129)]
    tower = [wall(*p, *q) for p, q in zip(ring, ring[1:])]
    assert set(touching(scene(walls=tower), FEET)) == {"east", "north"}
    assert spot_kind(scene(walls=tower), FEET, []) == "wall"


def test_looking_straight_down_the_crosshair_is_just_ahead_of_the_feet():
    assert crosshair(0.0) == pytest.approx((1.118, 0.0), abs=1e-3)
    assert crosshair(90.0) == pytest.approx((0.0, 1.118), abs=1e-3)


def test_the_floor_view_has_what_is_ahead_at_the_top():
    view = floor_view(scene(corner_image(), centre=(0.0, 10.0)), FEET, yaw=90.0)
    row, col = view.pixel((0.0, 10.0))
    assert row < len(view.ahead) / 2 and abs(col - len(view.right) // 2) < 1
    turned = floor_view(scene(), FEET, yaw=30.0, half=5.0, step=0.5)
    r, c = turned.pixel((2.0, -1.5))
    assert turned.offsets(np.array([round(r)]), np.array([round(c)]))[0] == pytest.approx((2.0, -1.5), abs=0.4)


def test_a_painted_corner_where_the_crosshair_belongs_makes_open_floor_findable():
    spot = assess(scene(corner_image(), centre=tuple(crosshair(0.0))), tolerance=4.0)
    assert spot.kind == "open" and spot.how == "floor mark" and spot.mark.kind == "texture"
    # Found within ~2 pixels (the texture's filtering and the corner detector's smoothing round it), and worth ~0.8
    # of a floor mark: FLOOR_CLEAR is a full-contrast painted edge's strength, a corner's is less.
    assert spot.error < 0.75 and spot.value > 0.5


def test_bare_open_floor_is_next_to_impossible_unless_the_lineup_does_not_mind():
    floor = read_floor(floor_view(scene(), FEET))
    assert floor.marks == [] and len(floor.points) == 0
    tight = assess_spot("open", [], floor, 0.0, [2.0] * 8)
    assert tight.how == "open" and tight.value == SPOT_SCORES["open"]
    loose = assess_spot("open", [], floor, 0.0, [32.0] * 8)
    assert loose.how == "by eye" and loose.value == pytest.approx(1 - (BY_EYE / 32) ** 2 / 4)


def test_a_floor_mark_is_no_help_beyond_twice_the_tolerance():
    six_ahead = scene(corner_image(), centre=tuple(crosshair(0.0) + (6.0, 0.0)))
    assert assess(six_ahead, tolerance=2.0).how == "open"
    near_enough = assess(six_ahead, tolerance=8.0)
    assert near_enough.how == "floor mark" and abs(near_enough.error - 6.0) < 0.75 and near_enough.value > 0.4


def test_one_of_many_alike_floor_marks_is_no_help():
    checks = (np.add.outer(np.arange(256) // 8, np.arange(256) // 8) % 2) * 160 + 40  # 2u squares
    assert assess(scene(rgba(checks)), tolerance=4.0).value < 0.2


def test_against_a_wall_a_floor_line_across_the_way_along_it_says_where():
    stripe = np.full((256, 256), 200)
    stripe[:, 126:130] = 40  # 1u wide, north to south through the image's centre
    along_x = wall(-100, 17, 100, 17)  # just north of the player: the way along it is east-west
    spot = assess(scene(rgba(stripe), centre=tuple(crosshair(0.0)), walls=[along_x]), tolerance=4.0)
    assert spot.kind == "wall" and spot.how == "floor line" and spot.value > 0.8
    assert spot.error < 1.0


def test_against_a_wall_a_line_along_it_says_nothing():
    stripe = np.full((256, 256), 200)
    stripe[126:130, :] = 40  # east to west: along the wall
    spot = assess(scene(rgba(stripe), centre=tuple(crosshair(0.0)), walls=[wall(-100, 17, 100, 17)]), tolerance=4.0)
    assert spot.how == "wall" and spot.value == SPOT_SCORES["wall"]


def test_towards_takes_the_measured_direction_or_the_smaller_of_its_neighbours():
    tolerances = [8.0, 4.0, 2.0, 2.0, 2.0, 2.0, 2.0, 16.0]  # facing north: north, north-west, west, ...
    at = lambda x, y: float(towards(tolerances, 90.0, np.array([[x, y]]))[0])
    assert at(0, 1) == 8.0      # straight ahead
    assert at(-1, 1) == 4.0     # 45 degrees left
    assert at(-0.2, 1) == 4.0   # between ahead and 45 degrees left: the smaller
    assert at(1, 1) == 16.0     # 45 degrees right


def test_a_direction_holds_up_to_the_first_miss_or_until_a_wall_or_step():
    assert tolerance_of(True, [True, True, False, True, True]) == 4.0
    assert tolerance_of(True, [True] * 5) == 32.0
    assert tolerance_of(True, [True, None, None, None, None]) is None
    assert tolerance_of(True, [False, True, True, None, None]) == 0.0
    assert tolerance_of(False, [True] * 5) == 0.0


def test_shifted_feet_stop_at_walls_and_drops():
    # A wall 20u east (4u beyond the hull), the floor ending 11u west.
    s = scene(walls=[wall(20, -100, 20, 100)], floor=(-11.0, -200.0, 200.0, 200.0))
    shifted = shifted_feet(s, FEET, 0.0)
    east, north, west = shifted[0], shifted[2], shifted[4]
    assert [f is not None for f in east] == [True, True, False, False, False]
    assert [f is not None for f in west] == [True, True, True, False, False]
    assert north[3] == pytest.approx((0.0, 16.0, 0.0), abs=1e-6)


def test_measure_keeps_how_far_off_the_spot_stand_ins_still_hit():
    s = scene(walls=[wall(19, -100, 19, 100)])  # touching the hull on the east: a wall spot
    lineup = Lineup(Throw(FEET, -30.0, 0.0), MIRAGE_WINDOW.pos, 0.0, 1.0)
    # Hits from within 5u of the spot.
    throw = lambda throws: [MIRAGE_WINDOW.pos if math.hypot(*t.feet[:2]) <= 5 else (0.0, 0.0, 0.0) for t in throws]
    measure([lineup], MIRAGE_WINDOW, throw, log=lambda _: None, scene=s, spawns=[])
    # East (and the diagonals beside it) the wall stops the player before a throw misses; 4u off still hits elsewhere.
    assert lineup.spot_tolerance == [None, None, 4.0, 4.0, 4.0, 4.0, 4.0, None]
    assert spot_tolerances(lineup) == ([math.inf, math.inf] + [4.0] * 5 + [math.inf], True)


def test_corners_and_spawn_points_need_no_measuring():
    s = scene(walls=[wall(16, -100, 16, 100), wall(-100, 16, 100, 16)])
    lineup = Lineup(Throw(FEET, -30.0, 0.0), MIRAGE_WINDOW.pos, 0.0, 1.0)
    thrown = []
    measure([lineup], MIRAGE_WINDOW, lambda throws: thrown.extend(throws) or [], log=lambda _: None, scene=s, spawns=[])
    assert thrown == [] and lineup.spot_tolerance is None


def test_until_measured_a_lineup_needs_its_exact_spot():
    x, y, z = MIRAGE_WINDOW.pos
    lineup = Lineup(Throw(FEET, 0.0, 0.0), MIRAGE_WINDOW.pos, 0.0, 0.0, real_rests=[[x, y, z]] * 3)
    assert spot_tolerances(lineup) == ([0.0] * 8, False)  # dead centre, but a shifted throw may clip the frame
    assert assess(scene(), tolerance=0.0).value == SPOT_SCORES["open"]


def test_lineups_keep_their_spot_tolerance():
    lineup = Lineup(Throw(FEET, 0.0, 0.0), MIRAGE_WINDOW.pos, 0.0, 0.0, spot_tolerance=[None, 2.0] + [4.0] * 6)
    assert Lineup.from_dict(json.loads(json.dumps(asdict(lineup)))).spot_tolerance == lineup.spot_tolerance


def test_the_spot_and_the_aim_are_scored_separately():
    lineup = Lineup(Throw(FEET, 0.0, 0.0), MIRAGE_WINDOW.pos, 0.0, 0.0)
    aims, spots = HasOrienteer(), SpotFindability()
    aims.assess = lambda l, t: Orienteer(0.8, 0.5)
    spots.assess = lambda l, t: Spot(0.3, "open", "floor mark")
    assert aims.value(lineup, MIRAGE_WINDOW) == 0.8 and spots.value(lineup, MIRAGE_WINDOW) == 0.3
