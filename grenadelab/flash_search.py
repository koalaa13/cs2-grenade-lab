"""Flashbang lineup search: find left-click throws whose flash blinds a target's enemies and gives them no time to
turn away.

    uv run python -m grenadelab.flash_search --target flash-window [--plan quick|spawns|fractal|anchors] [--dry-run]
    uv run python -m grenadelab.flash_search --resume [<run> | data/runs/<name>]   # default: this branch's latest

The same search as for smokes (grenadelab.search: its spots, sweep, refine grid, second level, real check and spot
tolerance), on the real CS2 server. What differs is what a throw does: a flash goes off on its fuse wherever it is, and
the game blinds whoever sees it. So bots stand where the target's enemies are, looking their way, and every flash -
stand-in or thrown by a bot - reports how long the game blinded each of them (grenadelab.flashes). Stand-ins are given
a thrown flash's fuse and bounce (flash_model.json, measured by grenadelab.measure_flashes).

1. Spots:  as for smokes, within ranges() of the enemies: how far a flash flies before it goes off, plus how far from
           an enemy a flash in their full view still blinds them min_blind (flashes.blind_reach).
2. Sweep:  from each spot every pitch, aimed at the enemies and SWEEP_YAWS off them, with every movement.
3. Refine: every (spot, movement) family whose best stand-in blinded the enemies at least REFINE_BLIND on average gets
           the fine grid; each family's best is the aim with the most neighbouring aims that also work, then the best
           flash (flashes.quality: blinds long, no time to turn away).
   Grow:   (fractal) the spots around the families whose best blinded at least GROW_BLIND, as for smokes.
4. Check:  bots throw each candidate as for smokes (repeats, neighbouring aims, run-up timing, walk-jumps slower), staying and
           looking along the aim until the flash goes off (how long it blinds the thrower is kept too). A flash works if
           it blinds the enemies at least the target's min_blind on average; a lineup counts if every repeat works.
5. Spot:   how far off its spot each lineup still works (stand-ins), as for smokes.

grenadelab.rank re-ranks the candidates with the flash scorer (blind, reaction, safety and the ease metrics).
"""

import argparse
import hashlib
import json
import math
from dataclasses import asdict, replace
from pathlib import Path

from grenadelab import rank
from grenadelab.anchors import anchors_file
from grenadelab.danger import line_of_sight
from grenadelab.flashes import FLASH_MODEL_FILE, blind_reach, evaluate, flash_model, quality, victims
from grenadelab.lineups import RESULTS_DIR, RUNS, Lineup, report, save
from grenadelab.runs import RUNS_DIR, Run, latest_link, pin_server
from grenadelab.search import (BOT_RATE, GRID_PITCH, GRID_SPEED, GRID_STEP, GRID_YAW, GRID_YAW_W, GROW_FLOOR, GROW_PITCH,
                               GROW_SPEED, MIN_TIMING_WINDOW, PLANS as SMOKE_PLANS, REAL_REPEATS, RUN_UPS, SPEED_OFFSETS,
                               STANDIN_CHUNK, STANDIN_RATE, SWEEP_PITCHES, TIMING_OFFSETS, TROUBLE, VARIANTS, WALK_SLACK,
                               Key, Plan, bot_throws, check_throws, checks_on_floor, choose_spots, count_by_movement,
                               grow_on_floor, grow_throws, spots_on_floor,
                               min_timing_window, refine_grid, run_up_start, sweep_throws, tally)
from grenadelab.server import Server
from grenadelab.spot import measure as measure_spots
from grenadelab.targets import FlashTarget, add_target_argument, get_target
from grenadelab.targets import _target as target_from_dict
from grenadelab.throws import MODEL_FILE, MOVEMENTS, THROW_SPEED_LEFT_CLICK, Throw, default_model

MIN_RANGE = 300.0
# The movements tried are the smoke search's (search.VARIANTS): walk-jumps, not W taps, whose speed a player can't
# repeat.
# Besides straight at the enemies: flashes popped over a wall to one side of them.
SWEEP_YAWS = (-10.0, 0.0, 10.0)
# Families whose best stand-in blinded the enemies at least this long (s, on average) are refined, and those at least
# GROW_BLIND long grown; plans' refine_within and grow_within become min_blind minus these.
REFINE_BLIND = 0.5
GROW_BLIND = 1.0
# A flight that hasn't gone off by then never will (a flash goes off ~1.5 s after it appears).
MAX_FLIGHT = 5.0
# All bots of a batch: the victims and the throwers.
BOTS = 16
# The thrower stays where it threw, looking along its aim, until its flash goes off (how long it blinds the thrower).
BOT_OPTIONS = {"grenade": "flash", "holdThrower": True, "trace": True}
# Results that mean the server had trouble, not that the flash didn't work: thrown again, else unknown.
STANDIN_TROUBLE = {"interrupted", "collided", "busy", "no_bot"}
# A victim standing farther than this from its spot (it fell, or was pushed) blinds the wrong place: say so.
VICTIM_DRIFT = 8.0

PLANS = {name: plan for name, plan in SMOKE_PLANS.items() if name != "dense"}


def ranges(flight: float, min_blind: float) -> dict[str, float]:
    """How far from the enemies a spot can be for each movement: as far as a flash flies in flight seconds (its whole
    launch speed forward), plus how far from an enemy a flash in their full view still blinds them min_blind."""
    model = default_model()
    speeds = {m: model.forward_speed(Throw((0.0, 0.0, 0.0), 0.0, 0.0, m, s)) for m, s in VARIANTS}
    return {m: (THROW_SPEED_LEFT_CLICK + model.player_velocity_share * v) * flight + blind_reach(min_blind)
            for m, v in speeds.items()}


def for_target(plan: Plan, target: FlashTarget) -> Plan:
    """The plan with the target's blind thresholds; flashes don't need the fan stage (the sweep tries SWEEP_YAWS)."""
    return replace(plan, refine_within=target.min_blind - REFINE_BLIND, grow_within=target.min_blind - GROW_BLIND,
                   fan_yaws=(), fan_hours=0.0)


def run_params(plan: Plan, target: FlashTarget) -> dict:
    """Everything that decides which throws a run makes; a run can only be resumed with the same."""
    model = flash_model()
    params = {
        "grenade": "flash",
        "target": asdict(target),
        "plan": asdict(plan),
        "variants": VARIANTS,
        "ranges": [MIN_RANGE, ranges(model.flight, target.min_blind)],
        "pitches": SWEEP_PITCHES,
        "yaws": SWEEP_YAWS,
        "grid": [GRID_STEP, GRID_YAW, GRID_PITCH, GRID_YAW_W, GRID_SPEED],
        "grow": [GROW_PITCH, GROW_SPEED, GROW_FLOOR],
        "real": [REAL_REPEATS, TIMING_OFFSETS, MIN_TIMING_WINDOW, SPEED_OFFSETS, RUN_UPS, WALK_SLACK, BOTS, BOT_OPTIONS],
        "throw_model": hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()[:16],
        # Spots and run-up starts on the floor where the game stands a player (on_floor), not at nav heights.
        "floor": "settled",
        "flash_model": hashlib.sha256(FLASH_MODEL_FILE.read_bytes()).hexdigest()[:16],
    }
    if plan.spots == "anchors":
        params["anchors"] = hashlib.sha256(anchors_file(target.map).read_bytes()).hexdigest()[:16]
    return json.loads(json.dumps(params))  # the form it has once saved (tuples become lists)


class Flashes:
    """Throws flashes on the server for one target: stand-ins and bots, with victims at the enemies' spots, and turns
    the plugin's results into what each flash did (flashes.evaluate)."""

    def __init__(self, run: Run, server: Server, target: FlashTarget):
        self.run, self.server, self.target = run, server, target
        model = flash_model()
        # A stand-in flash needs a thrower: without one it goes off and blinds, but the game doesn't report it going
        # off (docs/findings.md).
        self.standin_options = {"fuseSeconds": model.fuse, "elasticity": model.elasticity, "trace": True,
                                "thrower": True, "victims": victims(target)}
        self.bot_options = {**BOT_OPTIONS, "victims": victims(target)}
        self.visible_many, how = line_of_sight(target.map)
        if self.visible_many is None:
            raise SystemExit(f"flashes need the map's geometry to tell when an enemy sees a flash coming: {how}")
        self._drift_logged = False

    def trouble(self, result: dict) -> bool:
        """The server couldn't really make this throw (or place every victim): neither a hit nor a miss."""
        if result["status"] in STANDIN_TROUBLE | TROUBLE:
            return True
        return result["status"] == "detonated" and (result.get("blinds") is None or None in result["blinds"])

    def check_victims(self) -> None:
        """Say once if a victim didn't stand where its enemy does."""
        if self._drift_logged or not self.server.victims:
            return
        for enemy, feet in zip(self.target.enemies, self.server.victims):
            if feet is not None and math.dist(enemy.pos, feet) > VICTIM_DRIFT:
                self.run.log(f"a victim meant for {enemy.pos} stood at ({feet[0]:.0f}, {feet[1]:.0f}, {feet[2]:.0f}): "
                             f"check the target's enemy spots")
                self._drift_logged = True

    def standins(self, stage: str, throws: list[Throw]) -> list[dict | None]:
        """What each throw's stand-in flash did (flashes.evaluate); None if it didn't go off."""
        def work(chunk):
            results = self.server.throw([t.launch() for t in chunk], MAX_FLIGHT, self.standin_options)
            self.check_victims()
            for _ in range(3):
                again = [i for i, r in enumerate(results) if self.trouble(r)]
                if not again:
                    break
                self.run.log(f"{stage}: {len(again)} of {len(chunk)} flashes interrupted or without victims; "
                             f"throwing those again")
                retried = self.server.throw([chunk[i].launch() for i in again], MAX_FLIGHT, self.standin_options)
                for i, result in zip(again, retried):
                    results[i] = result
            # What still had trouble counts as not going off.
            results = [{**r, "status": "unknown"} if self.trouble(r) else r for r in results]
            return evaluate(self.target, results, self.visible_many)
        return self.run.chunks(stage, throws, work, STANDIN_CHUNK)

    def bot_throws(self, stage: str, throws: list[Throw]) -> list[dict]:
        """Bots really throw them, with the victims standing (the plugin's raw results)."""
        bots = max(1, BOTS - len(self.target.enemies))
        results = bot_throws(self.run, self.server, stage, throws, bots=bots, options=self.bot_options)
        self.check_victims()
        return results


def keep_best(target: FlashTarget, best: dict[Key, tuple[float, Throw]], qualities: dict[Key, float], keys: list[Key],
              throws: list[Throw], outcomes: list[dict | None]) -> None:
    """Remember each family's best flash - closest to working (target.closeness), then the best (quality) - and the
    throw that made it."""
    for key, throw, outcome in zip(keys, throws, outcomes):
        rank_ = (target.closeness(outcome), -quality(outcome))
        if key not in best or rank_ < (best[key][0], -qualities[key]):
            best[key] = (rank_[0], throw)
            qualities[key] = quality(outcome)


def grid_candidates(target: FlashTarget, grid: list[tuple[Key, tuple[int, int, int], Throw]],
                    outcomes: list[dict | None]) -> list[Lineup]:
    """Each family's best stand-in that works in its grid: most neighbouring aims (same speed) that also work, then the
    best flash."""
    works: dict[Key, dict[tuple[int, int, int], tuple[Throw, dict]]] = {}
    for (key, cell, throw), outcome in zip(grid, outcomes):
        if target.is_hit(outcome):
            works.setdefault(key, {})[cell] = (throw, outcome)
    candidates = []
    for cells in works.values():
        def score(cell):
            i, j, k = cell
            neighbours = sum((i + di, j + dj, k) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, quality(cells[cell][1])
        cell = max(cells, key=score)
        throw, outcome = cells[cell]
        candidates.append(Lineup(throw, tuple(outcome["pop"]), 0.0, score(cell)[0], blind=outcome["blind"],
                                 window=outcome["window"]))
    return candidates


def search(run: Run, flashes: Flashes, plan: Plan) -> list[Lineup]:
    target, server = flashes.target, flashes.server
    reach = ranges(flash_model().flight, target.min_blind)
    spots, spawns = spots_on_floor(run, server, *choose_spots(server, target, plan, reach, MIN_RANGE))
    run.log(f"{len(spots)} spots: {spawns} {target.side} spawn points + {len(spots) - spawns} others")

    # Sweep: towards the enemies and SWEEP_YAWS off them, every pitch; remember the best flash per family.
    sweep = sweep_throws(spots, target, reach, VARIANTS, SWEEP_YAWS)
    best: dict[Key, tuple[float, Throw]] = {}
    qualities: dict[Key, float] = {}
    keep_best(target, best, qualities, [(t.feet, t.movement, t.speed) for t in sweep], sweep, flashes.standins("sweep", sweep))

    promising = sorted(((k, v) for k, v in best.items() if v[0] <= plan.refine_within), key=lambda kv: (kv[1][0], -qualities[kv[0]]))
    promising = promising[:plan.refine_pairs]
    run.log(f"refine: {len(promising)} families blinded at least {target.min_blind - plan.refine_within:.1f}s "
            f"(of {len(best)} thrown)")
    grid = refine_grid([(k, t) for k, (_, t) in promising])
    outcomes = flashes.standins("refine", [g[2] for g in grid])
    candidates = grid_candidates(target, grid, outcomes)
    run.log(f"{len(candidates)} families with a stand-in that works: {count_by_movement(candidates)}")

    # Grow: the denser second level around every family that came close (the fine grid's flashes count).
    level2: set[int] = set()
    if plan.grow_step:
        keep_best(target, best, qualities, [g[0] for g in grid], [g[2] for g in grid], outcomes)
        grow = grow_on_floor(run, server, grow_throws(target, plan, best, reach, MIN_RANGE))
        run.log(f"grow: families that blinded at least {target.min_blind - plan.grow_within:.1f}s -> "
                f"{len({k for k, _ in grow})} at spots {plan.grow_step:.0f}u away")
        grown: dict[Key, tuple[float, Throw]] = {}
        grown_qualities: dict[Key, float] = {}
        keep_best(target, grown, grown_qualities, [k for k, _ in grow], [t for _, t in grow],
                  flashes.standins("grow", [t for _, t in grow]))
        close = sorted(((k, v) for k, v in grown.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
        run.log(f"refine2: {len(close)} of them blinded at least {target.min_blind - plan.refine_within:.1f}s")
        grid2 = refine_grid([(k, t) for k, (_, t) in close])
        more = grid_candidates(target, grid2, flashes.standins("refine2", [g[2] for g in grid2]))
        level2 = {id(c) for c in more}
        run.log(f"{len(more)} more families with a stand-in that works: {count_by_movement(more)}")
        candidates += more

    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.throw)
    candidates = [c for c in candidates if c.throw.movement not in RUNS or c.run_up]
    candidates.sort(key=lambda c: (-c.forgiveness, -quality({"blind": c.blind, "window": c.window})))
    if plan.max_candidates and len(candidates) > plan.max_candidates:
        run.log(f"real check: the best {plan.max_candidates} of {len(candidates)} by stand-in results")
        candidates = candidates[:plan.max_candidates]

    real_check(run, flashes, candidates)
    candidates = [c for c in candidates if c.real_hits == 1.0
                  and (c.throw.movement not in RUNS or c.timing_window >= min_timing_window(c.throw))
                  and (c.throw.movement != "walkjump" or (c.speed_window or 0.0) >= WALK_SLACK)]
    grown_passed = sum(id(c) in level2 for c in candidates)
    run.log(f"{len(candidates)} passed the real check: {count_by_movement(candidates)}"
            + (f"; {grown_passed} of them from the second level" if plan.grow_step else ""))
    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.practice) or c.run_up
    measure_spots(candidates, target, lambda throws: flashes.standins("spot", throws), run.log)
    return candidates


def real_check(run: Run, flashes: Flashes, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate's check throws (search.check_throws) with the victims standing; a throw hits
    if its flash works. The repeats also record what each flash did."""
    target = flashes.target
    throws, missed = checks_on_floor(run, flashes.server, *check_throws(target.map, candidates), candidates)
    results = flashes.bot_throws("real", [t for _, _, t in throws])
    known = [not flashes.trouble(r) for r in results]
    outcomes = evaluate(target, [r if ok else {**r, "status": "unknown"} for r, ok in zip(results, known)],
                        flashes.visible_many, thrown=True)
    hits: dict[int, dict] = {id(c): {} for c in candidates}
    for (c, kind, _), result, ok, outcome in zip(throws, results, known, outcomes):
        if not ok:
            continue  # never really thrown (or a victim was missing): neither a hit nor a miss
        hits[id(c)].setdefault(kind, []).append(target.is_hit(outcome))
        if kind == "repeat":
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result.get("startFeet") else None)
            c.real_rests = (c.real_rests or []) + [outcome["pop"] if outcome else None]
            none = [0.0] * len(target.enemies)
            c.real_blinds = (c.real_blinds or []) + [outcome["blind"] if outcome else none]
            c.real_windows = (c.real_windows or []) + [outcome["window"] if outcome else none]
            c.real_self_blinds = (c.real_self_blinds or []) + [outcome["self"] if outcome else None]
    tally(run, candidates, hits, missed, known.count(False))


def estimate(server: Server, target: FlashTarget, plan: Plan) -> None:
    """Print how big the sweep is and roughly how long it takes, without throwing."""
    reach = ranges(flash_model().flight, target.min_blind)
    spots, spawns = choose_spots(server, target, plan, reach, MIN_RANGE)
    sweep = sweep_throws(spots, target, reach, VARIANTS, SWEEP_YAWS)
    per_movement = {m: sum(t.movement == m for t in sweep) for m in MOVEMENTS}
    print(f"plan {plan.name!r} for the {target.map} {target.name} flash ({len(target.enemies)} enemies):")
    print(f"  sweep: {len(spots)} spots ({spawns} spawn points), {len(sweep):,} stand-ins, "
          f"~{len(sweep) / STANDIN_RATE / 3600:.1f} h at the smokes' {STANDIN_RATE:.0f}/s (flashes fly shorter)")
    print(f"  sweep throws by movement: {per_movement}")
    print(f"  then the refine grid for every family that blinded at least {REFINE_BLIND:.1f}s, and bot throws "
          f"(~{BOT_RATE:.0f}/s for smokes; flashes keep their thrower until they go off) for every one that works")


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
        if saved.get("grenade") != "flash":
            raise SystemExit(f"{directory.name} isn't a flash run: resume it with grenadelab.search")
        plan = Plan(**{**saved["plan"], "fan_yaws": tuple(saved["plan"]["fan_yaws"])})
        target = target_from_dict(saved["target"])
    else:
        target = get_target(args.target)
        if not isinstance(target, FlashTarget):
            raise SystemExit(f"{target.map}/{target.name} is a smoke target: search it with grenadelab.search")
        plan = for_target(PLANS[args.plan], target)

    if args.dry_run:
        estimate(Server(), target, plan)
        return

    params = run_params(plan, target)
    run = Run(directory, params) if args.resume else Run.start(f"{target.map}-{target.name}-{plan.name}", params)
    run.log(f"{'resuming' if args.resume else 'starting'} run {run.dir.name}")
    server = Server(retry=True, restart=True, log=run.log)
    pin_server(run, server, target.map)

    candidates = search(run, Flashes(run, server, target), plan)
    save(candidates, RESULTS_DIR / f"{run.dir.name}.candidates.json")
    chosen = rank.pick(candidates, target)
    print()
    report(chosen, target, notes=rank.score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{run.dir.name}.picks.json")
    run.log(f"done: {len(candidates)} lineups passed, {len(chosen)} picked")


if __name__ == "__main__":
    main()
