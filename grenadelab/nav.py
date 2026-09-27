"""Walkable spots from the map's nav mesh (dumped by tools/NavDump)."""

import json
import math
from functools import cache
from pathlib import Path

from grenadelab.throws import Vec3

MAPS_DIR = Path(__file__).resolve().parent.parent / "data" / "maps"
# Highest step a player walks up without jumping (the nav mesh's MaxClimb is 16).
STEP_HEIGHT = 18.0
# Grid cell size of the spatial index that finds the areas under a point.
INDEX_CELL = 128.0


@cache
def _areas(map_name: str) -> list[list[Vec3]]:
    areas = json.loads((MAPS_DIR / f"{map_name}.navareas.json").read_text())["areas"]
    return [[tuple(c) for c in area["corners"]] for area in areas]


@cache
def _index(map_name: str) -> dict[tuple[int, int], list[int]]:
    """Grid cell -> indices of the areas whose bounding box overlaps it."""
    index: dict[tuple[int, int], list[int]] = {}
    for n, corners in enumerate(_areas(map_name)):
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        for cx in range(math.floor(min(xs) / INDEX_CELL), math.floor(max(xs) / INDEX_CELL) + 1):
            for cy in range(math.floor(min(ys) / INDEX_CELL), math.floor(max(ys) / INDEX_CELL) + 1):
                index.setdefault((cx, cy), []).append(n)
    return index


def area_centres(map_name: str) -> list[Vec3]:
    """Centre of every nav area of the standing player hull; each is a spot a player can stand on."""
    return [tuple(sum(c[i] for c in corners) / len(corners) for i in range(3)) for corners in _areas(map_name)]


def area_corners(map_name: str, grid: float = 8.0) -> list[Vec3]:
    """Corners of the nav areas, each once (corners shared by neighbouring areas, or closer than grid,
    are merged). Areas stop 16u short of walls, so many corners are spots against a wall or in a corner:
    where real lineups start and a player's feet position is easy to repeat."""
    seen: dict[tuple[int, int, int], Vec3] = {}
    for corners in _areas(map_name):
        for c in corners:
            seen.setdefault(tuple(round(v / grid) for v in c), c)
    return list(seen.values())


def floor_heights(map_name: str, x: float, y: float) -> list[float]:
    """Heights of the walkable floor at (x, y), one per nav area covering the point (several where
    floors overlap, e.g. under a bridge). Nav areas stop 16u short of walls, so a point on one is
    somewhere a player's centre can be."""
    heights = []
    areas = _areas(map_name)
    for n in _index(map_name).get((math.floor(x / INDEX_CELL), math.floor(y / INDEX_CELL)), []):
        corners = areas[n]
        # Areas are convex polygons: split into a triangle fan and interpolate z in the triangle hit.
        a = corners[0]
        for b, c in zip(corners[1:], corners[2:]):
            det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
            if det == 0:
                continue
            u = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
            v = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
            if u >= -1e-6 and v >= -1e-6 and u + v <= 1 + 1e-6:
                heights.append(u * a[2] + v * b[2] + (1 - u - v) * c[2])
                break
    return heights


def walkable_line(map_name: str, start: Vec3, end: Vec3, step: float = 16.0) -> Vec3 | None:
    """If a player can walk straight from start to end - every point on the way is walkable floor and
    the height never changes by more than a step between samples - return start on the floor, else None.
    Walks backwards from end, whose height is known."""
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    samples = max(1, math.ceil(length / step))
    z = end[2]
    for i in range(1, samples + 1):
        k = i / samples
        x = end[0] + (start[0] - end[0]) * k
        y = end[1] + (start[1] - end[1]) * k
        near = [h for h in floor_heights(map_name, x, y) if abs(h - z) <= STEP_HEIGHT]
        if not near:
            return None
        z = min(near, key=lambda h: abs(h - z))
    return start[0], start[1], z


def grid_spots(map_name: str, step: float) -> list[Vec3]:
    """Spots on a square grid (multiples of step) over the whole walkable floor: one per floor at every grid
    point (several where floors overlap, e.g. under a bridge)."""
    corners = [c for area in _areas(map_name) for c in area]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    spots = []
    for i in range(math.floor(min(xs) / step), math.floor(max(xs) / step) + 1):
        for j in range(math.floor(min(ys) / step), math.floor(max(ys) / step) + 1):
            x, y = i * step, j * step
            heights = sorted(floor_heights(map_name, x, y))
            # Overlapping areas of one floor give (nearly) the same height more than once.
            heights = [h for n, h in enumerate(heights) if n == 0 or h - heights[n - 1] > STEP_HEIGHT]
            spots += [(x, y, h) for h in heights]
    return spots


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


def floor_near(map_name: str, x: float, y: float, z: float, within: float = 64.0) -> Vec3 | None:
    """The walkable floor at (x, y) closest to z, at most within units up or down, e.g. to stand a player
    on a spawn point (the entities sit ~20u above the floor a player drops onto)."""
    heights = [h for h in floor_heights(map_name, x, y) if abs(h - z) <= within]
    return (x, y, min(heights, key=lambda h: abs(h - z))) if heights else None
