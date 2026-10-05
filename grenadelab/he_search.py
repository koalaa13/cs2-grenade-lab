"""HE lineup search: find left-click throws whose HE goes off where it hurts the enemies at a target's spots.

    uv run python -m grenadelab.he_search --target window-he [--plan quick|spawns|fractal|anchors] [--dry-run]
    uv run python -m grenadelab.he_search --resume [<run> | data/runs/<name>]   # default: this branch's latest

The same search as for smokes (grenadelab.search: its spots, sweep, refine grid, second level, real check and spot
tolerance), on the real CS2 server. What differs is what a throw does: an HE goes off 104 ticks after it appears,
wherever it is, and hurts whoever is near (grenadelab.he).

1. Spots:  as for smokes, within ranges() of the enemies: how far an HE flies before it goes off, plus how far its
           damage reaches.
2. Sweep:  from each spot, aimed at the enemies, every pitch and movement; a stand-in reports where it is when the HE
           would go off (he_model.json's fuseTicks), and he.evaluate how near the nearest enemy that is and the damage
           expected there.
3. Refine: every (spot, movement) family whose best stand-in went off within refine_within of an enemy gets the fine
           grid; each family's best is the aim with the most neighbouring aims expected to do min_damage, then the most
           expected damage.
   Grow:   (fractal) the spots around the families that came within grow_within, as for smokes.
4. Check:  bots throw each candidate as for smokes (search.check_throws), 16 at a time. Their HEs are kept from going off
           and read where they would have (real explosions push bots and grenades: docs/findings.md). Every place one
           would have gone off is then blasted (Server.blast): a real HE set off there with an enemy bot standing at one
           of the target's spots at a time, and the game says the damage. A throw works if it did min_damage to an
           enemy at one of the spots, on average over them; a lineup counts if every repeat works.
5. Spot:   how far off its spot each lineup still works (stand-ins), as for smokes.

grenadelab.rank re-ranks the candidates with the HE scorer (damage, warning, safety and the ease metrics).
"""

import argparse
import hashlib
import json
import math
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from grenadelab import rank
from grenadelab.anchors import anchors_file
from grenadelab.he import HE_MODEL_FILE, evaluate, he_model, thrower_spots, victim
from grenadelab.lineups import RESULTS_DIR, RUNS, Lineup, report, save
from grenadelab.runs import RUNS_DIR, Run, latest_link, pin_server
from grenadelab.search import (BOT_RATE, GRID_PITCH, GRID_SPEED, GRID_STEP, GRID_YAW, GRID_YAW_W, GROW_FLOOR, GROW_PITCH,
                               GROW_SPEED, MIN_TIMING_WINDOW, PLANS as SMOKE_PLANS, REAL_REPEATS, RUN_UPS, SPEED_OFFSETS,
                               STANDIN_CHUNK, SWEEP_PITCHES, TIMING_OFFSETS, TROUBLE, VARIANTS, WALK_SLACK, Key, Plan,
                               bot_throws, check_throws, checks_on_floor, choose_spots, count_by_movement, grow_on_floor,
                               grow_throws, min_timing_window, spots_on_floor,
                               refine_grid, run_up_start, sweep_throws, tally)
from grenadelab.server import Server
from grenadelab.spot import measure as measure_spots
from grenadelab.targets import HETarget, add_target_argument, get_target
from grenadelab.targets import _target as target_from_dict
from grenadelab.throws import MODEL_FILE, MOVEMENTS, THROW_SPEED_LEFT_CLICK, Throw, default_model

MIN_RANGE = 300.0
# A stand-in that hasn't stopped by then never will; an HE's ends at its fuse (1.6 s).
MAX_FLIGHT = 4.0
# All bots of a batch.
BOTS = 16
# Measured: stand-ins that end at the fuse, ~530 a second (a smoke's roll to a stop: ~75); blasts ~5 a second.
STANDIN_RATE = 530.0
BLAST_RATE = 5.0
# Blasts per saved checkpoint (~80 s).
BLAST_CHUNK = 400

PLANS = {name: plan for name, plan in SMOKE_PLANS.items() if name != "dense"}


def ranges() -> dict[str, float]:
    """How far from the enemies a spot can be for each movement: as far as an HE flies before it goes off (its whole
    launch speed forward), plus how far its damage reaches."""
    model, throws = he_model(), default_model()
    speeds = {m: throws.forward_speed(Throw((0.0, 0.0, 0.0), 0.0, 0.0, m, s)) for m, s in VARIANTS}
    return {m: (THROW_SPEED_LEFT_CLICK + throws.player_velocity_share * v) * model.fuse_seconds + model.radius
            for m, v in speeds.items()}


def run_params(plan: Plan, target: HETarget) -> dict:
    """Everything that decides which throws a run makes; a run can only be resumed with the same."""
    params = {
        "grenade": "he",
        "target": asdict(target),
        "plan": asdict(plan),
        "variants": VARIANTS,
        "ranges": [MIN_RANGE, ranges()],
        "pitches": SWEEP_PITCHES,
        "grid": [GRID_STEP, GRID_YAW, GRID_PITCH, GRID_YAW_W, GRID_SPEED],
        "grow": [GROW_PITCH, GROW_SPEED, GROW_FLOOR],
        "real": [REAL_REPEATS, TIMING_OFFSETS, MIN_TIMING_WINDOW, SPEED_OFFSETS, RUN_UPS, WALK_SLACK, BOTS],
        "throw_model": hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()[:16],
        # Spots and run-up starts on the floor where the game stands a player (on_floor), not at nav heights.
        "floor": "settled",
        "he_model": hashlib.sha256(HE_MODEL_FILE.read_bytes()).hexdigest()[:16],
    }
    if plan.spots == "anchors":
        params["anchors"] = hashlib.sha256(anchors_file(target.map).read_bytes()).hexdigest()[:16]
    return json.loads(json.dumps(params))  # the form it has once saved (tuples become lists)


class HEs:
    """Throws HEs on the server for one target: stand-ins, bots, and blasts with an enemy at each of its spots."""

    def __init__(self, run: Run, server: Server, target: HETarget):
        self.run, self.server, self.target = run, server, target

    def standins(self, stage: str, throws: list[Throw]) -> list[dict | None]:
        """What each throw's stand-in HE did (he.evaluate); None if it never got to where it would go off."""
        options = he_model().standin_options()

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
            return [r["rest"] if r["status"] == "detonated" else None for r in results]
        rests = self.run.chunks(stage, throws, work, STANDIN_CHUNK)
        return evaluate(self.target, [tuple(r) if r else None for r in rests])

    def bot_throws(self, stage: str, throws: list[Throw]) -> list[dict]:
        """Bots really throw them, their HEs kept from going off (the plugin's raw results: rest is where it would have,
        path its flight)."""
        return bot_throws(self.run, self.server, stage, throws, bots=BOTS, options=he_model().bot_options())

    def blast_damages(self, results: list[dict]) -> list[list[float] | None]:
        """Per real throw, the health an enemy at each of the target's spots lost where its HE would have gone off -
        None where it didn't get there or a blast kept failing. Every place is blasted once per spot, one enemy bot
        standing at that spot (one enemy at one of the spots, as the target means: players shield each other);
        repeats go off at the same place and share it."""
        target = self.target
        places = sorted({tuple(r["rest"]) for r in results if r["status"] == "detonated"})
        # Spot by spot: the enemy stands there throughout one bot batch.
        items = [(s, place) for s in range(len(target.enemies)) for place in places]
        throwers = thrower_spots(target.map, list(places) + list(target.enemies))

        def work(chunk):
            blasts = [{"pos": list(place), "victims": [victim(target, target.enemies[s])]} for s, place in chunk]
            out = self.server.blast(blasts, throwers)
            for _ in range(3):
                failed = [i for i, r in enumerate(out) if r["status"] != "done"]
                if not failed:
                    break
                self.run.log(f"blast: {len(failed)} of {len(chunk)} blasts failed "
                             f"({dict(Counter(out[i]['status'] for i in failed))}); blasting those again")
                for i, r in zip(failed, self.server.blast([blasts[i] for i in failed], throwers)):
                    out[i] = r
            return [r["victims"][0]["health"] if r["status"] == "done" else None for r in out]

        damage = dict(zip(items, self.run.chunks("blast", items, work, BLAST_CHUNK)))
        rows: list[list[float] | None] = []
        for r in results:
            per_spot = [damage[s, tuple(r["rest"])] for s in range(len(target.enemies))] if r["status"] == "detonated" else []
            rows.append(per_spot if per_spot and None not in per_spot else None)
        return rows


def keep_closest(target: HETarget, best: dict[Key, tuple[float, Throw]], keys: list[Key], throws: list[Throw],
                 outcomes: list[dict | None]) -> None:
    """Remember each family's closest HE (target.closeness: how near an enemy it went off) and the throw that made it."""
    for key, throw, outcome in zip(keys, throws, outcomes):
        d = target.closeness(outcome)
        if d < best.get(key, (math.inf, None))[0]:
            best[key] = (d, throw)


def grid_candidates(target: HETarget, grid: list[tuple[Key, tuple[int, int, int], Throw]],
                    outcomes: list[dict | None]) -> list[Lineup]:
    """Each family's best stand-in expected to work in its grid: most neighbouring aims (same speed) that also do, then
    the most expected damage."""
    works: dict[Key, dict[tuple[int, int, int], tuple[Throw, dict]]] = {}
    for (key, cell, throw), outcome in zip(grid, outcomes):
        if target.is_hit(outcome):
            works.setdefault(key, {})[cell] = (throw, outcome)
    candidates = []
    for cells in works.values():
        def score(cell):
            i, j, k = cell
            neighbours = sum((i + di, j + dj, k) in cells for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj)
            return neighbours / 8, target.damage(cells[cell][1])
        cell = max(cells, key=score)
        throw, outcome = cells[cell]
        candidates.append(Lineup(throw, tuple(outcome["rest"]), outcome["near"], score(cell)[0]))
    return candidates


def search(run: Run, hes: HEs, plan: Plan) -> list[Lineup]:
    target, server = hes.target, hes.server
    reach = ranges()
    spots, spawns = spots_on_floor(run, server, *choose_spots(server, target, plan, reach, MIN_RANGE))
    run.log(f"{len(spots)} spots: {spawns} {target.side} spawn points + {len(spots) - spawns} others")

    # Sweep: towards the enemies, every pitch; remember the closest HE per family.
    sweep = sweep_throws(spots, target, reach, VARIANTS)
    best: dict[Key, tuple[float, Throw]] = {}
    keep_closest(target, best, [(t.feet, t.movement, t.speed) for t in sweep], sweep, hes.standins("sweep", sweep))

    promising = sorted(((k, v) for k, v in best.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
    promising = promising[:plan.refine_pairs]
    run.log(f"refine: {len(promising)} families went off within {plan.refine_within:.0f}u of an enemy "
            f"(of {len(best)} thrown)")
    grid = refine_grid([(k, t) for k, (_, t) in promising])
    outcomes = hes.standins("refine", [g[2] for g in grid])
    candidates = grid_candidates(target, grid, outcomes)
    run.log(f"{len(candidates)} families with a stand-in expected to work: {count_by_movement(candidates)}")

    # Grow: the denser second level around every family that came close (the fine grid's HEs count).
    level2: set[int] = set()
    if plan.grow_step:
        keep_closest(target, best, [g[0] for g in grid], [g[2] for g in grid], outcomes)
        grow = grow_on_floor(run, server, grow_throws(target, plan, best, reach, MIN_RANGE))
        run.log(f"grow: families within {plan.grow_within:.0f}u -> {len({k for k, _ in grow})} at spots "
                f"{plan.grow_step:.0f}u away")
        grown: dict[Key, tuple[float, Throw]] = {}
        keep_closest(target, grown, [k for k, _ in grow], [t for _, t in grow], hes.standins("grow", [t for _, t in grow]))
        close = sorted(((k, v) for k, v in grown.items() if v[0] <= plan.refine_within), key=lambda kv: kv[1][0])
        run.log(f"refine2: {len(close)} of them went off within {plan.refine_within:.0f}u")
        grid2 = refine_grid([(k, t) for k, (_, t) in close])
        more = grid_candidates(target, grid2, hes.standins("refine2", [g[2] for g in grid2]))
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

    real_check(run, hes, candidates)
    candidates = [c for c in candidates if c.real_hits == 1.0
                  and (c.throw.movement not in RUNS or c.timing_window >= min_timing_window(c.throw))
                  and (c.throw.movement != "walkjump" or (c.speed_window or 0.0) >= WALK_SLACK)]
    grown_passed = sum(id(c) in level2 for c in candidates)
    run.log(f"{len(candidates)} passed the real check: {count_by_movement(candidates)}"
            + (f"; {grown_passed} of them from the second level" if plan.grow_step else ""))
    for c in candidates:
        if c.throw.movement in RUNS:
            c.run_up = run_up_start(target.map, c.practice) or c.run_up
    measure_spots(candidates, target, lambda throws: hes.standins("spot", throws), run.log)
    return candidates


def real_check(run: Run, hes: HEs, candidates: list[Lineup]) -> None:
    """Bots really throw every candidate's check throws (search.check_throws); every place their HEs would have gone off
    is blasted, and a throw hits if the game's damage to an enemy at one of the spots is min_damage on average. The
    repeats also record the damage, and the first one its flight (for the WarningTime metric)."""
    target = hes.target
    throws, missed = checks_on_floor(run, hes.server, *check_throws(target.map, candidates), candidates)
    results = hes.bot_throws("real", [t for _, _, t in throws])
    damages = hes.blast_damages(results)
    hits: dict[int, dict] = {id(c): {} for c in candidates}
    unknown = 0
    for (c, kind, _), result, damage in zip(throws, results, damages):
        if result["status"] in TROUBLE or (result["status"] == "detonated" and damage is None):
            unknown += 1
            continue  # never really thrown (or blasted): neither a hit nor a miss
        hits[id(c)].setdefault(kind, []).append(target.is_hit({"damage": damage}))
        if kind == "repeat":
            c.real_feet = c.real_feet or (tuple(result["startFeet"]) if result.get("startFeet") else None)
            c.real_rests = (c.real_rests or []) + [result["rest"]]
            if damage is not None:
                c.real_damage = (c.real_damage or []) + [damage]
            if result.get("path") and c.real_path is None:
                c.real_path = [[round(v, 2) for v in p] for p in result["path"]]
                c.real_path_start, c.real_detonate_ticks = result["pathStart"], result["detonateTicks"]
    tally(run, candidates, hits, missed, unknown)


def estimate(server: Server, target: HETarget, plan: Plan) -> None:
    """Print how big the sweep is and roughly how long it takes, without throwing."""
    reach = ranges()
    spots, spawns = choose_spots(server, target, plan, reach, MIN_RANGE)
    sweep = sweep_throws(spots, target, reach, VARIANTS)
    per_movement = {m: sum(t.movement == m for t in sweep) for m in MOVEMENTS}
    print(f"plan {plan.name!r} for the {target.map} {target.name} HE ({len(target.enemies)} enemy spots):")
    print(f"  sweep: {len(spots)} spots ({spawns} spawn points), {len(sweep):,} stand-ins, "
          f"~{len(sweep) / STANDIN_RATE / 60:.0f} min at {STANDIN_RATE:.0f}/s")
    print(f"  sweep throws by movement: {per_movement}")
    print(f"  then the refine grid for every family within {plan.refine_within:.0f}u of an enemy, bot throws "
          f"(~{BOT_RATE:.0f}/s) for every one expected to work, and a blast per place and enemy spot (~{BLAST_RATE:.0f}/s)")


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
        if saved.get("grenade") != "he":
            raise SystemExit(f"{directory.name} isn't an HE run: resume it with grenadelab.search or flash_search")
        plan = Plan(**{**saved["plan"], "fan_yaws": tuple(saved["plan"]["fan_yaws"])})
        target = target_from_dict(saved["target"])
    else:
        target = get_target(args.target)
        if not isinstance(target, HETarget):
            raise SystemExit(f"{target.map}/{target.name} isn't an HE target: search it with grenadelab.search or "
                             f"flash_search")
        plan = PLANS[args.plan]

    if args.dry_run:
        estimate(Server(), target, plan)
        return

    params = run_params(plan, target)
    run = Run(directory, params) if args.resume else Run.start(f"{target.map}-{target.name}-{plan.name}", params)
    run.log(f"{'resuming' if args.resume else 'starting'} run {run.dir.name}")
    server = Server(retry=True, restart=True, log=run.log)
    pin_server(run, server, target.map)

    candidates = search(run, HEs(run, server, target), plan)
    save(candidates, RESULTS_DIR / f"{run.dir.name}.candidates.json")
    chosen = rank.pick(candidates, target)
    print()
    report(chosen, target, notes=rank.score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{run.dir.name}.picks.json")
    run.log(f"done: {len(candidates)} lineups passed, {len(chosen)} picked")


if __name__ == "__main__":
    main()
