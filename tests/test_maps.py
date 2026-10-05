import json

import pytest

from grenadelab import danger, maps, nav, server as server_module
from grenadelab.runs import Run, pin_server
from grenadelab.server import Server
from grenadelab.slots import Slot

SLOT = Slot("slot1", "D:/cs2-slots/slot1", 27016, 8081, "GrenadeLabServer-slot1")
IDENTITY = {"build": "1.41.8.5", "plugin": "aaaa" * 10}


class FakeGame:
    """A server's API: on map, loads another on "changelevel X", and keeps every request it got."""
    def __init__(self, map_name: str = "de_mirage"):
        self.map = map_name
        self.requests: list[tuple[str, dict | None]] = []

    def send(self, method, path, body, timeout):
        self.requests.append((path, body))
        if path == "/status":
            return {"map": self.map, "tick": 1, "players": 0, **IDENTITY}
        if path == "/exec":
            self.map = body["command"].removeprefix("changelevel ")
            return {"ok": True}
        return {"results": [{"status": "rest", "rest": [0, 0, 0], "ticks": 1} for _ in body["throws"]]}


@pytest.fixture
def game(monkeypatch):
    monkeypatch.setattr(server_module.time, "sleep", lambda seconds: None)
    return FakeGame()


def connect(game: FakeGame) -> Server:
    server = Server(slot=SLOT, token="t", log=lambda message: None)
    server._send = game.send
    return server


def test_every_throw_request_says_where_this_maps_bots_wait(game):
    connect(game).throw([((0, 0, 0), (1, 0, 0))])
    throw = next(body for path, body in game.requests if path == "/throw")
    assert throw["park"] == [0.0, -800.0, 1500.0]  # Mirage's, as before there were other maps


def test_a_map_without_a_park_point_isnt_thrown_on(game):
    game.map = "de_nowhere"
    with pytest.raises(SystemExit, match="maps prepare de_nowhere"):
        connect(game).throw([((0, 0, 0), (1, 0, 0))])


def test_a_run_puts_the_server_on_its_map(game, tmp_path, monkeypatch):
    monkeypatch.setattr(maps, "known", lambda: {"de_inferno": {"park": [1.0, 2.0, 3.0]}})
    server = connect(game)
    pin_server(Run(tmp_path, {}), server, "de_inferno")
    assert ("/exec", {"command": "changelevel de_inferno"}) in game.requests
    assert server.pinned["map"] == "de_inferno"
    server.throw([((0, 0, 0), (1, 0, 0))])
    assert game.requests[-2][1]["park"] == [1.0, 2.0, 3.0]


def test_a_restarted_server_comes_back_on_the_runs_map(game, tmp_path, monkeypatch):
    monkeypatch.setenv("GRENADELAB_SSH", "me@pc")
    monkeypatch.setattr(server_module.subprocess, "run", lambda *args, **kwargs: None)
    server = connect(game)
    server.pin({**IDENTITY, "map": "de_inferno"})
    game.map = "de_mirage"  # what the scheduled task starts
    server.restart_server()
    assert game.map == "de_inferno"


def test_the_park_point_is_over_everything_a_grenade_can_reach(monkeypatch):
    floors = [[(0.0, 0.0, 100.0), (1000.0, 0.0, 100.0), (1000.0, 2000.0, 250.0)], [(-1000.0, -500.0, -50.0)]]
    monkeypatch.setattr(nav, "_areas", lambda map_name: floors)
    reach = maps.reach_above_floor()
    assert reach == pytest.approx(1512, abs=1)  # jump-thrown straight up: 949 u/s from 106u up, gravity 320
    x, y, z = maps.park_for("de_test")["park"]
    assert z == round(250 + reach + maps.PARK_CLEARANCE)
    assert y == 750


def test_a_map_must_play_by_mirages_rules():
    same = dict(maps.RULES, sv_gravity="800.000000")
    assert maps.rule_differences(same) == []
    assert maps.rule_differences(dict(maps.RULES, sv_gravity="600")) == ["sv_gravity 600, not 800"]
    assert maps.rule_differences({**maps.RULES, "sv_jump_impulse": None}) == ["sv_jump_impulse None, not 301.99338"]


def test_spawn_points_arent_cached_from_a_server_on_another_map(game, tmp_path, monkeypatch):
    monkeypatch.setattr(danger, "MAPS_DIR", tmp_path)
    monkeypatch.setattr(server_module, "Server", lambda: connect(game))
    with pytest.raises(SystemExit, match="on de_mirage, not de_inferno"):
        danger.load_spawns("de_inferno")
    assert not (tmp_path / "de_inferno.spawns.json").exists()


def test_primitives_sharing_a_vertex_buffer_take_only_the_vertices_they_use(tmp_path):
    """As the exporter writes meshes: every primitive's POSITION covers the mesh's whole vertex buffer, its indices
    use a range of it. Read each with the whole buffer, a 1.3M-triangle map became 26M vertices (Inferno 884M)."""
    import struct

    import numpy as np

    from grenadelab.geometry import INCH, read_glb

    # 1000 vertices (meters, glTF Y up); two primitives use 0-2 and 997-999.
    positions = np.arange(3000, dtype=np.float32).reshape(1000, 3) * 0.01
    indices = np.array([0, 1, 2, 997, 998, 999], np.uint32)
    binary = positions.tobytes() + indices.tobytes()
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
           "nodes": [{"name": "wall", "mesh": 0, "translation": [1.0, 0.0, 0.0]}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1},
                                      {"attributes": {"POSITION": 0}, "indices": 2}]}],
           "buffers": [{"byteLength": len(binary)}],
           "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": positions.nbytes},
                           {"buffer": 0, "byteOffset": positions.nbytes, "byteLength": indices.nbytes}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "count": 1000, "type": "VEC3"},
                         {"bufferView": 1, "componentType": 5125, "count": 3, "type": "SCALAR"},
                         {"bufferView": 1, "byteOffset": 12, "componentType": 5125, "count": 3, "type": "SCALAR"}]}
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    path = tmp_path / "test.glb"
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, 28 + len(text) + len(binary)) + struct.pack("<II", len(text), 0x4E4F534A)
                     + text + struct.pack("<II", len(binary), 0x004E4942) + binary)
    mesh = read_glb(path)
    assert len(mesh.vertices) == 6
    world = (positions[indices].astype(np.float64) + [1.0, 0.0, 0.0])[:, [2, 0, 1]] / INCH
    assert np.array_equal(mesh.vertices[mesh.triangles].reshape(-1, 3), world.astype(np.float32))


def test_when_no_bot_can_join_the_map_is_reloaded_once(game):
    class StuckSlots(FakeGame):
        def send(self, method, path, body, timeout):
            if path == "/botthrow":
                self.requests.append((path, body))
                stuck = not any(p == "/exec" for p, _ in self.requests)
                return {"results": [{"status": "no_bot" if stuck else "rest", "rest": [0, 0, 0]} for _ in body["throws"]]}
            return super().send(method, path, body, timeout)

    from grenadelab.throws import Throw

    stuck = StuckSlots()
    server = connect(stuck)
    server.retry = True
    results = server.bot_throw([Throw((0.0, 0.0, 0.0), 0.0, 0.0, "stand")])
    assert ("/exec", {"command": "changelevel de_mirage"}) in stuck.requests
    assert [r["status"] for r in results] == ["rest"]
