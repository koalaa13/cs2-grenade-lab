"""Smoke lineup search: find left-click throws (standing, jumping, running, run-jumping) whose smoke
comes to rest on a target.

    uv run python -m grenadelab.search

Everything happens on the real CS2 server (via the GrenadeLab plugin); nothing is simulated locally.
Steps 1-3 use spawned stand-in grenades (fast, ~1000 at once, launched from our measured throw model).
Step 4 has bots really throw the candidates, so the game itself decides release point and velocity.

1. Spots:  walkable nav-area centres within throwing range of the target, spread out.
2. Sweep:  from each spot, face the target and throw at every pitch in a coarse range, with every
           movement whose range reaches the target from there.
3. Refine: for the (spot, movement) pairs whose sweep came closest, throw a fine yaw x pitch grid
           around the best aim; keep each pair's best hit (most neighbouring aims that also hit).
4. Check:  bots throw each candidate REAL_REPEATS times (different bots release the grenade from
           slightly different places) plus once at each neighbouring aim one grid step away.
           A lineup counts only if every repeat hits; ranked by how many neighbours also hit, and
           picked round-robin over movement types so the result isn't all standing throws.
"""

import json
import math
import time
from dataclasses import asdict, dataclass

from grenadelab.nav import area_centres, spread_out, walkable_line
from grenadelab.server import REPO, Server
from grenadelab.targets import MIRAGE_WINDOW, Target
from grenadelab.throws import MOVEMENTS, Throw, Vec3, yaw_towards

MIN_RANGE = 300.0
# Farthest a smoke goes on flat ground (Valve's Mapper's Reference: 1754 / 2653 / 3045 / 4380u), rounded up.
MAX_RANGE = {"stand": 1800.0, "jump": 2700.0, "run": 3100.0, "runjump": 4450.0}
SPOT_COUNT = 160
SWEEP_PITCHES = [float(p) for p in range(-70, 11, 2)]
REFINE_PAIRS = 60
GRID_STEP = 0.5
GRID_YAW = [i * GRID_STEP for i in range(-6, 7)]
GRID_PITCH = [i * GRID_STEP for i in range(-4, 5)]
MIN_SPOT_GAP = 150.0
WANTED = 8
REAL_REPEATS = 3
NEIGHBOURS = [(dy, dp) for dy in (-1, 0, 1) for dp in (-1, 0, 1) if dy or dp]
# Straight run-up lengths to try, longest first. Full speed (245 u/s) takes ~22u, so 64u is plenty.
RUN_UPS = (150.0, 120.0, 90.0, 64.0)

HOW_TO_THROW = {
    "stand": "stand still, left click",
    "jump": "jump-throw: jump and release left click at the same moment",
    "run": "run forward (W) along the aim, release left click as you pass the spot",
    "runjump": "run forward (W) along the aim, jump and release left click together as you pass the spot",
}


@dataclass
class Lineup:
    throw: Throw
    rest: Vec3
    miss: float
    # Share of the 8 surrounding grid aims (GRID_STEP degrees away) that also hit (stand-in).
    forgiveness: float
    # Filled in by the real bot-throw check.
    real_hits: float = 0.0          # share of the REAL_REPEATS real throws that hit
    real_forgiveness: float = 0.0   # share of the 8 neighbouring aims that hit, really thrown
    real_feet: Vec3 | None = None   # where the bot really stood at the release (nav centres can be a bit high)
    real_rests: list | None = None
    # For run and run-jump throws: where to start running, straight behind the release spot.
    run_up: Vec3 | None = None

    @property
    def practice(self) -> Throw:
        """The lineup as a player should throw it: from where the bot really stood."""
        t = self.throw
        return Throw(self.real_feet or t.feet, t.pitch, t.yaw, t.movement)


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
    reach = max(MAX_RANGE.values())
    spots = [s for s in area_centres(target.map) if MIN_RANGE <= horizontal(s, target.pos) <= reach]
    spots = spread_out(spots, SPOT_COUNT)
    print(f"{len(spots)} spots, {MIN_RANGE:.0f}-{reach:.0f}u from {target.name}")

    # Sweep: face the target, try every pitch with every movement that can reach it from the spot;
    # remember the closest landing per (spot, movement).
    sweep = [
        Throw(s, p, yaw_towards(s, target.pos), m)
        for s in spots
        for m in MOVEMENTS
        if horizontal(s, target.pos) <= MAX_RANGE[m]
        for p in SWEEP_PITCHES
    ]
    rests = throw_all(server, sweep, "sweep")
    best: dict[tuple[Vec3, str], tuple[float, Throw]] = {}
    for throw, rest in zip(sweep, rests):
        key = (throw.feet, throw.movement)
        d = closeness(target, rest)
        if d < best.get(key, (math.inf, None))[0]:
            best[key] = (d, throw)
    promising = sorted((v for v in best.values() if v[0] < math.inf), key=lambda v: v[0])[:REFINE_PAIRS]
    print(f"  closest sweep landings: {', '.join(f'{d:.0f}u ({t.movement})' for d, t in promising[:8])} ...")

    # Refine: a fine grid around each promising aim.
    grid = [
        ((centre.feet, centre.movement), i, j, Throw(centre.feet, centre.pitch + dp, centre.yaw + dy, centre.movement))
        for _, centre in promising
        for i, dy in enumerate(GRID_YAW)
        for j, dp in enumerate(GRID_PITCH)
    ]
    rests = throw_all(server, [g[3] for g in grid], "refine")
    hits: dict[tuple[Vec3, str], dict[tuple[int, int], tuple[Throw, Vec3]]] = {}
    for (key, i, j, throw), rest in zip(grid, rests):
        if rest is not None and target.is_hit(rest):
            hits.setdefault(key, {})[(i, j)] = (throw, rest)

    # Best hit per (spot, movement): most neighbours that also hit, then closest to the target.
    candidates = []
    for cells in hits.values():
        def score(cell):
            i, j = cell
            neighbours = sum((i + di, j + dj) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, -target.distance(cells[cell][1])
        cell = max(cells, key=score)
        throw, rest = cells[cell]
        candidates.append(Lineup(throw, rest, target.distance(rest), score(cell)[0]))
    print(f"  {len(hits)} (spot, movement) pairs with at least one stand-in hit: "
          f"{ {m: sum(c.throw.movement == m for c in candidates) for m in MOVEMENTS} }")

    # A run lineup is only usable if a player can run straight up to the release spot. (The bot doesn't
    # run up: it is placed on the spot already at full speed, so it would "throw" these anyway.)
    for c in candidates:
        if c.throw.movement in ("run", "runjump"):
            c.run_up = run_up_start(target.map, c.throw)
    runs = [c for c in candidates if c.throw.movement in ("run", "runjump")]
    candidates = [c for c in candidates if c.throw.movement not in ("run", "runjump") or c.run_up]
    print(f"  dropped {sum(c.run_up is None for c in runs)} of {len(runs)} run throws: no straight walkable run-up")

    real_check(server, target, candidates)
    candidates = [c for c in candidates if c.real_hits == 1.0]
    candidates.sort(key=lambda l: (-l.real_forgiveness, l.miss))
    print(f"  {len(candidates)} hit on every real throw: {dict((m, sum(c.throw.movement == m for c in candidates)) for m in MOVEMENTS)}")
    return pick(candidates)


def pick(candidates: list[Lineup]) -> list[Lineup]:
    """Up to WANTED lineups, spots at least MIN_SPOT_GAP apart, taking the best remaining lineup of
    each movement type in turn so every kind of throw that works is represented."""
    queues = {m: [c for c in candidates if c.throw.movement == m] for m in MOVEMENTS}
    chosen: list[Lineup] = []
    while len(chosen) < WANTED and any(queues.values()):
        for m in MOVEMENTS:
            while queues[m]:
                lineup = queues[m].pop(0)
                if all(horizontal(lineup.throw.feet, c.throw.feet) >= MIN_SPOT_GAP for c in chosen):
                    chosen.append(lineup)
                    break
            if len(chosen) == WANTED:
                break
    return chosen


def real_check(server: Server, target: Target, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate REAL_REPEATS times and once at each neighbouring aim."""
    throws: list[tuple[Lineup, bool, Throw]] = []
    for c in candidates:
        t = c.throw
        throws += [(c, True, t)] * REAL_REPEATS
        throws += [(c, False, Throw(t.feet, t.pitch + dp * GRID_STEP, t.yaw + dy * GRID_STEP, t.movement)) for dy, dp in NEIGHBOURS]
    started = time.time()
    results = server.bot_throw([t for _, _, t in throws])
    print(f"  real check: {len(throws)} bot throws in {time.time() - started:.0f}s")

    tally: dict[int, dict] = {id(c): {"repeat": [], "neighbour": []} for c in candidates}
    for (c, repeat, _), result in zip(throws, results):
        hit = result["status"] == "rest" and target.is_hit(tuple(result["rest"]))
        tally[id(c)]["repeat" if repeat else "neighbour"].append(hit)
        if repeat:
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result["startFeet"] else None)
            c.real_rests = (c.real_rests or []) + [result["rest"]]
    for c in candidates:
        t = tally[id(c)]
        c.real_hits = sum(t["repeat"]) / len(t["repeat"])
        c.real_forgiveness = sum(t["neighbour"]) / len(t["neighbour"])


def run_up_start(map_name: str, t: Throw) -> Vec3 | None:
    """Where to start running, straight behind the release spot along the aim, so the player is at full
    speed when passing it: the longest of RUN_UPS whose whole path is walkable floor, or None."""
    y = math.radians(t.yaw)
    x, yy, z = t.feet
    for length in RUN_UPS:
        start = walkable_line(map_name, (x - length * math.cos(y), yy - length * math.sin(y), z), t.feet)
        if start:
            return start
    return None


def main() -> None:
    server = Server()
    target = MIRAGE_WINDOW
    status = server.status()
    if status["map"] != target.map:
        raise SystemExit(f"server is on {status['map']}, target needs {target.map}")

    lineups = search(server, target)
    print(f"\n{len(lineups)} lineups for {target.map} {target.name} (left click):")
    for n, l in enumerate(lineups, 1):
        t = l.practice
        misses = ", ".join(f"{target.distance(tuple(r)):.0f}u" if r else "-" for r in l.real_rests or [])
        print(f"{n}. {t.movement}: {HOW_TO_THROW[t.movement]}")
        print(f"   real throws: {l.real_hits:.0%} hit (miss {misses}), aim forgiveness {l.real_forgiveness:.0%} "
              f"(stand-in: {l.forgiveness:.0%}), {horizontal(t.feet, target.pos):.0f}u from the target")
        print(f"   release spot: {t.console()}")
        if t.movement in ("run", "runjump"):
            # Recompute from where the bot really stood; keep the earlier one if that fails.
            l.run_up = run_up_start(target.map, t) or l.run_up
            start = Throw(l.run_up, t.pitch, t.yaw, t.movement)
            print(f"   run-up start ({horizontal(l.run_up, t.feet):.0f}u back): {start.console()}")

    out = REPO / "data" / "results" / f"{target.map}-{target.name}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([{**asdict(l), "console": l.practice.console()} for l in lineups], indent=2))
    print(f"\nsaved {out.relative_to(REPO)}")


if __name__ == "__main__":
    main()
