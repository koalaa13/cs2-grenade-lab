"""Smoke targets: where a smoke has to come to rest to count as a hit.

    uv run python -m grenadelab.targets     # print the targets and a setpos to look at each in-game
"""

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]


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


# First version: one hardcoded target.
# Position = centre of the most common pro smoke landing on Mirage (73 smokes, spread 54u), taken from
# cs2-smoke-solver's data/de_mirage.targets.json, which clusters smoke landings parsed from pro demos.
# It sits on the mid floor in front of Window; the cluster is labelled "near CTSpawn" because Window
# has no place label of its own in the map.
MIRAGE_WINDOW = Target(map="de_mirage", name="window", pos=(-1185.0, -647.0, -166.0), radius=60.0)

TARGETS = [MIRAGE_WINDOW]


if __name__ == "__main__":
    for target in TARGETS:
        x, y, z = target.pos
        print(f"{target.map} {target.name}: pos=({x:.0f}, {y:.0f}, {z:.0f}) radius={target.radius:.0f}u")
        print(f"  look at it in-game: setpos {x:.0f} {y:.0f} {z:.0f}; setang 0 180 0")
