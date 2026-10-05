"""Molotov lineup search: find left-click throws whose fire makes every one of a target's enemy spots unholdable.

    uv run python -m grenadelab.molotov_search --target window-molly [--plan quick|spawns|fractal|anchors] [--dry-run]
    uv run python -m grenadelab.molotov_search --resume [<run> | data/runs/<name>]   # default: this branch's latest

The same search as for smokes and HEs (grenadelab.search: its spots, sweep, refine grid, second level, real check and
spot tolerance), on the real CS2 server. What differs is what a throw does: a molotov bursts where it first touches a
floor flat enough (or in the air after 2 s), and its fire burns every spot within reach of its flames (grenadelab.molotovs).

1. Spots:  as for smokes, within ranges() of the enemies: as far as a molotov flies before it bursts, plus its fire's
           spread and reach.
2. Sweep:  from each spot, aimed at the enemies, every pitch and movement; a stand-in (a flashbang: a molotov the plugin
           creates never bursts) reports where the molotov would burst, and molotovs.evaluate where its fire would start,
           how far the farthest enemy spot is and the burn expected at each.
3. Refine: every (spot, movement) family whose best fire started within refine_within of the farthest spot gets the fine
           grid; each family's best is the aim with the most neighbouring aims expected to burn every spot min_burn, then
           the most expected burn at the spot that burns least.
   Grow:   (fractal) the spots around the families that came within grow_within, as for smokes.
4. Check:  bots throw each candidate as for smokes (search.check_throws), 16 at a time: real molotovs (incendiaries for a
           CT target), followed until their fire is out, every flame recorded as the game lit it. A throw works if the
           spot that burns least burns min_burn (molotovs.burn_per_spot: the game's flames, the measured reach); a lineup
           counts if every repeat works.
5. Spot:   how far off its spot each lineup still works (stand-ins), as for smokes.

grenadelab.rank re-ranks the candidates with the molotov scorer (burn, warning, safety and the ease metrics).
"""

import argparse
import hashlib
import json
import math
from dataclasses import asdict
from pathlib import Path

from grenadelab import rank
from grenadelab.anchors import anchors_file
from grenadelab.lineups import RESULTS_DIR, RUNS, Lineup, report, save
from grenadelab.molotovs import BURNED, MOLOTOV_MODEL_FILE, burn_per_spot, compact_fire, evaluate, molotov_model
from grenadelab.runs import RUNS_DIR, Run, latest_link, pin_server
from grenadelab.search import (BOT_RATE, GRID_PITCH, GRID_SPEED, GRID_STEP, GRID_YAW, GRID_YAW_W, GROW_FLOOR, GROW_PITCH,
                               GROW_SPEED, MIN_TIMING_WINDOW, PLANS as SMOKE_PLANS, REAL_REPEATS, RUN_UPS, SPEED_OFFSETS,
                               STANDIN_CHUNK, SWEEP_PITCHES, TIMING_OFFSETS, TROUBLE, VARIANTS, WALK_SLACK, Key, Plan,
                               bot_throws, check_throws, checks_on_floor, choose_spots, count_by_movement, grow_on_floor,
                               grow_throws, min_timing_window, spots_on_floor,
                               refine_grid, run_up_start, sweep_throws, tally)
from grenadelab.server import Server
from grenadelab.spot import measure as measure_spots
from grenadelab.targets import MolotovTarget, add_target_argument, get_target
from grenadelab.targets import _target as target_from_dict
from grenadelab.throws import MODEL_FILE, MOVEMENTS, THROW_SPEED_LEFT_CLICK, Throw, default_model

MIN_RANGE = 300.0
# A stand-in ends where the molotov bursts: on a floor, or in the air at its fuse (2 s).
MAX_FLIGHT = 3.0
# All bots of a batch.
BOTS = 16
# Stand-ins that end where the molotov bursts (most within a second): about as many a second as an HE's.
STANDIN_RATE = 500.0

PLANS = {name: plan for name, plan in SMOKE_PLANS.items() if name != "dense"}


def ranges(target: MolotovTarget) -> dict[str, float]:
    """How far from the enemies a spot can be for each movement: as far as a molotov flies before it bursts (its whole
    launch speed forward, for its whole fuse), plus how far its fire spreads and reaches."""
    model, throws = molotov_model(), default_model()
    speeds = {m: throws.forward_speed(Throw((0.0, 0.0, 0.0), 0.0, 0.0, m, s)) for m, s in VARIANTS}
    beyond = model.spread[target.weapon] + model.reach + 16.0
    return {m: (THROW_SPEED_LEFT_CLICK + throws.player_velocity_share * v) * model.flight_seconds + beyond
            for m, v in speeds.items()}


def run_params(plan: Plan, target: MolotovTarget) -> dict:
    """Everything that decides which throws a run makes; a run can only be resumed with the same."""
    params = {
        "grenade": "molotov",
        "target": asdict(target),
        "plan": asdict(plan),
        "variants": VARIANTS,
        "ranges": [MIN_RANGE, ranges(target)],
        "pitches": SWEEP_PITCHES,
        "grid": [GRID_STEP, GRID_YAW, GRID_PITCH, GRID_YAW_W, GRID_SPEED],
        "grow": [GROW_PITCH, GROW_SPEED, GROW_FLOOR],
        "real": [REAL_REPEATS, TIMING_OFFSETS, MIN_TIMING_WINDOW, SPEED_OFFSETS, RUN_UPS, WALK_SLACK, BOTS],
        "throw_model": hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()[:16],
        # Spots and run-up starts on the floor where the game stands a player (on_floor), not at nav heights.
        "floor": "settled",
        "molotov_model": hashlib.sha256(MOLOTOV_MODEL_FILE.read_bytes()).hexdigest()[:16],
    }
    if plan.spots == "anchors":
        params["anchors"] = hashlib.sha256(anchors_file(target.map).read_bytes()).hexdigest()[:16]
    return json.loads(json.dumps(params))  # the form it has once saved (tuples become lists)


class Molotovs:
    """Throws molotovs on the server for one target: stand-ins, and bots throwing real ones."""

    def __init__(self, run: Run, server: Server, target: MolotovTarget):
        self.run, self.server, self.target = run, server, target

    def standins(self, stage: str, throws: list[Throw]) -> list[dict | None]:
        """What each throw's molotov would do, by its stand-in (molotovs.evaluate); None if it would light no fire."""
        options = molotov_model().standin_options()

        def work(chunk):
            results = self.server.throw([t.launch() for t in chunk], MAX_FLIGHT, options)
            # A round restart removes grenades in flight: throw those again. What still fails counts as a miss.
            for _ in range(3):
                again = [i for i, r in enumerate(results) if r["status"] == "interrupted"]
                if not again:
                    break
                self.run.log(f"{stage}: {len(again)} of {len(chunk)} throws interrupted; throwing those again")
                for i, result in zip(again, self.server.throw([chunk[i].launch() for i in again], MAX_FLIGHT, options)):
                    results[i] = result
            return [{"status": r["status"], "rest": r.get("rest"), "normal": r.get("normal")} for r in results]
        return evaluate(self.target, self.run.chunks(stage, throws, work, STANDIN_CHUNK))

    def bot_throws(self, stage: str, throws: list[Throw]) -> list[dict]:
        """Bots really throw them (the plugin's raw results: fire is the game's own, flame by flame)."""
        return bot_throws(self.run, self.server, stage, throws, bots=BOTS,
                          options=molotov_model().bot_options(self.target.weapon))


def keep_closest(target: MolotovTarget, best: dict[Key, tuple[float, Throw]], keys: list[Key], throws: list[Throw],
                 outcomes: list[dict | None]) -> None:
    """Remember each family's closest fire (target.closeness: how far its farthest enemy spot was) and its throw."""
    for key, throw, outcome in zip(keys, throws, outcomes):
        d = target.closeness(outcome)
        if d < best.get(key, (math.inf, None))[0]:
            best[key] = (d, throw)


def grid_candidates(target: MolotovTarget, grid: list[tuple[Key, tuple[int, int, int], Throw]],
                    outcomes: list[dict | None]) -> list[Lineup]:
    """Each family's best stand-in expected to work in its grid: most neighbouring aims (same speed) that also do, then
    the most expected burn at the spot that burns least."""
    works: dict[Key, dict[tuple[int, int, int], tuple[Throw, dict]]] = {}
    for (key, cell, throw), outcome in zip(grid, outcomes):
        if target.is_hit(outcome):
            works.setdefault(key, {})[cell] = (throw, outcome)
    candidates = []
    for cells in works.values():
        def score(cell):
            i, j, k = cell
            neighbours = sum((i + di, j + dj, k) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, target.burn(cells[cell][1])
        cell = max(cells, key=score)
        throw, outcome = cells[cell]
        candidates.append(Lineup(throw, tuple(outcome["rest"]), outcome["near"], score(cell)[0]))
    return candidates


def search(run: Run, molotovs: Molotovs, plan: Plan) -> list[Lineup]:
    target, server = molotovs.target, molotovs.server
    reach = ranges(target)
    spots, spawns = spots_on_floor(run, server, *choose_spots(server, target, plan, reach, MIN_RANGE))
    run.log(f"{len(spots)} spots: {spawns} {target.side} spawn points + {len(spots) - spawns} others")

    # Sweep: towards the enemies, every pitch; remember the closest fire per family.
    sweep = sweep_throws(spots, target, reach, VARIANTS)
    best: dict[Key, tuple[float, Throw]] = {}
    keep_closest(target, best, [(t.feet, t.movement, t.speed) for t in sweep], sweep, molotovs.standins("sweep", sweep))

    promising = sorted(((k, v) for k, v in best.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
    promising = promising[:plan.refine_pairs]
    run.log(f"refine: {len(promising)} families started a fire within {plan.refine_within:.0f}u of every enemy spot "
            f"(of {len(best)} thrown)")
    grid = refine_grid([(k, t) for k, (_, t) in promising])
    outcomes = molotovs.standins("refine", [g[2] for g in grid])
    candidates = grid_candidates(target, grid, outcomes)
    run.log(f"{len(candidates)} families with a stand-in expected to work: {count_by_movement(candidates)}")

    # Grow: the denser second level around every family that came close (the fine grid's fires count).
    level2: set[int] = set()
    if plan.grow_step:
        keep_closest(target, best, [g[0] for g in grid], [g[2] for g in grid], outcomes)
        grow = grow_on_floor(run, server, grow_throws(target, plan, best, reach, MIN_RANGE))
        run.log(f"grow: families within {plan.grow_within:.0f}u -> {len({k for k, _ in grow})} at spots "
                f"{plan.grow_step:.0f}u away")
        grown: dict[Key, tuple[float, Throw]] = {}
        keep_closest(target, grown, [k for k, _ in grow], [t for _, t in grow],
                     molotovs.standins("grow", [t for _, t in grow]))
        close = sorted(((k, v) for k, v in grown.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
        run.log(f"refine2: {len(close)} of them started a fire within {plan.refine_within:.0f}u")
        grid2 = refine_grid([(k, t) for k, (_, t) in close])
        more = grid_candidates(target, grid2, molotovs.standins("refine2", [g[2] for g in grid2]))
        level2 = {id(c) for c in more}
        run.log(f"{len(more)} more families with a stand-in expected to work: {count_by_movement(more)}")
        candidates += more

    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.throw)
    candidates = [c for c in candidates if c.throw.movement not in RUNS or c.run_up]
    candidates.sort(key=lambda c: (-c.forgiveness, c.miss))
    if plan.max_candidates and len(candidates) > plan.max_candidates:
        run.log(f"real check: the best {plan.max_candidates} of {len(candidates)} by stand-in results")
        candidates = candidates[:plan.max_candidates]

    real_check(run, molotovs, candidates)
    candidates = [c for c in candidates if c.real_hits == 1.0
                  and (c.throw.movement not in RUNS or c.timing_window >= min_timing_window(c.throw))
                  and (c.throw.movement != "walkjump" or (c.speed_window or 0.0) >= WALK_SLACK)]
    grown_passed = sum(id(c) in level2 for c in candidates)
    run.log(f"{len(candidates)} passed the real check: {count_by_movement(candidates)}"
            + (f"; {grown_passed} of them from the second level" if plan.grow_step else ""))
    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.practice) or c.run_up
    measure_spots(candidates, target, lambda throws: molotovs.standins("spot", throws), run.log)
    return candidates


def real_check(run: Run, molotovs: Molotovs, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate's check throws (search.check_throws), and a throw hits if its fire - the game's,
    flame by flame - burns the spot that burns least min_burn (molotovs.burn_per_spot). The repeats also record the burn
    at every spot, and the first one its fire and flight (for the FireWarning metric)."""
    target = molotovs.target
    throws, missed = checks_on_floor(run, molotovs.server, *check_throws(target.map, candidates), candidates)
    results = molotovs.bot_throws("real", [t for _, _, t in throws])
    hits: dict[int, dict] = {id(c): {} for c in candidates}
    unknown = 0
    for (c, kind, _), result in zip(throws, results):
        if result["status"] in TROUBLE:
            unknown += 1
            continue  # never really thrown: neither a hit nor a miss
        fire = result.get("fire") if result["status"] == BURNED else None
        burns = burn_per_spot(target, fire)
        hits[id(c)].setdefault(kind, []).append(target.is_hit({"burn": burns}))
        if kind == "repeat":
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result.get("startFeet") else None)
            c.real_rests = (c.real_rests or []) + [fire["origin"] if fire else result.get("rest")]
            c.real_burns = (c.real_burns or []) + [burns]
            if fire and c.real_fire is None:
                c.real_fire = compact_fire(fire)
                c.real_path = [[round(v, 2) for v in p] for p in result.get("path") or []]
                c.real_path_start, c.real_detonate_ticks = result.get("pathStart"), result.get("detonateTicks")
    tally(run, candidates, hits, missed, unknown)


def estimate(server: Server, target: MolotovTarget, plan: Plan) -> None:
    """Print how big the sweep is and roughly how long it takes, without throwing."""
    reach = ranges(target)
    spots, spawns = choose_spots(server, target, plan, reach, MIN_RANGE)
    sweep = sweep_throws(spots, target, reach, VARIANTS)
    per_movement = {m: sum(t.movement == m for t in sweep) for m in MOVEMENTS}
    print(f"plan {plan.name!r} for the {target.map} {target.name} {target.weapon} ({len(target.enemies)} enemy spots):")
    print(f"  sweep: {len(spots)} spots ({spawns} spawn points), {len(sweep):,} stand-ins, "
          f"~{len(sweep) / STANDIN_RATE / 60:.0f} min at {STANDIN_RATE:.0f}/s")
    print(f"  sweep throws by movement: {per_movement}")
    print(f"  then the refine grid for every family whose fire started within {plan.refine_within:.0f}u of every spot, "
          f"and bot throws (~{BOT_RATE:.0f}/s, each followed until its fire is out) for every one expected to work")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", choices=PLANS, default="quick")
    parser.add_argument("--dry-run", action="store_true", help="only print the plan's size and duration")
    parser.add_argument("--resume", nargs="?", const=latest_link(), metavar="RUN",
                        help="continue an interrupted run (default: this branch's latest)")
    add_target_argument(parser)
    args = parser.parse_args()

    if args.resume:
        directory = (RUNS_DIR / args.resume if "/" not in args.resume else Path(args.resume)).resolve()
        saved = Run.saved_params(directory)
        if saved.get("grenade") != "molotov":
            raise SystemExit(f"{directory.name} isn't a molotov run: resume it with its own search")
        plan = Plan(**{**saved["plan"], "fan_yaws": tuple(saved["plan"]["fan_yaws"])})
        target = target_from_dict(saved["target"])
    else:
        target = get_target(args.target)
        if not isinstance(target, MolotovTarget):
            raise SystemExit(f"{target.map}/{target.name} isn't a molotov target: search it with its own search")
        plan = PLANS[args.plan]

    if args.dry_run:
        estimate(Server(), target, plan)
        return

    params = run_params(plan, target)
    run = Run(directory, params) if args.resume else Run.start(f"{target.map}-{target.name}-{plan.name}", params)
    run.log(f"{'resuming' if args.resume else 'starting'} run {run.dir.name}")
    server = Server(retry=True, restart=True, log=run.log)
    pin_server(run, server, target.map)

    candidates = search(run, Molotovs(run, server, target), plan)
    save(candidates, RESULTS_DIR / f"{run.dir.name}.candidates.json")
    chosen = rank.pick(candidates, target)
    print()
    report(chosen, target, notes=rank.score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{run.dir.name}.picks.json")
    run.log(f"done: {len(candidates)} lineups passed, {len(chosen)} picked")


if __name__ == "__main__":
    main()
