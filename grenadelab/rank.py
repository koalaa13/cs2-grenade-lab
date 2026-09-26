"""Ranking: order verified lineups by how useful they are and pick a varied handful.

    uv run python -m grenadelab.rank     # re-rank the last search's candidates, no throwing

Hard requirements (every real throw hits, run release window) are filters in the search; the score
only orders lineups that passed them.
"""

import time

from grenadelab.lineups import RESULTS_DIR, Lineup, horizontal, latest, load, report, save
from grenadelab.targets import MIRAGE_WINDOW, Target
from grenadelab.throws import MOVEMENTS

WANTED = 8
MIN_SPOT_GAP = 150.0


def score(lineup: Lineup, target: Target) -> float:
    """How good a lineup is; higher is better. For now simply how far from the target it is thrown:
    the farther away, the less the thrower has to walk into contested space to smoke it."""
    return horizontal(lineup.practice.feet, target.pos)


def pick(candidates: list[Lineup], target: Target) -> list[Lineup]:
    """Up to WANTED lineups, best score first, spots at least MIN_SPOT_GAP apart, taking the best
    remaining lineup of each movement type in turn so every kind of throw that works is represented."""
    ranked = sorted(candidates, key=lambda l: score(l, target), reverse=True)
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
    return sorted(chosen, key=lambda l: score(l, target), reverse=True)


def main() -> None:
    target = MIRAGE_WINDOW
    source = latest(target, "candidates")
    candidates = load(source)
    print(f"{len(candidates)} candidates from {source.name}\n")
    chosen = pick(candidates, target)
    report(chosen, target)
    save(chosen, RESULTS_DIR / f"{target.map}-{target.name}-{time.strftime('%Y%m%d-%H%M%S')}.picks.json")


if __name__ == "__main__":
    main()
