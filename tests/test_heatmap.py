import math

import numpy as np
import pandas as pd
import pytest

from grenadelab.heatmap import (Player, Round, Spot, Stop, facing, file_name, find_stops, group_stops, rounds_of,
                                spot_of)


def track(*legs, rate=4):
    """Times and horizontal positions of a player doing each leg in turn: (seconds, speed u/s) runs along +x,
    (seconds, 0, jiggle) stands still swaying jiggle units left and right every sample."""
    times, points, x, t = [], [], 0.0, 0.0
    for seconds, speed, *jiggle in legs:
        for i in range(int(seconds * rate)):
            sway = (jiggle[0] if jiggle else 0.0) * (1 if i % 2 else -1)
            times.append(t)
            points.append((x, sway))
            x += speed / rate
            t += 1 / rate
    return np.array(times), np.array(points)


def stop(number, start, end, centre, yaw=0.0, place="Window"):
    """A stop with one sample per second at centre, looking at yaw."""
    n = int(end - start) + 1
    samples = pd.DataFrame({"X": [centre[0]] * n, "Y": [centre[1]] * n, "Z": [centre[2]] * n, "yaw": [yaw] * n,
                            "pitch": [0.0] * n, "place": [place] * n, "t": np.linspace(start, end, n)})
    return Stop(number, start, end, samples)


def timeline(*phases):
    """The game's state at ticks 0, 1, ... through phases (name, ticks): "warmup", "freeze", "live", "over" (the
    round is decided: the count of rounds played goes up), "surrender" (the count goes up in freeze time),
    "restart" (the count goes back to 0, in freeze time)."""
    freeze, warmup, played, count = [], [], [], 0
    for name, n in phases:
        count = count + 1 if name in ("over", "surrender") else 0 if name == "restart" else count
        freeze += [name in ("freeze", "surrender", "restart")] * n
        warmup += [name == "warmup"] * n
        played += [count] * n
    return np.arange(len(freeze)), np.array(freeze), np.array(warmup), np.array(played)


def test_rounds_run_from_freeze_time_ending_to_the_round_being_decided():
    rounds = rounds_of(*timeline(("freeze", 10), ("live", 50), ("over", 20), ("freeze", 10), ("live", 40),
                                 ("over", 5)))
    assert rounds == [Round(1, 10, 59), Round(2, 90, 129)]


def test_a_demo_ending_mid_round_and_a_surrender_in_freeze_time():
    assert rounds_of(*timeline(("freeze", 10), ("live", 50), ("over", 5), ("freeze", 10), ("live", 20))) == [
        Round(1, 10, 59), Round(2, 75, 94)]
    assert rounds_of(*timeline(("freeze", 10), ("live", 50), ("over", 5), ("surrender", 10))) == [Round(1, 10, 59)]


def test_warmup_and_a_round_started_before_the_demo_are_left_out():
    assert rounds_of(*timeline(("warmup", 30), ("freeze", 10), ("live", 20), ("over", 5))) == [Round(1, 40, 59)]
    assert rounds_of(*timeline(("live", 20), ("over", 5), ("freeze", 5), ("live", 10))) == [Round(1, 30, 39)]


def test_rounds_before_a_restart_are_left_out():
    rounds = rounds_of(*timeline(("freeze", 5), ("live", 10), ("over", 5), ("freeze", 5), ("live", 10),
                                 ("restart", 5), ("live", 10), ("over", 2)))
    assert rounds == [Round(1, 40, 49)]


def test_a_player_who_stands_still_between_runs_makes_one_stop():
    times, points = track((2, 250), (3, 0, 30), (2, 250))
    (first, last), = find_stops(times, points)
    # The standing samples (8 to 20: a leg starts where the last one ended), and at most the samples arriving and
    # leaving, which are within the radius.
    assert first in (7, 8) and last in (20, 21)


def test_walking_or_a_short_pause_is_not_a_stop():
    assert find_stops(*track((10, 130))) == []
    assert find_stops(*track((2, 250), (1.5, 0), (2, 250))) == []


def test_stops_close_together_in_different_rounds_are_one_spot():
    groups = group_stops([stop(1, 10, 20, (0, 0, 0)), stop(2, 12, 15, (60, 30, 0)), stop(3, 8, 30, (500, 0, 0))])
    assert sorted(len(g) for g in groups) == [1, 2]


def test_a_floor_above_is_another_spot():
    assert len(group_stops([stop(1, 10, 20, (0, 0, 0)), stop(2, 10, 20, (0, 0, 128))])) == 2


def test_a_spot_does_not_creep_along_a_corridor():
    # Each stop is 80u from the next, but the longest (first) one is the spot: only its neighbour joins it.
    stops = [stop(1, 0, 30, (0, 0, 0))] + [stop(n, 0, 10, (80 * n, 0, 0)) for n in range(1, 5)]
    assert len(group_stops(stops)[0]) == 2


def test_facing_wraps_around_behind():
    yaws = [178, 179, -179, -178] * 5
    (main,) = facing(yaws, [0.0] * len(yaws))
    assert abs((main["yaw"] + 360) % 360 - 180) < 1 and main["share"] == 1.0


def test_facing_one_way_all_the_time():
    (main,) = facing([100.7] * 12, [5.0] * 12)
    assert main == {"yaw": 100.7, "pitch": 5.0, "share": 1.0}


def test_facing_always_gives_the_main_direction():
    yaws = np.arange(0, 360, 5.0)  # looking all around: no direction is half the time, but one is still the most
    assert len(facing(yaws, np.zeros(len(yaws)), least=0.5)) == 1


def test_facing_lists_the_main_directions_most_first_and_drops_glances():
    yaws = [90.0] * 14 + [0.0] * 5 + [-120.0]
    assert [(round(f["yaw"]), f["share"]) for f in facing(yaws, [0.0] * len(yaws))] == [(90, 0.7), (0, 0.25)]


def test_a_spot_counts_rounds_and_when_it_is_held():
    group = [stop(1, 10, 20, (0, 0, 0), yaw=90), stop(1, 25, 30, (0, 0, 0), yaw=90), stop(3, 14, 18, (0, 0, 0), yaw=90)]
    spot = spot_of(group, rounds_played=4)
    assert (spot.rounds, spot.share, spot.place) == (2, 0.5, "Window")
    assert spot.time == (12.0, 24.0)  # median arrival 10 and 14, median leaving 30 and 18
    assert spot.dwell == pytest.approx((10 + 5 + 4) / 2, abs=0.1)
    assert spot.console().endswith("setang 0.00 90.00 0")


def test_file_names_keep_letters_and_drop_the_rest():
    player = lambda name: Player("7656", name, "CT", 1, [], np.zeros((0, 3)))
    assert file_name(player("Голова, глаза")) == "Голова_глаза-CT"
    assert file_name(player("<3")) == "3-CT"
    assert file_name(player("!!")) == "7656-CT"
