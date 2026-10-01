"""Targets: where a smoke has to come to rest to count as a hit, or which enemies a flash has to blind.

The targets live in grenadelab/targets.json, so they can be added by hand or generated (later: from a heat-map of
real demos - where players stand and fight, i.e. what's worth smoking off). Every command takes --target:

    uv run python -m grenadelab.search --plan fractal --target window      # "window", or "de_mirage/window"
    uv run python -m grenadelab.targets                                     # list them, with a setpos to look at each
    uv run python -m grenadelab.targets add de_mirage jungle X Y Z [--radius 60] [--side T] [--note "..."]
    uv run python -m grenadelab.targets add-flash de_mirage window-player --enemy X Y Z PITCH YAW [--enemy ...]

A smoke target's position is on the ground where the smoke should rest: stand there in-game and type getpos (it prints
the eye: take 64 off the height). A flash target is where enemies stand (feet) and where they look: the setpos and
setang lines of grenadelab.heatmap's positions.txt are exactly these numbers.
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


@dataclass(frozen=True)
class Enemy:
    """Where an enemy holds an angle: feet, and the way they look (degrees, negative pitch looks up)."""
    pos: Vec3
    pitch: float = 0.0
    yaw: float = 0.0


@dataclass(frozen=True)
class FlashTarget:
    """Enemies a flash has to blind. A flash's result (flashes.evaluate) holds how long the game blinded each one."""
    map: str
    name: str
    enemies: tuple[Enemy, ...]
    # Which team throws it; the enemies are the other team.
    side: str = "T"
    # The flash works when it blinds the enemies at least this long on average (s, the game's player_blind).
    min_blind: float = 1.5
    grenade: str = "flash"

    @property
    def pos(self) -> Vec3:
        """The middle of the enemies' feet: what throws are aimed towards and spots are chosen around."""
        return tuple(sum(e.pos[i] for e in self.enemies) / len(self.enemies) for i in range(3))

    def blind(self, result: dict | None) -> float:
        """How long a flash blinded the enemies on average (s); 0 if it didn't go off."""
        if not result or not result.get("blind"):
            return 0.0
        return sum(result["blind"]) / len(result["blind"])

    def is_hit(self, result: dict | None) -> bool:
        return self.blind(result) >= self.min_blind

    def closeness(self, result: dict | None) -> float:
        """How far (s) the flash's blind falls short of min_blind: 0 for a hit, infinity if it never went off."""
        if not result or result.get("pop") is None:
            return math.inf
        return max(0.0, self.min_blind - self.blind(result))


def _read(path: Path = TARGETS_FILE) -> list[dict]:
    return json.loads(path.read_text())


def _target(row: dict) -> Target | FlashTarget:
    if row.get("grenade") == "flash":
        fields = FlashTarget.__dataclass_fields__
        enemies = tuple(Enemy(tuple(e["pos"]), e.get("pitch", 0.0), e.get("yaw", 0.0)) for e in row["enemies"])
        return FlashTarget(**{**{k: v for k, v in row.items() if k in fields}, "enemies": enemies})
    fields = Target.__dataclass_fields__
    return Target(**{**{k: v for k, v in row.items() if k in fields}, "pos": tuple(row["pos"])})


def load_targets(path: Path = TARGETS_FILE) -> list[Target | FlashTarget]:
    """Every target in the file (its notes are for people and aren't part of the target)."""
    return [_target(row) for row in _read(path)]


def get_target(name: str, path: Path = TARGETS_FILE) -> Target | FlashTarget:
    """A target by "map/name", or by name alone when only one map has it."""
    targets = load_targets(path)
    found = [t for t in targets if f"{t.map}/{t.name}" == name] or [t for t in targets if t.name == name]
    if len(found) != 1:
        known = ", ".join(f"{t.map}/{t.name}" for t in targets)
        raise SystemExit(f"target {name!r} is {'ambiguous' if found else 'unknown'}; known: {known}")
    return found[0]


def add_target_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", default=DEFAULT, help=f"a target from {TARGETS_FILE.name} (default: {DEFAULT})")


def add_target(target: Target | FlashTarget, note: str = "", path: Path = TARGETS_FILE) -> None:
    rows = [t for t in _read(path) if (t["map"], t["name"]) != (target.map, target.name)]
    row = asdict(target)
    if isinstance(target, FlashTarget):
        row["enemies"] = [{**e, "pos": list(e["pos"])} for e in row["enemies"]]
    else:
        row["pos"] = list(target.pos)
    rows.append({**row, **({"note": note} if note else {})})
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
    flash = commands.add_parser("add-flash", help="add a flash target: the enemies it has to blind")
    flash.add_argument("map")
    flash.add_argument("name")
    flash.add_argument("--enemy", nargs=5, type=float, action="append", required=True,
                       metavar=("X", "Y", "Z", "PITCH", "YAW"), help="an enemy's feet and view (repeat for more)")
    flash.add_argument("--min-blind", type=float, default=1.5, help="average blind (s) for the flash to count")
    flash.add_argument("--side", choices=("T", "CT"), default="T", help="the side throwing it")
    flash.add_argument("--note", default="", help="where the enemies come from")
    args = parser.parse_args()
    if args.command == "add":
        add_target(Target(args.map, args.name, tuple(args.pos), args.radius, args.height, args.side), args.note)
    if args.command == "add-flash":
        enemies = tuple(Enemy((x, y, z), pitch, yaw) for x, y, z, pitch, yaw in args.enemy)
        add_target(FlashTarget(args.map, args.name, enemies, args.side, args.min_blind), args.note)
    for row in _read():
        note = f"  - {row['note']}" if row.get("note") else ""
        if row.get("grenade") == "flash":
            print(f"{row['map']}/{row['name']}: flash, blind {len(row['enemies'])} enemies at least "
                  f"{row.get('min_blind', 1.5):.1f}s on average, thrown by {row.get('side', 'T')}{note}")
            for e in row["enemies"]:
                x, y, z = e["pos"]
                print(f"  enemy: setpos {x:.0f} {y:.0f} {z:.0f}; setang {e.get('pitch', 0):.0f} {e.get('yaw', 0):.0f} 0")
            continue
        x, y, z = row["pos"]
        print(f"{row['map']}/{row['name']}: pos=({x:.0f}, {y:.0f}, {z:.0f}) radius={row['radius']:.0f}u, thrown by "
              f"{row.get('side', 'T')}{note}")
        print(f"  look at it in-game: setpos {x:.0f} {y:.0f} {z:.0f}; setang 0 180 0")


if __name__ == "__main__":
    main()
