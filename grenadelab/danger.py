"""How dangerous a lineup's throw spot is: can an enemy be there, or see the thrower, by the time the smoke is
thrown? PositionSafety (1 - danger) is a scoring.Metric.

    uv run python -m grenadelab.danger [data/results/<run>.candidates.json]

Every time is counted from the end of freeze time, when both teams start moving:
  t_throw  the thrower runs from the nearest own spawn point to the spot along the nav mesh at FRIENDLY_SPEED,
           then takes SETUP_SECONDS to line the throw up. From a spawn point that's only the setup.
  t_enemy  the earliest an enemy can be in each nav area, from their spawn points at ENEMY_SPEED.
Two ways the thrower gets hurt, each turned into a danger from 0 to 1 by how much time is left (danger_of):
  territory  an enemy walks up to the spot: margin = t_enemy(spot) - t_throw.
  exposure   an enemy stands anywhere with a line of sight to the thrower's head or chest: the smallest
             margin over those places. Needs the map's geometry (grenadelab.geometry); without it only
             territory counts, which misses long sightlines (e.g. from Window across mid).
danger = the larger of the two.

Nav data comes from tools/NavDump (data/maps/<map>.navareas.json and .navgraph.json), spawn points from the
plugin's GET /spawns, cached in data/maps/<map>.spawns.json.
"""

import argparse
import heapq
import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Callable, Sequence

from grenadelab.lineups import Lineup, latest, load
from grenadelab.nav import INDEX_CELL, MAPS_DIR, _index
from grenadelab.scoring import Metric
from grenadelab.server import REPO
from grenadelab.targets import Target, add_target_argument, get_target
from grenadelab.throws import Vec3

# Running speeds (u/s). The thrower has the smoke out: 245, measured (docs/findings.md). The enemy is assumed
# to rotate with the knife out, the fastest a player runs (250): the worst case for the thrower.
FRIENDLY_SPEED = 245.0
ENEMY_SPEED = 250.0
# Climbing a ladder, roughly; Mirage has two, so it hardly matters.
LADDER_SPEED = 200.0
# From arriving at the spot to the smoke leaving the hand: settling on the exact position and aim of a
# practised lineup, and the throw itself (the smoke can be drawn on the way).
SETUP_SECONDS = 3.0
# An enemy is only harmless if it's at least this far (in time) from being able to hurt the thrower when the
# throw happens: the thrower doesn't vanish at the release, and 2 s at 250 u/s is 500u, about one corner.
NEEDED_MARGIN = 2.0
# How uncertain those times are: players leave spawn late, stop to clear corners or carry slower weapons. The
# danger goes from 0.5 at the needed margin to 0.12 with 3 s more and 0.02 with 6 s more.
MARGIN_SCALE = 1.5
# Enemy places that can't pass this danger aren't checked for a line of sight.
MIN_DANGER = 0.01
# Eye 64.06u above the feet (measured, docs/findings.md); the chest is a target too.
EYE_HEIGHT = 64.06
CHEST_HEIGHT = 40.0
# Where an enemy may stand in an area: its centre and its corners pulled in this far towards the centre
# (big open areas see differently from different sides).
CORNER_INSET = 16.0
# How far below or above an area's floor a point may be to count as standing on it.
FLOOR_TOLERANCE = 40.0
# A spot just outside every area (areas stop 16u short of walls) belongs to the nearest one this close.
NEAREST_AREA_WITHIN = 64.0
# Areas no walkable path leads to (box tops, ledges: 124 of Mirage's 2544) are climbed onto from a lower area
# at most a crouch-jump below (~66u in CS2) and this close, taking JUMP_SECONDS.
JUMP_HEIGHT = 66.0
JUMP_REACH = 64.0
JUMP_SECONDS = 0.6

# visible_many(origins, targets): for each pair, whether the straight line between them is unobstructed.
VisibleMany = Callable[[Sequence[Vec3], Sequence[Vec3]], Sequence[bool]]


def danger_of(margin: float) -> float:
    """Danger from how much time (s) is left before an enemy can hurt the thrower: 0.5 at NEEDED_MARGIN, towards
    1 when the enemy is there first, towards 0 with seconds to spare. A logistic, because the times are rough."""
    x = (NEEDED_MARGIN - margin) / MARGIN_SCALE
    return 1.0 / (1.0 + math.exp(-x)) if x > -60 else 0.0


@dataclass
class Crossing:
    """One way from an area into the next: leave at entry (in the first area), arrive at exit (in the next), with
    seconds on top of the running. Walking over a shared edge enters and exits at the same point; a ladder is
    entered at one end and climbed at LADDER_SPEED."""
    source: int
    to: int
    entry: Vec3
    exit: Vec3
    seconds: float = 0.0


@dataclass
class NavGraph:
    """Nav areas (standing hull) and the crossings between them. Paths run in straight lines from crossing to
    crossing through each (convex) area: going through area centres instead made paths ~10-20% longer than a
    player runs (T spawn to top mid: 4225u through centres and edge midpoints, 3788u centre to centre)."""
    corners: list[list[Vec3]]
    centres: list[Vec3]
    crossings: list[Crossing]
    leaving: list[list[int]]   # per area: its crossings out
    entering: list[list[int]]  # per area: the crossings into it


def crossing_point(p: Vec3, q: Vec3, towards: Vec3) -> Vec3:
    """Where the edge p-q is crossed into the next area: its point nearest that area's centre (one edge can
    border several areas; this picks the part next to the right one)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    length2 = dx * dx + dy * dy
    t = 0.5 if length2 == 0 else max(0.0, min(1.0, ((towards[0] - p[0]) * dx + (towards[1] - p[1]) * dy) / length2))
    return tuple(p[i] + (q[i] - p[i]) * t for i in range(3))


def build_graph(areas: list[dict], graph: dict) -> NavGraph:
    """From NavDump's areas (id, corners) and graph (per area id: connections per polygon edge; ladders)."""
    index = {a["id"]: n for n, a in enumerate(areas)}
    corners = [[tuple(c) for c in a["corners"]] for a in areas]
    centres = [tuple(sum(c[i] for c in cs) / len(cs) for i in range(3)) for cs in corners]
    crossings = []
    for area in graph["areas"]:
        a = index[area["id"]]
        cs = corners[a]
        for e, neighbours in enumerate(area["connections"]):
            # Connections are stored per edge of the polygon: across corners[e] -> corners[e + 1]. One-way:
            # a drop from a ledge has no way back up.
            for other in neighbours:
                b = index[other]
                point = crossing_point(cs[e], cs[(e + 1) % len(cs)], centres[b])
                crossings.append(Crossing(a, b, point, point))
    for ladder in graph.get("ladders", []):
        climb = ladder["length"] / LADDER_SPEED
        bottom, top = tuple(ladder["bottom"]), tuple(ladder["top"])
        for b in ladder["bottomAreas"]:
            for t in ladder["topAreas"]:
                if b in index and t in index:
                    crossings.append(Crossing(index[b], index[t], bottom, top, climb))
                    crossings.append(Crossing(index[t], index[b], top, bottom, climb))
    leaving: list[list[int]] = [[] for _ in areas]
    entering: list[list[int]] = [[] for _ in areas]
    for n, c in enumerate(crossings):
        leaving[c.source].append(n)
        entering[c.to].append(n)
    return NavGraph(corners, centres, crossings, leaving, entering)


@cache
def load_graph(map_name: str) -> NavGraph:
    areas = json.loads((MAPS_DIR / f"{map_name}.navareas.json").read_text())["areas"]
    graph_file = MAPS_DIR / f"{map_name}.navgraph.json"
    if not graph_file.exists():
        raise SystemExit(f"no {graph_file.relative_to(REPO)}: dotnet run --project tools/NavDump -- "
                         f"data/maps/{map_name}.nav data/maps/{map_name}.navareas.json {graph_file.relative_to(REPO)}")
    return build_graph(areas, json.loads(graph_file.read_text()))


def floor_in(corners: list[Vec3], x: float, y: float) -> float | None:
    """The area's floor height at (x, y) if the point is inside the (convex) polygon."""
    a = corners[0]
    for b, c in zip(corners[1:], corners[2:]):
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if det == 0:
            continue
        u = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
        v = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
        if u >= -1e-6 and v >= -1e-6 and u + v <= 1 + 1e-6:
            return u * a[2] + v * b[2] + (1 - u - v) * c[2]
    return None


def area_at(graph: NavGraph, point: Vec3, candidates: Sequence[int] | None = None) -> int | None:
    """The area a player standing at point is on: the one under it whose floor is closest in height, else the
    nearest area within NEAREST_AREA_WITHIN (spots can be a little off the mesh)."""
    x, y, z = point
    pool = range(len(graph.corners)) if candidates is None else candidates
    under = [(abs(h - z), n) for n in pool if (h := floor_in(graph.corners[n], x, y)) is not None and abs(h - z) <= FLOOR_TOLERANCE]
    if under:
        return min(under)[1]
    near = [(d, n) for n in range(len(graph.corners)) if abs(graph.centres[n][2] - z) <= FLOOR_TOLERANCE
            and (d := distance_outside(graph.corners[n], x, y)) <= NEAREST_AREA_WITHIN]
    return min(near)[1] if near else None


def nearest_on_edge(corners: list[Vec3], x: float, y: float) -> Vec3:
    """The point of the polygon's outline closest to (x, y) horizontally, at the floor height there."""
    best, point = math.inf, corners[0]
    for p, q in zip(corners, corners[1:] + corners[:1]):
        dx, dy = q[0] - p[0], q[1] - p[1]
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - p[0]) * dx + (y - p[1]) * dy) / length2))
        d = math.hypot(x - p[0] - t * dx, y - p[1] - t * dy)
        if d < best:
            best, point = d, tuple(p[i] + (q[i] - p[i]) * t for i in range(3))
    return point


def distance_outside(corners: list[Vec3], x: float, y: float) -> float:
    """Horizontal distance from (x, y) to the nearest edge of the polygon."""
    edge = nearest_on_edge(corners, x, y)
    return math.hypot(edge[0] - x, edge[1] - y)


class Reach:
    """When one team can first be anywhere, running at speed from its starting points: Dijkstra over the
    crossings (arrival time at each crossing's exit), then a straight line to the point inside its area."""

    def __init__(self, graph: NavGraph, starts: Sequence[tuple[int, Vec3]], speed: float):
        self.graph, self.starts, self.speed = graph, list(starts), speed
        self.times = [math.inf] * len(graph.crossings)
        heap = []
        for area, point in self.starts:
            for n in graph.leaving[area]:
                c = graph.crossings[n]
                t = math.dist(point, c.entry) / speed + c.seconds
                if t < self.times[n]:
                    self.times[n] = t
                    heap.append((t, n))
        heapq.heapify(heap)
        while heap:
            t, n = heapq.heappop(heap)
            if t > self.times[n]:
                continue
            here = graph.crossings[n]
            for m in graph.leaving[here.to]:
                c = graph.crossings[m]
                arrival = t + math.dist(here.exit, c.entry) / speed + c.seconds
                if arrival < self.times[m]:
                    self.times[m] = arrival
                    heapq.heappush(heap, (arrival, m))

    def at(self, area: int, point: Vec3) -> float:
        """Earliest time (s) anyone of the team can stand at point, in area."""
        best = min((math.dist(s, point) / self.speed for a, s in self.starts if a == area), default=math.inf)
        for n in self.graph.entering[area]:
            best = min(best, self.times[n] + math.dist(self.graph.crossings[n].exit, point) / self.speed)
        return best


@dataclass
class Assessment:
    area: int | None
    t_arrive: float      # the thrower reaches the spot
    t_throw: float       # the smoke leaves the hand
    t_enemy: float       # the earliest an enemy can stand on the spot
    territory: float     # danger of an enemy walking up to the spot
    exposure: float | None  # danger of an enemy seeing the thrower; None without map geometry
    seen_from: Vec3 | None  # the enemy place behind the exposure (feet)
    seen_margin: float | None  # how many seconds after the throw an enemy can be there (negative: before)
    climbed: bool = False  # no walkable path leads there: the thrower climbs up from a lower area

    @property
    def danger(self) -> float:
        return max(self.territory, self.exposure or 0.0)

    @property
    def safety(self) -> float:
        return 1.0 - self.danger

    def explain(self) -> str:
        if self.area is None:
            return "not on the walkable map"
        if self.t_arrive == math.inf:
            return "no way up there on the nav mesh (not even a crouch-jump)"
        climb = ", climbing up" if self.climbed else ""
        text = (f"thrown at {self.t_throw:4.1f}s (arrives {self.t_arrive:4.1f}s{climb}); an enemy can stand here at "
                f"{self.t_enemy:4.1f}s (danger {self.territory:.2f})")
        if self.exposure is None:
            return text + "; line of sight not checked"
        if self.seen_from is None:
            return text + "; no enemy can see the spot in time"
        x, y, z = self.seen_from
        when = f"{-self.seen_margin:.1f}s before" if self.seen_margin < 0 else f"{self.seen_margin:.1f}s after"
        return text + f"; seen from ({x:.0f}, {y:.0f}, {z:.0f}) {when} the throw (danger {self.exposure:.2f})"


class DangerModel:
    """Travel times of both teams on one map, and (optionally) line of sight, to assess throw spots."""

    def __init__(self, graph: NavGraph, own_spawns: Sequence[Vec3], enemy_spawns: Sequence[Vec3],
                 visible_many: VisibleMany | None = None, index: dict[tuple[int, int], list[int]] | None = None):
        """index: grid cell (INDEX_CELL) -> areas over it, to find a spot's area quickly (nav._index)."""
        self.graph = graph
        self.index = index
        self.own = Reach(graph, self._starts(own_spawns), FRIENDLY_SPEED)
        self.enemy = Reach(graph, self._starts(enemy_spawns), ENEMY_SPEED)
        # When an enemy can first stand in each area (at its centre): which areas can matter at all.
        self.enemy_areas = [self.enemy.at(a, c) for a, c in enumerate(graph.centres)]
        self.visible_many = visible_many
        self._cache: dict[tuple[int, int, int], Assessment] = {}

    def _starts(self, spawns: Sequence[Vec3]) -> list[tuple[int, Vec3]]:
        """Spawn points on the floor of their areas (the entities sit ~20u above it)."""
        starts = []
        for x, y, z in spawns:
            area = area_at(self.graph, (x, y, z))
            if area is not None:
                floor = floor_in(self.graph.corners[area], x, y)
                starts.append((area, (x, y, self.graph.centres[area][2] if floor is None else floor)))
        return starts

    def assess(self, feet: Vec3) -> Assessment:
        key = tuple(round(v) for v in feet)
        if key not in self._cache:
            self._cache[key] = self._assess(feet)
        return self._cache[key]

    def _assess(self, feet: Vec3) -> Assessment:
        cell = (math.floor(feet[0] / INDEX_CELL), math.floor(feet[1] / INDEX_CELL))
        area = area_at(self.graph, feet, self.index.get(cell, []) if self.index is not None else None)
        if area is None:
            return Assessment(None, math.inf, math.inf, math.inf, 1.0, None, None, None)
        t_arrive = self.own.at(area, feet)
        climbed = t_arrive == math.inf
        if climbed:
            t_arrive = self.climb(self.own, feet)
        if t_arrive == math.inf:
            # Nobody gets there on the nav mesh (a boost spot?): no timing to judge, so no credit for safety.
            return Assessment(area, math.inf, math.inf, math.inf, 1.0, None, None, None, climbed)
        t_throw = t_arrive + SETUP_SECONDS
        t_enemy = self.enemy.at(area, feet)
        if t_enemy == math.inf:
            t_enemy = self.climb(self.enemy, feet)
        territory = danger_of(t_enemy - t_throw)
        exposure, seen_from, seen_margin = self._exposure(feet, t_throw) if self.visible_many else (None, None, None)
        return Assessment(area, t_arrive, t_throw, t_enemy, territory, exposure, seen_from, seen_margin, climbed)

    def climb(self, reach: Reach, feet: Vec3) -> float:
        """Time to a spot no walkable path leads to: from the nearest point of a lower area within a crouch-jump."""
        best = math.inf
        for n, corners in enumerate(self.graph.corners):
            edge = nearest_on_edge(corners, feet[0], feet[1])
            if 0 < feet[2] - edge[2] <= JUMP_HEIGHT and math.hypot(edge[0] - feet[0], edge[1] - feet[1]) <= JUMP_REACH:
                best = min(best, reach.at(n, edge) + math.dist(edge[:2], feet[:2]) / reach.speed + JUMP_SECONDS)
        return best

    def _exposure(self, feet: Vec3, t_throw: float) -> tuple[float, Vec3 | None, float | None]:
        """The worst danger over every place an enemy can stand in time with a line of sight to the thrower."""
        head = (feet[0], feet[1], feet[2] + EYE_HEIGHT)
        chest = (feet[0], feet[1], feet[2] + CHEST_HEIGHT)
        places: list[tuple[float, Vec3]] = []  # (margin, feet of an enemy standing there)
        for area, t in enumerate(self.enemy_areas):
            # A place in the area is at most a few seconds off its centre; skip areas that are far too late.
            if danger_of(t - t_throw - 2 * MARGIN_SCALE) < MIN_DANGER:
                continue
            for place in self._places(area):
                places.append((self.enemy.at(area, place) - t_throw, place))
        if not places:
            return 0.0, None, None
        origins = [(p[0], p[1], p[2] + EYE_HEIGHT) for _, p in places for _ in (0, 1)]
        targets = [head, chest] * len(places)
        visible = self.visible_many(origins, targets)
        seen = [places[i // 2] for i, v in enumerate(visible) if v]
        if not seen:
            return 0.0, None, None
        margin, place = min(seen)
        return danger_of(margin), place, margin

    def _places(self, area: int) -> list[Vec3]:
        centre = self.graph.centres[area]
        places = [centre]
        for c in self.graph.corners[area]:
            d = math.dist(c[:2], centre[:2])
            f = max(0.0, 1.0 - CORNER_INSET / d) if d else 0.0
            places.append(tuple(centre[i] + (c[i] - centre[i]) * f for i in range(3)))
        return places


def line_of_sight(map_name: str) -> tuple[VisibleMany | None, str]:
    """The map geometry's visibility test (grenadelab.geometry), or None and why there's none."""
    try:
        from grenadelab import geometry
        import numpy as np
        scene = geometry.load_scene(map_name)
    except (ImportError, OSError, AttributeError, ValueError) as error:
        return None, f"line of sight off ({type(error).__name__}: {error})"

    def visible_many(origins: Sequence[Vec3], targets: Sequence[Vec3]) -> Sequence[bool]:
        return [bool(v) for v in scene.visible_many(np.asarray(origins, dtype=float), np.asarray(targets, dtype=float))]
    return visible_many, "line of sight from grenadelab.geometry"


def load_spawns(map_name: str) -> dict[str, list[Vec3]]:
    """Spawn points by side ("t", "ct"), from the cache of the plugin's GET /spawns (fetched once if missing, from a
    server on that map: another map's spawns would be cached as this one's)."""
    path = MAPS_DIR / f"{map_name}.spawns.json"
    if not path.exists():
        from grenadelab.server import Server
        server = Server()
        if (on := server.map_name()) != map_name:
            raise SystemExit(f"{path.name} is missing and the server is on {on}, not {map_name}: "
                             f"uv run python -m grenadelab.maps prepare {map_name}")
        path.write_text(json.dumps(server.spawns(), indent=1))
    spawns = json.loads(path.read_text())
    return {side: [tuple(s["pos"]) for s in points if s.get("enabled", True)] for side, points in spawns.items()}


def load_model(map_name: str, side: str, use_geometry: bool = True) -> tuple[DangerModel, str]:
    """The danger model for throwing as side ("T" or "CT") on a map, and how exposure is handled."""
    spawns = load_spawns(map_name)
    own, enemy = ("t", "ct") if side.upper() == "T" else ("ct", "t")
    visible_many, how = line_of_sight(map_name) if use_geometry else (None, "line of sight off")
    # The nav module's spatial index lists the areas over each grid cell, from the same areas file.
    return DangerModel(load_graph(map_name), spawns[own], spawns[enemy], visible_many, _index(map_name)), how


class PositionSafety(Metric):
    """1 - danger of the throw spot (see the module docstring): 1 when no enemy can reach or see the thrower
    before the throw, 0 when one is there first."""

    name = "safety"

    def __init__(self, use_geometry: bool = True):
        self.use_geometry = use_geometry
        self._models: dict[tuple[str, str], DangerModel] = {}
        self.how = ""

    def model(self, target: Target) -> DangerModel:
        key = (target.map, target.side)
        if key not in self._models:
            self._models[key], self.how = load_model(target.map, target.side, self.use_geometry)
        return self._models[key]

    def value(self, lineup: Lineup, target: Target) -> float:
        return self.model(target).assess(lineup.practice.feet).safety


def main() -> None:
    parser = argparse.ArgumentParser(description="Safety of every lineup in a results file.")
    parser.add_argument("candidates", nargs="?", help="a *.candidates.json (default: the target's newest)")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    path = Path(args.candidates) if args.candidates else latest(target, "candidates")
    lineups = load(path)
    metric = PositionSafety()
    model = metric.model(target)
    print(f"{len(lineups)} lineups from {path.name}; {metric.how}")
    rows = sorted(((model.assess(l.practice.feet), l) for l in lineups), key=lambda r: -r[0].safety)
    for a, l in rows:
        t = l.practice
        speed = f" {t.speed:.1f}u/s" if t.movement == "wjump" else ""
        print(f"  safety {a.safety:.2f}  {t.movement}{speed:9s} ({t.feet[0]:6.0f}, {t.feet[1]:6.0f}, {t.feet[2]:5.0f})  {a.explain()}")
    bands = [sum(lo <= a.safety < hi for a, _ in rows) for lo, hi in ((0.9, 1.01), (0.5, 0.9), (0.0, 0.5))]
    print(f"safety >= 0.9: {bands[0]}, 0.5-0.9: {bands[1]}, < 0.5: {bands[2]}")


if __name__ == "__main__":
    main()
