import math

import numpy as np

from grenadelab.geometry import SEE_THROUGH, SOLID, Scene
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
