"""Smoke lineup search: find left-click throws (standing, jumping, running, run-jumping, walk-jumping)
whose smoke comes to rest on a target.

    uv run python -m grenadelab.search [--plan quick|spawns|dense|fractal|anchors] [--fan-hours H] [--dry-run]
    uv run python -m grenadelab.search --resume [latest | data/runs/<name>]
    tools/overnight.sh [--fan-hours H]      # a dense run in the background, Mac kept awake

Everything happens on the real CS2 server (via the GrenadeLab plugin); nothing is simulated locally.
Stand-in grenades (spawned, ~1000 at once, launched from our measured throw model) do the searching;
bots really throw the candidates at the end, so the game itself decides release point and velocity.

Every stage saves its progress chunk by chunk under data/runs/<name>/ (see runs.py), and --resume
continues an interrupted run where it stopped. Server requests are retried, and a server that stops
answering is restarted over SSH, so a run can go on unattended for hours.

1. Spots:  the throwing side's spawn points, plus walkable spots within range of the target: a spread-out
           sample of nav-area centres (quick), every area centre and corner (dense), or a sparse square grid
           over the walkable floor (fractal). Or only spots a player can find again (anchors): corners and walls,
           where bots walking into them stopped (anchors.py) - often off the nav mesh.
2. Sweep:  from each spot, face the target and throw at every pitch in a coarse range, with every
           movement whose range reaches the target from there. Run-up throws (running, walking) only
           where a player can come straight up to the spot.
3. Fan:    (dense) for the (spot, movement) pairs whose sweep came close, also aim FAN_YAWS off the
           straight line (bank shots, throws around corners), as many pairs as the time budget allows.
4. Refine: for every pair whose best landing came within refine_within, throw a fine yaw x pitch grid
           around the best aim; keep each pair's best hit (most neighbouring aims that also hit). No cap on
           how many: lineups cluster (T spawn has dozens), and all of them are kept to be ranked later.
   Grow:   (fractal) the second, denser level: around every (spot, movement) that came within grow_within,
           the spots grow_step away in 8 directions - lineups come in families that reach 64-128u around
           one hit - each starting from that family's best throw re-aimed from there, with a small aim
           search; those that come close get the same fine grid.
5. Check:  bots throw each candidate REAL_REPEATS times (different bots release the grenade from
           slightly different places) plus once at each neighbouring aim one grid step away - every
           candidate with a stand-in hit, not just the best ones. Run-up throws are also released
           earlier and later along the way (TIMING_OFFSETS at running speed, the same times at walking
           speed). A lineup counts only if every repeat hits (and, for run-ups, the release window is at
           least MIN_TIMING_WINDOW's time).
6. Spot:   stand-ins from every passing lineup's spot shifted 2-32u in 8 directions: how far off it still hits,
           for how easy the spot is to find (spot.py). Everything that passed is saved (*.candidates.json);
           grenadelab.rank orders it and picks a varied handful (*.picks.json).
"""

import argparse
import hashlib
import itertools
import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from grenadelab import rank
from grenadelab.anchors import anchors_file, load_anchors
from grenadelab.lineups import RESULTS_DIR, RUNS, Lineup, horizontal, report, save
from grenadelab.nav import area_centres, area_corners, floor_near, grid_spots, spread_out, walkable_line
from grenadelab.runs import RUNS_DIR, Run, latest_link, pin_server
from grenadelab.server import Server
from grenadelab.spot import measure as measure_spots
from grenadelab.targets import Target, add_target_argument, get_target
from grenadelab.throws import MODEL_FILE, MOVEMENTS, Throw, Vec3, default_model, yaw_towards

MIN_RANGE = 300.0
# Farthest a smoke goes on flat ground (Valve's Mapper's Reference: 1754 / 2653 / 3045 / 4380u), rounded up; a
# walk-jump between a jump and a run-jump, by its speed.
MAX_RANGE = {"stand": 1800.0, "jump": 2700.0, "run": 3100.0, "runjump": 4450.0, "walkjump": 3700.0, "wjump": 3100.0}
# (movement, forward speed) combinations the sweep tries from every spot. W-tap jumps ("wjump", a quick W tap from
# standstill) aren't searched any more: a player's tap speed varies far more than any lineup allows (30-113 u/s over
# 9 tries of one 72 u/s lineup, docs/findings.md). Walking (Shift + W held) gives the same speed every time.
VARIANTS = [("stand", None), ("jump", None), ("run", None), ("runjump", None), ("walkjump", None)]
SWEEP_PITCHES = [float(p) for p in range(-70, 11, 2)]
GRID_STEP = 0.5
GRID_YAW = [i * GRID_STEP for i in range(-6, 7)]
GRID_PITCH = [i * GRID_STEP for i in range(-4, 5)]
# W-tap jumps also vary the speed, between the sweep's speeds; they fly straight at the target, so a
# narrower yaw range is enough.
GRID_YAW_W = [i * GRID_STEP for i in range(-3, 4)]
GRID_SPEED = (-5.0, -2.5, 0.0, 2.5, 5.0)
# Growing: a neighbouring spot starts from the family's best throw, re-aimed from there, and tries these
# pitch and W-speed changes (with them every spot 32u from a published lineup hit, and 3 in 4 at 64u).
GROW_DIRECTIONS = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
GROW_PITCH = [float(p) for p in range(-3, 4)]
GROW_SPEED = (-8.0, -4.0, 0.0, 4.0, 8.0)
# A neighbouring spot must be on the same floor: at most this much higher or lower.
GROW_FLOOR = 40.0
REAL_REPEATS = 3
NEIGHBOURS = [(dy, dp) for dy in (-1, 0, 1) for dp in (-1, 0, 1) if dy or dp]
# Straight run-up lengths to try, longest first. Full speed (245 u/s) takes ~22u, so 64u is plenty.
RUN_UPS = (150.0, 120.0, 90.0, 64.0)
# Releasing a run throw early or late moves the release point along the run by 245 u/s x the error:
# 16 / 32 / 48u is about 0.07 / 0.13 / 0.2 s. A run lineup must still hit at +-MIN_TIMING_WINDOW. A player's
# error is in time, so a walk-jump is tried and judged at the same times: shorter distances (timing_offsets).
TIMING_OFFSETS = (16.0, 32.0, 48.0)
MIN_TIMING_WINDOW = 32.0
# Walking up, a player is often a little short of steady walking speed at the jump (124.2-127.4 u/s in 7 of 8
# measured walk-jumps, docs/findings.md): a walk-jump must still hit thrown this much slower.
WALK_SLACK = 4.0
# A W tap's speed differs from throw to throw: W-tap lineups are also thrown this much slower and faster.
SPEED_OFFSETS = (5.0, 10.0, 15.0)

# Measured throughput of one server, for estimates and for the fan budget until this run measures its own.
STANDIN_RATE = 74.0   # stand-in throws per second, 1000 at a time
BOT_RATE = 7.0        # real bot throws per second, 16 bots
# Work per saved checkpoint: one server request of stand-ins, or a bot batch of ~20-30 s.
STANDIN_CHUNK = 1000
BOT_CHUNK = 150
# Spots settled per checkpoint (Server.settle: ~30 a second with 16 bots).
SETTLE_CHUNK = 200
# Bot results that mean the server had trouble, not that the throw missed: such a chunk is thrown again.
TROUBLE = {"stalled", "no_bot", "bot_lost", "busy", "pending", "interrupted", "collided"}

# A family of throws: spot, movement and (W-tap jumps) the sweep's speed.
Key = tuple[Vec3, str, float | None]


@dataclass(frozen=True)
class Plan:
    name: str
    # "spread": spot_count area centres spread over the range; "all": every area centre and corner;
    # "grid": a grid_step square grid over the walkable floor; "none": spawn points only; "anchors": corners and
    # walls only, from data/maps/<map>.anchors.json (no spawn points).
    spots: str
    spot_count: int = 160
    grid_step: float = 128.0
    # Aim offsets (degrees) tried around the straight line in the fan stage; empty skips it.
    fan_yaws: tuple[float, ...] = ()
    # Only pairs whose sweep landed this close get fanned, closest first, for at most fan_hours.
    fan_within: float = 400.0
    fan_hours: float = 0.0
    # Every pair whose best sweep/fan landing came this close gets the fine refine grid.
    refine_within: float = 300.0
    # Optional caps (None: no cap): refine only the closest refine_pairs pairs; real-check only the
    # max_candidates best by stand-in results. Off by default, so every lineup survives to be ranked.
    refine_pairs: int | None = None
    max_candidates: int | None = None
    # The second level (0: none): spots grow_step away from every family whose best landing came within
    # grow_within.
    grow_step: float = 0.0
    grow_within: float = 150.0


PLANS = {
    "quick": Plan("quick", "spread"),
    "spawns": Plan("spawns", "none"),
    # ~7.5 h in total on one server: the sweep alone is ~5.6 h (61% of it W-tap jumps).
    "dense": Plan("dense", "all", fan_yaws=(-15.0, -10.0, -5.0, 5.0, 10.0, 15.0), fan_hours=1.5),
    # Sparse first, then denser only where it came close: a 128u grid, then spots 64u from the families
    # that came within 150u.
    "fractal": Plan("fractal", "grid", grid_step=128.0, grow_step=64.0, grow_within=150.0),
    # The spots a player can stand on exactly again, which the grid misses. Not grown: a spot 64u from a corner is
    # open floor again, and the fractal plan covers those.
    "anchors": Plan("anchors", "anchors"),
}


def run_params(plan: Plan, target: Target) -> dict:
    """Everything that decides which throws a run makes; a run can only be resumed with the same."""
    params = {
        "target": asdict(target),
        "plan": asdict(plan),
        "variants": VARIANTS,
        "ranges": [MIN_RANGE, MAX_RANGE],
        "pitches": SWEEP_PITCHES,
        "grid": [GRID_STEP, GRID_YAW, GRID_PITCH, GRID_YAW_W, GRID_SPEED],
        "grow": [GROW_PITCH, GROW_SPEED, GROW_FLOOR],
        "real": [REAL_REPEATS, TIMING_OFFSETS, MIN_TIMING_WINDOW, SPEED_OFFSETS, RUN_UPS, WALK_SLACK],
        "throw_model": hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()[:16],
        # Spots and run-up starts on the floor where the game stands a player (on_floor), not at nav heights.
        "floor": "settled",
    }
    if plan.spots == "anchors":
        params["anchors"] = hashlib.sha256(anchors_file(target.map).read_bytes()).hexdigest()[:16]
    return json.loads(json.dumps(params))  # the form it has once saved (tuples become lists)


def spawn_spots(server: Server, target: Target) -> list[Vec3]:
    """The throwing side's spawn points, standing on the floor (the entities sit ~20u above it)."""
    spawns = server.spawns()[target.side.lower()]
    spots = [floor_near(target.map, *s["pos"]) for s in spawns if s["enabled"]]
    return sorted(s for s in spots if s)


def choose_spots(server: Server, target: Target, plan: Plan, ranges: dict[str, float] = MAX_RANGE,
                 min_range: float = MIN_RANGE) -> tuple[list[Vec3], int]:
    """Spawn points first, then the plan's spots within ranges of the target; also returns how many are spawn points."""
    reach = max(ranges.values())
    if plan.spots == "anchors":
        corners, walls = load_anchors(target.map)
        return [s for s in corners + walls if min_range <= horizontal(s, target.pos) <= reach], 0
    spawns = spawn_spots(server, target)
    others: list[Vec3] = []
    if plan.spots == "grid":
        others = [s for s in grid_spots(target.map, plan.grid_step) if min_range <= horizontal(s, target.pos) <= reach]
    elif plan.spots != "none":
        pool = area_centres(target.map) + (area_corners(target.map) if plan.spots == "all" else [])
        pool = [s for s in pool if min_range <= horizontal(s, target.pos) <= reach]
        others = spread_out(pool, plan.spot_count) if plan.spots == "spread" else pool
    return spawns + others, len(spawns)


def sweep_throws(spots: list[Vec3], target: Target, ranges: dict[str, float] = MAX_RANGE,
                 variants: list[tuple[str, float | None]] = VARIANTS, yaw_offsets: tuple[float, ...] = (0.0,)) -> list[Throw]:
    """From every spot, every variant within its range of the target, at every sweep pitch, facing the target (and
    yaw_offsets off it)."""
    throws = []
    for s in spots:
        straight, distance = yaw_towards(s, target.pos), horizontal(s, target.pos)
        for offset in yaw_offsets:
            yaw = straight + offset
            can_run = None
            for movement, speed in variants:
                if distance > ranges[movement]:
                    continue
                if movement in RUNS:
                    # A player can't use a run throw without a straight run-up; don't throw those at all.
                    if can_run is None:
                        can_run = run_up_start(target.map, Throw(s, 0.0, yaw, movement)) is not None
                    if not can_run:
                        continue
                throws += [Throw(s, p, yaw, movement, speed) for p in SWEEP_PITCHES]
    return throws


def closeness(target: Target, rest: Vec3 | None) -> float:
    """Horizontal distance to the target, or infinity if the smoke never settled or is on another floor."""
    if rest is None or abs(rest[2] - target.pos[2]) > target.max_height_diff:
        return math.inf
    return target.distance(rest)


def on_floor(run: Run, server: Server, stage: str, spots: list[Vec3]) -> list[Vec3 | None]:
    """Where the game stands a player put at each spot (Server.settle), saved chunk by chunk; None where no bot came to
    rest. Every spot a stand-in or a bot throws from is one of these, not a nav height: from the nav height a stand-in
    landed within 10u of the bots' smoke for 67% of Inferno's candidates, from here for 94% (docs/findings.md)."""
    def work(chunk):
        return [r["startFeet"] if r["status"] == "settled" else None for r in server.settle(list(chunk))]
    return [tuple(s) if s else None for s in run.chunks(stage, spots, work, SETTLE_CHUNK)]


def spots_on_floor(run: Run, server: Server, spots: list[Vec3], spawns: int) -> tuple[list[Vec3], int]:
    """choose_spots' spots on the floor, without those no bot came to rest on (nor two that came to one place); also
    returns how many are spawn points."""
    settled = on_floor(run, server, "floor", spots)
    kept: list[Vec3] = []
    kept_spawns = 0
    for i, s in enumerate(settled):
        if s is not None and s not in kept:
            kept.append(s)
            kept_spawns += i < spawns
    if len(kept) < len(spots):
        run.log(f"floor: {len(spots) - len(kept)} of {len(spots)} spots left out: no bot came to rest there")
    return kept, kept_spawns


def grow_on_floor(run: Run, server: Server, grow: list[tuple[Key, Throw]]) -> list[tuple[Key, Throw]]:
    """grow_throws' throws from their spots put on the floor (on_floor); spots no bot came to rest on are left out."""
    spots = sorted({k[0] for k, _ in grow})
    floor = dict(zip(spots, on_floor(run, server, "grow_floor", spots)))
    return [((floor[k[0]], k[1], k[2]), replace(t, feet=floor[k[0]])) for k, t in grow if floor[k[0]]]


def checks_on_floor(run: Run, server: Server, throws: list["Check"], missed: list[tuple[Lineup, float]],
                    candidates: list[Lineup]) -> tuple[list["Check"], list[tuple[Lineup, float]]]:
    """check_throws' throws with the run-ups' early and late releases (release_shifted: nav heights) put on the floor;
    one no bot comes to rest on is one a player can't make (a miss, like release_shifted's None)."""
    known = {c.throw.feet for c in candidates}
    spots = sorted({t.feet for _, _, t in throws if t.feet not in known})
    floor = dict(zip(spots, on_floor(run, server, "real_floor", spots)))
    kept = []
    for c, kind, t in throws:
        if t.feet in known:
            kept.append((c, kind, t))
        elif floor[t.feet]:
            kept.append((c, kind, replace(t, feet=floor[t.feet])))
        else:
            missed.append((c, kind))
    return kept, missed


def standins(run: Run, server: Server, stage: str, throws: list[Throw]) -> list[Vec3 | None]:
    def work(chunk):
        results = server.throw([t.launch() for t in chunk])
        # A round restart removes grenades in flight, and a grenade that came close to a player (someone who
        # joined the server) may have bounced off them; neither says what the throw does on an empty map, so
        # throw those again. What still fails counts as a miss.
        for _ in range(3):
            again = [i for i, r in enumerate(results) if r["status"] in ("interrupted", "collided")]
            if not again:
                break
            run.log(f"{stage}: {len(again)} of {len(chunk)} throws interrupted or near a player; throwing those again")
            for i, result in zip(again, server.throw([chunk[i].launch() for i in again])):
                results[i] = result
        return [r["rest"] if r["status"] == "rest" else None for r in results]
    return [tuple(r) if r else None for r in run.chunks(stage, throws, work, STANDIN_CHUNK)]


def bot_throws(run: Run, server: Server, stage: str, throws: list[Throw], **bot_args) -> list[dict]:
    """Bots throw them chunk by chunk (bot_args: Server.bot_throw's, e.g. options for flashes)."""
    def work(chunk):
        chunk = list(chunk)
        results = server.bot_throw(chunk, **bot_args)
        # Throw again only what failed on the server's side; what still fails is saved as it is and
        # counts as unknown, never as a miss.
        for _ in range(3):
            failed = [i for i, r in enumerate(results) if r["status"] in TROUBLE]
            if not failed:
                break
            run.log(f"{stage}: {len(failed)} of {len(chunk)} bot throws failed on the server's side; throwing those again")
            for i, result in zip(failed, server.bot_throw([chunk[i] for i in failed], **bot_args)):
                results[i] = result
        return results
    return run.chunks(stage, throws, work, BOT_CHUNK)


def keep_closest(target: Target, best: dict[Key, tuple[float, Throw]], keys: list[Key], throws: list[Throw],
                 rests: list[Vec3 | None]) -> None:
    """Remember each family's closest landing and the throw that made it."""
    for key, throw, rest in zip(keys, throws, rests):
        d = closeness(target, rest)
        if d < best.get(key, (math.inf, None))[0]:
            best[key] = (d, throw)


def refine_grid(centres: list[tuple[Key, Throw]]) -> list[tuple[Key, tuple[int, int, int], Throw]]:
    """The fine grid around each family's best throw: yaw x pitch, and for W-tap jumps also speed."""
    grid = []
    for key, c in centres:
        wtap = c.movement == "wjump"
        for i, dy in enumerate(GRID_YAW_W if wtap else GRID_YAW):
            for j, dp in enumerate(GRID_PITCH):
                for k, ds in enumerate(GRID_SPEED if wtap else (0.0,)):
                    speed = max(0.0, c.speed + ds) if wtap else c.speed
                    grid.append((key, (i, j, k), Throw(c.feet, c.pitch + dp, c.yaw + dy, c.movement, speed)))
    return grid


def grid_candidates(target: Target, grid: list[tuple[Key, tuple[int, int, int], Throw]],
                    rests: list[Vec3 | None]) -> list[Lineup]:
    """Each family's best stand-in hit in its grid: most neighbouring aims (same speed) that also hit, then
    closest to the target."""
    hits: dict[Key, dict[tuple[int, int, int], tuple[Throw, Vec3]]] = {}
    for (key, cell, throw), rest in zip(grid, rests):
        if rest is not None and target.is_hit(rest):
            hits.setdefault(key, {})[cell] = (throw, rest)
    candidates = []
    for cells in hits.values():
        def score(cell):
            i, j, k = cell
            neighbours = sum((i + di, j + dj, k) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, -target.distance(cells[cell][1])
        cell = max(cells, key=score)
        throw, rest = cells[cell]
        candidates.append(Lineup(throw, rest, target.distance(rest), score(cell)[0]))
    return candidates


def grow_throws(target: Target, plan: Plan, best: dict[Key, tuple[float, Throw]], ranges: dict[str, float] = MAX_RANGE,
                min_range: float = MIN_RANGE) -> list[tuple[Key, Throw]]:
    """The second level: around every (spot, movement) whose best landing came within grow_within, the spots
    grow_step away in 8 directions on the same floor. Each starts from the closest family's best throw, aimed
    off the straight line to the target as much as there, with GROW_PITCH (and GROW_SPEED) changes. A spot
    reached from several spots is grown once, from the first."""
    # One family per (spot, movement) grows. From one spot, W-tap jumps hit at many speeds (a T spawn point:
    # 10 to 95 u/s, the pitch steeper the faster), and growing every speed separately made the second level
    # 5x bigger with near-duplicates. The neighbours still try speeds around the chosen one.
    chosen: dict[tuple[Vec3, str], Key] = {}
    for key, (d, _) in best.items():
        if d <= plan.grow_within and ((key[0], key[1]) not in chosen or d < best[chosen[key[0], key[1]]][0]):
            chosen[key[0], key[1]] = key
    throws: list[tuple[Key, Throw]] = []
    grown: set[Key] = set()
    for spot, movement, speed in chosen.values():
        best_throw = best[spot, movement, speed][1]
        offset = best_throw.yaw - yaw_towards(spot, target.pos)
        for dx, dy in GROW_DIRECTIONS:
            neighbour = floor_near(target.map, spot[0] + dx * plan.grow_step, spot[1] + dy * plan.grow_step,
                                   spot[2], within=GROW_FLOOR)
            key = (neighbour, movement, speed)
            if neighbour is None or key in best or key in grown:
                continue
            if not min_range <= horizontal(neighbour, target.pos) <= ranges[movement]:
                continue
            yaw = yaw_towards(neighbour, target.pos) + offset
            if movement in RUNS and run_up_start(target.map, Throw(neighbour, 0.0, yaw, movement)) is None:
                continue
            grown.add(key)
            speeds = [max(0.0, best_throw.speed + v) for v in GROW_SPEED] if movement == "wjump" else [best_throw.speed]
            throws += [(key, Throw(neighbour, max(-89.0, min(89.0, best_throw.pitch + dp)), yaw, movement, v))
                       for dp in GROW_PITCH for v in speeds]
    return throws


def search(run: Run, server: Server, target: Target, plan: Plan) -> list[Lineup]:
    spots, spawns = spots_on_floor(run, server, *choose_spots(server, target, plan))
    run.log(f"{len(spots)} spots: {spawns} {target.side} spawn points + {len(spots) - spawns} others")

    # Sweep: face the target, try every pitch; remember the closest landing per family.
    sweep = sweep_throws(spots, target)
    best: dict[Key, tuple[float, Throw]] = {}
    keep_closest(target, best, [(t.feet, t.movement, t.speed) for t in sweep], sweep, standins(run, server, "sweep", sweep))

    # Fan: aim off the straight line around the pairs that came close, as many as the budget allows.
    if plan.fan_yaws:
        near = sorted(((k, v) for k, v in best.items() if v[0] <= plan.fan_within), key=lambda kv: kv[1][0])
        per_pair = len(plan.fan_yaws) * len(SWEEP_PITCHES)
        rate = run.rates.get("sweep", STANDIN_RATE)
        fanned = run.decide("fan_pairs", lambda: min(len(near), int(plan.fan_hours * 3600 * rate / per_pair)))
        run.log(f"fan: {fanned} of {len(near)} pairs within {plan.fan_within:.0f}u fit in {plan.fan_hours:g} h")
        fan = [(k, Throw(t.feet, p, yaw_towards(t.feet, target.pos) + dy, t.movement, t.speed))
               for k, (_, t) in near[:fanned] for dy in plan.fan_yaws for p in SWEEP_PITCHES]
        keep_closest(target, best, [k for k, _ in fan], [t for _, t in fan], standins(run, server, "fan", [t for _, t in fan]))

    promising = sorted(((k, v) for k, v in best.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
    promising = promising[:plan.refine_pairs]
    run.log(f"refine: {len(promising)} pairs landed within {plan.refine_within:.0f}u "
            f"(of {len(best)} pairs thrown){f', capped at {plan.refine_pairs}' if plan.refine_pairs else ''}")
    run.log(f"closest landings: {', '.join(f'{d:.0f}u ({describe(t)})' for _, (d, t) in promising[:8])} ...")

    # Refine: a fine grid around each promising aim.
    grid = refine_grid([(k, t) for k, (_, t) in promising])
    rests = standins(run, server, "refine", [g[2] for g in grid])
    candidates = grid_candidates(target, grid, rests)
    run.log(f"{len(candidates)} pairs with a stand-in hit: {count_by_movement(candidates)}")

    # Grow: the denser second level around every family that came close (the fine grid's landings count).
    level2: set[int] = set()
    if plan.grow_step:
        keep_closest(target, best, [g[0] for g in grid], [g[2] for g in grid], rests)
        grow = grow_on_floor(run, server, grow_throws(target, plan, best))
        near = {(k[0], k[1]) for k, (d, _) in best.items() if d <= plan.grow_within}
        run.log(f"grow: {len(near)} (spot, movement) pairs within {plan.grow_within:.0f}u "
                f"-> {len({k for k, _ in grow})} at spots {plan.grow_step:.0f}u away")
        grown: dict[Key, tuple[float, Throw]] = {}
        keep_closest(target, grown, [k for k, _ in grow], [t for _, t in grow], standins(run, server, "grow", [t for _, t in grow]))
        close = sorted(((k, v) for k, v in grown.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
        run.log(f"refine2: {len(close)} of them landed within {plan.refine_within:.0f}u")
        grid2 = refine_grid([(k, t) for k, (_, t) in close])
        more = grid_candidates(target, grid2, standins(run, server, "refine2", [g[2] for g in grid2]))
        level2 = {id(c) for c in more}
        run.log(f"{len(more)} more pairs with a stand-in hit: {count_by_movement(more)}")
        candidates += more

    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.throw)
    candidates = [c for c in candidates if c.throw.movement not in RUNS or c.run_up]
    candidates.sort(key=lambda c: (-c.forgiveness, c.miss))
    if plan.max_candidates and len(candidates) > plan.max_candidates:
        run.log(f"real check: the best {plan.max_candidates} of {len(candidates)} by stand-in results")
        candidates = candidates[:plan.max_candidates]

    real_check(run, server, target, candidates)
    candidates = [c for c in candidates if c.real_hits == 1.0
                  and (c.throw.movement not in RUNS or c.timing_window >= min_timing_window(c.throw))
                  and (c.throw.movement != "walkjump" or (c.speed_window or 0.0) >= WALK_SLACK)]
    grown_passed = sum(id(c) in level2 for c in candidates)
    run.log(f"{len(candidates)} passed the real check: {count_by_movement(candidates)}"
            + (f"; {grown_passed} of them from the second level" if plan.grow_step else ""))
    # Run-ups for where the bot really stood (keep the earlier one if that fails).
    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.practice) or c.run_up
    measure_spots(candidates, target, lambda throws: standins(run, server, "spot", throws), run.log)
    return candidates


# A check throw: the candidate, what kind ("repeat", "neighbour", a signed timing offset or ("speed", offset)), the throw.
Check = tuple[Lineup, object, Throw]


def check_throws(map_name: str, candidates: list[Lineup]) -> tuple[list[Check], list[tuple[Lineup, float]]]:
    """Every candidate REAL_REPEATS times and once at each neighbouring aim; run-up throws also with the release
    timing_offsets earlier and later along the way, walk-jumps also twice WALK_SLACK slower (W-tap jumps, from older
    runs, SPEED_OFFSETS slower and faster). Also returns the run-up offsets a player can't release at (they count as
    misses)."""
    per_candidate: list[list[Check]] = []
    missed: list[tuple[Lineup, float]] = []
    for c in candidates:
        t = c.throw
        throws: list[Check] = [(c, "repeat", t)] * REAL_REPEATS
        throws += [(c, "neighbour", Throw(t.feet, t.pitch + dp * GRID_STEP, t.yaw + dy * GRID_STEP, t.movement, t.speed))
                   for dy, dp in NEIGHBOURS]
        if t.movement == "wjump":
            throws += [(c, ("speed", sign * o), Throw(t.feet, t.pitch, t.yaw, t.movement, max(0.0, t.speed + sign * o)))
                       for o in SPEED_OFFSETS for sign in (-1, 1)]
        if t.movement == "walkjump":
            slower = default_model().forward_speed(t) - WALK_SLACK
            throws += [(c, ("speed", -WALK_SLACK), Throw(t.feet, t.pitch, t.yaw, t.movement, slower))] * 2
        if t.movement in RUNS:
            for offset in (sign * o for o in timing_offsets(t) for sign in (-1, 1)):
                shifted = release_shifted(map_name, t, offset)
                if shifted:
                    throws.append((c, offset, shifted))
                else:
                    # Early: the run-up doesn't reach back that far. Late: the run is blocked ahead.
                    missed.append((c, offset))
        per_candidate.append(throws)
    # Every candidate's first throw, then every second throw, and so on: a candidate's throws all start at one
    # spot, and two bots can't share a spot, so candidate by candidate kept most bots waiting (4.5/s, not 9).
    return [item for round_ in itertools.zip_longest(*per_candidate) for item in round_ if item is not None], missed


def tally(run: Run, candidates: list[Lineup], hits: dict[int, dict], missed: list[tuple[Lineup, float]],
          unknown: int) -> None:
    """Set each candidate's real_hits, real_forgiveness and (run-ups, walk-jumps, W taps) release windows from which of
    its check throws hit (hits: id(candidate) -> kind -> [hit, ...]; throws that couldn't be made are left out)."""
    for c, offset in missed:
        hits[id(c)].setdefault(offset, []).append(False)
    unverified = 0
    for c in candidates:
        h = hits[id(c)]
        repeats = h.get("repeat", [])
        # Passing needs all REAL_REPEATS exact throws really made (and hitting).
        if len(repeats) < REAL_REPEATS:
            unverified += 1
        c.real_hits = sum(repeats) / REAL_REPEATS
        neighbours = h.get("neighbour", [])
        c.real_forgiveness = sum(neighbours) / len(neighbours) if neighbours else 0.0
        if c.throw.movement in RUNS:
            c.timing_window = window(timing_offsets(c.throw), lambda o: h.get(-o, []) + h.get(o, []))
        if c.throw.movement == "wjump":
            c.speed_window = window(SPEED_OFFSETS, lambda o: h.get(("speed", -o), []) + h.get(("speed", o), []))
        if c.throw.movement == "walkjump":
            c.speed_window = window((WALK_SLACK,), lambda o: h.get(("speed", -o), []))
    if unknown:
        run.log(f"real check: {unknown} bot throws couldn't be made (server trouble); "
                f"{unverified} candidates lack a full set of exact throws and don't pass")


def timing_offsets(t: Throw) -> tuple[float, ...]:
    """How much earlier and later along the way (u) a run-up throw is also released: TIMING_OFFSETS at running
    speed, the same times at its own speed (a walk-jump: about half the distances)."""
    model = default_model()
    return tuple(o * model.forward_speed(t) / model.run_speed for o in TIMING_OFFSETS)


def min_timing_window(t: Throw) -> float:
    """MIN_TIMING_WINDOW's time, as a distance along the way at the throw's speed."""
    model = default_model()
    return MIN_TIMING_WINDOW * model.forward_speed(t) / model.run_speed


def real_check(run: Run, server: Server, target: Target, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate's check_throws."""
    throws, missed = checks_on_floor(run, server, *check_throws(target.map, candidates), candidates)
    results = bot_throws(run, server, "real", [t for _, _, t in throws])

    hits: dict[int, dict] = {id(c): {} for c in candidates}
    unknown = 0
    for (c, kind, _), result in zip(throws, results):
        if result["status"] in TROUBLE:
            unknown += 1
            continue  # never really thrown: neither a hit nor a miss
        hit = result["status"] == "rest" and target.is_hit(tuple(result["rest"]))
        hits[id(c)].setdefault(kind, []).append(hit)
        if kind == "repeat":
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result["startFeet"] else None)
            c.real_rests = (c.real_rests or []) + [result["rest"]]
    tally(run, candidates, hits, missed, unknown)


def window(offsets, hits_at) -> float:
    """The largest offset up to which every throw at +-offset was made and hit."""
    widest = 0.0
    for o in offsets:
        throws = hits_at(o)
        if not throws or not all(throws):
            break
        widest = o
    return widest


def release_shifted(map_name: str, t: Throw, offset: float) -> Throw | None:
    """The run throw released offset units later along the run (earlier if negative), standing on the
    floor there; None if a player running this line can't be there."""
    y = math.radians(t.yaw)
    x, yy, z = t.feet
    feet = walkable_line(map_name, (x + offset * math.cos(y), yy + offset * math.sin(y), z), t.feet)
    return Throw(feet, t.pitch, t.yaw, t.movement) if feet else None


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


def describe(t: Throw) -> str:
    return f"{t.movement} {t.speed:.0f}u/s" if t.movement == "wjump" else t.movement


def count_by_movement(lineups: list[Lineup]) -> dict[str, int]:
    return {m: n for m in MOVEMENTS if (n := sum(c.throw.movement == m for c in lineups))}


def estimate(server: Server, target: Target, plan: Plan) -> None:
    """Print how big each stage of the plan is and roughly how long it takes, without throwing."""
    spots, spawns = choose_spots(server, target, plan)
    sweep = sweep_throws(spots, target)
    per_movement = {m: sum(t.movement == m for t in sweep) for m in MOVEMENTS}
    per_pair = len(GRID_YAW) * len(GRID_PITCH)
    # At most, for a walk-jump: repeats, neighbours, early and late releases, and the slower walk.
    per_candidate = REAL_REPEATS + len(NEIGHBOURS) + 2 * len(TIMING_OFFSETS) + 2
    # The refine and real-check sizes depend on how many pairs the sweep brings close: shown per 1000 pairs.
    refine = 1000 * per_pair
    real = 1000 * per_candidate
    hours = lambda n, rate: n / rate / 3600
    rows = [
        (f"sweep ({len(spots)} spots: {spawns} spawns + {len(spots) - spawns} others)", len(sweep), hours(len(sweep), STANDIN_RATE)),
        (f"fan (budget, +-{max(plan.fan_yaws, default=0):g} deg)", None, plan.fan_hours if plan.fan_yaws else 0.0),
    ]
    print(f"plan {plan.name!r} for {target.map} {target.name}:")
    for name, n, h in rows:
        print(f"  {name:58s} {'' if n is None else f'{n:>9,d} throws'}  {h:5.1f} h")
    print(f"  sweep throws by movement: {per_movement}")
    print(f"  refine grid: {per_pair} stand-ins per family")
    if plan.grow_step:
        per_grown = len(GROW_DIRECTIONS) * len(GROW_PITCH)
        print(f"  grow: for every family within {plan.grow_within:.0f}u, up to {len(GROW_DIRECTIONS)} spots "
              f"{plan.grow_step:.0f}u away x {len(GROW_PITCH)} pitches: up to {per_grown:,} stand-ins, then the refine "
              f"grid for those landing within {plan.refine_within:.0f}u")
    print(f"  so far: about {sum(h for _, _, h in rows):.1f} h, plus for every 1000 pairs landing within "
          f"{plan.refine_within:.0f}u: refine {refine:,} stand-ins ({hours(refine, STANDIN_RATE):.1f} h) and, for those with a "
          f"hit, up to {real:,} bot throws ({hours(real, BOT_RATE):.1f} h). The sweep tells how many; the progress log "
          f"shows the time left per stage.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", choices=PLANS, default="quick")
    parser.add_argument("--fan-hours", type=float, help="time budget of the fan stage (dense plan)")
    parser.add_argument("--dry-run", action="store_true", help="only print the plan's size and duration")
    parser.add_argument("--resume", nargs="?", const=latest_link(), metavar="RUN",
                        help="continue an interrupted run (default: this branch's latest)")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    if any(m == "walkjump" for m, _ in VARIANTS) and default_model().walk_speed is None:
        raise SystemExit("walk-jumps need the walking speed measured first (walk_speed in grenadelab/throw_model.json): "
                         "a player throws a few on the server holding Shift + W - see docs/findings.md")

    if args.resume:
        directory = RUNS_DIR / args.resume if "/" not in args.resume else Path(args.resume)
        saved = Run.saved_params(directory.resolve())
        plan = Plan(**{**saved["plan"], "fan_yaws": tuple(saved["plan"]["fan_yaws"])})
        # The run's own target, whatever --target says.
        target = Target(**{**saved["target"], "pos": tuple(saved["target"]["pos"])})
    else:
        plan = PLANS[args.plan]
        if args.fan_hours is not None:
            plan = replace(plan, fan_hours=args.fan_hours)

    if args.dry_run:
        estimate(Server(), target, plan)
        return

    params = run_params(plan, target)
    run = Run(directory.resolve(), params) if args.resume else Run.start(f"{target.map}-{target.name}-{plan.name}", params)
    run.log(f"{'resuming' if args.resume else 'starting'} run {run.dir.name}")
    server = Server(retry=True, restart=True, log=run.log)
    pin_server(run, server, target.map)

    candidates = search(run, server, target, plan)
    save(candidates, RESULTS_DIR / f"{run.dir.name}.candidates.json")
    chosen = rank.pick(candidates, target)
    print()
    report(chosen, target, notes=rank.score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{run.dir.name}.picks.json")
    run.log(f"done: {len(candidates)} lineups passed, {len(chosen)} picked")


if __name__ == "__main__":
    main()
