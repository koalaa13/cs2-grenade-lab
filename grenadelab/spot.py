"""Can a player stand exactly on a lineup's spot again? (SpotFindability: the metric "spot")

The ways to find a spot, from the easiest:
  spawn   a spawn point: the game puts you there;
  corner  the player can't move at least two ways: walls stop the hull on two sides - back into them;
  wall    back into it: the wall fixes one direction; where along it takes a mark on the floor - unless the lineup
          doesn't mind;
  floor   look straight down and put the crosshair on a mark on the floor: the corner of a slab, where two materials
          meet, the end of a step. Looking down (pitch 89, the game's limit), the crosshair meets the floor 1.1u ahead
          of the feet;
  by eye  "about here" - enough if the lineup still hits BY_EYE off the spot.
Open floor with none of these is next to impossible.

The floor is seen as from the eye looking straight down: rays from the eye through a grid of points on the floor's
plane around the spot, through the textured map (geometry.py). Its marks are found as the aim point's are
(orienteer.py): edges where the colour steps or the surface ends or turns, corners where they meet; one of many alike
(cobblestones, bricks, slabs) can't be told from the next and counts less.

A mark helps only if the lineup still hits from where it puts the player: within the spot's tolerance, how far the
feet may be off the spot, in each direction. measure() finds it on the server with stand-ins thrown from the spot
shifted SHIFTS in 8 directions. Until then all that's known is that the lineup hits from the spot itself, so it
counts as needing it exactly: only a mark right where the crosshair belongs helps. (How far inside the target the
real throws came to rest is no estimate: a smoke through a window clips its frame long before it lands outside.)

    uv run python -m grenadelab.spot data/results/<run>.candidates.json [...]    # measure; saved in the files
"""

import argparse
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from grenadelab.geometry import Scene, load_scene
from grenadelab.lineups import Lineup, load, save
from grenadelab.nav import MAPS_DIR, STEP_HEIGHT
from grenadelab.orienteer import (EDGE_FREE, EDGE_SCALE, EYE_HEIGHT, OUTLINE_EDGE, SIMILAR_RADIUS,
                                  TEXTURE_EDGE, all_edges, blur, corner_points, edge_share, mark, repeat_factors,
                                  through_holes, with_edges)
from grenadelab.orienteer import STEP as AIM_STEP
from grenadelab.scoring import Metric
from grenadelab.targets import Target, add_target_argument, get_target
from grenadelab.throws import MODEL_FILE, Throw, Vec3

# What a player can back into, with nothing on the floor to line up with: a spawn point or a corner is easy, a wall a
# little harder, open floor next to impossible.
SPOT_SCORES = {"spawn": 1.0, "corner": 1.0, "wall": 0.7, "open": 0.1}
HULL_HALF = 16.0   # the player's hull is 32u wide
WALL_SLACK = 4.0   # a wall this much beyond the hull still counts as touching it
WALL_HEIGHTS = (20.0, 45.0)   # walls are looked for at knee and chest height: above kerbs and steps
# The player's hull is an axis-aligned square: whether it can move east, north, west or south is tested with rays
# straight out from SIDE_RAYS points across each side. Stopped two ways is a corner if the walls close in on the player:
# one stands at least CORNER_DEPTH in front of the other's face (a corner of any angle, a niche, a narrow passage).
# One slanted wall pressing on the hull's corner stops two sides too, but along one plane, and a round wall or a
# block's outside edge from behind each other's face: the player slides along them.
SIDES = {"east": (1.0, 0.0), "north": (0.0, 1.0), "west": (-1.0, 0.0), "south": (0.0, -1.0)}
SIDE_RAYS = 9
CORNER_DEPTH = 1.0
SPAWN_WITHIN = 2.0
# With a mark on the floor: in open floor, a clear corner right where the crosshair belongs is as good as a wall;
# against a wall, a mark that says where along it makes the spot nearly a corner. A line fixes one direction only:
# half, as for the aim point - but against a wall, a line across the way along it fixes the one that's left.
FLOOR_MARK, WALL_AND_MARK, LINE = 0.7, 0.9, 0.5
# A mark is worth its strength as a share of a full-contrast painted edge's (right under the eye, colour shows as well
# as the edge of a step): a clean painted right angle comes out at ~0.8 of it (the texture's filtering rounds it), an
# outline's or a crease's corner at up to all of it.
FLOOR_CLEAR = TEXTURE_EDGE
# Looking straight down: the game stops the pitch at 89 degrees.
LOOK_DOWN = 89.0
# How far off a player stands "about here", with nothing to line up with: half the player's width.
BY_EYE = 16.0
# Marks farther than this from where the crosshair belongs don't count: the lineup would have to hit that far off
# anyway, and then "about here" does. Alike ones this close to each other can't be told apart (as SIMILAR_* for the
# aim point): about as far as a player knows where to stand without a mark.
FLOOR_REACH = BY_EYE
FLOOR_SIMILAR = BY_EYE
# The floor view: +-FLOOR_HALF around the feet (the marks in reach, and the ones around them), one pixel per
# FLOOR_STEP (a floor texel is 0.5-1u with the 256 px textures).
FLOOR_STEP = 0.2
FLOOR_HALF = FLOOR_REACH + FLOOR_SIMILAR + 2.0
# A line among many parallel ones (brick joints) counts less as for the aim point, at as many lines through the
# window around it: EDGE_FREE and EDGE_SCALE are shares of the aim point's window, 2 x SIMILAR_RADIUS wide.
_WINDOWS = (2 * round(SIMILAR_RADIUS / AIM_STEP) + 1) / (2 * round(FLOOR_SIMILAR / FLOOR_STEP) + 1)
FLOOR_EDGE_FREE, FLOOR_EDGE_SCALE = EDGE_FREE * _WINDOWS, EDGE_SCALE * _WINDOWS
# Sliding along a wall, a line crossing the way at less than this is too slanted to stop at.
LINE_CROSSING = 30.0
# Spot tolerance: stand-ins from the feet shifted this far (u) towards DIRECTIONS directions. Missing at the smallest
# shift, a lineup still gets TOLERANCE_MIN: a sharp floor mark puts the feet about that close.
SHIFTS = (2.0, 4.0, 8.0, 16.0, 32.0)
DIRECTIONS = 8
TOLERANCE_MIN = 1.0


def touching(scene: Scene, feet: Vec3) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """The sides of the player's hull (SIDES) that can't move more than WALL_SLACK that way, each with where (x, y)
    the faces stopping it were hit and which way (unit x, y) they face. The outside edge of a block that only comes
    near the hull's corner stops no side: the rays go straight out from the sides, not at the corners."""
    across = np.linspace(-HULL_HALF + 0.5, HULL_HALF - 0.5, SIDE_RAYS)
    stopped = {}
    for side, (dx, dy) in SIDES.items():
        origins = np.array([(feet[0] - dy * a, feet[1] + dx * a, feet[2] + height)
                            for a in across for height in WALL_HEIGHTS])
        hits = scene.cast(origins, np.tile([dx, dy, 0.0], (len(origins), 1)))
        near = hits.distance <= HULL_HALF + WALL_SLACK
        if near.any():
            points = origins[near, :2] + np.array([dx, dy]) * hits.distance[near, None]
            faces = hits.normal[near, :2]
            stopped[side] = points, faces / np.maximum(np.linalg.norm(faces, axis=1, keepdims=True), 1e-9)
    return stopped


def kind_of(feet: Vec3, walls: dict[str, tuple[np.ndarray, np.ndarray]], spawns: list[Vec3]) -> str:
    """What a player can back into at the spot, given the sides of the hull walls stop (touching): "spawn", "corner"
    (it can't move at least two ways), "wall" (one way) or "open"."""
    if any(math.hypot(feet[0] - s[0], feet[1] - s[1]) <= SPAWN_WITHIN and abs(feet[2] - s[2]) < 40 for s in spawns):
        return "spawn"
    if not walls:
        return "open"
    sides = list(walls.values())
    for i, (points, faces) in enumerate(sides):
        for others, _ in sides[:i] + sides[i + 1:]:
            # How far in front of this side's faces the other side's hits are.
            ahead = ((others[None, :, :] - points[:, None, :]) * faces[:, None, :]).sum(axis=-1)
            if ahead.max() > CORNER_DEPTH:
                return "corner"
    return "wall"


def spot_kind(scene: Scene, feet: Vec3, spawns: list[Vec3]) -> str:
    return kind_of(feet, touching(scene, feet), spawns)


def load_spawns(map_name: str, side: str) -> list[Vec3]:
    """The side's spawn points, from the cache of the server's GET /spawns (data/maps/<map>.spawns.json)."""
    path = MAPS_DIR / f"{map_name}.spawns.json"
    if not path.exists():
        return []
    return [tuple(s["pos"]) for s in json.loads(path.read_text())[side.lower()] if s.get("enabled", True)]


def facing(yaw: float) -> tuple[np.ndarray, np.ndarray]:
    """The world directions (x, y) ahead of and to the right of a player facing yaw (yaw grows to the left)."""
    y = math.radians(yaw)
    return np.array([math.cos(y), math.sin(y)]), np.array([math.sin(y), -math.cos(y)])


def crosshair(yaw: float) -> np.ndarray:
    """Where on the floor the crosshair is, from the feet, looking straight down while facing yaw."""
    return facing(yaw)[0] * EYE_HEIGHT / math.tan(math.radians(LOOK_DOWN))


@dataclass
class FloorView:
    """The floor around a spot as a player standing there sees it looking straight down. Row i, column j is the point
    of the floor's plane ahead[i] units ahead of the feet and right[j] units to their right (facing yaw); as in
    orienteer.View, each pixel has the depth, kind, normal and colour of the first surface its ray from the eye meets."""
    feet: Vec3
    yaw: float
    ahead: np.ndarray    # (H,) the top row is the farthest ahead
    right: np.ndarray    # (W,)
    depth: np.ndarray    # (H, W)
    kind: np.ndarray
    normal: np.ndarray
    colour: np.ndarray | None = None

    def offsets(self, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """(N, 2) world offsets (x, y) of pixels from the feet."""
        forward, right = facing(self.yaw)
        return np.multiply.outer(self.ahead[rows], forward) + np.multiply.outer(self.right[cols], right)

    def pixel(self, offset) -> tuple[float, float]:
        """(row, column) of a world offset (x, y) from the feet."""
        forward, right = facing(self.yaw)
        step = self.right[1] - self.right[0]
        return (self.ahead[0] - float(np.dot(offset, forward))) / step, (float(np.dot(offset, right)) - self.right[0]) / step


def floor_view(scene: Scene, feet: Vec3, yaw: float = 90.0, half: float = FLOOR_HALF,
               step: float = FLOOR_STEP) -> FloorView:
    """The floor within half units of the feet, one pixel per step units, as seen from the eye looking straight down;
    yaw is up (by default north: +y)."""
    n = int(round(half / step))
    offsets = np.arange(-n, n + 1) * step
    ahead, right = offsets[::-1].copy(), offsets
    forward, across = facing(yaw)
    points = np.asarray(feet[:2]) + ahead[:, None, None] * forward + right[None, :, None] * across
    eye = np.array([feet[0], feet[1], feet[2] + EYE_HEIGHT], np.float32)
    rays = np.concatenate([points, np.full(points.shape[:2] + (1,), feet[2])], axis=-1).reshape(-1, 3) - eye
    rays = (rays / np.linalg.norm(rays, axis=1, keepdims=True)).astype(np.float32)
    origins = np.broadcast_to(eye, rays.shape)
    hits = scene.cast(origins, rays)
    shape = (len(ahead), len(right))
    colour = None
    if scene.textures is not None:
        hits, colour = through_holes(scene, origins, rays, hits)
        colour = colour.reshape(*shape, 4)
    return FloorView(feet, yaw, ahead, right, hits.distance.reshape(shape), hits.kind.reshape(shape),
                     hits.normal.reshape(*shape, 3), colour)


def floor_edges(view: FloorView) -> tuple[np.ndarray, np.ndarray]:
    """orienteer.all_edges of the floor. There's no sky under the feet: a ray that meets nothing slipped through a
    seam between two meshes - at an edge, but no clearer than an outline."""
    strength, painted = all_edges(view)
    return np.minimum(strength, OUTLINE_EDGE), painted


@dataclass
class FloorMark:
    offset: tuple[float, float]  # where on the floor, from the feet (world x, y)
    strength: float              # 0..1, as orienteer.Corner's
    kind: str                    # "outline" (a step's or a thing's edge), "crease" (the foot of a wall or a step),
                                 # "texture" (painted), "see-through"


def floor_marks(view: FloorView, strength: np.ndarray | None = None,
                painted: np.ndarray | None = None) -> list[FloorMark]:
    """Corners on the floor, clearest first; one of many alike within FLOOR_SIMILAR counts less."""
    if strength is None:
        strength, painted = floor_edges(view)
    found = corner_points(view, strength, painted)
    if not found:
        return []
    offsets = view.offsets(np.array([r for r, _, _, _ in found]), np.array([c for _, c, _, _ in found]))
    strengths = np.array([s for _, _, s, _ in found])
    factors = repeat_factors(offsets, strengths, np.array([k for _, _, _, k in found]), FLOOR_SIMILAR)
    return sorted((FloorMark((float(o[0]), float(o[1])), s * float(f), k)
                   for o, (_, _, s, k), f in zip(offsets, found, factors)), key=lambda m: -m.strength)


def line_angles(edge: np.ndarray) -> np.ndarray:
    """Which way the line through each pixel of an edge map runs: an angle in the picture (radians from along a row,
    turning down), across the way the map changes most around it (its structure tensor)."""
    gy, gx = np.gradient(blur(edge.astype(np.float64), 1.0))
    xx, yy, xy = blur(gx * gx, 2.0), blur(gy * gy, 2.0), blur(gx * gy, 2.0)
    return 0.5 * np.arctan2(2 * xy, xx - yy) + math.pi / 2


@dataclass
class Floor:
    """What the floor around a spot offers to line up with, at world offsets (x, y) from the feet: corners, and every
    edge pixel as a point on a line."""
    marks: list[FloorMark]
    points: np.ndarray      # (N, 2)
    value: np.ndarray       # (N,) edge strength, less where many lines crowd (FLOOR_EDGE_FREE)
    direction: np.ndarray   # (N, 2) unit: which way the line runs there
    kinds: np.ndarray       # (N,) "texture", "outline" or "crease"


def read_floor(view: FloorView) -> Floor:
    strength, painted = floor_edges(view)
    edge = strength > 0
    rows, cols = np.nonzero(edge)
    crowd = edge_share(edge, int(round(FLOOR_SIMILAR / FLOOR_STEP)))[rows, cols]
    clear = 1.0 / (1.0 + np.maximum(crowd - FLOOR_EDGE_FREE, 0) / FLOOR_EDGE_SCALE)
    angles = line_angles(edge)[rows, cols]
    forward, right = facing(view.yaw)
    # The picture's rows run down it: away from where the player faces.
    direction = np.cos(angles)[:, None] * right - np.sin(angles)[:, None] * forward
    s = strength[rows, cols]
    kinds = np.where(painted[rows, cols], "texture", np.where(s >= OUTLINE_EDGE, "outline", "crease"))
    return Floor(floor_marks(view, strength, painted), view.offsets(rows, cols), s * clear, direction, kinds)


@dataclass
class Spot:
    value: float                   # 0..1: how easy it is to stand exactly on the spot again
    kind: str                      # what the player can back into: "spawn", "corner", "wall" or "open"
    how: str                       # the easiest way: the kind itself, "by eye", "floor mark" (a corner), "floor line"
    mark: FloorMark | None = None  # on the floor: where to put the crosshair, looking straight down
    error: float = 0.0             # how far off the spot that way puts the feet (u)
    tolerance: float = math.inf    # how far off the spot the lineup still hits, that way (u)
    measured: bool = False         # the tolerance thrown on the server (else the exact spot is needed)


def spot_tolerances(lineup: Lineup) -> tuple[list[float], bool]:
    """How far (u) the feet may be off the spot towards each of the DIRECTIONS directions (the throw's forward, then
    every 45 degrees to the left) with the lineup still hitting - inf where a wall or a step stops the player first -
    and whether that was measured. Unmeasured: 0 every way (see the module docstring)."""
    if lineup.spot_tolerance is None:
        return [0.0] * DIRECTIONS, False
    return [math.inf if t is None else float(t) for t in lineup.spot_tolerance], True


def towards(tolerances: list[float], yaw: float, ways: np.ndarray) -> np.ndarray:
    """The tolerance towards each world direction (N, 2): that of the measured direction, or else the smaller of the
    two around it."""
    t = np.asarray(tolerances, dtype=np.float64)
    turn = (np.degrees(np.arctan2(ways[:, 1], ways[:, 0])) - yaw) % 360 / (360 / DIRECTIONS)
    exact = np.abs(turn - np.round(turn)) < 1e-6
    below = np.floor(turn).astype(int) % DIRECTIONS
    return np.where(exact, t[np.round(turn).astype(int) % DIRECTIONS],
                    np.minimum(t[below], t[(below + 1) % DIRECTIONS]))


def fit(error, tolerance):
    """orienteer.closeness for arrays: 1 on the spot, 0.75 at the tolerance, 0 at twice it (never under TOLERANCE_MIN)."""
    return np.clip(1 - (np.asarray(error) / np.maximum(tolerance, TOLERANCE_MIN)) ** 2 / 4, 0, None)


def assess_spot(kind: str, walls: dict[str, tuple[np.ndarray, np.ndarray]], floor: Floor | None, yaw: float,
                tolerances: list[float], measured: bool = True) -> Spot:
    """How easy the spot is to find (see the module docstring). kind and walls as kind_of and touching give them, floor
    from read_floor (not needed at a spawn point or in a corner), tolerances as spot_tolerances gives them."""
    if kind in ("spawn", "corner"):
        return Spot(SPOT_SCORES[kind], kind, kind, measured=measured)
    if kind == "wall":
        # The wall holds the player one way; along it is the way left.
        normal = np.concatenate([faces for _, faces in walls.values()]).sum(axis=0)
        normal /= np.linalg.norm(normal)
        along = np.array([-normal[1], normal[0]])
        free = np.array([along, -along])
    else:
        angles = np.radians(yaw + np.arange(DIRECTIONS) * 360 / DIRECTIONS)
        free = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    tightest = float(towards(tolerances, yaw, free).min())
    best = Spot(SPOT_SCORES[kind], kind, kind, tolerance=tightest, measured=measured)
    by_eye = float(fit(BY_EYE, tightest))
    if by_eye > best.value:
        best = Spot(by_eye, kind, "by eye", error=BY_EYE, tolerance=tightest, measured=measured)
    if floor is None:
        return best

    aim = crosshair(yaw)
    factor = WALL_AND_MARK if kind == "wall" else FLOOR_MARK
    for m in floor.marks:
        o = np.asarray(m.offset) - aim
        error = float(np.hypot(*o))
        if error > FLOOR_REACH:
            continue
        # Standing on the mark puts the feet off the spot the way the mark is - against a wall, only along it.
        way = (along if o @ along >= 0 else -along) if kind == "wall" else o
        tolerance = float(towards(tolerances, yaw, way[None])[0])
        value = factor * min(1.0, m.strength / FLOOR_CLEAR) * float(fit(error, tolerance))
        if value > best.value:
            best = Spot(value, kind, "floor mark", m, error, tolerance, measured)

    o = floor.points - aim
    clear = np.minimum(1.0, floor.value / FLOOR_CLEAR)
    if kind == "wall":
        # Sliding along the wall, the crosshair crosses the lines on its way: one crossing it steeply stops it there.
        error = np.abs(o @ along)
        tolerance = towards(tolerances, yaw, np.where((o @ along >= 0)[:, None], along, -along))
        crossing = np.abs(floor.direction @ normal) >= math.sin(math.radians(LINE_CROSSING))
        usable = (np.abs(o @ normal) <= FLOOR_STEP) & crossing & (error <= FLOOR_REACH)
        values = np.where(usable, WALL_AND_MARK * clear * fit(error, tolerance), 0.0)
    else:
        error = np.hypot(o[:, 0], o[:, 1])
        tolerance = towards(tolerances, yaw, o)
        values = np.where(error <= FLOOR_REACH, FLOOR_MARK * LINE * clear * fit(error, tolerance), 0.0)
    if len(values) and values.max() > best.value:
        i = int(np.argmax(values))
        line = FloorMark((float(floor.points[i, 0]), float(floor.points[i, 1])), float(floor.value[i]), str(floor.kinds[i]))
        best = Spot(float(values[i]), kind, "floor line", line, float(error[i]), float(tolerance[i]), measured)
    return best


class SpotFindability(Metric):
    """How easy it is to stand exactly on the spot again (see the module docstring): 1 on a spawn point or in a
    corner, 0.7 against a wall, 0.1 in open floor - more with a mark on the floor where the crosshair belongs when
    looking down, or if the lineup doesn't mind being off the spot. The floor's colours are the textures' own (no
    lighting, decals dropped), so a mark a player uses can be missed."""

    name = "spot"

    def __init__(self):
        self._spawns: dict[tuple[str, str], list[Vec3]] = {}
        self._places: dict[tuple, tuple[str, dict[str, tuple[np.ndarray, np.ndarray]], Floor | None]] = {}
        self._assessed: dict[tuple, Spot] = {}

    def place(self, target: Target, feet: Vec3) -> tuple[str, dict[str, tuple[np.ndarray, np.ndarray]], Floor | None]:
        """The spot's kind, the walls touching it, and what its floor offers (not needed at a spawn point or in a
        corner)."""
        key = (target.map, target.side, feet)
        if key not in self._places:
            scene = load_scene(target.map)
            if (target.map, target.side) not in self._spawns:
                self._spawns[target.map, target.side] = load_spawns(target.map, target.side)
            walls = touching(scene, feet)
            kind = kind_of(feet, walls, self._spawns[target.map, target.side])
            floor = read_floor(floor_view(scene, feet)) if kind in ("wall", "open") else None
            self._places[key] = kind, walls, floor
        return self._places[key]

    def assess(self, lineup: Lineup, target: Target) -> Spot:
        t = lineup.practice
        tolerances, measured = spot_tolerances(lineup)
        key = (target.map, target.side, t.feet, t.yaw, tuple(tolerances), measured)
        if key not in self._assessed:
            self._assessed[key] = assess_spot(*self.place(target, t.feet), t.yaw, tolerances, measured)
        return self._assessed[key]

    def value(self, lineup: Lineup, target: Target) -> float:
        return self.assess(lineup, target).value


MARK_WORDS = {"texture": "a painted corner on the floor", "outline": "the corner of a step or ledge",
              "crease": "a corner at the foot of a wall or step", "see-through": "a corner of a see-through thing"}
LINE_WORDS = {"texture": "a painted line on the floor", "outline": "the edge of a step or ledge",
              "crease": "the foot of a wall or step", "see-through": "the edge of a see-through thing"}


def describe_spot(s: Spot) -> str:
    """How to find the spot, in words."""
    if not s.measured:
        hits = " (how far off it still hits: not measured yet)"
    elif math.isinf(s.tolerance):
        hits = ""
    else:
        hits = f" ({f'still hits {s.tolerance:.0f}u off' if s.tolerance >= SHIFTS[0] else f'misses {SHIFTS[0]:.0f}u off'})"
    if s.how == "spawn":
        return "a spawn point: the game puts you there"
    if s.how == "corner":
        return "a corner: back into it"
    wall = "a wall: back into it, " if s.kind == "wall" else "open floor: "
    if s.how == "wall":
        return f"{wall}along it nothing to line up with{hits}"
    if s.how == "open":
        return f"{wall}nothing to line up with{hits}"
    if s.how == "by eye":
        return f"{wall}about here is enough{hits}"
    words = MARK_WORDS if s.how == "floor mark" else LINE_WORDS
    return (f"{wall}look straight down, crosshair on {words.get(s.mark.kind, s.mark.kind)}, {s.error:.1f}u from where "
            f"it belongs{hits}")


def draw_line(rgb: np.ndarray, a: tuple[float, float], b: tuple[float, float], colour) -> None:
    steps = int(max(abs(b[0] - a[0]), abs(b[1] - a[1]))) + 1
    for i in range(steps + 1):
        r, c = int(round(a[0] + (b[0] - a[0]) * i / steps)), int(round(a[1] + (b[1] - a[1]) * i / steps))
        if 0 <= r < rgb.shape[0] and 0 <= c < rgb.shape[1]:
            rgb[r, c] = colour


def floor_picture(scene: Scene, lineup: Lineup, spot: Spot, scale: int = 2) -> np.ndarray:
    """The floor under the spot as the player sees it looking straight down, facing the throw (up): its edges (see
    orienteer.with_edges), corners (green), where the crosshair belongs (red), how far off the lineup still hits
    around it (white: towards each of the 8 directions; to the picture's edge where nothing stops it) and the chosen
    mark (cyan)."""
    t = lineup.practice
    view = floor_view(scene, t.feet, t.yaw)
    strength, painted = floor_edges(view)
    rgb = with_edges(view, strength, painted, scale)
    at = lambda offset: tuple(scale * v + scale / 2 for v in view.pixel(offset))
    for m in floor_marks(view, strength, painted):
        mark(rgb, *at(m.offset), (40, 220, 40), 4)
    aim = crosshair(t.yaw)
    tolerances, _ = spot_tolerances(lineup)
    outline = []
    for k, tolerance in enumerate(tolerances):
        a = math.radians(t.yaw + k * 360 / DIRECTIONS)
        outline.append(at(aim + min(max(tolerance, TOLERANCE_MIN), FLOOR_HALF) * np.array([math.cos(a), math.sin(a)])))
    for a, b in zip(outline, outline[1:] + outline[:1]):
        draw_line(rgb, a, b, (255, 255, 255))
    mark(rgb, *at(aim), (255, 0, 0), 8)
    if spot.mark:
        mark(rgb, *at(spot.mark.offset), (0, 230, 255), 8)
    return rgb


def shifted_feet(scene: Scene, feet: Vec3, yaw: float) -> list[list[Vec3 | None]]:
    """The feet shifted by each of SHIFTS towards each of the DIRECTIONS directions (see spot_tolerances), on the floor
    there; None from where a player can't be off that far: a wall in the way, or a climb or drop of more than a step on
    the way (they'd notice)."""
    angles = np.radians(yaw + np.arange(DIRECTIONS) * 360 / DIRECTIONS)
    ways = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    # How far the hull can move each way: to the first wall at knee or chest height, less the hull's own reach.
    reach = HULL_HALF / np.maximum(np.abs(ways[:, 0]), np.abs(ways[:, 1]))
    flat = np.concatenate([ways, np.zeros((DIRECTIONS, 1))], axis=1)
    free = np.full(DIRECTIONS, np.inf)
    for height in WALL_HEIGHTS:
        hits = scene.cast(np.tile([feet[0], feet[1], feet[2] + height], (DIRECTIONS, 1)), flat)
        free = np.minimum(free, hits.distance - reach)
    # The floor on the way, every smallest shift: the first surface below eye height.
    walked = np.arange(1, int(SHIFTS[-1] / SHIFTS[0]) + 1) * SHIFTS[0]
    points = np.asarray(feet[:2]) + walked[None, :, None] * ways[:, None, :]
    starts = np.concatenate([points, np.full(points.shape[:2] + (1,), feet[2] + EYE_HEIGHT)], axis=-1)
    down = scene.cast(starts.reshape(-1, 3), np.tile([0.0, 0.0, -1.0], (starts.size // 3, 1)))
    floors = (feet[2] + EYE_HEIGHT - down.distance).reshape(DIRECTIONS, len(walked))
    shifted = []
    for k in range(DIRECTIONS):
        row, height, ok = [], feet[2], True
        for i, d in enumerate(walked):
            ok = ok and d <= free[k] and abs(floors[k, i] - height) <= STEP_HEIGHT
            if ok:
                height = floors[k, i]
            if d in SHIFTS:
                row.append((float(points[k, i, 0]), float(points[k, i, 1]), float(height)) if ok else None)
        shifted.append(row)
    return shifted


def tolerance_of(centre: bool, hits: list[bool | None]) -> float | None:
    """One direction's tolerance from its stand-ins (in the order of SHIFTS; None where the player can't be): the
    largest shift up to which every one hit, 0 if the spot's own missed; None if a wall or a step stops the player
    before one misses."""
    if not centre:
        return 0.0
    widest = 0.0
    for shift, hit in zip(SHIFTS, hits):
        if hit is None:
            return None
        if not hit:
            return widest
        widest = shift
    return widest


def measure(lineups: list[Lineup], target: Target, throw: Callable[[list[Throw]], list],
            log: Callable[[str], None] = print, scene: Scene | None = None, spawns: list[Vec3] | None = None) -> None:
    """Set the spot_tolerance of every lineup off spawn points and corners (where it doesn't matter): stand-ins thrown
    (throw: what each did - where a smoke came to rest, what a flash did - for target.is_hit) from its spot, and from
    the spot shifted SHIFTS towards every direction."""
    scene = scene or load_scene(target.map)
    spawns = load_spawns(target.map, target.side) if spawns is None else spawns
    todo = [l for l in lineups if spot_kind(scene, l.practice.feet, spawns) in ("wall", "open")]
    plans: list[tuple[Lineup, int, list[list[Vec3 | None]]]] = []
    throws: list[Throw] = []
    for l in todo:
        t = l.practice
        shifted = shifted_feet(scene, t.feet, t.yaw)
        plans.append((l, len(throws), shifted))
        throws.append(t)
        throws += [Throw(f, t.pitch, t.yaw, t.movement, t.speed) for row in shifted for f in row if f]
    log(f"spot tolerance: {len(todo)} of {len(lineups)} lineups off spawn points and corners, {len(throws)} stand-ins")
    hit = [r is not None and target.is_hit(r) for r in throw(throws)]
    missed = 0
    for l, start, shifted in plans:
        rows, i = [], start + 1
        for row in shifted:
            rows.append([])
            for f in row:
                rows[-1].append(hit[i] if f else None)
                i += f is not None
        missed += not hit[start]
        l.spot_tolerance = [tolerance_of(hit[start], r) for r in rows]
    if missed:
        log(f"spot tolerance: {missed} lineups missed even from the spot itself (stand-ins): check them again with bots")


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure how far off its spot every lineup in candidates files still "
                                                 "hits (stand-ins on the server) and save it in the files.")
    parser.add_argument("candidates", nargs="+", help="*.candidates.json files")
    add_target_argument(parser)
    args = parser.parse_args()
    # Thrown as the search throws its stand-ins (the search imports this module).
    from grenadelab.runs import RUNS_DIR, Run, pin_server
    from grenadelab.search import standins
    from grenadelab.server import Server

    target = get_target(args.target)
    files = [(Path(p).resolve(), load(Path(p))) for p in args.candidates]
    lineups = [l for _, ls in files for l in ls]
    # Checkpointed: measuring the same lineups again (after a crash) goes on where it stopped.
    what = hashlib.sha256(json.dumps([asdict(l.practice) for l in lineups]).encode()).hexdigest()[:12]
    params = {"lineups": what, "target": asdict(target), "shifts": SHIFTS, "directions": DIRECTIONS,
              "throw_model": hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()[:16]}
    run = Run(RUNS_DIR / f"spot-{what}", json.loads(json.dumps(params)))
    server = Server(retry=True, log=run.log)
    pin_server(run, server, target.map)
    measure(lineups, target, lambda throws: standins(run, server, "spot", throws), run.log)
    for path, ls in files:
        save(ls, path)


if __name__ == "__main__":
    main()
