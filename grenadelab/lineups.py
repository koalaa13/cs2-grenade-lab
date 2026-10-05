"""Lineups: a verified throw plus what the checks found out about it; saving, loading and printing."""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from grenadelab.server import REPO
from grenadelab.targets import AnyTarget, FlashTarget, HETarget, MolotovTarget, Target
from grenadelab.throws import Throw, Vec3, default_model

RESULTS_DIR = REPO / "data" / "results"
# Throws with a run-up: the player comes along the aim at steady speed and releases passing the spot.
RUNS = ("run", "runjump", "walkjump")

HOW_TO_THROW = {
    "stand": "stand still, left click",
    "jump": "jump-throw: jump and release left click at the same moment",
    "run": "run forward (W) along the aim, release left click as you pass the spot",
    "runjump": "run forward (W) along the aim, jump and release left click together as you pass the spot",
    "walkjump": "walk forward holding Shift + W along the aim, jump and release left click together as you pass the spot",
    "wjump": "from standstill, tap W and jump-throw right away (jump + release left click together)",
}


@dataclass
class Lineup:
    throw: Throw
    rest: Vec3
    miss: float
    # Share of the 8 surrounding grid aims (0.5 degrees away) that also hit (stand-in).
    forgiveness: float
    # Filled in by the real bot-throw check.
    real_hits: float = 0.0          # share of the real repeat throws that hit
    real_forgiveness: float = 0.0   # share of the 8 neighbouring aims that hit, really thrown
    real_feet: Vec3 | None = None   # where the bot really stood at the release (nav centres can be a bit high)
    real_rests: list | None = None
    # For run and run-jump throws: where to start running, straight behind the release spot, and
    # how far (u) the release may be early or late with every real throw still hitting.
    run_up: Vec3 | None = None
    timing_window: float | None = None
    # How far (u/s) the forward speed at release may be off with every real throw still hitting: for W-tap
    # jump-throws either way, for walk-jumps short of steady walking speed (search.WALK_SLACK, or 0).
    speed_window: float | None = None
    # How far (u) the feet may be off the spot with every stand-in still hitting, towards 8 directions: the throw's
    # forward, then every 45 degrees to the left; None where a wall or a step stops the player first (spot.measure).
    spot_tolerance: list[float | None] | None = None
    # Flashes (FlashTarget; rest is where the flash went off, miss is unused): per enemy, how long the stand-in blinded
    # them (s, the game's player_blind) and how long they could see it coming before it went off (s, flashes.window).
    blind: list[float] | None = None
    window: list[float] | None = None
    # ...the same for every real repeat (one list per throw), and how long each blinded its own thrower, who stayed and
    # kept looking along the aim.
    real_blinds: list[list[float]] | None = None
    real_windows: list[list[float]] | None = None
    real_self_blinds: list[float | None] | None = None
    # HEs (HETarget; rest and real_rests are where it went off, miss is how near the nearest enemy): per real repeat, the
    # health an enemy at each spot lost (blasts); and one real throw's flight, a point per tick from real_path_start
    # ticks after the HE appeared until it went off real_detonate_ticks after.
    real_damage: list[list[float]] | None = None
    real_path: list | None = None
    real_path_start: int | None = None
    real_detonate_ticks: int | None = None
    # Molotovs (MolotovTarget; rest and real_rests are where the fire started, miss how far from it the farthest enemy
    # spot is): per real repeat, how long the fire burned at each spot (s, molotovs.burn_per_spot); and the first real
    # throw's fire (the plugin's: every flame, when it was lit and went out), its flight in real_path as for HEs.
    real_burns: list[list[float]] | None = None
    real_fire: dict | None = None

    @property
    def practice(self) -> Throw:
        """The lineup as a player should throw it: from where the bot really stood."""
        t = self.throw
        return Throw(self.real_feet or t.feet, t.pitch, t.yaw, t.movement, t.speed)

    @classmethod
    def from_dict(cls, d: dict) -> "Lineup":
        tuple_or_none = lambda v: tuple(v) if v is not None else None
        t = d["throw"]
        return cls(
            throw=Throw(tuple(t["feet"]), t["pitch"], t["yaw"], t.get("movement", "stand"), t.get("speed")),
            rest=tuple(d["rest"]),
            miss=d["miss"],
            forgiveness=d["forgiveness"],
            real_hits=d.get("real_hits", 0.0),
            real_forgiveness=d.get("real_forgiveness", 0.0),
            real_feet=tuple_or_none(d.get("real_feet")),
            real_rests=d.get("real_rests"),
            run_up=tuple_or_none(d.get("run_up")),
            timing_window=d.get("timing_window"),
            speed_window=d.get("speed_window"),
            spot_tolerance=d.get("spot_tolerance"),
            blind=d.get("blind"),
            window=d.get("window"),
            real_blinds=d.get("real_blinds"),
            real_windows=d.get("real_windows"),
            real_self_blinds=d.get("real_self_blinds"),
            real_damage=d.get("real_damage"),
            real_path=d.get("real_path"),
            real_path_start=d.get("real_path_start"),
            real_detonate_ticks=d.get("real_detonate_ticks"),
            real_burns=d.get("real_burns"),
            real_fire=d.get("real_fire"),
        )


def horizontal(a: Vec3, b: Vec3) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def save(lineups: list[Lineup], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Through a temporary file: a file saved again with more measured (spot.measure) is never left half written.
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps([{**asdict(l), "console": l.practice.console()} for l in lineups], indent=2))
    tmp.replace(path)
    print(f"saved {path.relative_to(REPO)}")


def load(path: Path) -> list[Lineup]:
    return [Lineup.from_dict(d) for d in json.loads(path.read_text())]


def latest(target: Target, kind: str) -> Path:
    """Newest saved file for the target: kind "picks" (the chosen lineups) or "candidates" (everything
    that passed the real check)."""
    files = sorted(RESULTS_DIR.glob(f"{target.map}-{target.name}-*.{kind}.json"))
    if not files:
        raise SystemExit(f"no saved {kind} for {target.map} {target.name} - run: uv run python -m grenadelab.search")
    return files[-1]


def mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def flash_outcome(l: Lineup, target: FlashTarget) -> str:
    """How the real throws of a flash lineup went: per enemy the blind and how long they see it coming; the thrower."""
    blinds, windows = l.real_blinds or [], l.real_windows or []
    enemies = []
    for i in range(len(target.enemies)):
        b = [r[i] for r in blinds]
        w = [r[i] for r in windows]
        enemies.append(f"{min(b, default=0):.2f}-{max(b, default=0):.2f}s, sees it coming {mean(w):.2f}s before")
    self_blind = [s for s in l.real_self_blinds or [] if s is not None]
    return ("blind " + "; ".join(f"enemy {i + 1} {e}" for i, e in enumerate(enemies))
            + f"; blinds you {max(self_blind, default=0):.2f}s if you keep looking")


def report(lineups: list[Lineup], target: AnyTarget, notes: list[str] | None = None) -> None:
    """Print the lineups; notes, if given, is one extra line per lineup (e.g. its score breakdown)."""
    flash, he, molotov = isinstance(target, FlashTarget), isinstance(target, HETarget), isinstance(target, MolotovTarget)
    grenade = "flash" if flash else "HE" if he else target.weapon if molotov else "smoke"
    print(f"{len(lineups)} {grenade} lineups for {target.map} {target.name} (left click):")
    for n, l in enumerate(lineups, 1):
        t = l.practice
        print(f"{n}. {t.movement}: {HOW_TO_THROW[t.movement]}")
        if notes:
            print(f"   {notes[n - 1]}")
        if flash:
            print(f"   {horizontal(t.feet, target.pos):.0f}u from the enemies; real throws: {l.real_hits:.0%} work, "
                  f"aim forgiveness {l.real_forgiveness:.0%}")
            print(f"   {flash_outcome(l, target)}")
        elif he:
            # The damage to an enemy at each spot, per real throw.
            damage = "; ".join("/".join(f"{d:.0f}" for d in spots) for spots in l.real_damage or [])
            print(f"   {horizontal(t.feet, target.pos):.0f}u from the enemies; real throws: {l.real_hits:.0%} work "
                  f"(damage {damage}), aim forgiveness {l.real_forgiveness:.0%}")
        elif molotov:
            # How long the fire burned at each spot, per real throw.
            burns = "; ".join("/".join(f"{b:.1f}" for b in spots) for spots in l.real_burns or [])
            print(f"   {horizontal(t.feet, target.pos):.0f}u from the enemies; real throws: {l.real_hits:.0%} work "
                  f"(burning {burns} s), aim forgiveness {l.real_forgiveness:.0%}")
        else:
            misses = ", ".join(f"{target.distance(tuple(r)):.0f}u" if r else "-" for r in l.real_rests or [])
            print(f"   {horizontal(t.feet, target.pos):.0f}u from the target; real throws: {l.real_hits:.0%} hit "
                  f"(miss {misses}), aim forgiveness {l.real_forgiveness:.0%}")
        print(f"   release spot: {t.console()}")
        if t.movement == "wjump":
            print(f"   forward speed at release: {t.speed:.0f} u/s (a short W tap; full running speed is 245), "
                  f"hits within +-{l.speed_window or 0:.0f} u/s of it")
        if t.movement in RUNS and l.run_up:
            start = Throw(l.run_up, t.pitch, t.yaw, t.movement)
            print(f"   release window: +-{l.timing_window:.0f}u = +-{l.timing_window / default_model().forward_speed(t):.2f}s "
                  f"early or late still hits")
            print(f"   run-up start ({horizontal(l.run_up, t.feet):.0f}u back): {start.console()}")
