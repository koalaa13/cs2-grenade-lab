"""Targets from demos: where the throwing side (T by default) really smokes, and where its enemies really hold.

    uv run python -m grenadelab.targets from-demos demos/*.dem [--side T] [--top 3] [--during 0 40]
      -> data/heatmaps/<map>-<side>-targets/suggestions.txt   every suggestion, best first, with setpos/setang
         data/heatmaps/<map>-<side>-targets/suggestions.json  the same, for other tools
         data/heatmaps/<map>-<side>-targets/suggestions.png   the radar, the suggestions numbered (maps with a radar)
         grenadelab/targets.json      the top N of each kind seen in MIN_ROUNDS+ rounds, replacing the ones this
                                      command wrote before for that map and side (hand-made targets are never touched)

Demos of several maps are fine: each map gets its own. Several demos of one map count together: a spot held in more
rounds over all of them ranks higher. Five kinds of target, from two things in the demos:

  smoke-landing  where the throwing side's smokes popped (the smokegrenade_detonate event: a smoke pops where it comes
                 to rest), grouped like held spots, most rounds first
  and the enemies' held spots (grenadelab.heatmap's stops, of every enemy player in every demo, grouped as one list):
  flash          the enemy on the spot, looking the way they looked most from it
  he             the enemy somewhere on the spot: its middle and the farthest stops on it (up to HE_SPOTS)
  smoke-on       the smoke resting on the spot itself
  smoke-front    the smoke resting in front of it, on the floor along the way they look (front_of)

Each target is named after the game's place there (CS2's callout, e.g. snipers-nest-flash) and its note says where
it comes from: the kind, the demos, in how many rounds and when in the round. --during FROM TO keeps only what
happened then (seconds since freeze time ended): spots held, and smokes popped, in that time.

Positions are the game's own: a held spot is where the enemy's feet were, a landing where the smokes popped (they pop
once at rest). Only the smoke in front of a held spot is worked out: without the map's nav mesh
(data/maps/<map>.navareas.json) there are no smoke-front targets, without its built scene (geometry's cache: this
never builds one) the one in front isn't checked for being in view, and without a radar there's no picture.
"""

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from demoparser2 import DemoParser
from PIL import Image, ImageDraw, ImageFont

from grenadelab.export import Radar, load_radar
from grenadelab.heatmap import (FACING_WIDTH, FLOOR_HEIGHT, HEATMAPS_DIR, HOLD_RADIUS, SPOT_RADIUS, TICKRATE, Spot,
                                Stop, clock, group_stops, read_demo, spot_of, stops_in)
from grenadelab.nav import MAPS_DIR, STEP_HEIGHT, floor_heights
from grenadelab.targets import TARGETS_FILE, Enemy, FlashTarget, HETarget, Target, _read, row_of, write_rows
from grenadelab.throws import Vec3

KINDS = ("smoke-landing", "smoke-front", "smoke-on", "flash", "he")
# What the rows this command writes carry, so the next run replaces them and never a hand-made one.
SOURCE = "demos"
# A target needs to have been seen in at least this many rounds: one round's smoke or stop can be a one-off.
MIN_ROUNDS = 2
# A spot the enemies leave before the throwing side's grenades can get anywhere is no target (CTs stand in their spawn
# while they buy, 0:02-0:04 into the round): held spots left (median) before the earliest EARLIEST_SHARE of the
# side's smokes in the demos pop are dropped.
EARLIEST_SHARE = 0.05
# An HE target's spots: the held spot's middle, then up to HE_SPOTS - 1 of its stops' centres, farthest first, each
# more than HOLD_RADIUS from those already chosen (a spot held from one place is one point).
HE_SPOTS = 3
# The smoke in front of a held spot rests on the floor along the way the enemy looks most from it: the nearest floor
# between AHEAD_MIN and AHEAD_MAX that they see. Nearer than a smoke cloud's radius it would be on them (that is
# smoke-on); beyond AHEAD_MAX the cloud covers less than the +-FACING_WIDTH around that way that count as one way of
# looking (asin(SMOKE_CLOUD / distance) < 20 degrees: ~421u).
SMOKE_CLOUD = 144.0  # u: CS:GO's smoke radius, taken for CS2's cloud on open floor (not measured here)
AHEAD_MIN = SMOKE_CLOUD
AHEAD_MAX = SMOKE_CLOUD / math.sin(math.radians(FACING_WIDTH))
AHEAD_STEP = 16.0
EYE = 64.0
# A smoke resting on the floor is in view if this much above the floor is: its cloud rises from there.
SEEN_ABOVE = 16.0
# The radar is drawn this many times its size, so numbers stay readable; colours of the kinds on it.
ENLARGE = 2
COLOURS = {"held": (255, 255, 255), "smoke-landing": (90, 200, 255), "smoke-front": (255, 200, 60)}


@dataclass
class Demo:
    path: Path
    map: str
    rounds: int
    samples: pd.DataFrame  # heatmap.read_demo's, rounds numbered on from the demos before
    smokes: pd.DataFrame   # every smoke that popped in a round: X Y Z, side (of the thrower), round, t


@dataclass
class Landing:
    """Smokes of the throwing side that popped at the same place."""
    pos: Vec3                  # median of where they popped
    spread: float              # 80% of them popped within this distance of pos
    place: str
    rounds: int
    share: float               # ... of the rounds in the demos
    time: tuple[float, float]  # the middle half of when they popped (s since freeze time ended)
    smokes: int


@dataclass
class Held:
    """A spot the enemies hold (any of them, in any demo), and what is made of it."""
    spot: Spot
    he: list[Vec3]                                    # where an enemy on it stands, for an HE
    front: Vec3 | None = None                         # the smoke in front of it, if there is floor in view
    names: dict[str, str] = field(default_factory=dict)  # kind -> the target written for it


def read(path: Path, first_round: int = 0) -> Demo:
    """A demo's players and smokes, its rounds numbered from first_round + 1."""
    map_name, rounds, samples = read_demo(path)
    samples["round"] += first_round
    events = DemoParser(str(path)).parse_event("smokegrenade_detonate", player=["team_num"])
    smokes = []
    for e in events.itertuples() if len(events) else []:
        r = next((r for r in rounds if r.start <= e.tick <= r.end), None)
        side = {2: "T", 3: "CT"}.get(e.user_team_num)
        if r and side:
            smokes.append({"X": e.x, "Y": e.y, "Z": e.z, "side": side, "round": r.number + first_round,
                           "t": (e.tick - r.start) / TICKRATE})
    return Demo(path, map_name, len(rounds), samples, pd.DataFrame(smokes, columns=["X", "Y", "Z", "side", "round", "t"]))


def read_all(paths: list[Path]) -> dict[str, list[Demo]]:
    """The demos by map, each map's rounds numbered on from one demo to the next."""
    maps: dict[str, list[Demo]] = {}
    for path in paths:
        header = DemoParser(str(path)).parse_header()["map_name"]
        before = maps.get(header, [])
        maps.setdefault(header, []).append(read(path, sum(d.rounds for d in before)))
    return maps


def overlaps(start: float, end: float, during: tuple[float, float] | None) -> bool:
    return during is None or (start <= during[1] and end >= during[0])


def group_landings(points: np.ndarray, radius: float = SPOT_RADIUS, height: float = FLOOR_HEIGHT) -> list[np.ndarray]:
    """Smokes that popped at the same place, as index arrays into points (n, 3): the smoke with the most others within
    radius (and height) makes a group with them, then the same among the rest - so a group is centred where the
    smokes are densest, not on whichever came first."""
    p = np.asarray(points, float).reshape(-1, 3)
    near = (np.hypot(p[:, None, 0] - p[None, :, 0], p[:, None, 1] - p[None, :, 1]) <= radius) & \
           (np.abs(p[:, None, 2] - p[None, :, 2]) <= height)
    left = np.ones(len(p), bool)
    groups = []
    while left.any():
        seed = int(np.where(left, (near & left).sum(axis=1), -1).argmax())
        members = near[seed] & left
        groups.append(np.flatnonzero(members))
        left &= ~members
    return groups


def landings(smokes: pd.DataFrame, samples: pd.DataFrame, side: str, rounds: int,
             during: tuple[float, float] | None = None) -> list[Landing]:
    """Where side's smokes popped, grouped, most rounds first (then most smokes)."""
    mine = smokes[(smokes["side"] == side) & np.array([overlaps(t, t, during) for t in smokes["t"]], bool)]
    points = mine[["X", "Y", "Z"]].to_numpy(float)
    found = []
    for group in group_landings(points):
        members = mine.iloc[group]
        pos = tuple(round(float(members[c].median()), 1) for c in ("X", "Y", "Z"))
        spread = np.hypot(members["X"] - pos[0], members["Y"] - pos[1])
        played = members["round"].nunique()
        found.append(Landing(pos, round(float(np.percentile(spread, 80)), 1), place_at(samples, pos), played,
                             round(played / rounds, 2), (round(float(members["t"].quantile(0.25)), 1),
                             round(float(members["t"].quantile(0.75)), 1)), len(members)))
    return sorted(found, key=lambda g: (-g.rounds, -g.smokes))


def place_at(samples: pd.DataFrame, pos: Vec3) -> str:
    """The game's name for the place at pos: that of the nearest sample of a living player on the same floor (the nav
    mesh's places aren't in our export, but every sample says where its player was)."""
    named = samples[(samples["place"] != "") & (np.abs(samples["Z"] - pos[2]) <= FLOOR_HEIGHT)]
    if not len(named):
        named = samples[samples["place"] != ""]
    if not len(named):
        return ""
    distance = np.hypot(named["X"] - pos[0], named["Y"] - pos[1])
    return str(named["place"].iloc[int(np.argmin(distance.to_numpy()))])


def held_spots(samples: pd.DataFrame, side: str, during: tuple[float, float] | None = None) -> list[Held]:
    """The spots side holds: the stops of all its players in all the demos, grouped as heatmap groups one player's,
    most rounds first (then most time)."""
    mine = samples[samples["side"] == side]
    stops = [s for _, player in mine.groupby("player", sort=False) for s in stops_in(player)
             if overlaps(s.start, s.end, during)]
    rounds = mine["round"].nunique()
    found = [Held(spot_of(g, rounds), he_spots(g)) for g in group_stops(stops)]
    return sorted(found, key=lambda h: (-h.spot.rounds, -h.spot.dwell * h.spot.rounds))


def he_spots(group: list[Stop], count: int = HE_SPOTS) -> list[Vec3]:
    """Where an enemy on a held spot stands: its middle, then the stops' centres farthest from those chosen, while more
    than HOLD_RADIUS away from all of them."""
    samples = pd.concat([s.samples for s in group])
    chosen = [tuple(round(float(samples[c].median()), 1) for c in ("X", "Y", "Z"))]
    centres = [tuple(round(v, 1) for v in s.centre) for s in group]
    while len(chosen) < count and centres:
        far = max(centres, key=lambda c: min(math.dist(c[:2], k[:2]) for k in chosen))
        if min(math.dist(far[:2], k[:2]) for k in chosen) <= HOLD_RADIUS:
            break
        chosen.append(far)
    return chosen


def front_of(spot: Spot, floors, seen=None) -> Vec3 | None:
    """Where a smoke in front of a held spot rests: along the way the enemy looks most from it, the nearest floor
    between AHEAD_MIN and AHEAD_MAX away that they see (seen(eye, point) - None: not checked) - of the floors there
    (floors(x, y): heights), the one nearest the spot's own height first. None where there is no such floor."""
    if not spot.facing:
        return None
    x, y, z = spot.pos
    yaw = math.radians(spot.facing[0]["yaw"])
    eye = (x, y, z + EYE)
    for step in range(int((AHEAD_MAX - AHEAD_MIN) // AHEAD_STEP) + 1):
        d = AHEAD_MIN + step * AHEAD_STEP
        px, py = x + d * math.cos(yaw), y + d * math.sin(yaw)
        for h in sorted(floors(px, py), key=lambda h: abs(h - z)):
            # Without the geometry only the spot's own floor (a step up or down) is sure to be in view.
            if seen(eye, (px, py, h + SEEN_ABOVE)) if seen else abs(h - z) <= STEP_HEIGHT:
                return round(px, 1), round(py, 1), round(h, 1)
    return None


def slug(place: str) -> str:
    """A target name from a place: SnipersNest -> snipers-nest, CTSpawn -> ct-spawn, BombsiteA -> bombsite-a."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "-", place)
    return re.sub(r"[^a-z0-9]+", "-", words.lower()).strip("-") or "spot"


class Names:
    """Target names: the place, numbered from the second landing or held spot at the same place on (ct-spawn-2), then
    the kind - so the targets of one held spot share their start (ct-spawn-2-flash, ct-spawn-2-he) - and -by-ct for CT
    throws (T is the default everywhere). A name that is taken (hand-made) gets -demo on the end."""

    def __init__(self, taken: set[str], side: str = "T"):
        self.taken = set(taken)
        self.side = side
        self.bases: dict[tuple, str] = {}
        self.counts: Counter = Counter()

    def __call__(self, key: tuple, place: str, kind: str) -> str:
        """The name of the target of this kind for key (("landing" or "held", which one))."""
        if key not in self.bases:
            self.counts[key[0], slug(place)] += 1
            n = self.counts[key[0], slug(place)]
            self.bases[key] = slug(place) if n == 1 else f"{slug(place)}-{n}"
        name = f"{self.bases[key]}-{kind}" + ("" if self.side == "T" else f"-by-{self.side.lower()}")
        while name in self.taken:
            name += "-demo"
        self.taken.add(name)
        return name


def from_where(demos: list[Demo]) -> str:
    names = ", ".join(d.path.name for d in demos)
    return f"{len(demos)} demos: {names}" if len(demos) > 1 else names


def landing_note(g: Landing, side: str, rounds: int, where: str) -> str:
    return (f"from demos (smoke-landing): {side} smokes popped here in {g.rounds} of {rounds} rounds ({g.smokes} "
            f"smokes, 80% within {g.spread:.0f}u), {clock(g.time[0])}-{clock(g.time[1])} into the round; {where}")


def held_note(kind: str, h: Held, enemy: str, rounds: int, where: str) -> str:
    s = h.spot
    looks = f", looking {s.facing[0]['yaw']:.0f}° ({s.facing[0]['share']:.0%} of the time)" if s.facing else ""
    what = {"flash": "the enemy there, looking the way they looked most",
            "he": f"the enemy on it ({len(h.he)} spot{'s' if len(h.he) > 1 else ''})",
            "smoke-on": "the smoke resting on it",
            "smoke-front": f"the smoke resting {math.dist(s.pos[:2], (h.front or s.pos)[:2]):.0f}u in front of it, "
                           "along the way they look"}[kind]
    return (f"from demos ({kind}): {what}; {enemy} held {s.place or 'this spot'} in {s.rounds} of {rounds} rounds, "
            f"usually {clock(s.time[0])}-{clock(s.time[1])}, {s.dwell:.0f} s per round{looks}; {where}")


def earliest_grenade(smokes: pd.DataFrame, side: str) -> float:
    """When the side's grenades start getting anywhere (s since freeze time ended): the earliest EARLIEST_SHARE of its
    smokes pop by then; 0 without smokes."""
    times = smokes.loc[smokes["side"] == side, "t"]
    return float(times.quantile(EARLIEST_SHARE)) if len(times) else 0.0


def scene_cache(map_name: str) -> Path | None:
    """The map's scene cache that geometry.load_scene would read, if it is built and up to date. Only a built one is
    used here: building it from the export takes far more memory than reading demos (Inferno's textured export is
    806 MB), so that is left to grenadelab.geometry."""
    textured = MAPS_DIR / f"{map_name}_textured" / f"{map_name}.glb"
    glb, cache = ((textured, MAPS_DIR / f"{map_name}.textured.npz") if textured.exists()
                  else (MAPS_DIR / f"{map_name}.glb", MAPS_DIR / f"{map_name}.scene.npz"))
    fresh = glb.exists() and cache.exists() and cache.stat().st_mtime >= glb.stat().st_mtime
    return cache if fresh else None


def suggest(demos: list[Demo], side: str = "T", during: tuple[float, float] | None = None,
            log=print) -> tuple[list[Landing], list[Held], int]:
    """A map's smoke landings and held enemy spots (with their HE spots and smokes in front), and the number of rounds
    they're out of."""
    map_name = demos[0].map
    enemy = "CT" if side == "T" else "T"
    samples = pd.concat([d.samples for d in demos], ignore_index=True)
    smokes = pd.concat([d.smokes for d in demos], ignore_index=True)
    rounds = sum(d.rounds for d in demos)
    found = landings(smokes, samples, side, rounds, during)
    held = held_spots(samples, enemy, during)
    earliest = earliest_grenade(smokes, side)
    gone = [h for h in held if h.spot.time[1] < earliest]
    held = [h for h in held if h.spot.time[1] >= earliest]
    if gone:
        log(f"{len(gone)} {enemy} spots left out: they leave them before {clock(earliest)}, when the first {side} smokes "
            "pop")
    if (MAPS_DIR / f"{map_name}.navareas.json").exists():
        floors = lambda x, y: floor_heights(map_name, x, y)
        seen = None
        if scene_cache(map_name):
            from grenadelab import geometry
            seen = geometry.load_scene(map_name).visible
        else:
            log(f"no built scene for {map_name} (tools/MapDump, then grenadelab.geometry builds its cache): smokes in "
                "front are on the spot's own floor by the nav mesh, not checked for being in view")
        for h in held:
            h.front = front_of(h.spot, floors, seen)
    else:
        log(f"no nav mesh for {map_name} (data/maps/{map_name}.navareas.json, tools/NavDump): no smoke-front targets")
    return found, held, rounds


def targets_of(map_name: str, side: str, found: list[Landing], held: list[Held], rounds: int, where: str, top: int,
               names: Names) -> list[dict]:
    """The top rows of each kind (seen in MIN_ROUNDS+ rounds) for the targets file, named (names) as they're chosen."""
    enemy = "CT" if side == "T" else "T"
    rows = []
    for g in [g for g in found if g.rounds >= MIN_ROUNDS][:top]:
        target = Target(map_name, names(("landing", id(g)), g.place, "smoke-landing"), g.pos, 60.0, side=side)
        rows.append(row_of(target, landing_note(g, side, rounds, where)))
    common = [h for h in held if h.spot.rounds >= MIN_ROUNDS]
    for kind in KINDS[1:]:
        chosen = [h for h in common if kind != "smoke-front" or h.front][:top]
        for h in chosen:
            s = h.spot
            name = h.names[kind] = names(("held", id(h)), s.place, kind)
            if kind == "smoke-front":
                target = Target(map_name, name, h.front, 60.0, side=side)
            elif kind == "smoke-on":
                target = Target(map_name, name, s.pos, 60.0, side=side)
            elif kind == "flash":
                look = s.facing[0] if s.facing else {"pitch": 0.0, "yaw": 0.0}
                target = FlashTarget(map_name, name, (Enemy(s.pos, look["pitch"], look["yaw"]),), side)
            else:
                target = HETarget(map_name, name, tuple(h.he), side)
            rows.append(row_of(target, held_note(kind, h, enemy, rounds, where)))
    return [{**r, "source": SOURCE} for r in rows]


def generated(row: dict, map_name: str, side: str) -> bool:
    """Whether this command wrote the row, for the map and side."""
    return row.get("source") == SOURCE and row["map"] == map_name and row.get("side", "T") == side


def replace_generated(map_name: str, side: str, rows: list[dict], path: Path = TARGETS_FILE) -> None:
    """Write rows into the targets file in place of the ones this command wrote before for the map and side."""
    write_rows([r for r in _read(path) if not generated(r, map_name, side)] + rows, path)


def report(map_name: str, side: str, found: list[Landing], held: list[Held], rounds: int, where: str) -> str:
    enemy = "CT" if side == "T" else "T"
    lines = [f"{map_name}, targets for {side} from {where}, {rounds} rounds. Written to targets.json: the names after "
             f"'->' (the top of each kind seen in {MIN_ROUNDS}+ rounds).", "",
             f"Smoke landings: where {side} smokes popped, most rounds first (rounds, smokes, 80% within, the middle "
             "half of when).", ""]
    for n, g in enumerate(found, 1):
        x, y, z = g.pos
        lines.append(f"  L{n}. {g.place or '?':<16} {g.rounds}/{rounds} rounds  {g.smokes} smokes  {g.spread:4.0f}u  "
                     f"{clock(g.time[0])}-{clock(g.time[1])}  setpos {x:.0f} {y:.0f} {z:.0f}")
    lines += ["", f"{enemy} held spots, most rounds first (rounds, usually from when to when, seconds per round, the "
              "way they look most). Each makes a flash, an HE, a smoke on it and a smoke in front of it.", ""]
    for n, h in enumerate(held, 1):
        s = h.spot
        looks = f"looks {s.facing[0]['yaw']:.0f}° ({s.facing[0]['share']:.0%})" if s.facing else ""
        lines.append(f"  H{n}. {s.place or '?':<16} {s.rounds}/{rounds} rounds  {clock(s.time[0])}-{clock(s.time[1])}"
                     f"  {s.dwell:4.0f} s  {looks}  {s.console()}")
        if h.front:
            lines.append(f"       in front: setpos {h.front[0]:.0f} {h.front[1]:.0f} {h.front[2]:.0f}")
        if h.names:
            lines.append(f"       -> {', '.join(h.names.values())}")
    return "\n".join(lines) + "\n"


def draw(found: list[Landing], held: list[Held], radar: Radar, title: str, path: Path, show: int = 15) -> None:
    """The radar with the best `show` landings (L) and held spots (H, an arrow the way they look, a line to the smoke
    in front of it)."""
    base = Image.open(radar.picture).convert("RGBA")
    size = base.width * ENLARGE
    image = Image.blend(base.resize((size, size), Image.LANCZOS), Image.new("RGBA", (size, size), (0, 0, 0, 255)), 0.45)
    pen = ImageDraw.Draw(image, "RGBA")
    font = ImageFont.load_default(size=11 * ENLARGE)
    r = 9 * ENLARGE
    for n, h in reversed(list(enumerate(held[:show], 1))):
        x, y = radar.pixel(h.spot.pos[0], h.spot.pos[1], size)
        if h.front:
            fx, fy = radar.pixel(h.front[0], h.front[1], size)
            pen.line((x, y, fx, fy), fill=COLOURS["smoke-front"] + (200,), width=ENLARGE)
            pen.ellipse((fx - r / 2, fy - r / 2, fx + r / 2, fy + r / 2), fill=COLOURS["smoke-front"] + (230,))
        if h.spot.facing:
            yaw = math.radians(h.spot.facing[0]["yaw"])
            pen.line((x, y, x + 2.5 * r * math.cos(yaw), y - 2.5 * r * math.sin(yaw)), fill=(255, 255, 255, 255),
                     width=ENLARGE)
        pen.ellipse((x - r, y - r, x + r, y + r), fill=(20, 20, 20, 230), outline=COLOURS["held"] + (255,), width=ENLARGE)
        pen.text((x, y), f"H{n}", font=font, fill=(255, 255, 255, 255), anchor="mm")
    for n, g in reversed(list(enumerate(found[:show], 1))):
        x, y = radar.pixel(g.pos[0], g.pos[1], size)
        pen.rectangle((x - r, y - r, x + r, y + r), fill=(10, 40, 70, 230), outline=COLOURS["smoke-landing"] + (255,),
                      width=ENLARGE)
        pen.text((x, y), f"L{n}", font=font, fill=(255, 255, 255, 255), anchor="mm")
    legend = [title, "L: smoke landings (blue squares)", "H: held enemy spots, arrow: the way they look",
              "yellow dot: the smoke in front of a held spot"]
    pen.rectangle((8, 8, 8 + 330 * ENLARGE, 12 + 15 * ENLARGE * len(legend)), fill=(0, 0, 0, 170))
    for i, text in enumerate(legend):
        pen.text((14, 12 + 15 * ENLARGE * i), text, font=font, fill=(255, 255, 255, 255))
    image.convert("RGB").save(path)


def run(paths: list[Path], side: str = "T", top: int = 3, during: tuple[float, float] | None = None) -> None:
    """Targets from the demos at paths, for each map in them (the command from-demos of grenadelab.targets)."""
    for map_name, demos in read_all(paths).items():
        where = from_where(demos)
        found, held, rounds = suggest(demos, side, during)
        out = HEATMAPS_DIR / f"{map_name}-{side}-targets"
        out.mkdir(parents=True, exist_ok=True)
        taken = {r["name"] for r in _read() if r["map"] == map_name and not generated(r, map_name, side)}
        rows = targets_of(map_name, side, found, held, rounds, where, top, Names(taken, side))
        if top:
            replace_generated(map_name, side, rows)
        (out / "suggestions.txt").write_text(report(map_name, side, found, held, rounds, where))
        (out / "suggestions.json").write_text(json.dumps(
            {"map": map_name, "side": side, "demos": [d.path.name for d in demos], "rounds": rounds,
             "during": during, "landings": [asdict(g) for g in found],
             "held": [{**asdict(h.spot), "he": h.he, "front": h.front, "targets": h.names}
                      for h in held]}, indent=1, ensure_ascii=False) + "\n")
        if (MAPS_DIR / "radar" / f"{map_name}.txt").exists():
            title = f"{map_name}: targets for {side}, {rounds} rounds"
            draw(found, held, load_radar(map_name), title, out / "suggestions.png")
            picture = ", suggestions.png"
        else:
            picture = f" (no radar for {map_name} in {MAPS_DIR / 'radar'}: no picture)"
        print(f"{map_name}: {len(found)} smoke landings, {len(held)} held {'CT' if side == 'T' else 'T'} spots "
              f"from {rounds} rounds -> {out}/suggestions.txt, suggestions.json{picture}; {len(rows)} targets written "
              f"to {TARGETS_FILE.name}")
