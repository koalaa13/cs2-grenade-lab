"""Metrics for ranking lineups. Each implements scoring.Metric: 0 (worst) to 1 (best)."""

from grenadelab.flashes import FULL_BLIND, blind_score, reaction_score
from grenadelab.he import he_model, mean_damages, warning_seconds
from grenadelab.lineups import RUNS, Lineup, horizontal
from grenadelab import molotovs
from grenadelab.scoring import Metric
from grenadelab.targets import Target
from grenadelab.throws import default_model


class ThrowDistance(Metric):
    """How far from the target the lineup is thrown. Farther means less walking into contested space,
    but past full_at it hardly matters any more, so the value saturates there."""

    name = "distance"

    def __init__(self, full_at: float = 1500.0):
        self.full_at = full_at

    def value(self, lineup: Lineup, target: Target) -> float:
        return min(horizontal(lineup.practice.feet, target.pos) / self.full_at, 1.0)


class HitMargin(Metric):
    """How far inside the target's hit radius the worst real throw came to rest: 1 dead centre, 0 on
    the edge or if a real throw didn't come to rest. A player's small errors eat into this margin."""

    name = "margin"

    def value(self, lineup: Lineup, target: Target) -> float:
        rests = lineup.real_rests or []
        if not rests or any(r is None for r in rests):
            return 0.0
        worst = max(target.distance(tuple(r)) for r in rests)
        return max(0.0, 1.0 - worst / target.radius)


class AimForgiveness(Metric):
    """Share of the aims 0.5 degrees around the lineup that still hit when really thrown."""

    name = "aim"

    def value(self, lineup: Lineup, target: Target) -> float:
        return lineup.real_forgiveness


class ThrowDifficulty(Metric):
    """How hard the movement is to repeat: a standing throw only needs the aim, a jump-throw also the
    jump timing, a run-throw the release moment at full speed (a walk-jump too, at half of it: half as
    far off for the same timing error). Judgement, not measured (yet)."""

    name = "difficulty"
    EASE = {"stand": 1.0, "jump": 0.85, "run": 0.7, "walkjump": 0.65, "wjump": 0.6, "runjump": 0.55}

    def value(self, lineup: Lineup, target: Target) -> float:
        return self.EASE[lineup.throw.movement]


class ReleaseTiming(Metric):
    """For run-up throws: how early or late the release may be and still hit, relative to widest_window
    (the largest offset the search tries at running speed, search.TIMING_OFFSETS; at walking speed the same
    times are shorter distances). Other throws have no release moment to get wrong, so they get 1."""

    name = "timing"

    def __init__(self, widest_window: float = 48.0):
        self.widest_window = widest_window

    def value(self, lineup: Lineup, target: Target) -> float:
        if lineup.throw.movement not in RUNS:
            return 1.0
        model = default_model()
        widest = self.widest_window * model.forward_speed(lineup.throw) / model.run_speed
        return min((lineup.timing_window or 0.0) / widest, 1.0)


class TapSpeed(Metric):
    """For W-tap jump-throws: how far the forward speed at release may be off and still hit, relative to
    widest_window (the largest offset the search tries, search.SPEED_OFFSETS). A W tap's speed varies from
    throw to throw, so a lineup that only works at exactly one speed is hard to repeat. Other throws: 1."""

    name = "tap"

    def __init__(self, widest_window: float = 15.0):
        self.widest_window = widest_window

    def value(self, lineup: Lineup, target: Target) -> float:
        if lineup.throw.movement != "wjump":
            return 1.0
        return min((lineup.speed_window or 0.0) / self.widest_window, 1.0)


class BlindTime(Metric):
    """Flashes: how long the enemies are blind - the game's own player_blind for the real throws: per enemy the shortest
    any repeat gave, averaged over the enemies, relative to full_at (past it a longer blind hardly matters)."""

    name = "blind"

    def __init__(self, full_at: float = FULL_BLIND):
        self.full_at = full_at

    def value(self, lineup: Lineup, target: Target) -> float:
        if not lineup.real_blinds:
            return 0.0
        return blind_score([min(column) for column in zip(*lineup.real_blinds)], self.full_at)


class TurnAway(Metric):
    """Flashes: how little time the enemies have to turn away, from the moment they can first see the flash coming (in
    their line of sight and on their screen) until it goes off: 1 if they can't react in time, 0 if anyone could turn
    away (flashes.reaction_score). Per enemy the longest time any real repeat gave, weighted by how long it blinds them."""

    name = "reaction"

    def value(self, lineup: Lineup, target: Target) -> float:
        if not lineup.real_blinds or not lineup.real_windows:
            return 0.0
        blinds = [min(column) for column in zip(*lineup.real_blinds)]
        windows = [max(column) for column in zip(*lineup.real_windows)]
        return reaction_score(windows, blinds)


class SelfFlash(Metric):
    """Flashes: how long the flash blinds its own thrower who keeps looking along the aim (the game's player_blind for the
    bot that threw it, the longest of the real repeats): 1 for not at all, down to `lowest` at full_at or longer. Never
    lower: a thrower can always turn away after the throw, the cost is having to. A lineup without the measurement
    (thrown before it was kept) gets 1."""

    name = "self"

    def __init__(self, full_at: float = FULL_BLIND, lowest: float = 0.5):
        self.full_at, self.lowest = full_at, lowest

    def value(self, lineup: Lineup, target: Target) -> float:
        measured = [s for s in lineup.real_self_blinds or [] if s is not None]
        if not measured:
            return 1.0
        return 1.0 - (1.0 - self.lowest) * min(max(measured) / self.full_at, 1.0)


class HEDamage(Metric):
    """HEs: the damage the real throws did to an enemy at one of the target's spots - the game's own, from blasts: the
    worst throw, on average over the spots - as a share of the most an HE does to an enemy with that armor."""

    name = "damage"

    def value(self, lineup: Lineup, target: Target) -> float:
        damages = mean_damages(lineup)
        if not damages:
            return 0.0
        return min(min(damages) / he_model().most_damage(target.armor > 0), 1.0)


class WarningTime(Metric):
    """HEs: how little warning the enemies get - 1 - (seconds they see it coming before it goes off, he.warning_seconds)
    / the fuse. Less warning, less time to run."""

    name = "warning"

    def value(self, lineup: Lineup, target: Target) -> float:
        if not lineup.real_path or lineup.real_detonate_ticks is None:
            return 0.0
        return max(0.0, 1.0 - warning_seconds(lineup, target) / he_model().fuse_seconds)


class FireBurn(Metric):
    """Molotovs: how long the fire makes the target's spots unholdable - per real repeat the spot that burned least (s,
    molotovs.burn_per_spot: the game's own flames), the worst repeat - as a share of the longest a spot can burn (from
    the fire's first damage until it goes out). An enemy driven off every spot but one stands on that one, and a lineup
    is only as good as its worst throw."""

    name = "burn"

    def value(self, lineup: Lineup, target: Target) -> float:
        burns = [min(spots) for spots in lineup.real_burns or [] if spots]
        if not burns:
            return 0.0
        return min(min(burns) / molotovs.molotov_model().full_burn(target.weapon), 1.0)


class FireWarning(Metric):
    """Molotovs: how little warning the enemies get - 1 - (seconds from first seeing the molotov until its fire reaches
    them, molotovs.warning_seconds) / the molotov's fuse. Seeing it coming saves an enemy health, not the spot: half
    weight in the scorer."""

    name = "warning"

    def value(self, lineup: Lineup, target: Target) -> float:
        if not lineup.real_fire or not lineup.real_burns:
            return 0.0
        return max(0.0, 1.0 - molotovs.warning_seconds(lineup, target) / molotovs.molotov_model().fuse_seconds)
