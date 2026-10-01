"""Flashes: how long a flash blinds the enemies, and how long they see it coming before it goes off.

The game decides the blind. Bots stand where the target's enemies are, looking their way (the plugin's victims), and
every flash - a stand-in or one a bot really throws - goes off on its own fuse and reports the game's player_blind for
each of them. Only how long an enemy sees it coming is ours: the flash's path, tick by tick, against the map's
geometry (grenadelab.geometry) and the enemy's screen. From the first tick it's both in their line of sight and on
their screen until it goes off, they can turn away; a pop flash gives them no time.

A stand-in flash flies exactly as a thrown one only with the thrown flash's own fuse and bounce, measured from real
throws: grenadelab/measure_flashes.py --write saves them to flash_model.json.
"""

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Sequence

import numpy as np

from grenadelab.danger import EYE_HEIGHT, VisibleMany
from grenadelab.targets import Enemy, FlashTarget
from grenadelab.throws import TICK, Vec3

FLASH_MODEL_FILE = Path(__file__).with_name("flash_model.json")
# What the plugin reports for a flash that went off.
DETONATED = "detonated"
# On screen: CS2 shows 90 degrees across a 4:3 screen and keeps the height on wider ones, so 16:9 shows 106 degrees
# across (tan 4/3) and 74 high (tan 3/4). A widescreen player sees a flash coming first: the worst case for the thrower.
SCREEN_TAN_ACROSS = 4 / 3
SCREEN_TAN_UP = 3 / 4
# How long an enemy needs to turn away: within REACT_SECONDS of first seeing the flash nobody can (a human's visual
# reaction); given ESCAPE_SECONDS anyone can: to cut the blind to a fifth they must turn more than ~102 degrees away
# (measured, docs/findings.md), a flick of ~0.15 s, plus some slack for recognising a flash. Judgement on top of those.
REACT_SECONDS = 0.25
ESCAPE_SECONDS = 0.6
# Past this blind (s, the game's player_blind) a longer one hardly matters: a flash in full view gives it within ~1300u
# (the most is 5.36 s, right in the face; findings.md). Judgement.
FULL_BLIND = 3.0
# The game's blind in full view (within 53 degrees of the view): BLIND_SPAN / BLIND_RATE s at the eye, falling linearly
# to nothing BLIND_SPAN away (measured to 0.0001 s, docs/findings.md).
BLIND_SPAN = 3000.0
BLIND_RATE = 560.0


@dataclass(frozen=True)
class FlashModel:
    # Seconds from a thrown flash appearing to the game setting it off (its DetonateTime - SpawnTime), and its bounce:
    # a stand-in given both flies and goes off as the thrown flash does.
    fuse: float
    elasticity: float
    # Ticks from appearing until it really goes off (the game checks the fuse on its own schedule: 104 for 1.5 s).
    detonate_ticks: float = 104.0

    @classmethod
    def from_dict(cls, d: dict) -> "FlashModel":
        return cls(fuse=d["fuse"], elasticity=d["elasticity"], detonate_ticks=d.get("detonate_ticks", 104.0))

    @property
    def flight(self) -> float:
        """Seconds a flash flies before it goes off."""
        return self.detonate_ticks * TICK


@cache
def flash_model() -> FlashModel:
    if not FLASH_MODEL_FILE.exists():
        raise FileNotFoundError(f"{FLASH_MODEL_FILE.name} is missing - run: uv run python -m grenadelab.measure_flashes --write")
    return FlashModel.from_dict(json.loads(FLASH_MODEL_FILE.read_text()))


def blind_reach(blind: float) -> float:
    """How far from an enemy a flash in their full view still blinds them this long (u)."""
    return max(BLIND_SPAN - blind * BLIND_RATE, 0.0)


def eye(enemy: Enemy) -> Vec3:
    x, y, z = enemy.pos
    return x, y, z + EYE_HEIGHT


def victims(target: FlashTarget) -> list[dict]:
    """The target's enemies as the plugin's victims."""
    return [{"feet": list(e.pos), "pitch": e.pitch, "yaw": e.yaw} for e in target.enemies]


def on_screen(enemy: Enemy, points: np.ndarray) -> np.ndarray:
    """Which points (N, 3) are on the enemy's screen, looking the way they look."""
    p, y = math.radians(enemy.pitch), math.radians(enemy.yaw)
    forward = np.array([math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)])
    right = np.array([math.sin(y), -math.cos(y), 0.0])
    up = np.cross(right, forward)
    offsets = np.asarray(points, dtype=float).reshape(-1, 3) - np.asarray(eye(enemy))
    ahead = offsets @ forward
    with np.errstate(divide="ignore", invalid="ignore"):
        across = np.abs(offsets @ right) / ahead
        high = np.abs(offsets @ up) / ahead
    return (ahead > 0) & (across <= SCREEN_TAN_ACROSS) & (high <= SCREEN_TAN_UP)


def evaluate(target: FlashTarget, results: Sequence[dict], visible_many: VisibleMany,
             thrown: bool = False) -> list[dict | None]:
    """What each flash did, from the plugin's results (with path, pathStart, detonateTicks, blinds): {"pop": where it went
    off, "blind": per enemy how long the game blinded them (s), "window": per enemy how long they could see it coming
    (s)}, for flashes bots threw (thrown) also "self": how long it blinded its thrower; None for a flash that didn't go
    off. Every result's blinds must be known (no victim missing)."""
    # Every (enemy, point) pair of every flash, checked for a line of sight at once.
    rows: list[tuple[int, int, np.ndarray, np.ndarray]] = []  # (result, enemy, ticks, points)
    for n, r in enumerate(results):
        if r["status"] != DETONATED:
            continue
        path = np.asarray(r.get("path") or np.zeros((0, 3)), dtype=float).reshape(-1, 3)
        ticks = np.concatenate([r.get("pathStart", 0) + np.arange(len(path)), [r["detonateTicks"]]])
        points = np.concatenate([path, [r["rest"]]])
        for k, enemy in enumerate(target.enemies):
            seen = on_screen(enemy, points)
            rows.append((n, k, ticks[seen], points[seen]))
    origins = [eye(target.enemies[k]) for _, k, _, points in rows for _ in points]
    sight = visible_many(origins, [tuple(p) for *_, points in rows for p in points]) if origins else []
    windows: dict[int, list[float]] = {}
    i = 0
    for n, k, ticks, points in rows:
        visible = np.asarray(sight[i:i + len(points)], dtype=bool)
        i += len(points)
        first = ticks[visible].min() if visible.any() else results[n]["detonateTicks"]
        windows.setdefault(n, [0.0] * len(target.enemies))[k] = round(float(results[n]["detonateTicks"] - first) * TICK, 4)
    out: list[dict | None] = []
    for n, r in enumerate(results):
        if r["status"] != DETONATED:
            out.append(None)
            continue
        blinds = r.get("blinds") or [0.0] * len(target.enemies)
        if any(b is None for b in blinds):
            raise ValueError("a flash's victims weren't all placed: its blinds are unknown")
        entry = {"pop": [round(v, 2) for v in r["rest"]], "blind": [round(b, 4) for b in blinds], "window": windows[n]}
        if thrown:
            entry["self"] = round(r.get("selfBlind") or 0.0, 4)
        out.append(entry)
    return out


def blind_score(blinds: Sequence[float], full_at: float = FULL_BLIND) -> float:
    """0..1: the average over the enemies of how long they're blind, relative to full_at."""
    return min(sum(blinds) / len(blinds) / full_at, 1.0) if blinds else 0.0


def reaction_score(windows: Sequence[float], blinds: Sequence[float]) -> float:
    """0..1: how little time the enemies have to turn away; 1 within REACT_SECONDS, 0 from ESCAPE_SECONDS on, averaged
    over the enemies weighted by their blind (an enemy the flash hardly blinds hardly matters). 0 if nobody is blind."""
    total = sum(blinds)
    if total <= 0:
        return 0.0
    score = lambda w: min(max((ESCAPE_SECONDS - w) / (ESCAPE_SECONDS - REACT_SECONDS), 0.0), 1.0)
    return sum(score(w) * b for w, b in zip(windows, blinds)) / total


def quality(result: dict | None) -> float:
    """One number for how good a flash is, to choose between stand-ins: blinds long, and gives no time to turn away."""
    if not result:
        return 0.0
    return blind_score(result["blind"]) * reaction_score(result["window"], result["blind"])
