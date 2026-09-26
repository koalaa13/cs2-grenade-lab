"""Naive smoke lineup search: find standing left-click throws whose smoke comes to rest on a target.

    uv run python -m grenadelab.search

Every throw is made on the real CS2 server (via the GrenadeLab plugin), so bounces and walls
are exact; nothing is simulated locally.

1. Spots:  walkable nav-area centres within throwing range of the target, spread out.
2. Sweep:  from each spot, face the target and throw at every pitch in a coarse range.
3. Refine: for the spots whose sweep came closest, throw a fine yaw x pitch grid around the best aim.
4. Pick:   grid throws that hit the target, scored by how many neighbouring aims (one grid step away)
           also hit - a rough measure of how forgiving the lineup is. One per spot, spots spread apart.
"""

import json
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from grenadelab.nav import area_centres, spread_out
from grenadelab.server import REPO, Server
from grenadelab.targets import MIRAGE_WINDOW, Target
from grenadelab.throws import Throw, Vec3, yaw_towards

MIN_RANGE, MAX_RANGE = 300.0, 1700.0
SPOT_COUNT = 120
SWEEP_PITCHES = [p / 1 for p in range(-70, 11, 2)]
REFINE_SPOTS = 40
GRID_STEP = 0.5
GRID_YAW = [i * GRID_STEP for i in range(-6, 7)]
GRID_PITCH = [i * GRID_STEP for i in range(-4, 5)]
MIN_SPOT_GAP = 150.0
WANTED = 5


@dataclass
class Lineup:
    throw: Throw
    rest: Vec3
    miss: float
    # Share of the 8 surrounding grid aims (GRID_STEP degrees away) that also hit.
    forgiveness: float


def horizontal(a: Vec3, b: Vec3) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def throw_all(server: Server, throws: list[Throw], label: str) -> list[Vec3 | None]:
    started = time.time()
    results = server.throw([t.launch() for t in throws])
    print(f"  {label}: {len(throws)} throws in {time.time() - started:.0f}s")
    return [tuple(r["rest"]) if r["status"] == "rest" else None for r in results]


def closeness(target: Target, rest: Vec3 | None) -> float:
    """Horizontal distance to the target, or infinity if the smoke never settled or is on another floor."""
    if rest is None or abs(rest[2] - target.pos[2]) > target.max_height_diff:
        return math.inf
    return target.distance(rest)


def search(server: Server, target: Target) -> list[Lineup]:
    spots = [s for s in area_centres(target.map) if MIN_RANGE <= horizontal(s, target.pos) <= MAX_RANGE]
    spots = spread_out(spots, SPOT_COUNT)
    print(f"{len(spots)} spots, {MIN_RANGE:.0f}-{MAX_RANGE:.0f}u from {target.name}")

    # Sweep: face the target, try every pitch; remember the closest landing per spot.
    sweep = [Throw(s, p, yaw_towards(s, target.pos)) for s in spots for p in SWEEP_PITCHES]
    rests = throw_all(server, sweep, "sweep")
    best: dict[Vec3, tuple[float, Throw]] = {}
    for throw, rest in zip(sweep, rests):
        d = closeness(target, rest)
        if d < best.get(throw.feet, (math.inf, None))[0]:
            best[throw.feet] = (d, throw)
    promising = sorted((v for v in best.values() if v[0] < math.inf), key=lambda v: v[0])[:REFINE_SPOTS]
    print(f"  closest sweep landings: {', '.join(f'{d:.0f}u' for d, _ in promising[:10])} ...")

    # Refine: a fine grid around each promising aim.
    grid = [
        (centre.feet, i, j, Throw(centre.feet, centre.pitch + dp, centre.yaw + dy))
        for _, centre in promising
        for i, dy in enumerate(GRID_YAW)
        for j, dp in enumerate(GRID_PITCH)
    ]
    rests = throw_all(server, [g[3] for g in grid], "refine")
    hits: dict[Vec3, dict[tuple[int, int], tuple[Throw, Vec3]]] = {}
    for (feet, i, j, throw), rest in zip(grid, rests):
        if rest is not None and target.is_hit(rest):
            hits.setdefault(feet, {})[(i, j)] = (throw, rest)

    # Best hit per spot: most neighbours that also hit, then closest to the target.
    candidates = []
    for cells in hits.values():
        def score(cell):
            i, j = cell
            neighbours = sum((i + di, j + dj) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, -target.distance(cells[cell][1])
        cell = max(cells, key=score)
        throw, rest = cells[cell]
        candidates.append(Lineup(throw, rest, target.distance(rest), score(cell)[0]))
    candidates.sort(key=lambda l: (-l.forgiveness, l.miss))

    chosen: list[Lineup] = []
    for lineup in candidates:
        if all(horizontal(lineup.throw.feet, c.throw.feet) >= MIN_SPOT_GAP for c in chosen):
            chosen.append(lineup)
        if len(chosen) == WANTED:
            break
    print(f"  {len(hits)} spots with at least one hit")
    return chosen


def main() -> None:
    server = Server()
    target = MIRAGE_WINDOW
    status = server.status()
    if status["map"] != target.map:
        raise SystemExit(f"server is on {status['map']}, target needs {target.map}")

    lineups = search(server, target)
    print(f"\n{len(lineups)} lineups for {target.map} {target.name} (standing, left click):")
    for n, l in enumerate(lineups, 1):
        print(f"{n}. miss {l.miss:4.0f}u, forgiveness {l.forgiveness:.0%}")
        print(f"   {l.throw.console()}")

    out = REPO / "data" / "results" / f"{target.map}-{target.name}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([{**asdict(l), "console": l.throw.console()} for l in lineups], indent=2))
    print(f"\nsaved {out.relative_to(REPO)}")


if __name__ == "__main__":
    main()
