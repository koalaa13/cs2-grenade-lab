"""Where every player of a match stands: the spots each one holds most often, and a heat-map of their time.

    uv run python -m grenadelab.heatmap demos/match.dem [--top 5]
      -> data/heatmaps/<demo>/positions.txt           per player and side: the most common spots, best first, with
                                                       setpos/setang to stand there and look the way they looked
         data/heatmaps/<demo>/positions.json          the same, every spot, for other tools
         data/heatmaps/<demo>/<player>-<side>.png     the radar: where the player spent time alive, the top spots
                                                       numbered, an arrow the way they look most (maps with a radar)

A spot is somewhere a player stops: stays within HOLD_RADIUS of one place for at least MIN_HOLD seconds (holding
an angle, waiting for a push, planting). Running through doesn't make a spot, but it is in the heat. Stops closer
than SPOT_RADIUS (on the same floor) in different rounds are one spot, and the most common spots are the ones held
in the most rounds. Times are seconds since freeze time ended. The demo is read with demoparser2.
"""

import argparse
import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from demoparser2 import DemoParser
from PIL import Image, ImageDraw, ImageFont

from grenadelab.export import Radar, load_radar
from grenadelab.nav import MAPS_DIR
from grenadelab.throws import Vec3

HEATMAPS_DIR = Path(__file__).resolve().parent.parent / "data" / "heatmaps"
# CS2 demos record 64 ticks a second; every 16th is 4 samples a second.
TICKRATE = 64
SAMPLE_EVERY = 16
# A stop: the player stays within this distance (horizontal) of where they stand on average...
HOLD_RADIUS = 64.0
# ...for at least this long (s). A player walking (130 u/s) or crouch-walking leaves the radius well within it.
MIN_HOLD = 2.0
# Stops in different rounds are the same spot when their centres are this close horizontally...
SPOT_RADIUS = 96.0
# ...and this close in height, so Window and the mid floor under it stay apart.
FLOOR_HEIGHT = 64.0
# A view direction is every yaw within this many degrees of it.
FACING_WIDTH = 20.0
SIDES = {2: "T", 3: "CT"}
# The radar is drawn this many times its size, so numbers stay readable.
ENLARGE = 2
# The heat is the time spent at each point, blurred by this much (u).
HEAT_BLUR = 40.0


@dataclass(frozen=True)
class Round:
    number: int
    start: int  # tick freeze time ended
    end: int    # tick the round was decided (or the demo ended)


@dataclass
class Stop:
    round: int
    start: float  # s since freeze time ended
    end: float
    samples: pd.DataFrame  # the player's samples during the stop

    @property
    def centre(self) -> Vec3:
        return tuple(float(self.samples[c].median()) for c in ("X", "Y", "Z"))


@dataclass
class Spot:
    pos: Vec3            # median feet position while held
    radius: float        # 80% of the time the player stands within this distance of pos
    place: str           # the map's name for the place (CS2's callout), "" where it has none
    rounds: int          # rounds the player held it in
    share: float         # ... of the rounds they played on that side
    time: tuple[float, float]  # usually from .. to (s since freeze time ended): median arrival and leaving
    dwell: float         # seconds held per round it was held in
    facing: list[dict]   # where they look from it, most first: {"yaw", "pitch", "share"} (share of the time held)

    def console(self) -> str:
        """Commands that put a player on the spot looking the way the player looked most (sv_cheats 1)."""
        x, y, z = self.pos
        look = self.facing[0] if self.facing else {"yaw": 0.0, "pitch": 0.0}
        return f"setpos {x:.2f} {y:.2f} {z:.2f}; setang {look['pitch']:.2f} {look['yaw']:.2f} 0"


@dataclass
class Player:
    steamid: str
    name: str
    side: str
    rounds: int          # rounds played alive on this side
    spots: list[Spot]
    heat: np.ndarray     # (n, 3) every sample alive, for the picture


def rounds_of(ticks: np.ndarray, freeze: np.ndarray, warmup: np.ndarray, played: np.ndarray) -> list[Round]:
    """Every round of the match from the game's state at each tick (ticks ascending; freeze time, warmup, the
    count of rounds played): from freeze time ending (outside warmup) to the round being decided (the count goes
    up), freeze time starting again or the demo ending. Not from the round_end event: some demos (BLAST's) have
    none. A round whose start isn't in the demo is left out, and so are the rounds before a restart (the count
    going back)."""
    live = ~freeze & ~warmup
    starts = np.flatnonzero(live[1:] & ~live[:-1]) + 1
    restarts = np.flatnonzero(played[1:] < played[:-1]) + 1
    if len(restarts):
        starts = starts[starts >= restarts[-1]]
    rounds = []
    for start in starts:
        over = np.flatnonzero(~live[start:] | (played[start:] != played[start]))
        end = start + over[0] - 1 if len(over) else len(ticks) - 1
        rounds.append(Round(len(rounds) + 1, int(ticks[start]), int(ticks[end])))
    return rounds


def find_stops(times: np.ndarray, points: np.ndarray, radius: float = HOLD_RADIUS,
               min_time: float = MIN_HOLD) -> list[tuple[int, int]]:
    """(first, last) sample of every stretch where a player stays within radius of where they stand on average
    for at least min_time seconds. times ascending (s), points (n, 2) horizontal positions."""
    stops = []
    i = 0
    while i < len(times):
        j, total = i + 1, points[i].astype(float)
        while j < len(times) and math.dist(points[j], total / (j - i)) <= radius:
            total = total + points[j]
            j += 1
        if times[j - 1] - times[i] >= min_time:
            stops.append((i, j - 1))
            i = j
        else:
            i += 1
    return stops


def group_stops(stops: list[Stop], radius: float = SPOT_RADIUS, height: float = FLOOR_HEIGHT) -> list[list[Stop]]:
    """Stops at the same spot: longest first, each joins the first group whose first (longest) stop is within
    radius and height of it, else starts a group. Measuring from the first stop keeps a group from creeping along
    a corridor one stop at a time."""
    groups: list[list[Stop]] = []
    for stop in sorted(stops, key=lambda s: s.start - s.end):
        cx, cy, cz = stop.centre
        for group in groups:
            gx, gy, gz = group[0].centre
            if math.hypot(cx - gx, cy - gy) <= radius and abs(cz - gz) <= height:
                group.append(stop)
                break
        else:
            groups.append([stop])
    return groups


def facing(yaws: np.ndarray, pitches: np.ndarray, width: float = FACING_WIDTH, most: int = 3,
           least: float = 0.1) -> list[dict]:
    """The directions a player looks in most, up to `most` of them: the whole degree with the most yaws within width
    degrees of it, then the next among the rest while it is at least `least` of the time. Each is the mean of those
    yaws (on the circle: 179 and -179 are 2 apart) and their median pitch."""
    yaws = np.asarray(yaws, float) % 360
    degrees = np.floor(yaws).astype(int) % 360
    pitches = np.asarray(pitches, float)
    w = int(width)
    left = np.ones(len(yaws), bool)
    found = []
    while len(found) < most and left.any():
        counts = np.bincount(degrees[left], minlength=360)
        near = np.convolve(np.concatenate([counts[-w:], counts, counts[:w]]), np.ones(2 * w + 1), "valid")
        # The same whole degrees as counted, so the members are never fewer than the count (never none).
        members = left & (np.abs((degrees - int(near.argmax()) + 180) % 360 - 180) <= w)
        share = members.sum() / len(yaws)
        if share < least and found:
            break
        radians = np.radians(yaws[members])
        yaw = math.degrees(math.atan2(np.sin(radians).mean(), np.cos(radians).mean()))
        found.append({"yaw": round(yaw, 1), "pitch": round(float(np.median(pitches[members])), 1),
                      "share": round(float(share), 2)})
        left &= ~members
    return found


def spot_of(group: list[Stop], rounds_played: int) -> Spot:
    samples = pd.concat([s.samples for s in group])
    pos = tuple(round(float(samples[c].median()), 1) for c in ("X", "Y", "Z"))
    spread = np.hypot(samples["X"] - pos[0], samples["Y"] - pos[1])
    per_round: dict[int, list[Stop]] = {}
    for stop in group:
        per_round.setdefault(stop.round, []).append(stop)
    arrive = np.median([min(s.start for s in stops) for stops in per_round.values()])
    leave = np.median([max(s.end for s in stops) for stops in per_round.values()])
    dwell = sum(s.end - s.start for s in group) / len(per_round)
    places = samples["place"][samples["place"] != ""]
    return Spot(pos, round(float(np.percentile(spread, 80)), 1), places.mode()[0] if len(places) else "",
                len(per_round), round(len(per_round) / rounds_played, 2), (round(float(arrive), 1),
                round(float(leave), 1)), round(dwell, 1), facing(samples["yaw"], samples["pitch"]))


def stops_in(mine: pd.DataFrame) -> list[Stop]:
    """Every stop of one player's samples, round by round."""
    stops = []
    for number, life in mine.groupby("round"):
        life = life.sort_values("t")
        for first, last in find_stops(life["t"].to_numpy(), life[["X", "Y"]].to_numpy()):
            held = life.iloc[first:last + 1]
            stops.append(Stop(number, float(held["t"].iloc[0]), float(held["t"].iloc[-1]), held))
    return stops


def players_of(samples: pd.DataFrame) -> list[Player]:
    """Every player on every side they played: their spots, most common first (most rounds, then most time)."""
    players = []
    for (_, side), mine in samples.groupby(["player", "side"], sort=False):
        rounds_played = mine["round"].nunique()
        spots = [spot_of(g, rounds_played) for g in group_stops(stops_in(mine))]
        spots.sort(key=lambda s: (-s.rounds, -s.dwell * s.rounds))
        players.append(Player(str(mine["steamid"].iloc[0]), mine["name"].iloc[-1], side, rounds_played, spots,
                              mine[["X", "Y", "Z"]].to_numpy()))
    return sorted(players, key=lambda p: (p.side, p.name.lower()))


def read_demo(path: Path) -> tuple[str, list[Round], pd.DataFrame]:
    """The map, the rounds, and every living player SAMPLE_EVERY ticks of each round's live time: tick, round, t
    (s since freeze time ended), steamid, name, player (who: steamid, or a bot's name), side, X Y Z (feet), yaw,
    pitch, place."""
    parser = DemoParser(str(path))
    map_name = parser.parse_header()["map_name"]
    state = parser.parse_ticks(["is_freeze_period", "is_warmup_period", "total_rounds_played"])
    state = state.drop_duplicates("tick").sort_values("tick")
    rounds = rounds_of(state["tick"].to_numpy(), state["is_freeze_period"].fillna(True).to_numpy(bool),
                       state["is_warmup_period"].fillna(False).to_numpy(bool),
                       state["total_rounds_played"].fillna(0).to_numpy(int))
    wanted = {tick: r for r in rounds for tick in range(r.start, r.end + 1, SAMPLE_EVERY)}
    samples = parser.parse_ticks(["X", "Y", "Z", "yaw", "pitch", "is_alive", "team_num", "last_place_name"],
                                 ticks=sorted(wanted))
    samples = samples[samples["is_alive"] & samples["team_num"].isin(list(SIDES))].copy()
    samples["round"] = [wanted[t].number for t in samples["tick"]]
    samples["t"] = [(t - wanted[t].start) / TICKRATE for t in samples["tick"]]
    samples["side"] = samples["team_num"].map(SIDES)
    samples["place"] = samples["last_place_name"].fillna("")
    # Bots all have steamid 0: they're told apart by name.
    samples["player"] = [str(i) if i else f"BOT {n}" for i, n in zip(samples["steamid"], samples["name"])]
    return map_name, rounds, samples


def clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def looks(spot: Spot) -> str:
    return ", ".join(f"{f['yaw']:.0f}° ({f['share']:.0%})" for f in spot.facing)


def report(players: list[Player], map_name: str, rounds: list[Round], demo: Path, top: int) -> str:
    lines = [f"{demo.name}: {map_name}, {len(rounds)} rounds. Each player's {top} most common spots per side: places "
             f"they stopped for {MIN_HOLD:.0f}+ s, in how many of their rounds, usually from when to when (since "
             "freeze time), seconds held per round, the yaws they looked at. setpos/setang puts you there, looking "
             "the main way (sv_cheats 1).", ""]
    for p in players:
        lines.append(f"{p.name} ({p.steamid}) {p.side}: {p.rounds} rounds, {len(p.spots)} spots")
        for n, s in enumerate(p.spots[:top], 1):
            lines.append(f"  {n}. {s.place or '?':<16} {s.rounds}/{p.rounds} rounds  {clock(s.time[0])}-"
                         f"{clock(s.time[1])}  {s.dwell:4.0f} s  looks {looks(s)}")
            lines.append(f"     {s.console()}")
        lines.append("")
    return "\n".join(lines)


def heat_layer(points: np.ndarray, radar: Radar, size: int) -> Image.Image:
    """The time spent at each pixel, blurred and coloured from clear blue (little) to red (most)."""
    counts = np.zeros((size, size))
    px, py = radar.pixel(points[:, 0], points[:, 1], size)
    inside = (px >= 0) & (px < size) & (py >= 0) & (py < size)
    np.add.at(counts, (py[inside].astype(int), px[inside].astype(int)), 1)
    sigma = HEAT_BLUR / (radar.units_per_pixel * 1024 / size)
    kernel = np.exp(-0.5 * (np.arange(-3 * int(sigma), 3 * int(sigma) + 1) / sigma) ** 2)
    for axis in (0, 1):
        counts = np.apply_along_axis(lambda row: np.convolve(row, kernel, "same"), axis, counts)
    value = np.clip(counts / max(np.percentile(counts[counts > 0], 99.5), 1e-9), 0, 1) if counts.any() else counts
    stops = [0, 0.25, 0.5, 0.75, 1]
    rgba = np.stack([np.interp(value, stops, [0, 0, 120, 255, 255]), np.interp(value, stops, [80, 200, 255, 200, 40]),
                     np.interp(value, stops, [255, 255, 80, 0, 0]),
                     np.where(value > 0.02, np.interp(value, [0, 0.3, 1], [60, 170, 220]), 0)], axis=-1)
    return Image.fromarray(rgba.astype(np.uint8), "RGBA")


def draw(player: Player, radar: Radar, top: int, path: Path) -> None:
    base = Image.open(radar.picture).convert("RGBA")
    size = base.width * ENLARGE
    image = Image.blend(base.resize((size, size), Image.LANCZOS), Image.new("RGBA", (size, size), (0, 0, 0, 255)), 0.45)
    image.alpha_composite(heat_layer(player.heat, radar, base.width).resize((size, size), Image.BILINEAR))
    pen = ImageDraw.Draw(image, "RGBA")
    font = ImageFont.load_default(size=13 * ENLARGE)
    for n, spot in reversed(list(enumerate(player.spots[:top], 1))):
        x, y = radar.pixel(spot.pos[0], spot.pos[1], size)
        if spot.facing:
            yaw = math.radians(spot.facing[0]["yaw"])
            length = 22 * ENLARGE
            pen.line((x, y, x + length * math.cos(yaw), y - length * math.sin(yaw)), fill=(255, 255, 255, 255),
                     width=2 * ENLARGE)
        r = 7 * ENLARGE
        pen.ellipse((x - r, y - r, x + r, y + r), fill=(20, 20, 20, 230), outline=(255, 255, 255, 255), width=ENLARGE)
        pen.text((x, y), str(n), font=font, fill=(255, 255, 255, 255), anchor="mm")
    legend = [f"{player.name} {player.side}: {player.rounds} rounds, heat = time alive",
              *(f"{n}. {s.place or '?'} {s.rounds}/{player.rounds} rounds, {clock(s.time[0])}-{clock(s.time[1])}"
                for n, s in enumerate(player.spots[:top], 1))]
    pen.rectangle((8, 8, 8 + 300 * ENLARGE, 12 + 17 * ENLARGE * len(legend)), fill=(0, 0, 0, 170))
    for i, text in enumerate(legend):
        pen.text((14, 12 + 17 * ENLARGE * i), text, font=font, fill=(255, 255, 255, 255))
    image.convert("RGB").save(path)


def file_name(player: Player) -> str:
    name = re.sub(r"[^\w.-]+", "_", player.name).strip("_.") or player.steamid
    return f"{name}-{player.side}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("demo", type=Path, help="a CS2 .dem file")
    parser.add_argument("--top", type=int, default=5, help="spots per player and side in the text and pictures")
    args = parser.parse_args()
    map_name, rounds, samples = read_demo(args.demo)
    players = players_of(samples)
    out = HEATMAPS_DIR / args.demo.name.split(".")[0]
    out.mkdir(parents=True, exist_ok=True)
    (out / "positions.txt").write_text(report(players, map_name, rounds, args.demo, args.top))
    params = {"hold_radius": HOLD_RADIUS, "min_hold": MIN_HOLD, "spot_radius": SPOT_RADIUS,
              "floor_height": FLOOR_HEIGHT, "samples_per_second": TICKRATE / SAMPLE_EVERY}
    (out / "positions.json").write_text(json.dumps(
        {"demo": args.demo.name, "map": map_name, "rounds": len(rounds), "params": params,
         "players": [{"steamid": p.steamid, "name": p.name, "side": p.side, "rounds": p.rounds,
                      "spots": [asdict(s) for s in p.spots]} for p in players]}, indent=1, ensure_ascii=False) + "\n")
    pictures = ""
    if (MAPS_DIR / "radar" / f"{map_name}.txt").exists():
        radar = load_radar(map_name)
        for p in players:
            draw(p, radar, args.top, out / f"{file_name(p)}.png")
        pictures = f", {len(players)} pictures"
    else:
        pictures = f" (no radar for {map_name} in {MAPS_DIR / 'radar'}: no pictures)"
    print(f"{map_name}: {len(rounds)} rounds, {len(players)} players -> {out}/positions.txt, positions.json{pictures}")


if __name__ == "__main__":
    main()
