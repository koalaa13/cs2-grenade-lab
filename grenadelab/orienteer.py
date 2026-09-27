"""Does a lineup have an orienteer: a spot a player can find again, and a point to put the crosshair on?

The view around the lineup's aim is ray-cast through the map's visible geometry (geometry.py) on an angle grid:
each pixel is the first surface a player sees in that direction - its depth and orientation - or sky. Edges are
where the sky begins, where the depth jumps (the outline of something in front of something else), or where the
surface turns (a crease: a wall corner, a roof edge); corners are where edges meet or turn. A corner is an aim
point: a player can put the crosshair exactly on it, again and again. It helps only if the lineup still hits when
aimed exactly there, so it must lie within the lineup's aim tolerance.

The spot: a spawn point is found exactly (the game puts you there), a corner between two walls too (back into it);
against one wall fixes one direction only, and open floor nothing.

Textures aren't in the export (see geometry.py): a painted mark or a window frame drawn on a flat wall is invisible
here, so a lineup can have an aim point this doesn't see - never the other way round for solid geometry.
"""

import argparse
import json
import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from grenadelab.geometry import SEE_THROUGH, Scene, load_scene
from grenadelab.lineups import RESULTS_DIR, Lineup, latest, load
from grenadelab.nav import MAPS_DIR
from grenadelab.scoring import Metric
from grenadelab.targets import MIRAGE_WINDOW, Target
from grenadelab.throws import Vec3

EYE_HEIGHT = 64.06  # measured: the eye above the feet of a standing player


@dataclass
class View:
    pitch: np.ndarray    # (H,) pitch of each row, top to bottom (positive looks down, as in the game)
    yaw: np.ndarray      # (W,) yaw of each column, left to right (yaw grows to the left, as in the game)
    depth: np.ndarray    # (H, W) distance to the first surface; inf for sky
    kind: np.ndarray     # (H, W) SOLID / SEE_THROUGH, -1 for sky
    normal: np.ndarray   # (H, W, 3)


def directions(pitch: np.ndarray, yaw: np.ndarray) -> np.ndarray:
    """Unit view directions for game angles in degrees (broadcast)."""
    p, y = np.radians(pitch), np.radians(yaw)
    return np.stack(np.broadcast_arrays(np.cos(p) * np.cos(y), np.cos(p) * np.sin(y), -np.sin(p)), axis=-1)


def render(scene: Scene, eye: Vec3, pitch: float, yaw: float, half_width: float, step: float) -> View:
    """What a player at eye sees within half_width degrees of the aim, one pixel per step degrees."""
    n = int(round(half_width / step))
    offsets = np.arange(-n, n + 1) * step
    pitches, yaws = pitch + offsets, yaw - offsets
    grid = directions(pitches[:, None], yaws[None, :]).reshape(-1, 3)
    hits = scene.cast(np.broadcast_to(np.asarray(eye, dtype=np.float32), grid.shape), grid)
    shape = (len(pitches), len(yaws))
    return View(pitches, yaws, hits.distance.reshape(shape), hits.kind.reshape(shape), hits.normal.reshape(*shape, 3))


def shade(view: View) -> np.ndarray:
    """An RGB picture of the view: grey surfaces lit from above-left and fading with distance, green see-through
    ones, blue sky."""
    light = np.array([0.4, 0.3, 0.87])
    lit = 0.35 + 0.65 * np.clip(view.normal @ (light / np.linalg.norm(light)), 0, 1)
    fog = np.clip(1 - np.nan_to_num(view.depth, posinf=0) / 6000, 0.4, 1)
    grey = (lit * fog * 230)[..., None] * np.array([1.0, 1.0, 1.0])
    image = np.where((view.kind == SEE_THROUGH)[..., None], grey * np.array([0.55, 0.9, 0.55]), grey)
    image[view.kind < 0] = (150, 190, 235)
    return image.clip(0, 255).astype(np.uint8)


def write_png(path: Path, rgb: np.ndarray) -> None:
    """A minimal PNG writer (8-bit RGB), so pictures need no imaging library."""
    height, width, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[row].tobytes() for row in range(height))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def mark(rgb: np.ndarray, row: float, col: float, colour, size: int = 6) -> None:
    """A small cross on the picture."""
    r, c = int(round(row)), int(round(col))
    h, w, _ = rgb.shape
    for d in range(-size, size + 1):
        if 0 <= r < h and 0 <= c + d < w:
            rgb[r, c + d] = colour
        if 0 <= r + d < h and 0 <= c < w:
            rgb[r + d, c] = colour


def angle_between(pitch1: float, yaw1: float, pitch2: float, yaw2: float) -> float:
    """Angle in degrees between two view directions."""
    cos = float(np.dot(directions(np.array(pitch1), np.array(yaw1)), directions(np.array(pitch2), np.array(yaw2))))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos))))


# How clearly each kind of edge shows. The sky's edge is the clearest there is; an outline (something in front of
# something farther) shows by parallax and shading; a crease only by shading. Edges of see-through surfaces
# (fences, foliage, glass) are poor aim points.
SKY_EDGE, OUTLINE_EDGE, CREASE_EDGE, SEE_THROUGH_FACTOR = 1.0, 0.8, 0.5, 0.3
# Neighbouring pixels are on different objects when their depths differ by more than this share; a surface seen
# at a grazing 85 degrees changes by ~0.4% per 0.02-degree pixel.
OUTLINE_JUMP = 0.1
CREASE_ANGLE = 30.0
# The view searched around the aim, and its resolution: finer than a screen pixel (~0.05 degrees at 1920 px).
HALF_WIDTH, STEP = 2.0, 0.02
# A lineup's aim tolerance, from the share of its neighbouring aims (0.5 degrees away) that also hit: all of them,
# so +-0.5 at least; none, so only its own 0.5-degree grid cell.
TOLERANCE_MIN, TOLERANCE_PER_FORGIVENESS = 0.25, 0.5
# A spot's findability: the game puts you on a spawn point; backing into a corner fixes both directions; one wall
# only one; open floor leaves it to marks on the ground this doesn't see.
SPOT_SCORES = {"spawn": 1.0, "corner": 1.0, "wall": 0.6, "open": 0.3}
HULL_HALF = 16.0   # the player's hull is 32u wide
WALL_SLACK = 4.0   # a wall this much beyond the hull still counts as touching it
SPAWN_WITHIN = 2.0


def edges(view: View) -> np.ndarray:
    """Edge strength of every pixel, 0..1: on the nearer side of an outline, the surface side of the sky's edge,
    both sides of a crease."""
    strength = np.zeros(view.depth.shape)
    sky = view.kind < 0
    for axis in (0, 1):
        a = (slice(None, -1), slice(None)) if axis == 0 else (slice(None), slice(None, -1))
        b = (slice(1, None), slice(None)) if axis == 0 else (slice(None), slice(1, None))
        da, db = view.depth[a], view.depth[b]
        both = ~sky[a] & ~sky[b]
        # The sky's edge belongs to the surface.
        np.maximum(strength[a], np.where(~sky[a] & sky[b], SKY_EDGE, 0), out=strength[a])
        np.maximum(strength[b], np.where(sky[a] & ~sky[b], SKY_EDGE, 0), out=strength[b])
        with np.errstate(invalid="ignore"):
            jump = both & (np.abs(da - db) > OUTLINE_JUMP * np.minimum(da, db))
        np.maximum(strength[a], np.where(jump & (da < db), OUTLINE_EDGE, 0), out=strength[a])
        np.maximum(strength[b], np.where(jump & (db < da), OUTLINE_EDGE, 0), out=strength[b])
        turn = np.degrees(np.arccos(np.clip(np.sum(view.normal[a] * view.normal[b], axis=-1), -1, 1)))
        crease = both & ~jump & (turn > CREASE_ANGLE)
        np.maximum(strength[a], np.where(crease, CREASE_EDGE, 0), out=strength[a])
        np.maximum(strength[b], np.where(crease, CREASE_EDGE, 0), out=strength[b])
    return np.where(view.kind == SEE_THROUGH, strength * SEE_THROUGH_FACTOR, strength)


def _blur(image: np.ndarray, sigma: float) -> np.ndarray:
    radius = int(math.ceil(3 * sigma))
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-x * x / (2 * sigma * sigma))
    kernel /= kernel.sum()
    padded = np.pad(image, radius, mode="edge")
    rows = np.apply_along_axis(np.convolve, 1, padded, kernel, mode="valid")
    return np.apply_along_axis(np.convolve, 0, rows, kernel, mode="valid")


def _harris(strength: np.ndarray) -> np.ndarray:
    smooth = _blur(strength, 1.0)
    gy, gx = np.gradient(smooth)
    xx, yy, xy = _blur(gx * gx, 2.0), _blur(gy * gy, 2.0), _blur(gx * gy, 2.0)
    return xx * yy - xy * xy - 0.05 * (xx + yy) ** 2


def _reference_corner_response() -> float:
    """The corner response of a clean right-angled corner of full-strength edges, to scale the others by."""
    square = np.zeros((41, 41))
    square[20, 20:] = 1
    square[20:, 20] = 1
    return float(_harris(square).max())


CORNER_RESPONSE = _reference_corner_response()
# A corner at least this clear, relative to a clean right angle of the sky's edge, counts.
MIN_CORNER = 0.15


@dataclass
class Corner:
    pitch: float
    yaw: float
    strength: float   # 0..1: how clear an aim point it is
    kind: str         # what its edges are: "sky", "outline", "crease", "see-through"


def corners(view: View, strength: np.ndarray | None = None) -> list[Corner]:
    """Points where edges meet or turn, clearest first."""
    strength = edges(view) if strength is None else strength
    response = _harris(strength) / CORNER_RESPONSE
    window = 9
    padded = np.pad(response, window // 2, mode="constant", constant_values=-np.inf)
    local_max = np.lib.stride_tricks.sliding_window_view(padded, (window, window)).max(axis=(-1, -2))
    rows, cols = np.nonzero((response >= local_max) & (response > MIN_CORNER))
    found = []
    for r, c in zip(rows, cols):
        near = strength[max(r - 2, 0):r + 3, max(c - 2, 0):c + 3]
        edge = float(near.max())
        if edge == 0:
            continue
        kinds = view.kind[max(r - 2, 0):r + 3, max(c - 2, 0):c + 3]
        kind = ("see-through" if (kinds == SEE_THROUGH).any() and edge <= SKY_EDGE * SEE_THROUGH_FACTOR
                else "sky" if edge >= SKY_EDGE else "outline" if edge >= OUTLINE_EDGE else "crease")
        clarity = min(1.0, math.sqrt(float(response[r, c])))
        found.append(Corner(float(view.pitch[r]), float(view.yaw[c]), edge * clarity, kind))
    return sorted(found, key=lambda k: -k.strength)


def closeness(offset: float, tolerance: float) -> float:
    """1 on the aim, 0.75 at the edge of the tolerance, 0 at twice it."""
    x = offset / tolerance
    return max(0.0, 1.0 - x * x / 4.0)


@dataclass
class Orienteer:
    score: float        # aim x spot, 0..1
    aim: float          # the best aim point's value, 0..1
    spot: float
    spot_kind: str      # "spawn", "corner", "wall" or "open"
    tolerance: float    # degrees the aim may be off (estimated from the stand-in grid)
    anchor: Corner | None = None   # the aim point to use instead of the bare angles
    anchor_offset: float = math.inf  # degrees from the lineup's aim
    anchor_is_edge: bool = False   # a line, not a point: it fixes one direction only


def aim_tolerance(lineup) -> float:
    forgiveness = lineup.real_forgiveness or lineup.forgiveness
    return TOLERANCE_MIN + TOLERANCE_PER_FORGIVENESS * forgiveness


def best_anchor(view: View, tolerance: float, pitch: float, yaw: float) -> tuple[float, Corner | None, float, bool]:
    """The best aim point in the view: a corner, or else a point on an edge at half value; (value, anchor, offset, is_edge)."""
    strength = edges(view)
    best = (0.0, None, math.inf, False)
    for corner in corners(view, strength):
        offset = angle_between(pitch, yaw, corner.pitch, corner.yaw)
        value = corner.strength * closeness(offset, tolerance)
        if value > best[0]:
            best = (value, corner, offset, False)
    rows, cols = np.nonzero(strength > 0)
    if len(rows):
        offsets = np.hypot(view.pitch[rows] - pitch, (view.yaw[cols] - yaw) * math.cos(math.radians(pitch)))
        values = 0.5 * strength[rows, cols] * np.clip(1 - (offsets / tolerance) ** 2 / 4, 0, None)
        i = int(np.argmax(values))
        if values[i] > best[0]:
            r, c = rows[i], cols[i]
            kind = "sky" if strength[r, c] >= SKY_EDGE else "outline" if strength[r, c] >= OUTLINE_EDGE else "crease"
            best = (float(values[i]), Corner(float(view.pitch[r]), float(view.yaw[c]), float(strength[r, c]), kind),
                    float(offsets[i]), True)
    return best


def spot_kind(scene: Scene, feet: Vec3, spawns: list[Vec3]) -> str:
    """How exactly a player can find the spot again: "spawn", "corner", "wall" or "open"."""
    if any(math.hypot(feet[0] - s[0], feet[1] - s[1]) <= SPAWN_WITHIN and abs(feet[2] - s[2]) < 40 for s in spawns):
        return "spawn"
    angles = np.radians(np.arange(0, 360, 5))
    flat = np.stack([np.cos(angles), np.sin(angles), np.zeros_like(angles)], axis=1)
    # The hull is an axis-aligned square: it reaches farther along the diagonals.
    reach = HULL_HALF / np.maximum(np.abs(flat[:, 0]), np.abs(flat[:, 1])) + WALL_SLACK
    walls = []
    for height in (20.0, 45.0):
        hits = scene.cast(np.tile(np.array([feet[0], feet[1], feet[2] + height]), (len(flat), 1)), flat)
        touching = hits.distance <= reach
        walls += [math.degrees(math.atan2(n[1], n[0])) for n in hits.normal[touching]]
    if not walls:
        return "open"
    # Two walls facing the spot from directions at least 60 degrees apart make a corner.
    spread = max(abs((a - b + 180) % 360 - 180) for a in walls for b in walls)
    return "corner" if spread >= 60 else "wall"


def picture(view: View, pitch: float, yaw: float, tolerance: float, anchor: Corner | None,
            scale: int = 3) -> np.ndarray:
    """The view with its edges (red: sky, orange: outlines, yellow: creases), corners (green), the lineup's aim
    (red cross), its tolerance (white ring) and the chosen aim point (cyan), enlarged scale times."""
    strength = edges(view)
    rgb = shade(view).astype(np.float64)
    colour = np.where((strength >= SKY_EDGE)[..., None], [255, 40, 40],
                      np.where((strength >= OUTLINE_EDGE)[..., None], [255, 150, 0], [255, 230, 0]))
    alpha = np.clip(strength * 1.2, 0, 1)[..., None]
    rgb = (rgb * (1 - alpha) + colour * alpha).astype(np.uint8)
    rgb = np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)
    step = abs(view.pitch[1] - view.pitch[0])
    to_pixel = lambda p, y: ((p - view.pitch[0]) / step * scale + scale / 2, (view.yaw[0] - y) / step * scale + scale / 2)
    for corner in corners(view, strength):
        mark(rgb, *to_pixel(corner.pitch, corner.yaw), (40, 220, 40), 4)
    centre = to_pixel(pitch, yaw)
    radius = tolerance / step * scale
    for a in np.linspace(0, 2 * math.pi, 360):
        r, c = int(centre[0] + radius * math.sin(a)), int(centre[1] + radius * math.cos(a))
        if 0 <= r < rgb.shape[0] and 0 <= c < rgb.shape[1]:
            rgb[r, c] = (255, 255, 255)
    mark(rgb, *centre, (255, 0, 0), 10)
    if anchor:
        mark(rgb, *to_pixel(anchor.pitch, anchor.yaw), (0, 230, 255), 10)
    return rgb


def assess(scene: Scene, lineup, spawns: list[Vec3]) -> Orienteer:
    t = lineup.practice
    eye = (t.feet[0], t.feet[1], t.feet[2] + EYE_HEIGHT)
    tolerance = aim_tolerance(lineup)
    view = render(scene, eye, t.pitch, t.yaw, HALF_WIDTH, STEP)
    aim, anchor, offset, is_edge = best_anchor(view, tolerance, t.pitch, t.yaw)
    kind = spot_kind(scene, t.feet, spawns)
    spot = SPOT_SCORES[kind]
    return Orienteer(aim * spot, aim, spot, kind, tolerance, anchor, offset, is_edge)


def load_spawns(map_name: str, side: str) -> list[Vec3]:
    """The side's spawn points, from the cache of the server's GET /spawns (data/maps/<map>.spawns.json)."""
    path = MAPS_DIR / f"{map_name}.spawns.json"
    if not path.exists():
        return []
    return [tuple(s["pos"]) for s in json.loads(path.read_text())[side.lower()] if s.get("enabled", True)]


class HasOrienteer(Metric):
    """How well a player can repeat the lineup from what they see: an aim point within its aim tolerance and a
    spot they can find again (see the module docstring). Geometry only: aim points drawn on flat walls (texture
    marks) don't count, so a low value can still be a learnable lineup."""

    name = "orienteer"

    def __init__(self):
        self._maps: dict[tuple[str, str], tuple[Scene, list[Vec3]]] = {}
        self._assessed: dict[tuple, Orienteer] = {}

    def assess(self, lineup: Lineup, target: Target) -> Orienteer:
        t = lineup.practice
        key = (target.map, t.feet, t.pitch, t.yaw, lineup.forgiveness, lineup.real_forgiveness)
        if key not in self._assessed:
            if (target.map, target.side) not in self._maps:
                self._maps[target.map, target.side] = load_scene(target.map), load_spawns(target.map, target.side)
            scene, spawns = self._maps[target.map, target.side]
            self._assessed[key] = assess(scene, lineup, spawns)
        return self._assessed[key]

    def value(self, lineup: Lineup, target: Target) -> float:
        return self.assess(lineup, target).score


def describe(o: Orienteer, pitch: float, yaw: float) -> str:
    """Where to put the crosshair, in words: which aim point, how far from the lineup's aim and which way."""
    if o.anchor is None:
        return "no aim point within 2 degrees"
    a = o.anchor
    what = f"{'an edge' if o.anchor_is_edge else 'a corner'} ({a.kind})"
    side = "right" if a.yaw < yaw else "left"
    up = "up" if a.pitch < pitch else "down"
    across = abs(a.yaw - yaw) * math.cos(math.radians(pitch))
    return (f"{what} {o.anchor_offset:.2f} deg off ({across:.2f} {side}, {abs(a.pitch - pitch):.2f} {up}), "
            f"tolerance {o.tolerance:.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Orienteer score of every lineup in a results file, with pictures.")
    parser.add_argument("candidates", nargs="?", help="a *.candidates.json or *.picks.json (default: the latest)")
    parser.add_argument("--pictures", type=int, default=10, help="write pictures of this many best lineups")
    args = parser.parse_args()
    target = MIRAGE_WINDOW
    path = Path(args.candidates) if args.candidates else latest(target, "candidates")
    lineups = load(path)
    metric = HasOrienteer()
    rows = sorted(((metric.assess(l, target), l) for l in lineups), key=lambda r: -r[0].score)
    spots: dict[str, int] = {}
    for o, _ in rows:
        spots[o.spot_kind] = spots.get(o.spot_kind, 0) + 1
    good = sum(o.aim >= 0.5 for o, _ in rows)
    print(f"{len(rows)} lineups from {path.name}: spots {spots}; {good} with an aim point worth >= 0.5")
    out = RESULTS_DIR / f"{path.name.split('.')[0]}.orienteer"
    for n, (o, l) in enumerate(rows):
        t = l.practice
        line = (f"{o.score:.2f} = aim {o.aim:.2f} x spot {o.spot:.1f} ({o.spot_kind:6s})  {t.movement:7s} "
                f"from ({t.feet[0]:.0f}, {t.feet[1]:.0f}) aim ({t.pitch:.2f}, {t.yaw:.2f}): {describe(o, t.pitch, t.yaw)}")
        if n < args.pictures:
            eye = (t.feet[0], t.feet[1], t.feet[2] + EYE_HEIGHT)
            view = render(metric._maps[target.map, target.side][0], eye, t.pitch, t.yaw, HALF_WIDTH, STEP)
            file = out / f"{n + 1:03d}.png"
            write_png(file, picture(view, t.pitch, t.yaw, o.tolerance, o.anchor))
            line += f"  [{file.relative_to(RESULTS_DIR.parent.parent)}]"
        if n < 40:
            print(line)


if __name__ == "__main__":
    main()
