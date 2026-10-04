from grenadelab.lineups import Lineup
from grenadelab.rank import POSITION_APART, best_per_position
from grenadelab.scoring import Score
from grenadelab.throws import Throw


def ranked(*spots):
    """Lineups from these spots, best first."""
    return [(Lineup(Throw(spot, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0, 0.0), Score(1.0 - n / 100, {}))
            for n, spot in enumerate(spots)]


def test_one_lineup_per_position_the_best_of_it():
    lineups = ranked((0.0, 0.0, 0.0),        # the best
                     (60.0, 0.0, 0.0),       # the same place: skipped
                     (0.0, 200.0, 2.0),      # still the same place
                     (300.0, 0.0, 0.0),      # another place
                     (10.0, 10.0, 120.0),    # right above the best one, on a roof: another place
                     (320.0, 40.0, 0.0))     # the same place as the other one
    chosen = [l.practice.feet for l, _ in best_per_position(lineups, 10)]
    assert chosen == [(0.0, 0.0, 0.0), (300.0, 0.0, 0.0), (10.0, 10.0, 120.0)]
    assert POSITION_APART > 200.0


def test_it_stops_at_as_many_positions_as_wanted_and_takes_a_closer_distance_too():
    lineups = ranked((0.0, 0.0, 0.0), (300.0, 0.0, 0.0), (600.0, 0.0, 0.0), (100.0, 0.0, 0.0))
    assert len(best_per_position(lineups, 2)) == 2
    assert len(best_per_position(lineups, 10, apart=50.0)) == 4
