import json
import math

import numpy as np
import pytest

from grenadelab import he, he_search, metrics
from grenadelab.he import HEModel
from grenadelab.he_search import HEs
from grenadelab.lineups import Lineup
from grenadelab.metrics import HEDamage, WarningTime
from grenadelab.runs import Run
from grenadelab.targets import HETarget, add_target, load_targets
from grenadelab.throws import Throw

TICK = 1 / 64
ENEMIES = ((0.0, 0.0, 0.0), (1000.0, 0.0, 0.0))
TARGET = HETarget("de_mirage", "test-he", ENEMIES, min_damage=20.0)
MODEL = HEModel(fuse_ticks=100, bot_fuse_ticks=100, standin_elasticity=0.45, standin_fuse_ticks=101,
                damage=99.0, radius=350.0, reference_height=36.0,
                falloff={"armored": ((0.0, 60.0), (100.0, 40.0), (300.0, 0.0)),
                         "unarmored": ((0.0, 100.0), (100.0, 70.0), (300.0, 0.0))})


class Walls:
    """A stand-in for the map's geometry: nothing can be seen across x = wall_x."""

    def __init__(self, wall_x: float = math.inf):
        self.wall_x = wall_x

    def visible_many(self, origins, targets):
        o, t = np.asarray(origins, float), np.asarray(targets, float)
        return (o[:, 0] < self.wall_x) == (t[:, 0] < self.wall_x)


@pytest.fixture
def model(monkeypatch):
    for module in (he, he_search, metrics):
        monkeypatch.setattr(module, "he_model", lambda: MODEL)
    return MODEL


def scene(monkeypatch, wall_x=math.inf):
    monkeypatch.setattr(he, "_scene", lambda _map: Walls(wall_x))


def test_an_he_target_keeps_its_enemies_through_the_targets_file(tmp_path):
    target = HETarget("de_mirage", "window-he", ((-1240.0, -720.0, -100.0), (-1170.0, -750.0, -168.0)), armor=0,
                      helmet=False, min_damage=30.0)
    path = tmp_path / "targets.json"
    path.write_text("[]")
    add_target(target, path=path)
    assert load_targets(path) == [target]
    assert target.pos == (-1205.0, -735.0, -134.0)
    assert json.loads(path.read_text())[0]["grenade"] == "he"


def test_damage_falls_off_as_measured_and_stops_past_the_table():
    assert MODEL.damage_at(50.0, armored=True) == pytest.approx(50.0)
    assert MODEL.damage_at(200.0, armored=False) == pytest.approx(35.0)
    assert MODEL.damage_at(301.0, armored=True) == 0.0
    assert MODEL.most_damage(armored=True) == 60.0


def test_the_expected_damage_is_none_where_the_map_hides_the_enemy(model, monkeypatch):
    scene(monkeypatch, wall_x=500.0)
    # 100u from the first enemy's reference point (36u above its feet), across the wall from the second.
    [hit, miss, never] = he.evaluate(TARGET, [(100.0, 0.0, 36.0), (101.0, 0.0, 36.0), None])
    assert hit["damage"] == [pytest.approx(40.0), 0.0]
    assert TARGET.damage(hit) == pytest.approx(20.0)
    assert TARGET.is_hit(hit) and not TARGET.is_hit(miss) and not TARGET.is_hit(never)
    assert TARGET.closeness(hit) == pytest.approx(100.0) and TARGET.closeness(never) == math.inf


def test_an_enemy_is_warned_from_the_first_tick_it_can_see_the_he(model, monkeypatch):
    scene(monkeypatch, wall_x=500.0)
    # The HE flies from behind the wall (x > 500) towards the first enemy: it comes into its sight on the 5th point.
    path = [(900.0 - 100.0 * i, 0.0, 50.0) for i in range(9)]
    # Path points are ticks 2, 3, ...; it goes off on tick 10, the path's last point.
    warnings = he.warning_per_spot(TARGET, path, path_start=2, detonate_ticks=10)
    assert warnings[0] == pytest.approx((10 - 2 - 5) * TICK)
    # The second enemy saw it until it crossed the wall, but not where it went off: still warned from the start.
    assert warnings[1] == pytest.approx((10 - 2) * TICK)


def test_warning_counts_the_spots_by_the_damage_done_there(model, monkeypatch):
    scene(monkeypatch, wall_x=500.0)
    path = [(900.0 - 100.0 * i, 0.0, 50.0) for i in range(9)]
    lineup = Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), path[-1], 0.0, 1.0, real_damage=[[30.0, 0.0]],
                    real_path=path, real_path_start=2, real_detonate_ticks=10)
    # Only the first enemy was hurt: its 3 ticks of warning count, the unhurt one's 8 don't.
    assert he.warning_seconds(lineup, TARGET) == pytest.approx(3 * TICK)
    assert WarningTime().value(lineup, TARGET) == pytest.approx(1 - 3 / 100)


def test_damage_metric_takes_the_worst_real_throw_on_average_over_the_spots(model):
    lineup = Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0,
                    real_damage=[[60.0, 0.0], [30.0, 6.0], [60.0, 0.0]])
    assert he.mean_damages(lineup) == [30.0, 18.0, 30.0]
    assert HEDamage().value(lineup, TARGET) == pytest.approx(18.0 / 60.0)
    assert HEDamage().value(Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0), TARGET) == 0.0


def place(throw: Throw) -> tuple[float, float, float]:
    """Where the fake server's HE of a throw goes off: one unit along x per degree of pitch."""
    return 100.0 + throw.pitch, 0.0, 36.0


THROWERS = [(3000.0, 0.0, 0.0)]


class FakeServer:
    """Bot throws go off at place(throw); a blast hurts an enemy at the first spot 50 up to x = 102, else 10, and never
    one at the second. Blasts in fail_once fail the first time."""

    def __init__(self, fail_once: set = frozenset()):
        self.fail_once, self.blasts = set(fail_once), []

    def bot_throw(self, throws, bots=16, options=None):
        assert options == MODEL.bot_options()
        return [{"status": "detonated", "rest": list(place(t)), "startFeet": list(t.feet),
                 "path": [[1.0, 2.0, 3.0], list(place(t))], "pathStart": 1, "detonateTicks": 100} for t in throws]

    def blast(self, blasts, throwers):
        assert throwers == THROWERS
        out = []
        for b in blasts:
            key = (tuple(b["pos"]), tuple(b["victims"][0]["feet"]))
            self.blasts.append(key)
            if key in self.fail_once:
                self.fail_once.discard(key)
                out.append({"status": "no_detonation", "victims": None})
            elif key[1] == ENEMIES[0]:
                out.append({"status": "done", "victims": [{"health": 50 if key[0][0] <= 102 else 10}]})
            else:
                out.append({"status": "done", "victims": [{"health": 0}]})
        return out


def test_real_he_throws_pass_on_the_damage_the_blasts_did(model, tmp_path, monkeypatch):
    monkeypatch.setattr(he_search, "thrower_spots", lambda _map, away: THROWERS)
    good, weak = Throw((0.0, 0.0, 0.0), 0.0, 0.0), Throw((5000.0, 0.0, 0.0), 5.0, 0.0)
    candidates = [Lineup(good, place(good), 0.0, 1.0), Lineup(weak, place(weak), 0.0, 1.0)]
    server = FakeServer(fail_once={(place(good), ENEMIES[1])})
    run = Run(tmp_path, {"t": 1})
    he_search.real_check(run, HEs(run, server, TARGET), candidates)

    good_lineup, weak_lineup = candidates
    # 50 and 0 is 25 on average over the spots: a hit; 10 and 0 isn't.
    assert good_lineup.real_hits == 1.0 and good_lineup.real_forgiveness == 1.0
    assert weak_lineup.real_hits == 0.0
    assert good_lineup.real_damage == [[50, 0]] * 3
    # One path kept, from the first exact throw.
    assert good_lineup.real_path == [[1.0, 2.0, 3.0], list(place(good))]
    assert (good_lineup.real_path_start, good_lineup.real_detonate_ticks) == (1, 100)
    # Every place blasted once per spot (repeats share theirs), and the failed blast again.
    # Pitches -0.5, 0 and 0.5 around each lineup: 6 places.
    assert len(server.blasts) == len(set(server.blasts)) + 1 == 6 * 2 + 1
