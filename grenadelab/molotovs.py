"""Molotovs: where one bursts, the fire it burns, and how long that fire makes each of a target's spots unholdable.

A molotov bursts where it first touches a surface at most 30 degrees from flat, or in the air when its 2 s fuse runs
out; an air burst lights its fire on the floor below if that is near enough (docs/findings.md, Molotovs). The fire - the
game's inferno - lights up to 16 flames within 150u of where it starts (an incendiary: 110u), along the way the molotov
flew and down slopes, and they all go out together 449 ticks after it appeared (an incendiary's: 352). The real check
models none of that: bots throw real molotovs and the plugin records every flame and when the game lit it. The burst
alone decides the fire, but chaotically: two bursts 0.02u apart lit flames up to 75u apart, so a lineup's fire is only as
certain as its repeats and neighbouring aims show.

What is ours is whom a lit flame hurts, measured with enemy bots in the fire (measure_molotov hurt, reach): a player
whose box is within damage.reach of it horizontally, with their feet at most damage.above over it (and at most a
player's height under it: not measured). The fire does damage every damage.interval_ticks from damage.first_ticks after
it appears until it goes out. How long a spot burns (burn_per_spot): from the first of those ticks with a lit flame in
reach of an enemy standing there until the fire goes out - how long an enemy can't hold it.

Stand-ins are flashbangs (a molotov the plugin creates never bursts): they fly exactly as the molotov does until it
bursts, and the plugin stops them at their first touch of a surface flat enough, or at the molotov's fuse in the air (90%
within 7u of the real burst). They burn nothing, so a stand-in's burn is an estimate (evaluate): the share of real fires
that reach a spot that far from where they start (fires.coverage), of a whole fire's burn - for a spot it can see, not
above its reach in height.

How long an enemy sees it coming (warning_per_spot): from the first tick of the molotov's flight in their line of sight
(from their eye, whichever way they look) until the fire reaches their spot.
"""

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Sequence

import numpy as np

from grenadelab.danger import EYE_HEIGHT
from grenadelab.lineups import Lineup
from grenadelab.targets import MolotovTarget
from grenadelab.throws import TICK, Vec3

MOLOTOV_MODEL_FILE = Path(__file__).with_name("molotov_model.json")
# What the plugin reports for a stand-in that got to where a molotov bursts, and for a real one whose fire burned out.
DETONATED = "detonated"
BURNED = "burned"
# A stand-in's fire is looked at from this high above where it starts, a spot this high above the enemy's feet.
SIGHT_HEIGHT = 16.0


@dataclass(frozen=True)
class MolotovModel:
    # As the game sets them on a thrown molotov; still in the air air_ticks after it appeared, it bursts there.
    elasticity: float
    gravity_scale: float
    fuse_seconds: float
    air_ticks: int
    # An air burst lit a fire on the floor at most lit_up_to below it, none from unlit_from (None: no case measured).
    air_fire_lit_up_to: float
    air_fire_unlit_from: float | None
    # Per weapon ("molotov", "incgrenade"): ticks from the fire appearing until every flame is out, how far from where it
    # starts it lit flames, and (distance, share of real fires reaching a spot that far) for the stand-ins' estimate.
    fire_ticks: dict[str, int]
    spread: dict[str, float]
    coverage: dict[str, tuple[tuple[float, float], ...]]
    # Damage: from first_ticks after the fire appeared, every interval_ticks (the game's 0.2 s timer), to every player
    # whose box is within reach of a lit flame, feet at most above over it and at most below under it.
    first_ticks: int
    interval_ticks: float
    reach: float
    above: float
    below: float
    # Stand-ins: a flashbang with this bounce, stopped where it first touches a surface at most burst_slope degrees from
    # flat (where the molotov bursts), or at fuse_ticks (where it bursts in the air).
    standin_elasticity: float
    burst_slope: float
    standin_fuse_ticks: int

    @classmethod
    def from_dict(cls, d: dict) -> "MolotovModel":
        fires, damage, standin = d["fires"], d["damage"], d["standin"]
        return cls(
            elasticity=d["elasticity"], gravity_scale=d["gravity_scale"], fuse_seconds=d["fuse_seconds"],
            air_ticks=d["air_ticks"], air_fire_lit_up_to=d["air_fire"]["lit_up_to"],
            air_fire_unlit_from=d["air_fire"]["unlit_from"],
            fire_ticks={w: f["ticks"] for w, f in fires.items()},
            spread={w: f["spread"] for w, f in fires.items()},
            coverage={w: tuple(tuple(p) for p in f["coverage"]) for w, f in fires.items()},
            first_ticks=damage["first_ticks"], interval_ticks=damage["interval_ticks"], reach=damage["reach"],
            above=damage["above"], below=damage["below"],
            standin_elasticity=standin["elasticity"], burst_slope=standin["burst_slope"],
            standin_fuse_ticks=standin["fuse_ticks"],
        )

    @property
    def flight_seconds(self) -> float:
        """The longest a molotov flies before it bursts."""
        return self.air_ticks * TICK

    @property
    def air_fire_height(self) -> float:
        """An air burst this high above a floor or lower lights a fire there (between what was measured to)."""
        unlit = self.air_fire_unlit_from or self.air_fire_lit_up_to
        return (self.air_fire_lit_up_to + unlit) / 2

    def full_burn(self, weapon: str) -> float:
        """The longest a spot can burn (s): from the fire's first damage until it goes out."""
        return (self.fire_ticks[weapon] - self.first_ticks) * TICK

    def damage_ticks(self, fire: dict) -> list[int]:
        """The ticks a fire (the plugin's record) does damage on, after the molotov appeared."""
        ticks, k = [], 0
        while (t := fire["start"] + self.first_ticks + round(self.interval_ticks * k)) < fire["end"]:
            ticks.append(t)
            k += 1
        return ticks

    def hurts(self, flame: Sequence[float], feet: Sequence[float]) -> bool:
        """Does a lit flame hurt a player standing at feet?"""
        dx, dy = abs(flame[0] - feet[0]) - 16.0, abs(flame[1] - feet[1]) - 16.0
        return (math.hypot(max(dx, 0.0), max(dy, 0.0)) <= self.reach
                and -self.below <= feet[2] - flame[2] <= self.above)

    def expected_share(self, weapon: str, distance: float) -> float:
        """The share of real fires that reach a spot this far (horizontally) from where they start."""
        curve = self.coverage[weapon]
        return float(np.interp(distance, [d for d, _ in curve], [c for _, c in curve], right=0.0))

    def standin_options(self) -> dict:
        """Server.throw options: stand-ins that report where a molotov would burst."""
        return {"elasticity": self.standin_elasticity, "burstSlope": self.burst_slope, "fuseTicks": self.standin_fuse_ticks}

    def bot_options(self, weapon: str) -> dict:
        """Server.bot_throw options: real molotovs (or incendiaries), traced, followed until their fire is out."""
        return {"grenade": weapon, "trace": True}


@cache
def molotov_model() -> MolotovModel:
    if not MOLOTOV_MODEL_FILE.exists():
        raise FileNotFoundError(f"{MOLOTOV_MODEL_FILE.name} is missing - run: uv run python -m grenadelab.measure_molotov "
                                f"--write")
    return MolotovModel.from_dict(json.loads(MOLOTOV_MODEL_FILE.read_text()))


@cache
def _scene(map_name: str):
    from grenadelab import geometry
    return geometry.load_scene(map_name)


def reach_ticks(target: MolotovTarget, fire: dict) -> list[int | None]:
    """Per enemy spot, the first tick (after the molotov appeared) the fire does damage there; None if it never does."""
    model = molotov_model()
    flames = sorted(fire["flames"], key=lambda f: f["start"])
    out: list[int | None] = []
    for feet in target.enemies:
        lit = min((f["start"] for f in flames if model.hurts(f["pos"], feet)), default=None)
        out.append(None if lit is None else next((t for t in model.damage_ticks(fire) if t >= lit), None))
    return out


def burn_per_spot(target: MolotovTarget, fire: dict | None) -> list[float]:
    """Per enemy spot, how long the fire (the plugin's record of a real one) burns there (s): from its first damage there
    until it goes out; 0 where it never does, or without a fire."""
    if not fire or not fire.get("flames"):
        return [0.0] * len(target.enemies)
    return [0.0 if t is None else round((fire["end"] - t) * TICK, 4) for t in reach_ticks(target, fire)]


def farthest_enemy(target: MolotovTarget, point: Vec3) -> float:
    """Distance from where a fire starts to the farthest enemy spot's feet: how near a stand-in came (every spot has to
    burn)."""
    return max(math.dist(point, e) for e in target.enemies)


def fire_origin(result: dict, map_name: str) -> Vec3 | None:
    """Where a stand-in's fire would start: where it touched a floor; for an air burst (no surface: no normal), on the
    floor below if that is near enough; None if it would light no fire."""
    if result.get("status") != DETONATED or not result.get("rest"):
        return None
    rest = tuple(result["rest"])
    if result.get("normal") is not None:
        return rest
    from grenadelab.nav import floor_heights
    model = molotov_model()
    below = [h for h in floor_heights(map_name, rest[0], rest[1]) if h <= rest[2] + 1]
    if not below or rest[2] - max(below) > model.air_fire_height:
        return None
    return rest[0], rest[1], max(below)


def evaluate(target: MolotovTarget, results: Sequence[dict]) -> list[dict | None]:
    """What each stand-in molotov would do, for MolotovTarget.is_hit and closeness: where its fire would start ("rest"),
    the burn expected at each spot ("burn", s: the share of real fires reaching that far, of a whole fire's burn, for a
    spot in its sight and not above its reach), and how far its farthest spot is ("near"); None if it would light no
    fire."""
    model = molotov_model()
    origins = [fire_origin(r, target.map) for r in results]
    pairs = [(n, k) for n, o in enumerate(origins) if o for k in range(len(target.enemies))]
    seen = []
    if pairs:
        starts = np.array([(origins[n][0], origins[n][1], origins[n][2] + SIGHT_HEIGHT) for n, _ in pairs])
        spots = np.array([(target.enemies[k][0], target.enemies[k][1], target.enemies[k][2] + SIGHT_HEIGHT)
                          for _, k in pairs])
        seen = _scene(target.map).visible_many(starts, spots)
    visible = dict(zip(pairs, (bool(s) for s in seen)))
    full = model.full_burn(target.weapon)
    out: list[dict | None] = []
    for n, origin in enumerate(origins):
        if origin is None:
            out.append(None)
            continue
        burn = []
        for k, feet in enumerate(target.enemies):
            level = feet[2] - origin[2] <= model.above
            share = model.expected_share(target.weapon, math.dist(origin[:2], feet[:2])) if visible[n, k] and level else 0.0
            burn.append(round(share * full, 4))
        out.append({"rest": [round(v, 2) for v in origin], "burn": burn, "near": farthest_enemy(target, origin)})
    return out


def compact_fire(fire: dict) -> dict:
    """What a lineup keeps of a real fire: when it started and went out, where, and each flame's place and start."""
    return {"start": fire["start"], "end": fire["end"], "origin": [round(v, 2) for v in fire["origin"]],
            "flames": [{"pos": [round(v, 2) for v in f["pos"]], "start": f["start"]} for f in fire["flames"]]}


def warning_per_spot(target: MolotovTarget, path: Sequence[Vec3], path_start: int, fire: dict) -> list[float]:
    """Per enemy spot, the seconds from the first tick an enemy there can see the molotov (a line of sight from their eye
    to it, whichever way they look) until the fire reaches them; 0 if they never see it or it never reaches them. path:
    one point a tick, the first path_start ticks after the molotov appeared."""
    reached = reach_ticks(target, fire)
    if not path:
        return [0.0] * len(target.enemies)
    scene = _scene(target.map)
    points = np.asarray(path, dtype=float)
    out = []
    for e, reach in zip(target.enemies, reached):
        eye = np.array([(e[0], e[1], e[2] + EYE_HEIGHT)] * len(points))
        seen = np.flatnonzero(scene.visible_many(eye, points))
        out.append(max(0.0, (reach - path_start - seen[0]) * TICK) if len(seen) and reach is not None else 0.0)
    return out


def warning_seconds(lineup: Lineup, target: MolotovTarget) -> float:
    """How long the enemies see a lineup's molotov coming before its fire reaches them: per spot (warning_per_spot) for
    its first real throw, weighted by how long the fire burned there (an enemy it doesn't reach has nothing to run from)."""
    if not lineup.real_fire:
        return 0.0
    per_spot = warning_per_spot(target, [tuple(p) for p in lineup.real_path or []], lineup.real_path_start or 0,
                                lineup.real_fire)
    weights = (lineup.real_burns or [[]])[0]
    if len(weights) != len(per_spot) or sum(weights) <= 0:
        weights = [1.0] * len(per_spot)
    return sum(w * s for w, s in zip(weights, per_spot)) / sum(weights)
