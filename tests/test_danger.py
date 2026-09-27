import math

import pytest

from grenadelab import danger
from grenadelab.danger import (ENEMY_SPEED, FRIENDLY_SPEED, LADDER_SPEED, NEEDED_MARGIN, SETUP_SECONDS, DangerModel,
                               PositionSafety, Reach, area_at, build_graph, danger_of)
from grenadelab.lineups import Lineup
from grenadelab.targets import MIRAGE_WINDOW
from grenadelab.throws import Throw


def square(area_id, x0, y0, size=100.0, z=0.0):
    """A square nav area as NavDump writes it; edges 0..3 are bottom, right, top, left."""
    corners = [[x0, y0, z], [x0 + size, y0, z], [x0 + size, y0 + size, z], [x0, y0 + size, z]]
    return {"id": area_id, "corners": corners}


def corridor(length=10, one_way_from=None):
    """Squares 1..length in a row along x, each connected to its neighbours both ways, except that area
    one_way_from only leads back (a drop: nothing leads into it)."""
    areas = [square(n, (n - 1) * 100.0, 0.0) for n in range(1, length + 1)]
    graph = []
    for n in range(1, length + 1):
        right = [n + 1] if n < length and n + 1 != one_way_from else []
        left = [n - 1] if n > 1 and n - 1 != one_way_from else []
        graph.append({"id": n, "flags": 0, "connections": [[], right, [], left]})
    return build_graph(areas, {"areas": graph, "ladders": []})


def test_danger_is_half_at_the_needed_margin_and_falls_with_more_time():
    assert danger_of(NEEDED_MARGIN) == pytest.approx(0.5)
    margins = [-10, -2, 0, 2, 4, 8, 30, 1000]
    dangers = [danger_of(m) for m in margins]
    assert dangers == sorted(dangers, reverse=True)
    assert dangers[0] > 0.99 and dangers[-1] == 0.0


def test_paths_run_straight_through_the_areas():
    graph = corridor()
    reach = Reach(graph, [(0, (50.0, 50.0, 0.0))], FRIENDLY_SPEED)
    # Straight down the corridor: the crossings lie on the line, so the time is distance / speed.
    assert reach.at(9, (950.0, 50.0, 0.0)) == pytest.approx(900.0 / FRIENDLY_SPEED)
    # A point off the line: via the crossings, never faster than the straight line.
    assert reach.at(9, (950.0, 90.0, 0.0)) >= math.dist((50, 50), (950, 90)) / FRIENDLY_SPEED


def test_a_one_way_drop_cannot_be_walked_back_up():
    graph = corridor(length=5, one_way_from=5)
    reach = Reach(graph, [(0, (50.0, 50.0, 0.0))], FRIENDLY_SPEED)
    assert reach.at(4, (450.0, 50.0, 0.0)) == math.inf
    back = Reach(graph, [(4, (450.0, 50.0, 0.0))], FRIENDLY_SPEED)
    assert back.at(0, (50.0, 50.0, 0.0)) == pytest.approx(400.0 / FRIENDLY_SPEED)


def test_a_ladder_costs_its_climb():
    areas = [square(1, 0.0, 0.0), square(2, 0.0, 0.0, z=136.0)]
    graph = {"areas": [{"id": 1, "flags": 0, "connections": [[], [], [], []]},
                       {"id": 2, "flags": 0, "connections": [[], [], [], []]}],
             "ladders": [{"id": 1, "top": [50, 100, 136], "bottom": [50, 100, 0], "width": 32, "length": 136,
                          "topAreas": [2], "bottomAreas": [1]}]}
    reach = Reach(build_graph(areas, graph), [(0, (50.0, 50.0, 0.0))], FRIENDLY_SPEED)
    expected = 50.0 / FRIENDLY_SPEED + 136.0 / LADDER_SPEED + 50.0 / FRIENDLY_SPEED
    assert reach.at(1, (50.0, 50.0, 136.0)) == pytest.approx(expected)


def test_a_point_belongs_to_the_area_whose_floor_is_closest_in_height():
    areas = [square(1, 0.0, 0.0), square(2, 0.0, 0.0, z=100.0)]
    graph = build_graph(areas, {"areas": [{"id": n, "flags": 0, "connections": [[], [], [], []]} for n in (1, 2)]})
    assert area_at(graph, (50.0, 50.0, 90.0)) == 1
    assert area_at(graph, (50.0, 50.0, 5.0)) == 0
    # Just off the mesh (areas stop short of walls): the nearest area.
    assert area_at(graph, (130.0, 50.0, 0.0)) == 0
    assert area_at(graph, (500.0, 50.0, 0.0)) is None


def model(visible_many=None, length=60):
    """A 6000u corridor: our spawn at x=50, the enemy's at the far end."""
    graph = corridor(length)
    return DangerModel(graph, [(50.0, 50.0, 0.0)], [(length * 100.0 - 50.0, 50.0, 0.0)], visible_many)


def test_a_spot_next_to_our_spawn_is_safe_and_one_next_to_theirs_is_not():
    m = model()
    home = m.assess((150.0, 50.0, 0.0))
    assert home.t_throw == pytest.approx(100.0 / FRIENDLY_SPEED + SETUP_SECONDS)
    assert home.safety > 0.99
    away = m.assess((5850.0, 50.0, 0.0))
    assert away.t_enemy < away.t_throw and away.safety < 0.01
    # The meeting point is where it gets dangerous: halfway, both sides need about 12 s.
    middle = m.assess((3000.0, 50.0, 0.0))
    assert 0.2 < middle.danger < 1.0


def test_without_line_of_sight_only_territory_counts():
    a = model().assess((1000.0, 50.0, 0.0))
    assert a.exposure is None and a.danger == a.territory


def test_an_enemy_who_can_see_the_spot_in_time_makes_it_dangerous():
    # The enemy can reach x >= 4000 early; from there it "sees" everything (a long open sightline).
    sees_from_far = lambda origins, targets: [o[0] >= 4000.0 for o in origins]
    spot = (1500.0, 50.0, 0.0)
    blind = model(visible_many=lambda origins, targets: [False] * len(origins)).assess(spot)
    seen = model(visible_many=sees_from_far).assess(spot)
    assert blind.exposure == 0.0 and blind.seen_from is None
    assert seen.exposure > 0.9 and seen.seen_from[0] >= 4000.0 and seen.seen_margin < 0
    assert seen.safety < blind.safety


def test_a_sightline_the_enemy_cannot_reach_in_time_is_harmless():
    # Only the enemy's far end sees the spot, but they need ~20 s to get close; the throw is at ~3 s.
    only_from_home = lambda origins, targets: [o[0] <= 300.0 for o in origins]
    a = model(visible_many=only_from_home).assess((150.0, 50.0, 0.0))
    assert a.exposure == 0.0


def test_position_safety_judges_where_the_bot_really_stood():
    metric = PositionSafety(use_geometry=False)
    metric._models[(MIRAGE_WINDOW.map, MIRAGE_WINDOW.side)] = model()
    thrown_at_home = Lineup(Throw((5850.0, 50.0, 0.0), -40.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0,
                            real_feet=(150.0, 50.0, 0.0))
    assert metric.value(thrown_at_home, MIRAGE_WINDOW) > 0.99


def test_enemy_speed_is_the_worst_case():
    # The enemy runs at least as fast as the thrower: a spot equally far from both spawns favours the enemy.
    assert ENEMY_SPEED >= FRIENDLY_SPEED
    assert danger.MIN_DANGER < 0.5


def test_a_box_top_is_reached_by_climbing_from_the_floor_beside_it():
    # Area 2 is a 60u-high box next to area 1, with no walkable connection up.
    areas = [square(1, 0.0, 0.0), square(2, 110.0, 0.0, size=50.0, z=60.0)]
    graph = build_graph(areas, {"areas": [{"id": n, "flags": 0, "connections": [[], [], [], []]} for n in (1, 2)]})
    m = DangerModel(graph, [(10.0, 50.0, 0.0)], [(5000.0, 50.0, 0.0)])
    a = m.assess((120.0, 50.0, 60.0))
    assert a.climbed and a.t_arrive == pytest.approx(110.0 / FRIENDLY_SPEED + danger.JUMP_SECONDS)
    # Too high to climb: no timing, no credit.
    tower = build_graph([square(1, 0.0, 0.0), square(2, 110.0, 0.0, size=50.0, z=200.0)],
                        {"areas": [{"id": n, "flags": 0, "connections": [[], [], [], []]} for n in (1, 2)]})
    b = DangerModel(tower, [(10.0, 50.0, 0.0)], [(5000.0, 50.0, 0.0)]).assess((120.0, 50.0, 200.0))
    assert b.t_arrive == math.inf and b.safety == 0.0
