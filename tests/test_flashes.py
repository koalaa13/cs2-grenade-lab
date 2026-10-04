import json
import math

import pytest

from grenadelab import flash_search
from grenadelab.flashes import (ESCAPE_SECONDS, REACT_SECONDS, blind_score, evaluate, on_screen, quality,
                                reaction_score)
from grenadelab.lineups import Lineup
from grenadelab.metrics import BlindTime, SelfFlash, TurnAway
from grenadelab.search import sweep_throws
from grenadelab.targets import Enemy, FlashTarget, add_target, get_target, load_targets
from grenadelab.throws import TICK, Throw

ENEMY = Enemy((0.0, 0.0, 0.0), 0.0, 0.0)  # eye at (0, 0, 64.06), looking along +x
TARGET = FlashTarget("de_mirage", "test", (ENEMY,), min_blind=1.5)


def everything_visible(origins, targets):
    return [True] * len(origins)


def detonated(path, rest, ticks, blinds=(2.0,), start=0, **extra):
    return {"status": "detonated", "path": [list(p) for p in path], "pathStart": start, "rest": list(rest),
            "detonateTicks": ticks, "blinds": list(blinds), **extra}


def test_a_flash_target_is_read_with_its_enemies_and_written_back(tmp_path):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps([{"map": "de_mirage", "name": "window", "pos": [1, 2, 3], "radius": 60.0}]))
    target = FlashTarget("de_mirage", "flash-window", (Enemy((1.0, 2.0, 3.0), -5.0, 7.0), Enemy((3.0, 4.0, 5.0))))
    add_target(target, note="by hand", path=path)
    assert load_targets(path)[1] == target
    assert get_target("flash-window", path).pos == (2.0, 3.0, 4.0)
    assert json.loads(path.read_text())[1]["enemies"][0] == {"pos": [1.0, 2.0, 3.0], "pitch": -5.0, "yaw": 7.0}


def test_a_flash_works_when_it_blinds_the_enemies_long_enough_on_average():
    two = FlashTarget("m", "t", (ENEMY, ENEMY), min_blind=1.5)
    assert two.is_hit({"pop": [0, 0, 0], "blind": [3.0, 0.0]})
    assert not two.is_hit({"pop": [0, 0, 0], "blind": [2.0, 0.5]})
    assert not two.is_hit(None)
    assert two.closeness({"pop": [0, 0, 0], "blind": [1.0, 0.0]}) == pytest.approx(1.0)
    assert two.closeness({"pop": [0, 0, 0], "blind": [3.0, 3.0]}) == 0.0
    assert two.closeness(None) == math.inf


def test_on_screen_is_the_widescreen_view():
    eye = (0.0, 0.0, 64.06)
    across = math.tan(math.radians(53.0))  # just inside the 16:9 screen's edge (53.13 degrees)
    points = [(100.0, 0.0, 64.06), (-100.0, 0.0, 64.06), (100.0, 100.0 * across, 64.06), (100.0, 140.0, 64.06),
              (100.0, 0.0, 64.06 + 70.0), (100.0, 0.0, 64.06 + 80.0)]
    assert on_screen(ENEMY, points).tolist() == [True, False, True, False, True, False]
    # Looking up 30 degrees, a point straight ahead at eye height is still on screen; one high above it too.
    up = Enemy((0.0, 0.0, 0.0), -30.0, 0.0)
    assert on_screen(up, [(100.0, 0.0, eye[2]), (100.0, 0.0, eye[2] + 150.0)]).tolist() == [True, True]


def test_the_window_runs_from_first_seeing_the_flash_to_it_going_off():
    # Behind the enemy for 10 ticks, then in front of them for 10 more, then it goes off at tick 25.
    path = [(-100.0, 0.0, 64.0)] * 10 + [(100.0, 0.0, 64.0)] * 10
    [out] = evaluate(TARGET, [detonated(path, (100.0, 0.0, 64.0), 25)], everything_visible)
    assert out == {"pop": [100.0, 0.0, 64.0], "blind": [2.0], "window": [round(15 * TICK, 4)]}


def test_a_flash_hidden_until_it_goes_off_leaves_no_time():
    path = [(100.0, 0.0, 64.0)] * 20
    hidden_but_the_pop = lambda origins, targets: [t == (100.0, 0.0, 65.0) for t in targets]
    [out] = evaluate(TARGET, [detonated(path, (100.0, 0.0, 65.0), 30)], hidden_but_the_pop)
    assert out["window"] == [0.0]


def test_path_ticks_count_from_when_the_flash_appeared():
    path = [(100.0, 0.0, 64.0)] * 5
    [out] = evaluate(TARGET, [detonated(path, (100.0, 0.0, 64.0), 96, start=1)], everything_visible)
    assert out["window"] == [round(95 * TICK, 4)]


def test_flashes_that_did_not_go_off_did_nothing_and_unknown_blinds_are_refused():
    assert evaluate(TARGET, [{"status": "timeout", "rest": [0, 0, 0]}], everything_visible) == [None]
    with pytest.raises(ValueError):
        evaluate(TARGET, [detonated([], (1.0, 0.0, 64.0), 10, blinds=(None,))], everything_visible)


def test_a_thrown_flash_also_says_how_long_it_blinded_its_thrower():
    r = detonated([], (100.0, 0.0, 64.0), 96, selfBlind=0.8)
    [standin] = evaluate(TARGET, [r], everything_visible)
    [thrown] = evaluate(TARGET, [r], everything_visible, thrown=True)
    assert "self" not in standin and thrown["self"] == 0.8
    [unblinded] = evaluate(TARGET, [detonated([], (100.0, 0.0, 64.0), 96)], everything_visible, thrown=True)
    assert unblinded["self"] == 0.0


def test_scores_reward_long_blinds_and_no_time_to_turn_away():
    assert blind_score([3.0, 0.0], full_at=3.0) == pytest.approx(0.5)
    assert blind_score([9.0], full_at=3.0) == 1.0
    assert reaction_score([REACT_SECONDS], [2.0]) == 1.0
    assert reaction_score([ESCAPE_SECONDS], [2.0]) == 0.0
    # The enemy it hardly blinds hardly counts.
    assert reaction_score([0.0, 5.0], [3.0, 0.0]) == 1.0
    assert reaction_score([0.0], [0.0]) == 0.0
    assert quality(None) == 0.0
    assert quality({"blind": [3.0], "window": [0.0]}) == 1.0


def lineup(**fields) -> Lineup:
    return Lineup(Throw((0.0, 0.0, 0.0), 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 1.0, **fields)


def test_metrics_take_the_worst_real_repeat():
    l = lineup(real_blinds=[[3.0, 1.5], [2.4, 3.0]], real_windows=[[0.1, 0.2], [0.9, 0.2]])
    assert BlindTime(full_at=3.0).value(l, TARGET) == pytest.approx((2.4 + 1.5) / 2 / 3.0)
    # Enemy 1 saw one repeat coming 0.9 s early: weighted by its blind (2.4 of 3.9).
    expected = (2.4 * reaction_score([0.9], [1.0]) + 1.5 * 1.0) / 3.9
    assert TurnAway().value(l, TARGET) == pytest.approx(expected)
    assert BlindTime().value(lineup(), TARGET) == 0.0 and TurnAway().value(lineup(), TARGET) == 0.0


def test_flash_fields_survive_saving():
    l = lineup(blind=[2.0], window=[0.1], real_blinds=[[2.0]], real_windows=[[0.1]], real_self_blinds=[None])
    from dataclasses import asdict
    assert Lineup.from_dict(json.loads(json.dumps(asdict(l)))) == Lineup.from_dict(asdict(l))
    assert Lineup.from_dict(json.loads(json.dumps(asdict(l)))).real_self_blinds == [None]


def test_each_family_keeps_the_aim_most_surrounded_by_working_ones():
    key = ((0.0, 0.0, 0.0), "stand", None)
    throw = Throw((0.0, 0.0, 0.0), -10.0, 0.0)
    works = {"pop": [1, 2, 3], "blind": [2.0], "window": [0.5]}
    better = {"pop": [1, 2, 3], "blind": [3.0], "window": [0.0]}
    fails = {"pop": [1, 2, 3], "blind": [0.2], "window": [0.0]}
    # (1, 1) has every neighbour working; (5, 5) is a better flash, alone.
    cells = [(i, j, 0) for i in range(3) for j in range(3)] + [(5, 5, 0), (6, 6, 0)]
    outcomes = [works] * 9 + [better, fails]
    [c] = flash_search.grid_candidates(TARGET, [(key, cell, throw) for cell in cells], outcomes)
    assert c.forgiveness == 1.0 and c.blind == [2.0] and c.rest == (1, 2, 3)


def test_the_best_flash_of_a_family_is_the_one_closest_to_working_then_the_better_one():
    best, qualities = {}, {}
    key = ((0.0, 0.0, 0.0), "stand", None)
    throws = [Throw((0.0, 0.0, 0.0), p, 0.0) for p in (-30.0, -20.0, -10.0, 0.0)]
    outcomes = [{"pop": [0, 0, 0], "blind": [1.0], "window": [0.0]}, {"pop": [0, 0, 0], "blind": [2.0], "window": [0.9]},
                {"pop": [0, 0, 0], "blind": [2.0], "window": [0.1]}, None]
    flash_search.keep_best(TARGET, best, qualities, [key] * 4, throws, outcomes)
    assert best[key] == (0.0, throws[2])


def test_flash_plans_use_the_targets_blind_thresholds():
    plan = flash_search.for_target(flash_search.PLANS["fractal"], TARGET)
    assert plan.refine_within == pytest.approx(TARGET.min_blind - flash_search.REFINE_BLIND)
    assert plan.grow_within == pytest.approx(TARGET.min_blind - flash_search.GROW_BLIND)
    reach = flash_search.ranges(1.625, 1.5)
    assert reach["stand"] == reach["jump"] < reach["walkjump"] < reach["run"] == reach["runjump"]
    assert "wjump" not in reach
    # A flash in full view blinds 1.5 s from 2160u away (measured: (3000 - d) / 560 s).
    assert reach["stand"] == pytest.approx(675 * 1.625 + 2160)


def test_the_sweep_can_also_aim_off_the_target():
    spot = (1000.0, 0.0, 0.0)
    straight = sweep_throws([spot], TARGET, {"stand": 2000.0}, [("stand", None)])
    fanned = sweep_throws([spot], TARGET, {"stand": 2000.0}, [("stand", None)], (-10.0, 0.0, 10.0))
    assert len(fanned) == 3 * len(straight)
    assert sorted({round(t.yaw, 6) for t in fanned}) == [170.0, 180.0, 190.0]


def test_a_flash_that_blinds_its_thrower_costs_a_little():
    metric = SelfFlash(full_at=3.0, lowest=0.5)
    assert metric.value(lineup(real_self_blinds=[0.0, 0.0, 0.0]), TARGET) == 1.0
    # The longest repeat counts; unknown repeats are left out.
    assert metric.value(lineup(real_self_blinds=[0.0, 1.5, None]), TARGET) == pytest.approx(0.75)
    assert metric.value(lineup(real_self_blinds=[5.0]), TARGET) == 0.5
    # Lineups found before the thrower's blind was kept aren't held against.
    assert metric.value(lineup(), TARGET) == 1.0
