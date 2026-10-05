"""Throw spots a player can find again: corners and walls, found by walking into them in the game.

Real lineups start where a player can stand exactly again: backed into a corner, pressed against a wall (with
something else fixing the position along it), or on a spawn point. Nav areas stop short of walls - and farther round
small props such as the T spawn trash can - so such spots are rarely on the nav mesh or on the search's grid.

Candidates are the nav mesh's area corners with walls within WALL_SEARCH (from the map's geometry, geometry.py). From
each, a bot walks into the walls in the game - diagonally into a corner between two walls, straight against each wall
- and where the game's collision stops it (invisible player clips included) is the spot: where a player walking in
stops too. Checked: from a spot by the T spawn trash can, walking east stops 0.9u from CS2Util's published Window
smoke spot (1422.95, 36.47), walking north exactly on practicalcs2's (1389.47, 70.97).

    uv run python -m grenadelab.anchors                      # needs the server; writes data/maps/<map>.anchors.json
    uv run python -m grenadelab.anchors --map de_inferno     # another map (or --target: that target's map)

The walks are saved chunk by chunk (data/runs/anchors-<map>-...): interrupted, the same command goes on.
"""

import argparse
import hashlib
import json
import math
import time

import numpy as np

from grenadelab.geometry import SOLID, Scene, load_scene
from grenadelab.nav import MAPS_DIR, area_corners
from grenadelab.server import Server
from grenadelab.spot import spot_kind
from grenadelab.throws import Vec3

# Walls this close to a nav area corner are walked into (nav areas stop ~16u short of a wall).
WALL_SEARCH = 48.0
# Wall surfaces seen at this height above the feet (knee high: over kerbs, under window sills).
WALL_HEIGHT = 20.0
# Two walls whose faces turn by at least this much make a corner; closer ones are one wall.
CORNER_ANGLE = 60.0
# A pushed bot moves up to ~120u (77u walking, then friction): farther means it slid off somewhere.
MAX_TRAVEL = 130.0
# Spots this close are the same corner (bots stop within ~1u of each other in one).
SAME_CORNER = 4.0
# Along a wall the spot is wherever the player stopped; keep one per this much of wall.
WALL_SPACING = 64.0
# Settling batch: bots that start closer than this could walk into the same corner and stop on each other.
CLEARANCE = 150.0
CHUNK = 400


def wall_normals(scene: Scene, feet: Vec3) -> list[float]:
    """Directions (degrees) the faces of walls within WALL_SEARCH point in, seen from the spot."""
    angles = np.radians(np.arange(0, 360, 10))
    rays = np.stack([np.cos(angles), np.sin(angles), np.zeros_like(angles)], axis=1)
    hits = scene.cast(np.tile([feet[0], feet[1], feet[2] + WALL_HEIGHT], (len(rays), 1)), rays)
    wall = (hits.distance <= WALL_SEARCH) & (hits.kind == SOLID) & (np.abs(hits.normal[:, 2]) < 0.7)
    return [math.degrees(math.atan2(n[1], n[0])) for n in hits.normal[wall]]


def _turn(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def pushes(normals: list[float]) -> list[tuple[str, tuple[float, float]]]:
    """Which way to walk: into each wall (against its face), and diagonally into each corner of two walls."""
    faces: list[float] = []
    for n in normals:
        if all(_turn(n, f) >= 20 for f in faces):
            faces.append(n)
    walk = lambda deg: (round(-math.cos(math.radians(deg)), 4), round(-math.sin(math.radians(deg)), 4))
    out = [("wall", walk(f)) for f in faces]
    for i, a in enumerate(faces):
        for b in faces[i + 1:]:
            if _turn(a, b) >= CORNER_ANGLE:
                x, y = math.cos(math.radians(a)) + math.cos(math.radians(b)), math.sin(math.radians(a)) + math.sin(math.radians(b))
                out.append(("corner", walk(math.degrees(math.atan2(y, x)))))
    return out


def candidates(scene: Scene, map_name: str) -> list[tuple[Vec3, str, tuple[float, float]]]:
    """(start, kind, walking direction) for every nav area corner with walls close by."""
    found = []
    for corner in area_corners(map_name):
        for kind, direction in pushes(wall_normals(scene, corner)):
            found.append((corner, kind, direction))
    return found


def spread(order: list, key, apart: float) -> list:
    """Reorder so consecutive items start far apart: bots take them in order, and two near each other at the same
    time could walk into the same corner."""
    rest, out = list(order), []
    while rest:
        batch, left = [], []
        for item in rest:
            (batch if all(math.dist(key(item)[:2], key(o)[:2]) > apart for o in batch[-16:]) else left).append(item)
        out += batch
        rest = left
    return out


def settle(server: Server, items: list[tuple[Vec3, str, tuple[float, float]]],
           chunks=None) -> list[Vec3 | None]:
    """Where a bot walking from each start in its direction stops (None if it didn't). chunks: Run.chunks bound to
    a stage, to save every chunk and go on where an interrupted walk stopped."""
    from grenadelab.search import TROUBLE

    def send(chunk) -> list[dict]:
        body = {"throws": [{"feet": list(feet), "pitch": 0.0, "yaw": math.degrees(math.atan2(d[1], d[0])),
                            "movement": "stand", "push": list(d)} for feet, _, d in chunk],
                "bots": 16, "settleOnly": True, "spotClearance": CLEARANCE}
        for _ in range(server.BUSY_TRIES):
            answer = server._request("POST", "/botthrow", body, timeout=600)["results"]
            # An interrupted walk's batch may still be running on the server: wait for it, as Server.bot_throw does.
            if not (answer and all(r["status"] == "busy" for r in answer)):
                return answer
            server.log(f"bots are busy with an earlier batch; waiting {server.BUSY_WAIT}s")
            time.sleep(server.BUSY_WAIT)
        return answer

    def walk(chunk) -> list:
        chunk = list(chunk)
        answer = send(chunk)
        # Walk again what failed on the server's side (the first batch after a map load: 318 of 400 walks interrupted
        # by the round restart on Cache, 315 on Inferno); what still fails stops the run, never counts as "didn't stop".
        for _ in range(3):
            failed = [i for i, r in enumerate(answer) if r["status"] in TROUBLE]
            if not failed:
                break
            server.log(f"{len(failed)} of {len(chunk)} walks failed on the server's side; walking those again")
            for i, r in zip(failed, send([chunk[i] for i in failed])):
                answer[i] = r
        if failed := [r["status"] for r in answer if r["status"] in TROUBLE]:
            raise RuntimeError(f"{len(failed)} walks kept failing on the server ({', '.join(sorted(set(failed)))}): "
                               f"run again")
        return [r["startFeet"] if r["status"] == "settled" and r["startFeet"] else None for r in answer]
    results = chunks(items, walk) if chunks else [r for i in range(0, len(items), CHUNK) for r in walk(items[i:i + CHUNK])]
    return [tuple(r) if r else None for r in results]


def keep(scene: Scene, items, settled) -> tuple[list[Vec3], list[Vec3]]:
    """Corners (one per corner) and wall spots (one per WALL_SPACING), as the game stopped the bots there."""
    corners: list[Vec3] = []
    walls: list[Vec3] = []
    for (start, kind, _), spot in zip(items, settled):
        if spot is None or math.dist(spot[:2], start[:2]) > MAX_TRAVEL or abs(spot[2] - start[2]) > 40:
            continue
        found = spot_kind(scene, spot, [])
        if found == "corner" and all(math.dist(spot, c) > SAME_CORNER for c in corners):
            corners.append(spot)
        elif found == "wall" and all(math.dist(spot, w) > WALL_SPACING for w in walls):
            walls.append(spot)
    # A wall spot right next to a corner adds nothing the corner doesn't.
    walls = [w for w in walls if all(math.dist(w, c) > WALL_SPACING / 2 for c in corners)]
    return corners, walls


def anchors_file(map_name: str):
    return MAPS_DIR / f"{map_name}.anchors.json"


def load_anchors(map_name: str) -> tuple[list[Vec3], list[Vec3]]:
    path = anchors_file(map_name)
    if not path.exists():
        raise SystemExit(f"{path} is missing: run `uv run python -m grenadelab.anchors --map {map_name}` first "
                         f"(needs the server), or `uv run python -m grenadelab.maps prepare {map_name}`")
    data = json.loads(path.read_text())
    return [tuple(c) for c in data["corners"]], [tuple(w) for w in data["walls"]]


def find(map_name: str, server: Server) -> None:
    """Walk bots into every wall near a nav area corner on map_name and save the corners and wall spots where they
    stopped. Checkpointed in data/runs/anchors-<map>-<walks>/: run again after an interruption, it goes on."""
    from grenadelab.runs import RUNS_DIR, Run, pin_server

    scene = load_scene(map_name)
    items = spread(candidates(scene, map_name), key=lambda item: item[0], apart=CLEARANCE)
    walks = hashlib.sha256(json.dumps(items).encode()).hexdigest()[:12]
    run = Run(RUNS_DIR / f"anchors-{map_name}-{walks}", {"map": map_name, "walks": walks, "chunk": CHUNK})
    server.log = run.log
    pin_server(run, server, map_name)
    run.log(f"{len(items)} walks into walls ({sum(k == 'corner' for _, k, _ in items)} into corners) "
            f"from {len({i[0] for i in items})} nav area corners")
    started = time.time()
    settled = settle(server, items, lambda its, work: run.chunks("settle", its, work, CHUNK))
    corners, walls = keep(scene, items, settled)
    anchors_file(map_name).write_text(json.dumps({"corners": corners, "walls": walls, "walks": len(items),
                                                  "stopped": sum(s is not None for s in settled)}))
    run.log(f"done: {len(corners)} corners and {len(walls)} wall spots ({time.time() - started:.0f} s) -> "
            f"{anchors_file(map_name)}")


def main() -> None:
    from grenadelab.targets import add_target_argument, get_target

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--map", help="the map (default: the target's)")
    add_target_argument(parser)
    args = parser.parse_args()
    map_name = args.map or get_target(args.target).map
    find(map_name, Server(retry=True, restart=True))


if __name__ == "__main__":
    main()
