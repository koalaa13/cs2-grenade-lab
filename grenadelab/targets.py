"""Smoke targets: where a smoke has to come to rest to count as a hit.

The targets live in grenadelab/targets.json, so they can be added by hand or generated (later: from a heat-map of
real demos - where players stand and fight, i.e. what's worth smoking off). Every command takes --target:

    uv run python -m grenadelab.search --plan fractal --target window      # "window", or "de_mirage/window"
    uv run python -m grenadelab.targets                                     # list them, with a setpos to look at each
    uv run python -m grenadelab.targets add de_mirage jungle X Y Z [--radius 60] [--side T] [--note "..."]

A target's position is on the ground where the smoke should rest: stand there in-game and type getpos (it prints the
eye: take 64 off the height).
"""

import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

Vec3 = tuple[float, float, float]

TARGETS_FILE = Path(__file__).with_name("targets.json")
DEFAULT = "de_mirage/window"


@dataclass(frozen=True)
class Target:
    map: str
    name: str
    # World position (Hammer units) of the spot on the ground where the smoke should rest.
    pos: Vec3
    # A smoke resting within this horizontal distance of pos counts as a hit.
    radius: float
    # ...and within this height difference, so a smoke on a roof above doesn't count.
    max_height_diff: float = 64.0
    # Which team throws this smoke ("T" or "CT"); its spawn points are always tried as throw spots.
    side: str = "T"

    def distance(self, rest: Vec3) -> float:
        """Horizontal distance from the target to where a smoke came to rest."""
        return math.hypot(rest[0] - self.pos[0], rest[1] - self.pos[1])

    def is_hit(self, rest: Vec3) -> bool:
        return self.distance(rest) <= self.radius and abs(rest[2] - self.pos[2]) <= self.max_height_diff


def _read(path: Path = TARGETS_FILE) -> list[dict]:
    return json.loads(path.read_text())


def load_targets(path: Path = TARGETS_FILE) -> list[Target]:
    """Every target in the file (its notes are for people and aren't part of the target)."""
    fields = Target.__dataclass_fields__
    return [Target(**{**{k: v for k, v in t.items() if k in fields}, "pos": tuple(t["pos"])}) for t in _read(path)]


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
    rows.append({**asdict(target), "pos": list(target.pos), **({"note": note} if note else {})})
    path.write_text(json.dumps(rows, indent=2) + "\n")


MIRAGE_WINDOW = get_target("de_mirage/window")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    add = commands.add_parser("add", help="add a target, or replace one with the same map and name")
    add.add_argument("map")
    add.add_argument("name")
    add.add_argument("pos", nargs=3, type=float, metavar=("X", "Y", "Z"))
    add.add_argument("--radius", type=float, default=60.0)
    add.add_argument("--height", type=float, default=64.0, help="how much higher or lower a smoke may rest")
    add.add_argument("--side", choices=("T", "CT"), default="T")
    add.add_argument("--note", default="", help="where the position comes from")
    args = parser.parse_args()
    if args.command == "add":
        add_target(Target(args.map, args.name, tuple(args.pos), args.radius, args.height, args.side), args.note)
    for row in _read():
        x, y, z = row["pos"]
        print(f"{row['map']}/{row['name']}: pos=({x:.0f}, {y:.0f}, {z:.0f}) radius={row['radius']:.0f}u, thrown by "
              f"{row.get('side', 'T')}{'  - ' + row['note'] if row.get('note') else ''}")
        print(f"  look at it in-game: setpos {x:.0f} {y:.0f} {z:.0f}; setang 0 180 0")


if __name__ == "__main__":
    main()
