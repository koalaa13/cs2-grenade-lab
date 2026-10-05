import json
import math

import numpy as np
import pytest

from grenadelab import molotov_search, molotovs, nav, rank
from grenadelab.lineups import Lineup
from grenadelab.metrics import FireBurn, FireWarning
from grenadelab.molotov_search import Molotovs
from grenadelab.molotovs import MolotovModel
from grenadelab.runs import Run
from grenadelab.targets import MolotovTarget, add_target, load_targets
from grenadelab.throws import Throw

TICK = 1 / 64
ENEMIES = ((0.0, 0.0, 0.0), (100.0, 0.0, 0.0))
TARGET = MolotovTarget("de_mirage", "test-molly", ENEMIES, min_burn=3.0)
MODEL = MolotovModel(
    elasticity=0.45, gravity_scale=0.4, fuse_seconds=2.0, air_ticks=129, air_fire_lit_up_to=100.0,
    air_fire_unlit_from=148.0, fire_ticks={"molotov": 449, "incgrenade": 352}, spread={"molotov": 150.0, "incgrenade": 110.0},
    coverage={"molotov": ((0.0, 1.0), (100.0, 1.0), (200.0, 0.0)), "incgrenade": ((0.0, 1.0), (100.0, 0.0))},
    first_ticks=27, interval_ticks=12.8, reach=60.0, above=63.0, below=72.0,
    standin_elasticity=0.45, burst_slope=30.0, standin_fuse_ticks=129)


class Walls:
    """A stand-in for the map's geometry: nothing can be seen across x = wall_x."""

    def __init__(self, wall_x: float = math.inf):
        self.wall_x = wall_x

    def visible_many(self, origins, targets):
        o, t = np.asarray(origins, float), np.asarray(targets, float)
        return (o[:, 0] < self.wall_x) == (t[:, 0] < self.wall_x)


@pytest.fixture
def model(monkeypatch):
    for module in (molotovs, molotov_search):
        monkeypatch.setattr(module, "molotov_model", lambda: MODEL)
    return MODEL


def scene(monkeypatch, wall_x=math.inf):
    monkeypatch.setattr(molotovs, "_scene", lambda _map: Walls(wall_x))


def fire(start: int, flames: list[tuple[tuple[float, float, float], int]], ticks: int = 449) -> dict:
    """A fire as the plugin records it: flames (position, ticks after the fire appeared when lit), all out at the end."""
    return {"start": start, "end": start + ticks, "origin": list(flames[0][0]),
            "flames": [{"pos": list(p), "start": start + lit, "end": start + ticks - 1, "normal": [0, 0, 1]}
                       for p, lit in flames]}


def test_a_molotov_target_keeps_its_spots_through_the_targets_file(tmp_path):
    target = MolotovTarget("de_mirage", "window-molly", ((-1240.0, -720.0, -168.0), (-1170.0, -750.0, -168.0)),
                           side="CT", min_burn=4.0)
    path = tmp_path / "targets.json"
    path.write_text("[]")
    add_target(target, path=path)
    assert load_targets(path) == [target]
    assert json.loads(path.read_text())[0]["grenade"] == "molotov"
    # A CT throws an incendiary: it burns differently.
    assert target.weapon == "incgrenade" and TARGET.weapon == "molotov"


def test_a_flame_hurts_a_player_whose_box_is_within_reach_and_not_too_high():
    flame = (0.0, 0.0, 0.0)
    # The box is 32u wide: 76u along an axis is 60u from it, but 76u diagonally (53.7u each way) is only 53.4u.
    assert MODEL.hurts(flame, (76.0, 0.0, 0.0)) and not MODEL.hurts(flame, (76.5, 0.0, 0.0))
    assert MODEL.hurts(flame, (53.7, 53.7, 0.0)) and not MODEL.hurts(flame, (60.0, 60.0, 0.0))
    # Feet at most 63u above the flame, at most a player's height (72u) below it.
    assert MODEL.hurts(flame, (0.0, 0.0, 63.0)) and not MODEL.hurts(flame, (0.0, 0.0, 64.0))
    assert MODEL.hurts(flame, (0.0, 0.0, -72.0)) and not MODEL.hurts(flame, (0.0, 0.0, -73.0))


def test_a_fire_does_damage_every_two_tenths_from_27_ticks_in_until_it_goes_out():
    ticks = MODEL.damage_ticks(fire(100, [((0.0, 0.0, 0.0), 0)]))
    assert ticks[:4] == [127, 140, 153, 165] and ticks[-1] < 549 and len(ticks) == 33
    assert MODEL.full_burn("molotov") == pytest.approx((449 - 27) * TICK)


def test_a_spot_burns_from_the_first_damage_a_lit_flame_reaches_it_until_the_fire_goes_out(model):
    # The first enemy is on the flame lit at once; the second 70u from one lit 30 ticks in (after the first damage, at 27).
    f = fire(10, [((0.0, 0.0, 0.0), 0), ((30.0, 0.0, 0.0), 30)])
    assert molotovs.reach_ticks(TARGET, f) == [37, 50]
    # Burns are kept to 0.1 ms.
    assert molotovs.burn_per_spot(TARGET, f) == [pytest.approx((459 - 37) * TICK, abs=1e-4),
                                                 pytest.approx((459 - 50) * TICK, abs=1e-4)]
    # A spot the fire never reaches, and no fire at all, burn nothing.
    far = MolotovTarget("de_mirage", "far", ((0.0, 0.0, 0.0), (500.0, 0.0, 0.0)))
    assert molotovs.burn_per_spot(far, f)[1] == 0.0
    assert molotovs.burn_per_spot(TARGET, None) == [0.0, 0.0]
    assert not TARGET.is_hit({"burn": molotovs.burn_per_spot(far, f)})
    assert TARGET.is_hit({"burn": molotovs.burn_per_spot(TARGET, f)})


def test_a_stand_in_expects_the_share_of_real_fires_that_reach_a_spot_it_can_see(model, monkeypatch):
    scene(monkeypatch)
    full = MODEL.full_burn("molotov")
    floor = {"status": "detonated", "rest": [-50.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0]}
    [near] = molotovs.evaluate(TARGET, [floor])
    # 50u and 150u from the spots: all real fires reach the first, half the second.
    assert near["burn"] == [pytest.approx(full, abs=1e-4), pytest.approx(full / 2, abs=1e-4)]
    assert TARGET.is_hit(near) and near["near"] == pytest.approx(150.0)
    # Across a wall (x = 50) from the first spot: no fire reaches it; the second is 50u away on its side.
    scene(monkeypatch, wall_x=50.0)
    [behind] = molotovs.evaluate(TARGET, [{**floor, "rest": [150.0, 0.0, 0.0]}])
    assert behind["burn"][0] == 0.0 and behind["burn"][1] == pytest.approx(full, abs=1e-4)


def test_an_air_burst_lights_a_fire_only_near_the_floor_below(model, monkeypatch):
    scene(monkeypatch)
    monkeypatch.setattr(nav, "floor_heights", lambda _map, x, y: [-200.0, 0.0])
    low = {"status": "detonated", "rest": [0.0, 0.0, 100.0], "normal": None}
    high = {**low, "rest": [0.0, 0.0, 130.0]}
    [lit, unlit, never] = molotovs.evaluate(TARGET, [low, high, {"status": "timeout", "rest": [0.0, 0.0, 0.0]}])
    # The fire starts on the floor under the burst (124u is the measured line: lit at 100, not at 148).
    assert lit["rest"] == [0.0, 0.0, 0.0]
    assert unlit is None and never is None
    assert TARGET.closeness(never) == math.inf


def test_an_enemy_is_warned_from_first_seeing_the_molotov_until_its_fire_reaches_them(model, monkeypatch):
    scene(monkeypatch, wall_x=50.0)
    # The molotov flies from behind the wall towards the first enemy: in its sight only at the 6th path point.
    path = [(450.0 - 100.0 * i, 0.0, 50.0) for i in range(6)]
    f = fire(10, [((0.0, 0.0, 0.0), 0), ((30.0, 0.0, 0.0), 30)])
    # Path points are ticks 2, 3, ...: seen on tick 7, the fire reaches the first enemy on tick 37.
    warnings = molotovs.warning_per_spot(TARGET, path, path_start=2, fire=f)
    assert warnings[0] == pytest.approx((37 - 7) * TICK)
    # The second enemy (x = 100, the molotov's side of the wall) saw it from the start; reached on tick 50.
    assert warnings[1] == pytest.approx((50 - 2) * TICK)


def test_burn_metric_takes_the_spot_that_burns_least_in_the_worst_throw(model, monkeypatch):
    scene(monkeypatch)
    f = fire(10, [((0.0, 0.0, 0.0), 0)])
    lineup = Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0,
                    real_burns=[[6.0, 3.3], [6.0, 4.0]], real_fire=molotovs.compact_fire(f),
                    real_path=[(0.0, 0.0, 50.0)], real_path_start=5)
    assert FireBurn().value(lineup, TARGET) == pytest.approx(3.3 / MODEL.full_burn("molotov"))
    # Seen from tick 5, reaching the first spot on tick 37 (32 ticks); the second, unreached, counts by its burn.
    warning = molotovs.warning_seconds(lineup, TARGET)
    assert warning == pytest.approx((6.0 * 32 * TICK + 3.3 * 0.0) / 9.3)
    assert FireWarning().value(lineup, TARGET) == pytest.approx(1 - warning / 2.0)
    assert FireBurn().value(Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0), TARGET) == 0.0


def test_molotov_targets_are_scored_by_the_molotov_scorer():
    assert rank.scorer_for(TARGET) is rank.MOLOTOV_SCORER
    weights = {m.name: w for m, w in rank.MOLOTOV_SCORER.metrics}
    assert weights["burn"] == 1.0 and weights["warning"] == 0.5 and weights["safety"] == 1.0


def burst_x(throw: Throw) -> float:
    """Where the fake server's molotov of a throw starts its fire: one unit along x per degree of pitch."""
    return 50.0 + throw.pitch


class FakeServer:
    """Bot throws burst at burst_x(throw) and burn a single flame there; throws in fail_once collide the first time."""

    def __init__(self, fail_once: set = frozenset()):
        self.fail_once, self.thrown = set(fail_once), []

    def bot_throw(self, throws, bots=16, options=None):
        assert options == MODEL.bot_options("molotov")
        out = []
        for t in throws:
            self.thrown.append(t)
            if t in self.fail_once:
                self.fail_once.discard(t)
                out.append({"status": "collided"})
                continue
            x = burst_x(t)
            out.append({"status": "burned", "rest": [x, 0.0, 10.0], "startFeet": list(t.feet),
                        "path": [[1.0, 2.0, 3.0], [x, 0.0, 10.0]], "pathStart": 1, "detonateTicks": 40,
                        "fire": fire(40, [((x, 0.0, 0.0), 0)])})
        return out


def test_real_molotov_throws_pass_on_the_burn_at_the_spot_that_burns_least(model, tmp_path):
    # Bursting at x = 50 the single flame reaches both spots (50u from each); at x = 140 only the second.
    good, weak = Throw((0.0, 0.0, 0.0), 0.0, 0.0), Throw((5000.0, 0.0, 0.0), 90.0, 0.0)
    candidates = [Lineup(good, (50.0, 0.0, 0.0), 0.0, 1.0), Lineup(weak, (140.0, 0.0, 0.0), 0.0, 1.0)]
    server = FakeServer(fail_once={good})
    run = Run(tmp_path, {"t": 1})
    molotov_search.real_check(run, Molotovs(run, server, TARGET), candidates)

    good_lineup, weak_lineup = candidates
    assert good_lineup.real_hits == 1.0 and good_lineup.real_forgiveness == 1.0
    assert weak_lineup.real_hits == 0.0
    burn = (449 - 27) * TICK
    assert good_lineup.real_burns == [[pytest.approx(burn, abs=1e-4), pytest.approx(burn, abs=1e-4)]] * 3
    # The first repeat's fire and flight are kept for the warning; real_rests are where the fires started.
    assert good_lineup.real_fire["flames"] == [{"pos": [50.0, 0.0, 0.0], "start": 40}]
    assert good_lineup.real_path == [[1.0, 2.0, 3.0], [50.0, 0.0, 10.0]] and good_lineup.real_path_start == 1
    assert good_lineup.real_rests == [[50.0, 0.0, 0.0]] * 3
    # The collided throw was thrown again (search.bot_throws), never counted as a miss.
    assert server.thrown.count(good) == 4
