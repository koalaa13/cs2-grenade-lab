"""Walkable spots from the map's nav mesh (dumped by tools/NavDump)."""

import json
import math
from pathlib import Path

from grenadelab.throws import Vec3

MAPS_DIR = Path(__file__).resolve().parent.parent / "data" / "maps"


def area_centres(map_name: str) -> list[Vec3]:
    """Centre of every nav area of the standing player hull; each is a spot a player can stand on."""
    areas = json.loads((MAPS_DIR / f"{map_name}.navareas.json").read_text())["areas"]
    centres = []
    for area in areas:
        corners = area["corners"]
        centres.append(tuple(sum(c[i] for c in corners) / len(corners) for i in range(3)))
    return centres


def spread_out(points: list[Vec3], count: int) -> list[Vec3]:
    """Pick up to count points that are as far from each other as possible (farthest-point sampling)."""
    if len(points) <= count:
        return list(points)
    chosen = [points[0]]
    nearest = [math.dist(p, chosen[0]) for p in points]
    while len(chosen) < count:
        index = max(range(len(points)), key=nearest.__getitem__)
        chosen.append(points[index])
        nearest = [min(d, math.dist(p, points[index])) for p, d in zip(points, nearest)]
    return chosen
