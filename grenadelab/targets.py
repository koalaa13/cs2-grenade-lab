"""Targets: what a grenade has to do to count as a hit.

A smoke target is where a smoke has to come to rest. An HE target is where enemies stand: an HE lineup hits when it
does at least min_damage to an enemy at one of the spots, on average over them (grenadelab.he).

The targets live in grenadelab/targets.json, so they can be added by hand or generated (later: from a heat-map of
real demos - where players stand and fight, i.e. what's worth smoking off). Every command takes --target:

    uv run python -m grenadelab.search --plan fractal --target window      # "window", or "de_mirage/window"
    uv run python -m grenadelab.targets                                     # list them, with a setpos to look at each
    uv run python -m grenadelab.targets add de_mirage jungle X Y Z [--radius 60] [--side T] [--note "..."]
    uv run python -m grenadelab.targets add de_mirage window-he --grenade he --enemy X Y Z [--enemy X Y Z ...]

A target's position is on the ground where the smoke should rest (an HE's: the middle of its enemy spots, worked out):
stand there in-game and type getpos (it prints the eye: take 64 off the height).
"""

import argparse
import json
import math
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path

Vec3 = tuple[float, float, float]

TARGETS_FILE = Path(__file__).with_name("targets.json")
DEFAULT = "de_mirage/window"
GRENADES = ("smoke", "he")
# Fields only HE targets have: a smoke target leaves them out of its params(), so runs started before they existed
# still resume.
HE_FIELDS = ("grenade", "enemies", "armor", "helmet", "min_damage")


@dataclass(frozen=True)
class Target:
    map: str
    name: str
    # World position (Hammer units) of the spot on the ground where the smoke should rest; an HE target's is the
    # middle of its enemy spots (lineups are aimed at it first).
    pos: Vec3
    # A smoke resting within this horizontal distance of pos counts as a hit.
    radius: float = 60.0
    # ...and within this height difference, so a smoke on a roof above doesn't count.
    max_height_diff: float = 64.0
    # Which team throws this grenade ("T" or "CT"); its spawn points are always tried as throw spots.
    side: str = "T"
    grenade: str = "smoke"
    # HE: where an enemy may stand (feet), one of these spots; with armor (0-100) and a helmet or not. A lineup hits
    # when the damage it does to an enemy at a spot, on average over the spots, is at least min_damage.
    enemies: tuple[Vec3, ...] = ()
    armor: int = 100
    helmet: bool = True
    min_damage: float = 20.0

    def __post_init__(self):
        if self.grenade not in GRENADES:
            raise ValueError(f"unknown grenade {self.grenade!r}; known: {', '.join(GRENADES)}")
        if self.grenade == "he" and not self.enemies:
            raise ValueError(f"HE target {self.name} needs enemy spots")

    @classmethod
    def from_dict(cls, d: dict) -> "Target":
        """From a targets.json row or a run's params (lists for tuples; unknown keys, such as notes, left out)."""
        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in d.items() if k in known}
        return cls(**{**d, "pos": tuple(d["pos"]), "enemies": tuple(tuple(e) for e in d.get("enemies", ()))})

    def params(self) -> dict:
        """The target as runs record it (and targets.json stores it)."""
        d = asdict(self)
        if self.grenade == "smoke":
            d = {k: v for k, v in d.items() if k not in HE_FIELDS}
        return d

    def distance(self, rest: Vec3) -> float:
        """Horizontal distance from the target to where a smoke came to rest."""
        return math.hypot(rest[0] - self.pos[0], rest[1] - self.pos[1])

    def is_hit(self, point: Vec3) -> bool:
        """A smoke resting at point hits; an HE going off at point is expected to hit (grenadelab.he's damage model,
        for stand-ins: real throws are blasted with enemies in place instead)."""
        if self.grenade == "he":
            from grenadelab import he
            return he.expected_damage(self, point) >= self.min_damage
        return self.distance(point) <= self.radius and abs(point[2] - self.pos[2]) <= self.max_height_diff


def _read(path: Path = TARGETS_FILE) -> list[dict]:
    return json.loads(path.read_text())


def load_targets(path: Path = TARGETS_FILE) -> list[Target]:
    """Every target in the file (its notes are for people and aren't part of the target)."""
    return [Target.from_dict(t) for t in _read(path)]


def get_target(name: str, path: Path = TARGETS_FILE) -> Target:
    """A target by "map/name", or by name alone when only one map has it."""
    targets = load_targets(path)
    found = [t for t in targets if f"{t.map}/{t.name}" == name] or [t for t in targets if t.name == name]
    if len(found) != 1:
        known = ", ".join(f"{t.map}/{t.name}" for t in targets)
        raise SystemExit(f"target {name!r} is {'ambiguous' if found else 'unknown'}; known: {known}")
    return found[0]


def add_target_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", default=DEFAULT, help=f"a target from {TARGETS_FILE.name} (default: {DEFAULT})")


def add_target(target: Target, note: str = "", path: Path = TARGETS_FILE) -> None:
    rows = [t for t in _read(path) if (t["map"], t["name"]) != (target.map, target.name)]
    rows.append({**json.loads(json.dumps(target.params())), **({"note": note} if note else {})})
    # A position on one line, as written by hand.
    text = re.sub(r"\[\s+(-?[\d.]+),\s+(-?[\d.]+),\s+(-?[\d.]+)\s+\]", r"[\1, \2, \3]", json.dumps(rows, indent=2))
    path.write_text(text + "\n")


def middle(points: tuple[Vec3, ...]) -> Vec3:
    return tuple(round(sum(p[i] for p in points) / len(points), 1) for i in range(3))


MIRAGE_WINDOW = get_target("de_mirage/window")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    add = commands.add_parser("add", help="add a target, or replace one with the same map and name")
    add.add_argument("map")
    add.add_argument("name")
    add.add_argument("pos", nargs="*", type=float, metavar="X Y Z", help="where a smoke rests (HE: the enemies' middle)")
    add.add_argument("--radius", type=float, default=60.0)
    add.add_argument("--height", type=float, default=64.0, help="how much higher or lower a smoke may rest")
    add.add_argument("--side", choices=("T", "CT"), default="T")
    add.add_argument("--grenade", choices=GRENADES, default="smoke")
    add.add_argument("--enemy", nargs=3, type=float, action="append", default=[], metavar=("X", "Y", "Z"),
                     help="HE: an enemy's feet (getpos minus 64 in height); repeat for every spot")
    add.add_argument("--armor", type=int, default=100, help="HE: the enemies' armor (0: none; else with a helmet)")
    add.add_argument("--min-damage", type=float, default=20.0, help="HE: the least average damage of a hit")
    add.add_argument("--note", default="", help="where the position comes from")
    args = parser.parse_args()
    if args.command == "add":
        enemies = tuple(tuple(e) for e in args.enemy)
        if len(args.pos) not in ((0, 3) if enemies else (3,)):
            parser.error("give the position as X Y Z")
        pos = tuple(args.pos) if args.pos else middle(enemies)
        add_target(Target(args.map, args.name, pos, args.radius, args.height, args.side, args.grenade, enemies,
                          args.armor, args.armor > 0, args.min_damage), args.note)
    for t, row in zip(load_targets(), _read()):
        x, y, z = t.pos
        what = (f"HE at {len(t.enemies)} enemy spots, armor {t.armor}, a hit from {t.min_damage:.0f} damage"
                if t.grenade == "he" else f"radius={t.radius:.0f}u")
        print(f"{t.map}/{t.name}: pos=({x:.0f}, {y:.0f}, {z:.0f}) {what}, thrown by "
              f"{t.side}{'  - ' + row['note'] if row.get('note') else ''}")
        print(f"  look at it in-game: setpos {x:.0f} {y:.0f} {z:.0f}; setang 0 180 0")


if __name__ == "__main__":
    main()
