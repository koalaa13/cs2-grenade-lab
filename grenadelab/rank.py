"""Ranking: order verified lineups by how useful they are and pick a varied handful.

    uv run python -m grenadelab.rank [data/results/<run>.candidates.json ...]   # re-rank, no throwing

Hard requirements (every real throw hits, run release window) are filters in the search; the score
only orders lineups that passed them. The score comes from SCORER below (HE_SCORER for HE targets): weighted
metrics (metrics.py, danger.py, he.py, ...) merged by a combiner (scoring.py).
"""

import argparse
import time
from pathlib import Path

from grenadelab.danger import PositionSafety
from grenadelab.he import HEDamage, WarningTime, warning_seconds
from grenadelab.lineups import RESULTS_DIR, Lineup, horizontal, latest, load, report, save
from grenadelab.metrics import AimForgiveness, HitMargin, ReleaseTiming, TapSpeed, ThrowDifficulty, ThrowDistance
from grenadelab.orienteer import HasOrienteer, describe
from grenadelab.scoring import Scorer, WeightedProduct
from grenadelab.spot import SpotFindability, describe_spot
from grenadelab.targets import Target, add_target_argument, get_target
from grenadelab.throws import MOVEMENTS

WANTED = 8
MIN_SPOT_GAP = 150.0

ORIENTEER = HasOrienteer()
SPOT = SpotFindability()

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
        (PositionSafety(), 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
    ],
    WeightedProduct(),
)

# HE lineups: how much damage the HE does to an enemy at the target's spots, how little warning the enemy gets (seconds
# they see it coming before it goes off), and how safe the throw spot is, in full; then the same metrics as smokes for
# how repeatable the throw is. A smoke's landing margin and throw distance don't apply: the damage says how well it
# lands, safety where it's thrown from.
HE_SCORER = Scorer(
    [
        (HEDamage(), 1.0),
        (WarningTime(), 1.0),
        (PositionSafety(), 1.0),
        (AimForgiveness(), 1.0),
        (SPOT, 1.0),
        (ORIENTEER, 0.5),
        (ThrowDifficulty(), 0.5),
        (ReleaseTiming(), 0.5),
        (TapSpeed(), 0.5),
    ],
    WeightedProduct(),
)


def scorer_for(target: Target) -> Scorer:
    return HE_SCORER if target.grenade == "he" else SCORER


def pick(candidates: list[Lineup], target: Target, scorer: Scorer | None = None) -> list[Lineup]:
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


def score_notes(lineups: list[Lineup], target: Target, scorer: Scorer | None = None) -> list[str]:
    """Per lineup: "score 0.72 = distance 0.95, margin 0.80, ..." and where to put the crosshair, for report()."""
    scorer = scorer or scorer_for(target)
    notes = []
    for l in lineups:
        o = ORIENTEER.assess(l, target)
        warning = f"\n     enemies see it coming {warning_seconds(l, target):.2f}s before it goes off" if l.real_path else ""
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
