"""Scoring interface: turn a lineup into one number for ranking.

A Metric measures one aspect of a lineup (how far from the target it is thrown, how reliably it lands,
how hard it is to throw, ...) as a number from 0 (worst) to 1 (best). A Scorer runs several metrics
and a Combiner merges their values, weighted, into the lineup's score.

To add a metric: subclass Metric (metrics.py has the existing ones), then give it a weight in the
scorer in rank.py. `uv run python -m grenadelab.rank` re-ranks the last search's candidates with it.
"""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass

from grenadelab.lineups import Lineup
from grenadelab.targets import Target


class Metric(ABC):
    """One aspect of how good a lineup is."""

    # Short identifier: the key in score breakdowns and in the combiner's weights.
    name: str

    @abstractmethod
    def value(self, lineup: Lineup, target: Target) -> float:
        """How good the lineup is in this respect, from 0 (worst) to 1 (best).

        Must be deterministic. It runs for every candidate, so anything expensive that doesn't depend
        on the lineup (map data, visibility tables, ...) belongs in __init__ or a cache."""


class Combiner(ABC):
    """Merges metric values into one score."""

    @abstractmethod
    def combine(self, values: dict[str, float], weights: dict[str, float]) -> float:
        """values (each 0..1) and weights (each > 0) are keyed by metric name; returns 0..1."""


class WeightedSum(Combiner):
    """Weighted average: a weak metric only costs its share, so being good at one thing can make up
    for being bad at another."""

    def combine(self, values: dict[str, float], weights: dict[str, float]) -> float:
        return sum(values[name] * w for name, w in weights.items()) / sum(weights.values())


class WeightedProduct(Combiner):
    """Weighted geometric mean: a metric near 0 pulls the whole score near 0, so every aspect has to be
    acceptable - e.g. a lineup can't make up for barely landing by being thrown from far away."""

    # Values are clamped up to this before taking logs, so lineups with a zero metric still keep an
    # order among themselves instead of all scoring exactly 0.
    FLOOR = 1e-3

    def combine(self, values: dict[str, float], weights: dict[str, float]) -> float:
        log_mean = sum(w * math.log(max(values[name], self.FLOOR)) for name, w in weights.items()) / sum(weights.values())
        return math.exp(log_mean)


@dataclass(frozen=True)
class Score:
    total: float
    # Each metric's value, by name, in the order the scorer lists them.
    parts: dict[str, float]

    def __str__(self) -> str:
        return f"{self.total:.2f} = " + ", ".join(f"{name} {v:.2f}" for name, v in self.parts.items())


class Scorer:
    """Scores lineups with weighted metrics merged by a combiner."""

    def __init__(self, metrics: list[tuple[Metric, float]], combiner: Combiner):
        names = [metric.name for metric, _ in metrics]
        if len(set(names)) != len(names):
            raise ValueError(f"metric names must be unique: {names}")
        if any(weight <= 0 for _, weight in metrics):
            raise ValueError("metric weights must be positive")
        self.metrics = metrics
        self.combiner = combiner

    def score(self, lineup: Lineup, target: Target) -> Score:
        values = {}
        for metric, _ in self.metrics:
            v = metric.value(lineup, target)
            if not 0.0 <= v <= 1.0:
                raise ValueError(f"metric {metric.name!r} returned {v}, expected a value from 0 to 1")
            values[metric.name] = v
        weights = {metric.name: weight for metric, weight in self.metrics}
        return Score(self.combiner.combine(values, weights), values)
