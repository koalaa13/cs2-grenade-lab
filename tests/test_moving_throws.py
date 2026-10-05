from dataclasses import replace

import pytest

from grenadelab import search, server as server_module
from grenadelab.lineups import Lineup
from grenadelab.runs import Run
from grenadelab.search import TIMING_OFFSETS, VARIANTS, timing_offsets
from grenadelab.server import Server
from grenadelab.slots import Slot
from grenadelab.targets import MIRAGE_WINDOW
from grenadelab.throws import TICK, Throw, default_model

SPOT = (100.0, 200.0, -160.0)


@pytest.fixture
def model(monkeypatch):
    """The throw model with a walking speed (any: what matters is that it's the measured one)."""
    m = replace(default_model(), walk_speed=130.0)
    monkeypatch.setattr(server_module, "default_model", lambda: m)
    monkeypatch.setattr(search, "default_model", lambda: m)
    return m


def test_a_moving_player_throws_from_where_they_are_at_the_release(model):
    # Facing north (+y). The game takes a player's throw the moment the button goes up: no step forward until the
    # grenade leaves the hand, only the speed on top of the throw.
    standing_pos, standing_vel = Throw(SPOT, -30.0, 90.0).launch(model)
    for movement in ("run", "runjump", "walkjump"):
        throw = Throw(SPOT, -30.0, 90.0, movement)
        pos, vel = throw.launch(model)
        assert pos[:2] == pytest.approx(standing_pos[:2])
        assert vel[1] - standing_vel[1] == pytest.approx(model.player_velocity_share * model.forward_speed(throw))
    assert model.forward_speed(Throw(SPOT, 0.0, 0.0, "walkjump")) == model.walk_speed


def test_walk_jumps_wait_for_the_measured_walking_speed():
    with pytest.raises(ValueError, match="walking speed"):
        Throw(SPOT, 0.0, 0.0, "walkjump").launch(replace(default_model(), walk_speed=None))


def test_a_moving_bot_starts_behind_the_spot_and_is_reported_on_it(model):
    sent = {}
    server = Server(slot=Slot("main", "D:/cs2-server", 27015, 8080, "GrenadeLabServer"), token="t", log=lambda m: None)

    def send(method, path, body, timeout):
        if path == "/status":
            return {"map": "de_mirage"}  # for the park point every bot request carries
        if body.get("settleOnly"):
            # The floor behind the spot is 2u lower than at it.
            return {"results": [{"status": "settled", "startFeet": [*s["feet"][:2], s["feet"][2] - 2.0]}
                                for s in body["throws"]]}
        sent.update(body)
        return {"results": [{"status": "rest", "rest": [0, 0, 0], "startFeet": list(s["feet"])} for s in body["throws"]]}
    server._send = send
    throws = [Throw(SPOT, -30.0, 90.0, "walkjump"), Throw(SPOT, -30.0, 90.0, "run"), Throw(SPOT, -30.0, 90.0, "jump")]
    results = server.bot_throw(throws)
    walk, run, jump = sent["throws"]
    # The game takes a bot's throw emit_ticks after the release: started that far behind (south), it's on the spot
    # then; put on the floor there, not into it or above it.
    assert walk["feet"] == pytest.approx([SPOT[0], SPOT[1] - model.walk_speed * model.emit_ticks * TICK, SPOT[2] - 2.0])
    assert run["feet"][1:] == pytest.approx([SPOT[1] - model.run_speed * model.emit_ticks * TICK, SPOT[2] - 2.0])
    assert jump["feet"] == pytest.approx(list(SPOT))
    # For the plugin a walk-jump is a jump while moving forward at a given speed.
    assert (walk["movement"], walk["speed"]) == ("wjump", model.walk_speed)
    for result in results:
        assert result["startFeet"][:2] == pytest.approx(list(SPOT[:2]))


def test_a_run_whose_start_the_game_pushes_aside_isnt_thrown(model):
    sent = []
    server = Server(slot=Slot("main", "D:/cs2-server", 27015, 8080, "GrenadeLabServer"), token="t", log=lambda m: None)

    def send(method, path, body, timeout):
        if path == "/status":
            return {"map": "de_mirage"}
        if body.get("settleOnly"):
            # Behind the spot is a wall: the game pushes the bot 3u out of it.
            return {"results": [{"status": "settled", "startFeet": [s["feet"][0] + 3.0, *s["feet"][1:]]}
                                for s in body["throws"]]}
        sent.extend(body["throws"])
        return {"results": [{"status": "rest", "rest": [0, 0, 0], "startFeet": list(s["feet"])} for s in body["throws"]]}
    server._send = send
    results = server.bot_throw([Throw(SPOT, -30.0, 90.0, "run"), Throw(SPOT, -30.0, 90.0, "stand")])
    assert [r["status"] for r in results] == ["blocked_start", "rest"]
    assert [s["movement"] for s in sent] == ["stand"]


def test_a_walk_jump_is_released_early_and_late_by_the_same_times_as_a_run_jump(model):
    run = timing_offsets(Throw(SPOT, 0.0, 0.0, "runjump"))
    walk = timing_offsets(Throw(SPOT, 0.0, 0.0, "walkjump"))
    assert run == pytest.approx(TIMING_OFFSETS)
    assert [w / model.walk_speed for w in walk] == pytest.approx([r / model.run_speed for r in run])


def test_w_taps_are_no_longer_searched_walk_jumps_are():
    movements = {m for m, _ in VARIANTS}
    assert "wjump" not in movements and "walkjump" in movements


def test_a_walk_jump_must_still_hit_a_little_short_of_walking_speed(model, tmp_path, monkeypatch):
    monkeypatch.setattr(search, "release_shifted",
                        lambda map_name, t, offset: replace(t, feet=(t.feet[0], t.feet[1] + offset, t.feet[2])))
    target = MIRAGE_WINDOW
    picky = Lineup(Throw((0.0, 0.0, 0.0), -30.0, 90.0, "walkjump"), target.pos, 0.0, 1.0)
    easy = Lineup(Throw((500.0, 0.0, 0.0), -30.0, 90.0, "walkjump"), target.pos, 0.0, 1.0)

    class Bots:
        def settle(self, spots):
            return [{"status": "settled", "startFeet": list(f)} for f in spots]

        def bot_throw(self, throws):
            # The picky lineup hits only at full walking speed (no explicit, slower speed).
            return [{"status": "rest", "startFeet": list(t.feet),
                     "rest": list(target.pos) if t.feet[0] == 500.0 or t.speed is None else [0.0, 0.0, 0.0]}
                    for t in throws]
    search.real_check(Run(tmp_path, {}), Bots(), target, [picky, easy])
    assert picky.real_hits == easy.real_hits == 1.0
    assert picky.speed_window == 0.0 and easy.speed_window == search.WALK_SLACK
