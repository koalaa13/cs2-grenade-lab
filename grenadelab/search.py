"""Smoke lineup search: find left-click throws (standing, jumping, running, run-jumping, W-tap
jumping) whose smoke comes to rest on a target.

    uv run python -m grenadelab.search [--spawns-only]

Everything happens on the real CS2 server (via the GrenadeLab plugin); nothing is simulated locally.
Steps 1-3 use spawned stand-in grenades (fast, ~1000 at once, launched from our measured throw model).
Step 4 has bots really throw the candidates, so the game itself decides release point and velocity.

1. Spots:  the throwing side's spawn points, plus walkable nav-area centres within throwing range of
           the target, spread out.
2. Sweep:  from each spot, face the target and throw at every pitch in a coarse range, with every
           movement (and W-tap speed) whose range reaches the target from there.
3. Refine: for the (spot, movement) pairs whose sweep came closest, throw a fine yaw x pitch grid
           around the best aim; keep each pair's best hit (most neighbouring aims that also hit).
4. Check:  bots throw each candidate REAL_REPEATS times (different bots release the grenade from
           slightly different places) plus once at each neighbouring aim one grid step away. Run
           throws are also released TIMING_OFFSETS earlier and later along the run, since a player
           can't hit the exact spot at full speed; W-tap jumps at SPEED_OFFSETS slower and faster, since
           a tap's speed varies. A lineup counts only if every repeat hits (and, for runs, the release
           window is at least MIN_TIMING_WINDOW); ranked by how many
           neighbours also hit. Everything that passes is saved (*.candidates.json); grenadelab.rank
           orders it and picks a varied handful (*.picks.json).
"""

import argparse
import math
import time

from grenadelab import rank
from grenadelab.lineups import RESULTS_DIR, RUNS, Lineup, horizontal, report, save
from grenadelab.nav import area_centres, floor_near, spread_out, walkable_line
from grenadelab.server import Server
from grenadelab.targets import MIRAGE_WINDOW, Target
from grenadelab.throws import MOVEMENTS, Throw, Vec3, yaw_towards

MIN_RANGE = 300.0
# Farthest a smoke goes on flat ground (Valve's Mapper's Reference: 1754 / 2653 / 3045 / 4380u), rounded up.
MAX_RANGE = {"stand": 1800.0, "jump": 2700.0, "run": 3100.0, "runjump": 4450.0, "wjump": 3100.0}
# Forward speeds of W-tap jump-throws to try. A quick W tap from standstill gives a few dozen u/s; the
# published T spawn Window smokes on Mirage landed on target at 25 u/s (and near it at 50-100).
W_TAP_SPEEDS = (25.0, 50.0, 75.0, 100.0)
# (movement, forward speed) combinations the sweep tries from every spot.
VARIANTS = [("stand", None), ("jump", None), ("run", None), ("runjump", None)] + [("wjump", s) for s in W_TAP_SPEEDS]
# A W tap's speed differs from throw to throw: W-tap lineups are also thrown this much slower and faster.
SPEED_OFFSETS = (5.0, 10.0, 15.0)
SPOT_COUNT = 160
SWEEP_PITCHES = [float(p) for p in range(-70, 11, 2)]
REFINE_PAIRS = 60
GRID_STEP = 0.5
GRID_YAW = [i * GRID_STEP for i in range(-6, 7)]
GRID_PITCH = [i * GRID_STEP for i in range(-4, 5)]
REAL_REPEATS = 3
NEIGHBOURS = [(dy, dp) for dy in (-1, 0, 1) for dp in (-1, 0, 1) if dy or dp]
# Straight run-up lengths to try, longest first. Full speed (245 u/s) takes ~22u, so 64u is plenty.
RUN_UPS = (150.0, 120.0, 90.0, 64.0)
# Releasing a run throw early or late moves the release point along the run by 245 u/s x the error:
# 16 / 32 / 48u is about 0.07 / 0.13 / 0.2 s. A run lineup must still hit at +-MIN_TIMING_WINDOW.
TIMING_OFFSETS = (16.0, 32.0, 48.0)
MIN_TIMING_WINDOW = 32.0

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


def spawn_spots(server: Server, target: Target) -> list[Vec3]:
    """The throwing side's spawn points, standing on the floor (the entities sit below it)."""
    spawns = server.spawns()[target.side.lower()]
    spots = [floor_near(target.map, *s["pos"]) for s in spawns if s["enabled"]]
    return [s for s in spots if s]


def search(server: Server, target: Target, spawns_only: bool = False) -> list[Lineup]:
    reach = max(MAX_RANGE.values())
    spawns = spawn_spots(server, target)
    spots = []
    if not spawns_only:
        spots = [s for s in area_centres(target.map) if MIN_RANGE <= horizontal(s, target.pos) <= reach]
        spots = spread_out(spots, SPOT_COUNT)
    spots = spawns + spots
    print(f"{len(spots)} spots: {len(spawns)} {target.side} spawn points + {len(spots) - len(spawns)} spread out, "
          f"{MIN_RANGE:.0f}-{reach:.0f}u from {target.name}")

    # Sweep: face the target, try every pitch with every movement that can reach it from the spot;
    # remember the closest landing per (spot, movement, speed).
    sweep = [
        Throw(s, p, yaw_towards(s, target.pos), m, speed)
        for s in spots
        for m, speed in VARIANTS
        if horizontal(s, target.pos) <= MAX_RANGE[m]
        for p in SWEEP_PITCHES
    ]
    rests = throw_all(server, sweep, "sweep")
    best: dict[tuple[Vec3, str, float | None], tuple[float, Throw]] = {}
    for throw, rest in zip(sweep, rests):
        key = (throw.feet, throw.movement, throw.speed)
        d = closeness(target, rest)
        if d < best.get(key, (math.inf, None))[0]:
            best[key] = (d, throw)
    promising = sorted((v for v in best.values() if v[0] < math.inf), key=lambda v: v[0])[:REFINE_PAIRS]
    print(f"  closest sweep landings: {', '.join(f'{d:.0f}u ({describe(t)})' for d, t in promising[:8])} ...")

    # Refine: a fine grid around each promising aim.
    grid = [
        ((centre.feet, centre.movement, centre.speed), i, j,
         Throw(centre.feet, centre.pitch + dp, centre.yaw + dy, centre.movement, centre.speed))
        for _, centre in promising
        for i, dy in enumerate(GRID_YAW)
        for j, dp in enumerate(GRID_PITCH)
    ]
    rests = throw_all(server, [g[3] for g in grid], "refine")
    hits: dict[tuple[Vec3, str, float | None], dict[tuple[int, int], tuple[Throw, Vec3]]] = {}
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
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.throw)
    runs = [c for c in candidates if c.throw.movement in RUNS]
    candidates = [c for c in candidates if c.throw.movement not in RUNS or c.run_up]
    print(f"  dropped {sum(c.run_up is None for c in runs)} of {len(runs)} run throws: no straight walkable run-up")

    real_check(server, target, candidates)
    runs = [c for c in candidates if c.throw.movement in RUNS and c.real_hits == 1.0]
    print(f"  run throws that hit on every real throw: {len(runs)}, release windows (u): "
          f"{sorted((c.timing_window for c in runs), reverse=True)}")
    candidates = [c for c in candidates if c.real_hits == 1.0
                  and (c.throw.movement not in RUNS or c.timing_window >= MIN_TIMING_WINDOW)]
    taps = [c for c in candidates if c.throw.movement == "wjump"]
    print(f"  W-tap jumps that hit on every real throw: {len(taps)}, speed windows (u/s): "
          f"{sorted((c.speed_window for c in taps), reverse=True)}")
    print(f"  {len(candidates)} passed the real check: {dict((m, sum(c.throw.movement == m for c in candidates)) for m in MOVEMENTS)}")
    # Run-ups for where the bot really stood (keep the earlier one if that fails).
    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.practice) or c.run_up
    return candidates


def real_check(server: Server, target: Target, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate REAL_REPEATS times and once at each neighbouring aim, and run
    throws also with the release TIMING_OFFSETS earlier and later along the run."""
    # (candidate, kind, throw); kind is "repeat", "neighbour" or the signed timing offset.
    throws: list[tuple[Lineup, str | float, Throw]] = []
    missed: list[tuple[Lineup, float]] = []
    for c in candidates:
        t = c.throw
        throws += [(c, "repeat", t)] * REAL_REPEATS
        throws += [(c, "neighbour", Throw(t.feet, t.pitch + dp * GRID_STEP, t.yaw + dy * GRID_STEP, t.movement, t.speed))
                   for dy, dp in NEIGHBOURS]
        if t.movement == "wjump":
            throws += [(c, ("speed", sign * o), Throw(t.feet, t.pitch, t.yaw, t.movement, max(0.0, t.speed + sign * o)))
                       for o in SPEED_OFFSETS for sign in (-1, 1)]
        if t.movement in RUNS:
            for offset in (sign * o for o in TIMING_OFFSETS for sign in (-1, 1)):
                shifted = release_shifted(target.map, t, offset)
                if shifted:
                    throws.append((c, offset, shifted))
                else:
                    # Early: the run-up doesn't reach back that far. Late: the run is blocked ahead.
                    missed.append((c, offset))
    started = time.time()
    results = server.bot_throw([t for _, _, t in throws])
    print(f"  real check: {len(throws)} bot throws in {time.time() - started:.0f}s")

    hits: dict[int, dict] = {id(c): {} for c in candidates}
    for (c, kind, _), result in zip(throws, results):
        hit = result["status"] == "rest" and target.is_hit(tuple(result["rest"]))
        hits[id(c)].setdefault(kind, []).append(hit)
        if kind == "repeat":
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result["startFeet"] else None)
            c.real_rests = (c.real_rests or []) + [result["rest"]]
    for c, offset in missed:
        hits[id(c)].setdefault(offset, []).append(False)
    for c in candidates:
        h = hits[id(c)]
        c.real_hits = sum(h["repeat"]) / len(h["repeat"])
        c.real_forgiveness = sum(h["neighbour"]) / len(h["neighbour"])
        if c.throw.movement in RUNS:
            c.timing_window = 0.0
            for o in TIMING_OFFSETS:
                if not all(h[-o] + h[o]):
                    break
                c.timing_window = o
        if c.throw.movement == "wjump":
            c.speed_window = 0.0
            for o in SPEED_OFFSETS:
                if not all(h[("speed", -o)] + h[("speed", o)]):
                    break
                c.speed_window = o


def release_shifted(map_name: str, t: Throw, offset: float) -> Throw | None:
    """The run throw released offset units later along the run (earlier if negative), standing on the
    floor there; None if a player running this line can't be there."""
    y = math.radians(t.yaw)
    x, yy, z = t.feet
    feet = walkable_line(map_name, (x + offset * math.cos(y), yy + offset * math.sin(y), z), t.feet)
    return Throw(feet, t.pitch, t.yaw, t.movement) if feet else None


def describe(t: Throw) -> str:
    return f"{t.movement} {t.speed:.0f}u/s" if t.movement == "wjump" else t.movement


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
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spawns-only", action="store_true", help="only throw from the spawn points (quick check)")
    args = parser.parse_args()

    server = Server()
    target = MIRAGE_WINDOW
    status = server.status()
    if status["map"] != target.map:
        raise SystemExit(f"server is on {status['map']}, target needs {target.map}")

    candidates = search(server, target, spawns_only=args.spawns_only)
    stamp = f"{target.map}-{target.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    save(candidates, RESULTS_DIR / f"{stamp}.candidates.json")
    chosen = rank.pick(candidates, target)
    print()
    report(chosen, target, notes=rank.score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{stamp}.picks.json")


if __name__ == "__main__":
    main()
