import math

import numpy as np

from grenadelab.geometry import SEE_THROUGH, SOLID, Scene, Textures
from grenadelab.orienteer import (SKY_EDGE, aim_tolerance, best_anchor, closeness, corners, edges, render, spot_kind)
from grenadelab.lineups import Lineup
from grenadelab.throws import Throw


def rectangles(*quads, kind=SOLID) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Triangles of flat rectangles, each given by 4 corners in order."""
    vertices = np.array([c for q in quads for c in q], dtype=np.float32)
    triangles = np.array([[4 * i, 4 * i + 1, 4 * i + 2] for i in range(len(quads))]
                         + [[4 * i, 4 * i + 2, 4 * i + 3] for i in range(len(quads))], dtype=np.int32)
    return vertices, triangles, np.full(len(triangles), kind, dtype=np.uint8)


def scene_of(*parts) -> Scene:
    vertices, triangles, kinds = [], [], []
    offset = 0
    for v, t, k in parts:
        vertices.append(v)
        triangles.append(t + offset)
        kinds.append(k)
        offset += len(v)
    return Scene(np.concatenate(vertices), np.concatenate(triangles), np.concatenate(kinds))


# A wall 500u ahead (looking along +x) filling the lower right of the view: its top-left corner is exactly
# straight ahead, with sky above and to the left of it.
CORNER_WALL = rectangles([(500, 0, 0), (500, -500, 0), (500, -500, -500), (500, 0, -500)])


def test_a_corner_against_the_sky_is_found_where_it_is():
    view = render(scene_of(CORNER_WALL), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    found = corners(view)
    assert found and found[0].kind == "sky"
    assert math.hypot(found[0].pitch, found[0].yaw) < 0.1
    value, anchor, offset, is_edge = best_anchor(view, 0.5, 0.0, 0.0)
    assert anchor is not None and not is_edge and offset < 0.1 and value > 0.9


def test_the_sky_edge_is_marked_on_the_surface_side():
    view = render(scene_of(CORNER_WALL), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    strength = edges(view)
    assert strength.max() == SKY_EDGE
    rows, cols = np.nonzero(strength == SKY_EDGE)
    assert (view.kind[rows, cols] == SOLID).all()


def test_a_bare_wall_has_no_aim_point():
    wall = rectangles([(500, 1000, 1000), (500, -1000, 1000), (500, -1000, -1000), (500, 1000, -1000)])
    view = render(scene_of(wall), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    assert corners(view) == []
    assert best_anchor(view, 0.5, 0.0, 0.0)[0] == 0.0


def test_see_through_corners_count_less():
    solid = best_anchor(render(scene_of(CORNER_WALL), (0, 0, 0), 0.0, 0.0, 1.0, 0.02), 0.5, 0.0, 0.0)[0]
    fence = rectangles([(500, 0, 0), (500, -500, 0), (500, -500, -500), (500, 0, -500)], kind=SEE_THROUGH)
    see_through = best_anchor(render(scene_of(fence), (0, 0, 0), 0.0, 0.0, 1.0, 0.02), 0.5, 0.0, 0.0)[0]
    assert see_through < solid / 2


def test_closeness_is_three_quarters_at_the_tolerance_and_zero_at_twice_it():
    assert closeness(0.0, 0.5) == 1.0
    assert closeness(0.5, 0.5) == 0.75
    assert closeness(1.0, 0.5) == 0.0


def test_aim_tolerance_grows_with_forgiveness():
    lineup = Lineup(Throw((0, 0, 0), 0, 0), (0, 0, 0), 0.0, 0.0)
    assert aim_tolerance(lineup) == 0.25
    lineup.real_forgiveness = 1.0
    assert aim_tolerance(lineup) == 0.75


def test_spot_kinds():
    feet = (0.0, 0.0, 0.0)
    east = rectangles([(16, -100, -10), (16, 100, -10), (16, 100, 100), (16, -100, 100)])
    north = rectangles([(-100, 16, -10), (100, 16, -10), (100, 16, 100), (-100, 16, 100)])
    far = rectangles([(300, -100, -10), (300, 100, -10), (300, 100, 100), (300, -100, 100)])
    assert spot_kind(scene_of(east, north), feet, []) == "corner"
    assert spot_kind(scene_of(east), feet, []) == "wall"
    assert spot_kind(scene_of(far), feet, []) == "open"
    assert spot_kind(scene_of(far), feet, [(1.0, 0.0, 20.0)]) == "spawn"


def textured_wall(image: np.ndarray, repeats: float = 1.0, size: float = 400.0) -> Scene:
    """A wall 500u ahead (looking along +x), size units square around the aim, showing image repeats times across.
    Seen from the eye its top left (+y, +z) is the image's top left, as glTF has it."""
    half = size / 2
    vertices = np.array([(500, half, half), (500, -half, half), (500, -half, -half), (500, half, -half)], np.float32)
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float32) * repeats
    textures = Textures(uv, np.zeros(2, np.int32), [image], np.ones((1, 4), np.float32))
    return Scene(vertices, np.array([[0, 1, 2], [0, 2, 3]], np.int32), np.zeros(2, np.uint8), textures)


def rgba(grey: np.ndarray) -> np.ndarray:
    return np.dstack([grey, grey, grey, np.full(grey.shape, 255)]).astype(np.uint8)


def test_colour_is_the_texel_the_ray_hit():
    image = np.full((4, 4), 200)
    image[2:, 2:] = 40  # the bottom right quarter is dark
    scene = textured_wall(rgba(image))
    hits = scene.cast([[0, 0, 0]] * 2, [[500, 100, 100], [500, -100, -100]])  # top left, bottom right
    colour = scene.colour(hits)
    assert np.allclose(colour[0, :3], 200 / 255) and np.allclose(colour[1, :3], 40 / 255)


def test_a_corner_painted_on_a_flat_wall_is_an_aim_point():
    image = np.full((256, 256), 200)
    image[128:, 128:] = 40  # a dark rectangle whose top-left corner is the middle of the wall: straight ahead
    view = render(textured_wall(rgba(image)), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    found = corners(view)
    assert found and found[0].kind == "texture"
    # A texel here is 0.17 degrees; the filtered corner can't be placed better than about half of one.
    assert math.hypot(found[0].pitch, found[0].yaw) < 0.15
    value, anchor, offset, is_edge = best_anchor(view, 0.5, 0.0, 0.0)
    assert not is_edge and anchor.kind == "texture" and value > 0.3


def test_one_tile_among_many_is_no_aim_point():
    size = 16
    checks = (np.add.outer(np.arange(256) // size, np.arange(256) // size) % 2) * 200 + 30
    # 20 repeats: a check is 1.25u, 0.14 degrees at 500u - dozens of identical corners around the aim.
    view = render(textured_wall(rgba(checks), repeats=20), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    assert len(corners(view)) > 20
    assert best_anchor(view, 0.5, 0.0, 0.0)[0] < 0.2


def test_faint_texture_makes_no_edges():
    rng = np.random.default_rng(0)
    plaster = 170 + rng.integers(-15, 16, (256, 256))  # +-9%: plaster's own variation
    view = render(textured_wall(rgba(plaster), repeats=4), (0, 0, 0), 0.0, 0.0, 1.0, 0.02)
    assert corners(view) == []
    assert best_anchor(view, 0.5, 0.0, 0.0)[0] == 0.0


def test_a_view_sees_through_the_holes_of_a_cut_out_surface():
    # A railing-like quad 300u ahead: its left half cut out (alpha 0), its right half solid; a plain wall behind.
    railing = np.full((4, 4, 4), 90, np.uint8)
    railing[..., 3] = 255
    railing[:, :2, 3] = 0
    vertices = np.array([(300, 200, 200), (300, -200, 200), (300, -200, -200), (300, 200, -200),
                         (600, 200, 200), (600, -200, 200), (600, -200, -200), (600, 200, -200)], np.float32)
    triangles = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], np.int32)
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]] * 2, np.float32)
    wall = np.full((1, 1, 4), 220, np.uint8)
    textures = Textures(uv, np.array([0, 0, 1, 1], np.int32), [railing, wall], np.ones((2, 4), np.float32),
                        np.array([0.5, 0.0], np.float32))
    scene = Scene(vertices, triangles, np.zeros(4, np.uint8), textures)
    view = render(scene, (0, 0, 0), 0.0, 0.0, 10.0, 1.0)
    left, right = view.depth[10, 5], view.depth[10, 15]  # yaw +5 (left) and -5 (right)
    assert abs(left - 600 / math.cos(math.radians(5))) < 1 and abs(right - 300 / math.cos(math.radians(5))) < 1
    assert abs(view.colour[10, 5, 0] - 220 / 255) < 1e-3


def test_spot_findability_and_aim_are_scored_separately():
    from grenadelab.orienteer import SPOT_SCORES, HasOrienteer, Orienteer, SpotFindability
    from grenadelab.targets import MIRAGE_WINDOW
    orienteer = HasOrienteer()
    spot = SpotFindability(orienteer)
    lineup = Lineup(Throw((0, 0, 0), 0, 0), (0, 0, 0), 0.0, 0.0)
    for kind in ("spawn", "corner", "wall", "open"):
        orienteer.assess = lambda l, t, kind=kind: Orienteer(0.8 * SPOT_SCORES[kind], 0.8, SPOT_SCORES[kind], kind, 0.5)
        assert orienteer.value(lineup, MIRAGE_WINDOW) == 0.8  # the aim point alone
        assert spot.value(lineup, MIRAGE_WINDOW) == SPOT_SCORES[kind]
    assert SPOT_SCORES["corner"] > SPOT_SCORES["wall"] > SPOT_SCORES["open"]
