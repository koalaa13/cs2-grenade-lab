"""HE grenades: where one goes off, the damage it does to enemies at a target's spots, and how long they see it coming.

An HE goes off a fixed time after it leaves the hand, wherever it is then: in the air or on the floor. The search's
stand-ins report where they are at that moment (fuseTicks: he_model.json, measured by grenadelab.measure_he), and bots
really throw the candidates. Every place a real HE went off is then blasted with one enemy bot standing at one of the
target's spots at a time, and the game itself says how much damage it took (Server.blast): the real check doesn't
model the damage at all.

Stand-ins only need an estimate, to tell close from far: expected_damage() looks up the damage measured at that
distance on open floor (he_model.json's falloff, to the body point it falls off from), and none where the map's
geometry hides the enemy's feet, chest and head from the explosion.

Metrics:
  HEDamage     how much damage the real throws did to an enemy at one of the spots (on average over them), as a share
               of the most an HE does to one with that armor.
  WarningTime  how long an enemy at a spot sees the HE coming: from the first tick of the real throw's flight with a
               line of sight from their eye (whichever way they look) until it goes off. Less is better:
               1 - warning / fuse. Over the spots, weighted by the damage at each (an enemy the HE can't hurt has
               nothing to run from).
"""

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Sequence

import numpy as np

from grenadelab.lineups import Lineup
from grenadelab.scoring import Metric
from grenadelab.targets import Target
from grenadelab.throws import FORWARD, THROW_SPEED_LEFT_CLICK, TICK, Vec3, default_model as throw_model

MODEL_FILE = Path(__file__).with_name("he_model.json")
# A standing player's eye and chest above the feet (docs/findings.md); the feet are looked at a little above the floor.
EYE_HEIGHT = 64.06
CHEST_HEIGHT = 40.0
FEET_HEIGHT = 4.0
BODY = (FEET_HEIGHT, CHEST_HEIGHT, EYE_HEIGHT)
# The bots throwing blasts stand this far from every blast and victim: farther than an HE's damage reaches (350u).
THROWER_CLEARANCE = 800.0


@dataclass(frozen=True)
class HEModel:
    # Ticks from a thrown HE appearing until it goes off.
    fuse_ticks: int
    # A bot's HE kept from going off is where it would have gone off at this tick (the search's real throws: HEs
    # thrown together then can't move each other with their explosions).
    bot_fuse_ticks: int
    # The stand-in that flies like an HE (entity, bounce factor) and the tick it's asked where it is (fuseTicks).
    standin_entity: str
    standin_elasticity: float
    standin_fuse_ticks: int
    # As the game sets them on a thrown HE.
    damage: float
    radius: float
    # Damage falls off with the distance to this point above the victim's feet...
    reference_height: float
    # ...as measured on open floor: (distance, health taken), sorted, for "armored" (kevlar and helmet) and
    # "unarmored" enemies.
    falloff: dict[str, tuple[tuple[float, float], ...]]

    @classmethod
    def from_dict(cls, d: dict) -> "HEModel":
        return cls(
            fuse_ticks=d["fuse_ticks"],
            bot_fuse_ticks=d["bot_fuse_ticks"],
            standin_entity=d["standin"]["entity"],
            standin_elasticity=d["standin"]["elasticity"],
            standin_fuse_ticks=d["standin"]["fuse_ticks"],
            damage=d["damage"],
            radius=d["radius"],
            reference_height=d["reference_height"],
            falloff={k: tuple(sorted(tuple(p) for p in v)) for k, v in d["falloff"].items()},
        )

    @property
    def fuse_seconds(self) -> float:
        return self.fuse_ticks * TICK

    def standin_options(self) -> dict:
        """Server.throw options: stand-ins that report where an HE would go off."""
        return {"entity": self.standin_entity, "elasticity": self.standin_elasticity, "fuseTicks": self.standin_fuse_ticks}

    def bot_options(self) -> dict:
        """Server.bot_throw options: real HEs, traced, that report where they would go off without going off."""
        return {"trace": True, "fuseTicks": self.bot_fuse_ticks}

    def damage_at(self, distance: float, armored: bool) -> float:
        """Health an enemy loses with the explosion this far from its reference point, nothing in between."""
        table = self.falloff["armored" if armored else "unarmored"]
        return float(np.interp(distance, [d for d, _ in table], [h for _, h in table], right=0.0))

    def most_damage(self, armored: bool) -> float:
        return max(h for _, h in self.falloff["armored" if armored else "unarmored"])

    def reach(self, movement: str) -> float:
        """How far (horizontally) an HE thrown with this movement can be when it goes off, at most: launched flat at
        full speed, plus the player's forward speed, for the whole fuse."""
        m = throw_model()
        forward = m.run_speed * m.player_velocity_share if movement in FORWARD else 0.0
        return (THROW_SPEED_LEFT_CLICK + forward) * self.fuse_seconds


@cache
def default_model() -> HEModel:
    if not MODEL_FILE.exists():
        raise FileNotFoundError(f"{MODEL_FILE.name} is missing - run: uv run python -m grenadelab.measure_he --write")
    return HEModel.from_dict(json.loads(MODEL_FILE.read_text()))


@cache
def _scene(map_name: str):
    from grenadelab import geometry
    return geometry.load_scene(map_name)


def victim(target: Target, spot: Vec3) -> dict:
    """An enemy at one of the target's spots, for Server.blast."""
    return {"feet": list(spot), "armor": target.armor, "helmet": target.helmet}


def thrower_spots(map_name: str, away_from: Sequence[Vec3], count: int = 16) -> list[Vec3]:
    """Where the bots throwing blasts (Server.blast) stand: spawn points of either side, else nav area centres, at
    least THROWER_CLEARANCE from every blast and victim (their HEs wait frozen next to them), spread out."""
    from grenadelab.danger import load_spawns
    from grenadelab.nav import area_centres, floor_near, spread_out
    spawns = [floor_near(map_name, *p) for side in load_spawns(map_name).values() for p in side]
    for pool in ([s for s in spawns if s], area_centres(map_name)):
        far = [s for s in pool if all(math.dist(s, p) >= THROWER_CLEARANCE for p in away_from)]
        if far:
            return spread_out(sorted(far), count)
    raise ValueError(f"nowhere on {map_name} is {THROWER_CLEARANCE:.0f}u from every blast")


def nearest_enemy(target: Target, point: Vec3) -> float:
    """Distance from where an HE goes off to the closest enemy's reference point: how close a stand-in came."""
    z = default_model().reference_height
    return min(math.dist(point, (e[0], e[1], e[2] + z)) for e in target.enemies)


def expected_damages(target: Target, point: Vec3) -> list[float]:
    """Per enemy spot, the damage an HE going off at point is expected to do: by distance as on open floor, nothing if
    the map hides the enemy's feet, chest and head from it (no line of sight from the explosion)."""
    model = default_model()
    parts = [(e[0], e[1], e[2] + h) for e in target.enemies for h in BODY]
    seen = _scene(target.map).visible_many(np.array([point] * len(parts)), np.array(parts)).reshape(-1, len(BODY))
    armored = target.armor > 0
    return [model.damage_at(math.dist(point, (e[0], e[1], e[2] + model.reference_height)), armored) if s.any() else 0.0
            for e, s in zip(target.enemies, seen)]


def expected_damage(target: Target, point: Vec3) -> float:
    """Damage to an enemy at one of the target's spots, on average over them (Target.is_hit for stand-ins)."""
    damages = expected_damages(target, point)
    return sum(damages) / len(damages)


def warning_per_spot(target: Target, path: Sequence[Vec3], path_start: int, detonate_ticks: int) -> list[float]:
    """Per enemy spot, the seconds from the first tick an enemy there can see the HE (a line of sight from their eye
    to it, whichever way they look) until it goes off; 0 if they never see it. path: one point a tick, the first
    path_start ticks after the HE appeared."""
    if not path:
        return [0.0] * len(target.enemies)
    scene = _scene(target.map)
    points = np.asarray(path, dtype=float)
    result = []
    for e in target.enemies:
        eye = np.array([(e[0], e[1], e[2] + EYE_HEIGHT)] * len(points))
        seen = np.flatnonzero(scene.visible_many(eye, points))
        result.append(max(0.0, (detonate_ticks - path_start - seen[0]) * TICK) if len(seen) else 0.0)
    return result


def mean_damages(lineup: Lineup) -> list[float]:
    """Each real repeat throw's damage to an enemy at one of the spots, on average over the spots."""
    return [sum(d) / len(d) for d in lineup.real_damage or [] if d]


class HEDamage(Metric):
    """The damage the real throws did to an enemy at one of the target's spots (the worst throw, on average over the
    spots), as a share of the most an HE does to an enemy with that armor."""

    name = "damage"

    def value(self, lineup: Lineup, target: Target) -> float:
        damages = mean_damages(lineup)
        if not damages:
            return 0.0
        return min(min(damages) / default_model().most_damage(target.armor > 0), 1.0)


class WarningTime(Metric):
    """How little warning enemies get: 1 - (seconds an enemy sees the HE coming before it goes off) / fuse, over the
    spots weighted by the damage done there."""

    name = "warning"

    def value(self, lineup: Lineup, target: Target) -> float:
        if not lineup.real_path or lineup.real_detonate_ticks is None:
            return 0.0
        seconds = warning_seconds(lineup, target)
        return max(0.0, 1.0 - seconds / default_model().fuse_seconds)


def warning_seconds(lineup: Lineup, target: Target) -> float:
    """The WarningTime metric's seconds: per spot (warning_per_spot()), weighted by the damage of the first real throw."""
    per_spot = warning_per_spot(target, [tuple(p) for p in lineup.real_path], lineup.real_path_start or 0,
                        lineup.real_detonate_ticks)
    weights = (lineup.real_damage or [[]])[0]
    if len(weights) != len(per_spot) or sum(weights) <= 0:
        weights = [1.0] * len(per_spot)
    return sum(w * s for w, s in zip(weights, per_spot)) / sum(weights)
