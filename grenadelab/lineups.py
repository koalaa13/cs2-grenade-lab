"""Lineups: a verified throw plus what the checks found out about it; saving, loading and printing."""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from grenadelab.server import REPO
from grenadelab.targets import Target
from grenadelab.throws import Throw, Vec3, default_model

RESULTS_DIR = REPO / "data" / "results"
RUNS = ("run", "runjump")

HOW_TO_THROW = {
    "stand": "stand still, left click",
    "jump": "jump-throw: jump and release left click at the same moment",
    "run": "run forward (W) along the aim, release left click as you pass the spot",
    "runjump": "run forward (W) along the aim, jump and release left click together as you pass the spot",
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
    # For W-tap jump-throws: how far (u/s) the forward speed at release may be off with every real
    # throw still hitting.
    speed_window: float | None = None
    # How far (u) the feet may be off the spot with every stand-in still hitting, towards 8 directions: the throw's
    # forward, then every 45 degrees to the left; None where a wall or a step stops the player first (spot.measure).
    spot_tolerance: list[float | None] | None = None
    # HE: per real repeat throw, the health an enemy at each of the target's spots lost when that HE went off (real_rests
    # is where it went off); and one real throw's flight, a point per tick from real_path_start ticks after the HE
    # appeared until it went off real_detonate_ticks after.
    real_damage: list[list[float]] | None = None
    real_path: list | None = None
    real_path_start: int | None = None
    real_detonate_ticks: int | None = None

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
            real_damage=d.get("real_damage"),
            real_path=d.get("real_path"),
            real_path_start=d.get("real_path_start"),
            real_detonate_ticks=d.get("real_detonate_ticks"),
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


def report(lineups: list[Lineup], target: Target, notes: list[str] | None = None) -> None:
    """Print the lineups; notes, if given, is one extra line per lineup (e.g. its score breakdown)."""
    print(f"{len(lineups)} lineups for {target.map} {target.name} (left click):")
    for n, l in enumerate(lineups, 1):
        t = l.practice
        if target.grenade == "he":
            # The damage to an enemy at each spot, per real throw.
            outcome = "damage " + "; ".join("/".join(f"{d:.0f}" for d in spots) for spots in l.real_damage or [])
        else:
            outcome = "miss " + ", ".join(f"{target.distance(tuple(r)):.0f}u" if r else "-" for r in l.real_rests or [])
        print(f"{n}. {t.movement}: {HOW_TO_THROW[t.movement]}")
        if notes:
            print(f"   {notes[n - 1]}")
        print(f"   {horizontal(t.feet, target.pos):.0f}u from the target; real throws: {l.real_hits:.0%} hit ({outcome}), "
              f"aim forgiveness {l.real_forgiveness:.0%}")
        print(f"   release spot: {t.console()}")
        if t.movement == "wjump":
            print(f"   forward speed at release: {t.speed:.0f} u/s (a short W tap; full running speed is 245), "
                  f"hits within +-{l.speed_window or 0:.0f} u/s of it")
        if t.movement in RUNS and l.run_up:
            start = Throw(l.run_up, t.pitch, t.yaw, t.movement)
            print(f"   release window: +-{l.timing_window:.0f}u = +-{l.timing_window / default_model().run_speed:.2f}s "
                  f"early or late still hits")
            print(f"   run-up start ({horizontal(l.run_up, t.feet):.0f}u back): {start.console()}")
