import math

from grenadelab import search
from grenadelab.runs import Run
from grenadelab.search import GRID_PITCH, GRID_SPEED, GRID_YAW, GRID_YAW_W, GROW_PITCH, GROW_SPEED, Plan
from grenadelab.targets import MIRAGE_WINDOW as TARGET
from grenadelab.throws import Throw

SPOT = (0.0, -600.0, -166.0)


def test_refine_grid_also_varies_w_tap_speed():
    grid = search.refine_grid([((SPOT, "wjump", 20.0), Throw(SPOT, -40.0, -170.0, "wjump", 20.0)),
                               ((SPOT, "jump", None), Throw(SPOT, -40.0, -170.0, "jump"))])
    wtap = [t for key, _, t in grid if key[1] == "wjump"]
    jump = [t for key, _, t in grid if key[1] == "jump"]
    assert len(wtap) == len(GRID_YAW_W) * len(GRID_PITCH) * len(GRID_SPEED)
    assert sorted({t.speed for t in wtap}) == [15.0, 17.5, 20.0, 22.5, 25.0]
    assert len(jump) == len(GRID_YAW) * len(GRID_PITCH) and all(t.speed is None for t in jump)


def test_forgiveness_counts_neighbouring_aims_at_the_same_speed():
    key = (SPOT, "wjump", 20.0)
    throw = Throw(SPOT, -40.0, -170.0, "wjump", 20.0)
    hit, miss = TARGET.pos, None
    # Cell (1, 1, 0) has all 8 neighbours hitting at its speed; (1, 1, 1) hits alone at the next speed.
    cells = [(i, j, 0) for i in range(3) for j in range(3)] + [(1, 1, 1), (0, 0, 2)]
    grid = [(key, cell, throw) for cell in cells]
    rests = [hit] * 10 + [miss]
    [lineup] = search.grid_candidates(TARGET, grid, rests)
    assert lineup.forgiveness == 1.0


def test_grow_tries_the_neighbours_of_close_families_once(monkeypatch):
    monkeypatch.setattr(search, "floor_near", lambda _map, x, y, z, within: (x, y, z))
    plan = Plan("t", "grid", grow_step=64.0, grow_within=150.0)
    near = (SPOT, "jump", None)
    far = ((1000.0, -600.0, -166.0), "jump", None)
    wtap = ((SPOT[0] + 128.0, SPOT[1], SPOT[2]), "wjump", 30.0)
    best = {
        near: (40.0, Throw(SPOT, -40.0, -171.0, "jump")),
        far: (400.0, Throw(far[0], -40.0, -175.0, "jump")),
        wtap: (100.0, Throw(wtap[0], -45.0, -170.0, "wjump", 32.5)),
    }
    throws = search.grow_throws(TARGET, plan, best)
    spots = {(key[0], key[1]) for key, _ in throws}
    # The far family isn't grown; the two close ones each get 8 neighbours 64u away.
    assert len(spots) == 16
    assert all(math.dist(s[:2], SPOT[:2]) == 64.0 or math.dist(s[:2], SPOT[:2]) == 64.0 * math.sqrt(2)
               for s, m in spots if m == "jump")
    # Each neighbour starts from the family's best throw, re-aimed: the same offset from the straight line.
    jump = [t for key, t in throws if key[1] == "jump"]
    assert len(jump) == 8 * len(GROW_PITCH)
    offset = -171.0 - search.yaw_towards(SPOT, TARGET.pos)
    assert all(abs(t.yaw - search.yaw_towards(t.feet, TARGET.pos) - offset) < 1e-9 for t in jump)
    # W-tap neighbours also try speeds around the family's best speed (not the sweep's).
    w = [t for key, t in throws if key[1] == "wjump"]
    assert len(w) == 8 * len(GROW_PITCH) * len(GROW_SPEED)
    assert sorted({t.speed for t in w}) == [32.5 + v for v in GROW_SPEED]


def test_a_neighbour_that_is_already_a_family_is_not_grown_again(monkeypatch):
    monkeypatch.setattr(search, "floor_near", lambda _map, x, y, z, within: (x, y, z))
    plan = Plan("t", "grid", grow_step=64.0, grow_within=150.0)
    other = (SPOT[0] + 64.0, SPOT[1], SPOT[2])
    best = {
        (SPOT, "jump", None): (40.0, Throw(SPOT, -40.0, -171.0, "jump")),
        (other, "jump", None): (500.0, Throw(other, -40.0, -171.0, "jump")),
    }
    spots = {key[0] for key, _ in search.grow_throws(TARGET, plan, best)}
    assert other not in spots and len(spots) == 7


def test_only_the_closest_w_tap_family_of_a_spot_grows(monkeypatch):
    monkeypatch.setattr(search, "floor_near", lambda _map, x, y, z, within: (x, y, z))
    plan = Plan("t", "grid", grow_step=64.0, grow_within=150.0)
    best = {
        (SPOT, "wjump", 20.0): (90.0, Throw(SPOT, -42.0, -171.0, "wjump", 20.0)),
        (SPOT, "wjump", 50.0): (30.0, Throw(SPOT, -50.0, -171.0, "wjump", 52.5)),
        (SPOT, "jump", None): (120.0, Throw(SPOT, -40.0, -171.0, "jump")),
    }
    throws = search.grow_throws(TARGET, plan, best)
    assert {key[2] for key, _ in throws if key[1] == "wjump"} == {50.0}
    assert {t.speed for key, t in throws if key[1] == "wjump"} == {52.5 + v for v in GROW_SPEED}
    assert len({key for key, _ in throws}) == 16  # 8 neighbours for W-tap jumps, 8 for jumps


def test_spots_are_where_the_game_stands_a_player(tmp_path):
    class Bots:
        def settle(self, spots):
            # The first spot drops 3u to the floor, the second lands where the first did, no bot rests on the third.
            out = {(0.0, 0.0, 10.0): [0.0, 0.0, 7.0], (0.5, 0.0, 9.0): [0.0, 0.0, 7.0], (50.0, 0.0, 0.0): None,
                   (90.0, 0.0, 0.0): [90.0, 0.0, 1.5]}
            return [{"status": "settled", "startFeet": out[s]} if out[s] else {"status": "moving"} for s in spots]

    spots, spawns = search.spots_on_floor(Run(tmp_path, {}), Bots(),
                                          [(0.0, 0.0, 10.0), (0.5, 0.0, 9.0), (50.0, 0.0, 0.0), (90.0, 0.0, 0.0)], 2)
    assert spots == [(0.0, 0.0, 7.0), (90.0, 0.0, 1.5)] and spawns == 1
