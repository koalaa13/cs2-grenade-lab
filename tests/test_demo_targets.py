import json
import math

import numpy as np
import pandas as pd
import pytest

from grenadelab.demo_targets import (AHEAD_MAX, AHEAD_MIN, SOURCE, Held, Landing, Names, earliest_grenade, front_of,
                                     group_landings, he_spots, held_spots, landings, replace_generated, slug, targets_of)
from grenadelab.heatmap import Spot, Stop
from grenadelab.targets import FlashTarget, HETarget, Target, load_targets


def standing(player, side, round_, pos, seconds=5.0, start=10.0, yaw=0.0, place="Window", rate=4):
    """Samples of a player standing at pos for seconds, looking at yaw."""
    n = int(seconds * rate)
    return pd.DataFrame({"player": [player] * n, "side": [side] * n, "round": [round_] * n,
                         "t": start + np.arange(n) / rate, "X": [pos[0]] * n, "Y": [pos[1]] * n, "Z": [pos[2]] * n,
                         "yaw": [yaw] * n, "pitch": [0.0] * n, "place": [place] * n})


def smokes(*rows):
    """Smokes that popped: (x, y, z, side, round, t)."""
    return pd.DataFrame(rows, columns=["X", "Y", "Z", "side", "round", "t"])


def spot(pos=(0.0, 0.0, 0.0), yaw=0.0, rounds=3, place="Window"):
    return Spot(pos, 10.0, place, rounds, 0.5, (8.0, 12.0), 4.0, [{"yaw": yaw, "pitch": 0.0, "share": 0.9}])


def test_landings_group_where_the_smokes_are_densest():
    points = np.array([[0, 0, 0], [60, 0, 0], [120, 0, 0], [180, 0, 0], [500, 0, 0], [0, 0, 200]], float)
    groups = [sorted(g.tolist()) for g in group_landings(points)]
    # The densest smoke (60 or 120: both have three within 96u) takes its neighbours; one on a floor 200u up stays apart.
    assert sorted(map(len, groups), reverse=True) == [3, 1, 1, 1] and [5] in groups and [4] in groups


def test_landings_count_rounds_of_the_throwing_side_only():
    s = smokes((0, 0, 0, "T", 1, 15.0), (20, 0, 0, "T", 2, 17.0), (10, 10, 0, "T", 2, 18.0), (900, 0, 0, "T", 3, 5.0),
               (0, 0, 0, "CT", 4, 30.0))
    samples = standing("a", "CT", 1, (0, 0, 0), place="Window")
    found = landings(s, samples, "T", rounds=10)
    assert [(g.rounds, g.smokes) for g in found] == [(2, 3), (1, 1)]
    assert found[0].pos == (10.0, 0.0, 0.0) and found[0].place == "Window" and found[0].share == 0.2
    assert found[0].time == (16.0, 17.5)
    assert [g.smokes for g in landings(s, samples, "T", 10, during=(0.0, 10.0))] == [1]


def test_held_spots_count_every_enemy_player_and_demo_together():
    # Two players at the same spot in different rounds (rounds of a second demo are numbered on), one also in the
    # first round: three rounds, not four stops.
    samples = pd.concat([standing("a", "CT", 1, (0, 0, 0)), standing("b", "CT", 1, (20, 0, 0)),
                         standing("b", "CT", 2, (10, 5, 0)), standing("c", "CT", 31, (0, 10, 0), yaw=90.0),
                         standing("t", "T", 1, (0, 0, 0)), standing("a", "CT", 3, (2000, 0, 0), place="Mid")],
                        ignore_index=True)
    held = held_spots(samples, "CT")
    assert [(h.spot.place, h.spot.rounds) for h in held] == [("Window", 3), ("Mid", 1)]
    assert held[0].spot.share == 0.75
    # Held at 10-15 s: nothing held from 20 s on.
    assert held_spots(samples, "CT", during=(20.0, 40.0)) == []


def stop(round_, centre, seconds=4.0):
    return Stop(round_, 10.0, 10.0 + seconds, standing("a", "CT", round_, centre, seconds))


def test_an_he_target_covers_the_spots_an_enemy_stands_on_apart():
    group = [stop(1, (0, 0, 0), 20), stop(2, (30, 0, 0)), stop(3, (0, 150, 0)), stop(4, (160, 0, 0))]
    he = he_spots(group)
    assert he[0] == (0.0, 0.0, 0.0) and sorted(he[1:]) == [(0.0, 150.0, 0.0), (160.0, 0.0, 0.0)]
    # All stops within HOLD_RADIUS of the middle (of all the time held): one spot.
    assert he_spots([stop(1, (0, 0, 0)), stop(2, (40, 0, 0))]) == [(20.0, 0.0, 0.0)]


def test_the_smoke_in_front_lands_on_the_nearest_floor_they_see_along_their_view():
    flat = lambda x, y: [0.0]
    assert front_of(spot(yaw=90.0), flat) == (0.0, AHEAD_MIN, 0.0)
    # A wall hides the floor nearer than 250u: the first floor seen past it.
    seen = lambda eye, p: math.hypot(p[0] - eye[0], p[1] - eye[1]) >= 250
    x, y, z = front_of(spot(yaw=0.0), flat, seen)
    assert 250 <= x < 250 + 16 and (y, z) == (0.0, 0.0)
    # Nothing in view within AHEAD_MAX, no floor there, or no way they look: none.
    assert front_of(spot(), flat, lambda eye, p: math.dist(eye, p) > AHEAD_MAX + 100) is None
    assert front_of(spot(), lambda x, y: []) is None
    assert front_of(Spot((0, 0, 0), 1.0, "", 2, 0.5, (0, 1), 2.0, []), flat) is None


def test_without_the_geometry_the_smoke_in_front_stays_on_the_spots_floor():
    # A floor 100u below (the mid floor under a window) can't be checked for being in view.
    assert front_of(spot(), lambda x, y: [-100.0]) is None
    assert front_of(spot(), lambda x, y: [-100.0, 10.0]) == (AHEAD_MIN, 0.0, 10.0)


def test_target_names_come_from_places():
    assert [slug(p) for p in ("SnipersNest", "CTSpawn", "BombsiteA", "TopofMid", "")] == [
        "snipers-nest", "ct-spawn", "bombsite-a", "topof-mid", "spot"]
    names = Names({"window-flash"})
    assert names(("held", 1), "Window", "flash") == "window-flash-demo"
    assert names(("held", 1), "Window", "he") == "window-he"
    assert names(("held", 2), "Window", "he") == "window-2-he"
    assert names(("landing", 1), "Window", "smoke-landing") == "window-smoke-landing"
    assert Names(set(), "CT")(("held", 1), "TSpawn", "flash") == "t-spawn-flash-by-ct"


def test_generated_targets_replace_only_their_own(tmp_path):
    path = tmp_path / "targets.json"
    hand = {"map": "de_mirage", "name": "window", "pos": [1, 2, 3], "radius": 60.0}
    old = {"map": "de_mirage", "name": "old-smoke-on", "pos": [0, 0, 0], "radius": 60.0, "side": "T", "source": SOURCE}
    other = {**old, "name": "old-smoke-on-by-ct", "side": "CT"}
    path.write_text(json.dumps([hand, old, other]))
    found = [Landing((5.0, 6.0, 7.0), 30.0, "Window", 4, 0.4, (10.0, 14.0), 5),
             Landing((50.0, 6.0, 7.0), 0.0, "Mid", 1, 0.1, (3.0, 3.0), 1)]
    held = [Held(spot((100.0, 0.0, 0.0), yaw=45.0, rounds=3), [(100.0, 0.0, 0.0), (180.0, 0.0, 0.0)],
                 front=(250.0, 150.0, 0.0)),
            Held(spot((900.0, 0.0, 0.0), rounds=2, place="Mid"), [(900.0, 0.0, 0.0)]),
            Held(spot((-900.0, 0.0, 0.0), rounds=1, place="Shop"), [(-900.0, 0.0, 0.0)])]
    rows = targets_of("de_mirage", "T", found, held, 10, "a.dem", 3, Names({"window"}))
    replace_generated("de_mirage", "T", rows, path)
    targets = {t.name: t for t in load_targets(path)}
    # The hand-made target and the other side's generated one stay; seen in one round only isn't written.
    assert set(targets) == {"window", "old-smoke-on-by-ct", "window-smoke-landing", "window-smoke-front",
                            "window-smoke-on", "window-flash", "window-he", "mid-smoke-on", "mid-flash", "mid-he"}
    assert targets["window-smoke-landing"] == Target("de_mirage", "window-smoke-landing", (5.0, 6.0, 7.0), 60.0)
    assert targets["window-smoke-front"].pos == (250.0, 150.0, 0.0)
    flash = targets["window-flash"]
    assert isinstance(flash, FlashTarget) and flash.enemies[0].pos == (100.0, 0.0, 0.0) and flash.enemies[0].yaw == 45
    assert isinstance(targets["window-he"], HETarget) and len(targets["window-he"].enemies) == 2
    assert held[0].names["flash"] == "window-flash"
    note = next(r["note"] for r in json.loads(path.read_text()) if r["name"] == "window-he")
    assert "CT held Window in 3 of 10 rounds" in note and "a.dem" in note
    # Run again: the same targets, not twice.
    replace_generated("de_mirage", "T", targets_of("de_mirage", "T", found, held, 10, "a.dem", 3, Names({"window"})),
                      path)
    assert len(load_targets(path)) == len(targets)


@pytest.mark.parametrize("top", [0, 1])
def test_top_limits_each_kind(top):
    held = [Held(spot((i * 500.0, 0.0, 0.0), rounds=5 - i), [(i * 500.0, 0.0, 0.0)]) for i in range(3)]
    rows = targets_of("de_mirage", "T", [], held, 10, "a.dem", top, Names(set()))
    assert len(rows) == 3 * top  # smoke-on, flash, he (no smoke in front without one)


def test_grenades_get_anywhere_when_the_sides_first_smokes_pop():
    s = smokes(*[(0, 0, 0, "T", r, 7.0 + r) for r in range(20)], (0, 0, 0, "CT", 1, 1.0))
    assert earliest_grenade(s, "T") == pytest.approx(7.95)
    assert earliest_grenade(s.iloc[:0], "T") == 0.0
