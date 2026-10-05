"""Ranking: order verified lineups by how useful they are and pick a varied handful.

    uv run python -m grenadelab.rank [data/results/<run>.candidates.json ...]   # re-rank, no throwing

Hard requirements (every real throw hits, run release window) are filters in the search; the score
only orders lineups that passed them. The score comes from SCORER (smokes), FLASH_SCORER (flashes), HE_SCORER
(HEs) or MOLOTOV_SCORER (molotovs) below: weighted metrics (metrics.py) merged by a combiner (scoring.py).
"""

import argparse
import time
from pathlib import Path

from grenadelab.danger import PositionSafety
from grenadelab.lineups import RESULTS_DIR, Lineup, horizontal, latest, load, report, save
from grenadelab import he, molotovs
from grenadelab.metrics import (AimForgiveness, BlindTime, FireBurn, FireWarning, HEDamage, HitMargin, ReleaseTiming,
                                SelfFlash, TapSpeed, ThrowDifficulty, ThrowDistance, TurnAway, WarningTime)
from grenadelab.orienteer import HasOrienteer, describe
from grenadelab.scoring import Score, Scorer, WeightedProduct
from grenadelab.spot import SpotFindability, describe_spot
from grenadelab.targets import AnyTarget, FlashTarget, HETarget, MolotovTarget, add_target_argument, get_target
from grenadelab.throws import MOVEMENTS

WANTED = 8
MIN_SPOT_GAP = 150.0
# A practice list wants one lineup per position, and a player thinks of a position as a place (by the barrels, top
# of the stairs), not a spot to the unit: lineups closer than POSITION_APART on the same floor (less than
# POSITION_FLOOR higher or lower: a roof above a street is another place) are one position.
POSITION_APART = 256.0
POSITION_FLOOR = 64.0

ORIENTEER = HasOrienteer()
SPOT = SpotFindability()
SAFETY = PositionSafety()

# (metric, weight). With a weighted product every metric has to be acceptable; a higher weight makes
# that metric pull the score harder in both directions. Safety says directly what distance only stood in for
# (thrown from far back, away from the enemy), so distance counts half. How easy the spot is to find counts in full:
# a lineup from the middle of open floor can't be repeated - unless a mark on the floor says where, or it doesn't mind
# being off the spot (spot.py). The aim point counts half: it sees geometry and painted
# marks, but no lighting, and it can't name a big pattern (a rug, a railing) the way a player would, so it misses
# some aim points a player can learn.
SCORER = Scorer(
    [
        (ThrowDistance(), 0.5),
        (HitMargin(), 1.0),
        (AimForgiveness(), 1.0),
        (SAFETY, 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
    ],
    WeightedProduct(),
)

# Flashes: how long the enemies are blind, how little time they have to turn away, and how safe the spot is, in full;
# then how easy the lineup is to repeat, as for smokes. Where the flash goes off needn't be exact, so there's no margin
# and no distance (safety says what distance stood in for). Last and light, how long it blinds its own thrower who keeps
# looking (a 3 s self-flash costs a lineup ~5%, about what a run-jump costs against a standing throw).
FLASH_SCORER = Scorer(
    [
        (BlindTime(), 1.0),
        (TurnAway(), 1.0),
        (SAFETY, 1.0),
        (AimForgiveness(), 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
        (SelfFlash(), 0.5),
    ],
    WeightedProduct(),
)

# HEs: how much damage the HE does to an enemy at the target's spots, how little warning the enemy gets (seconds they
# see it coming before it goes off), and how safe the spot is, in full; then how easy the lineup is to repeat, as for
# smokes. The damage says how well it lands, safety where it's thrown from: no margin, no distance.
HE_SCORER = Scorer(
    [
        (HEDamage(), 1.0),
        (WarningTime(), 1.0),
        (SAFETY, 1.0),
        (AimForgiveness(), 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
    ],
    WeightedProduct(),
)


# Molotovs: how long the fire makes the enemies' spots unholdable (the spot that burns least, the worst throw) and how
# safe the spot is, in full; how little warning the enemies get, half - seeing it coming saves them health, not the
# spot; then how easy the lineup is to repeat, as for smokes. The burn says how well it lands, safety where it's thrown
# from: no margin, no distance.
MOLOTOV_SCORER = Scorer(
    [
        (FireBurn(), 1.0),
        (FireWarning(), 0.5),
        (SAFETY, 1.0),
        (AimForgiveness(), 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
    ],
    WeightedProduct(),
)


def scorer_for(target: AnyTarget) -> Scorer:
    return {FlashTarget: FLASH_SCORER, HETarget: HE_SCORER, MolotovTarget: MOLOTOV_SCORER}.get(type(target), SCORER)


def pick(candidates: list[Lineup], target: AnyTarget, scorer: Scorer | None = None) -> list[Lineup]:
    """Up to WANTED lineups, best score first, spots at least MIN_SPOT_GAP apart, taking the best
    remaining lineup of each movement type in turn so every kind of throw that works is represented."""
    scorer = scorer or scorer_for(target)
    scores = {id(c): scorer.score(c, target).total for c in candidates}
    ranked = sorted(candidates, key=lambda l: scores[id(l)], reverse=True)
    queues = {m: [c for c in ranked if c.throw.movement == m] for m in MOVEMENTS}
    chosen: list[Lineup] = []
    while len(chosen) < WANTED and any(queues.values()):
        for m in MOVEMENTS:
            while queues[m]:
                lineup = queues[m].pop(0)
                if all(horizontal(lineup.practice.feet, c.practice.feet) >= MIN_SPOT_GAP for c in chosen):
                    chosen.append(lineup)
                    break
            if len(chosen) == WANTED:
                break
    # Present the pick in score order, not in the round-robin order it was taken in.
    return sorted(chosen, key=lambda l: scores[id(l)], reverse=True)


def best_per_position(ranked: list[tuple[Lineup, Score]], wanted: int,
                      apart: float = POSITION_APART) -> list[tuple[Lineup, Score]]:
    """Going down the ranked lineups (best first), each one taken only if it's from another position than every one
    taken so far (see POSITION_APART), until wanted are taken: the best of each position, the best positions first."""
    chosen: list[tuple[Lineup, Score]] = []
    for lineup, score in ranked:
        feet = lineup.practice.feet
        if all(horizontal(feet, c.practice.feet) >= apart or abs(feet[2] - c.practice.feet[2]) >= POSITION_FLOOR
               for c, _ in chosen):
            chosen.append((lineup, score))
            if len(chosen) == wanted:
                break
    return chosen


def score_notes(lineups: list[Lineup], target: AnyTarget, scorer: Scorer | None = None) -> list[str]:
    """Per lineup: "score 0.72 = distance 0.95, margin 0.80, ..." and where to put the crosshair, for report()."""
    scorer = scorer or scorer_for(target)
    notes = []
    for l in lineups:
        o = ORIENTEER.assess(l, target)
        warning = ""
        if isinstance(target, HETarget) and l.real_path:
            warning = f"\n     enemies see it coming {he.warning_seconds(l, target):.2f}s before it goes off"
        elif isinstance(target, MolotovTarget) and l.real_fire:
            warning = f"\n     enemies see it coming {molotovs.warning_seconds(l, target):.2f}s before the fire reaches them"
        notes.append(f"score {scorer.score(l, target)}\n     aim point: {describe(o, l.practice.pitch, l.practice.yaw)}"
                     f"\n     spot: {describe_spot(SPOT.assess(l, target))}{warning}")
    return notes


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-rank lineups (no throwing) and pick a varied handful.")
    parser.add_argument("candidates", nargs="*", help="*.candidates.json files (default: the target's newest)")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    sources = [Path(a) for a in args.candidates] or [latest(target, "candidates")]
    candidates = [c for source in sources for c in load(source)]
    print(f"{len(candidates)} candidates from {', '.join(source.name for source in sources)}\n")
    chosen = pick(candidates, target)
    report(chosen, target, notes=score_notes(chosen, target))
    save(chosen, RESULTS_DIR / f"{target.map}-{target.name}-{time.strftime('%Y%m%d-%H%M%S')}.picks.json")


if __name__ == "__main__":
    main()
