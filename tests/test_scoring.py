import math

import pytest

from grenadelab.lineups import Lineup
from grenadelab.metrics import HitMargin, ReleaseTiming, ThrowDistance
from grenadelab.scoring import Metric, Scorer, WeightedProduct, WeightedSum
from grenadelab.targets import MIRAGE_WINDOW as TARGET
from grenadelab.throws import Throw


def lineup(feet=(0.0, 0.0, 0.0), movement="stand", rests=None, timing_window=None) -> Lineup:
    return Lineup(
        throw=Throw(feet, 0.0, 0.0, movement),
        rest=TARGET.pos,
        miss=0.0,
        forgiveness=1.0,
        real_rests=rests,
        timing_window=timing_window,
    )


class Constant(Metric):
    def __init__(self, name: str, v: float):
        self.name = name
        self.v = v

    def value(self, lineup, target):
        return self.v


def test_weighted_sum_is_a_weighted_average():
    assert WeightedSum().combine({"a": 1.0, "b": 0.0}, {"a": 3.0, "b": 1.0}) == pytest.approx(0.75)


def test_weighted_product_is_a_weighted_geometric_mean():
    got = WeightedProduct().combine({"a": 0.8, "b": 0.2}, {"a": 1.0, "b": 1.0})
    assert got == pytest.approx(math.sqrt(0.8 * 0.2))


def test_weighted_product_lets_a_zero_metric_sink_the_score():
    product = WeightedProduct().combine({"a": 1.0, "b": 0.0}, {"a": 1.0, "b": 1.0})
    average = WeightedSum().combine({"a": 1.0, "b": 0.0}, {"a": 1.0, "b": 1.0})
    assert product < 0.05 < average


def test_scorer_reports_every_metric_and_the_combined_total():
    scorer = Scorer([(Constant("a", 0.5), 1.0), (Constant("b", 1.0), 1.0)], WeightedSum())
    score = scorer.score(lineup(), TARGET)
    assert score.parts == {"a": 0.5, "b": 1.0}
    assert score.total == pytest.approx(0.75)


def test_scorer_rejects_a_metric_outside_zero_to_one():
    scorer = Scorer([(Constant("broken", 1.5), 1.0)], WeightedSum())
    with pytest.raises(ValueError, match="broken"):
        scorer.score(lineup(), TARGET)


@pytest.mark.parametrize("metrics", [
    [(Constant("a", 1.0), 1.0), (Constant("a", 1.0), 1.0)],
    [(Constant("a", 1.0), 0.0)],
])
def test_scorer_rejects_duplicate_names_and_non_positive_weights(metrics):
    with pytest.raises(ValueError):
        Scorer(metrics, WeightedSum())


def test_distance_grows_then_saturates():
    x, y, z = TARGET.pos
    near, far, farther = (lineup((x + d, y, z)) for d in (300.0, 1500.0, 3000.0))
    metric = ThrowDistance(full_at=1500.0)
    assert metric.value(near, TARGET) == pytest.approx(0.2)
    assert metric.value(far, TARGET) == metric.value(farther, TARGET) == 1.0


def test_hit_margin_is_set_by_the_worst_real_throw():
    x, y, z = TARGET.pos
    rests = [[x, y, z], [x + TARGET.radius / 2, y, z]]
    assert HitMargin().value(lineup(rests=rests), TARGET) == pytest.approx(0.5)
    assert HitMargin().value(lineup(rests=rests + [None]), TARGET) == 0.0


def test_release_timing_only_matters_for_run_throws():
    assert ReleaseTiming().value(lineup(movement="jump"), TARGET) == 1.0
    assert ReleaseTiming(widest_window=48.0).value(lineup(movement="run", timing_window=32.0), TARGET) == pytest.approx(2 / 3)
