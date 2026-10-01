"""Every found lineup as console commands, and their spots on the map's radar.

    uv run python -m grenadelab.export [data/results/<run>.candidates.json ...]    # default: the newest
      -> data/results/<name>.lineups.txt   best first: how to throw, setpos/setang to paste into the console
         data/results/<name>.map.png       the radar with every spot, coloured by safety, the best ones numbered

setpos puts the feet at the spot (needs sv_cheats 1; a player's own getpos prints the eye, 64u higher). The radar
picture and where it lies in the world come from the game (tools/RadarDump -> data/maps/radar/).
"""

import argparse
import math
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from grenadelab.he import mean_damages, warning_seconds
from grenadelab.lineups import HOW_TO_THROW, RESULTS_DIR, RUNS, Lineup, horizontal, latest, load
from grenadelab.nav import MAPS_DIR
from grenadelab.orienteer import describe
from grenadelab.rank import ORIENTEER, SPOT, scorer_for
from grenadelab.scoring import Score
from grenadelab.spot import describe_spot
from grenadelab.targets import Target, add_target_argument, get_target
from grenadelab.throws import Throw, default_model

# The best spots get their best lineup's number on the map.
LABELLED = 25
SAFE, RISKY = 0.9, 0.1
COLOURS = {"safe": (70, 220, 100), "risky": (250, 200, 40), "dangerous": (235, 70, 70)}
# The radar is drawn this many times its size, so markers and numbers stay readable.
ENLARGE = 2


@dataclass
class Radar:
    picture: Path
    x0: float              # world position of the picture's left edge
    y0: float              # ... and top edge
    units_per_pixel: float  # at 1024 px wide, as the overview file gives it

    def pixel(self, x: float, y: float, width: int) -> tuple[float, float]:
        per = self.units_per_pixel * 1024 / width
        return (x - self.x0) / per, (self.y0 - y) / per


def load_radar(map_name: str) -> Radar:
    text = (MAPS_DIR / "radar" / f"{map_name}.txt").read_text()
    value = lambda key: float(re.search(rf'"{key}"\s+"([-\d.]+)"', text).group(1))
    return Radar(MAPS_DIR / "radar" / f"{map_name}_radar_psd.png", value("pos_x"), value("pos_y"), value("scale"))


def safety_band(safety: float) -> str:
    return "safe" if safety >= SAFE else "risky" if safety >= RISKY else "dangerous"


def entry(n: int, lineup: Lineup, score: Score, target: Target) -> str:
    """One lineup: how to throw it and the console commands that put a player there."""
    t = lineup.practice
    lines = [f"#{n}  score {score.total:.2f}  {t.movement}: {HOW_TO_THROW[t.movement]}",
             f"    {t.console()}"]
    if t.movement == "wjump":
        lines.append(f"    W tap: forward speed {t.speed:.0f} u/s at the jump (full running is 245), "
                     f"hits within +-{lineup.speed_window or 0:.0f} u/s")
    if t.movement in RUNS and lineup.run_up:
        start = Throw(lineup.run_up, t.pitch, t.yaw, t.movement)
        lines.append(f"    run-up start ({horizontal(lineup.run_up, t.feet):.0f}u back): {start.console()}; release "
                     f"+-{lineup.timing_window:.0f}u = +-{lineup.timing_window / default_model().run_speed:.2f} s")
    o = ORIENTEER.assess(lineup, target)
    lines.append(f"    {horizontal(t.feet, target.pos):.0f}u from {target.name}, safety {score.parts['safety']:.2f}, "
                 f"aim forgiveness {lineup.real_forgiveness:.0%}; aim point: {describe(o, t.pitch, t.yaw)}")
    lines.append(f"    spot: {describe_spot(SPOT.assess(lineup, target))}")
    if target.grenade == "he" and lineup.real_damage:
        lines.append(f"    damage to an enemy at the spots: {min(mean_damages(lineup)):.0f} on average "
                     f"({', '.join(f'{d:.0f}' for d in lineup.real_damage[0])}); they see it coming "
                     f"{warning_seconds(lineup, target):.2f} s before it goes off")
    return "\n".join(lines)


def draw_map(ranked: list[tuple[Lineup, Score]], target: Target, radar: Radar, path: Path) -> None:
    base = Image.open(radar.picture).convert("RGB")
    size = (base.width * ENLARGE, base.height * ENLARGE)
    image = Image.blend(base.resize(size, Image.LANCZOS), Image.new("RGB", size, (0, 0, 0)), 0.35)
    pen = ImageDraw.Draw(image, "RGBA")
    font = ImageFont.load_default(size=13 * ENLARGE)
    to_pixel = lambda p: radar.pixel(p[0], p[1], image.width)

    # One marker per spot: the safest band among its lineups, bigger with more lineups there.
    spots: dict[tuple, dict] = {}
    for n, (lineup, score) in enumerate(ranked, 1):
        feet = lineup.practice.feet
        spot = spots.setdefault((round(feet[0]), round(feet[1]), round(feet[2] / 32)),
                                {"feet": feet, "count": 0, "safety": 0.0, "first": n})
        spot["count"] += 1
        spot["safety"] = max(spot["safety"], score.parts["safety"])
    order = sorted(spots.values(), key=lambda s: s["safety"])  # safe ones drawn last, on top
    for spot in order:
        x, y = to_pixel(spot["feet"])
        r = (3 + 1.5 * math.log2(spot["count"])) * ENLARGE
        pen.ellipse((x - r, y - r, x + r, y + r), fill=COLOURS[safety_band(spot["safety"])] + (230,),
                    outline=(0, 0, 0, 255), width=ENLARGE)

    tx, ty = to_pixel(target.pos)
    ring = target.radius / radar.units_per_pixel * image.width / 1024
    # An HE target's enemy spots get a small ring each; a smoke target its hit radius.
    for x, y in [to_pixel(e) for e in target.enemies] or [(tx, ty)]:
        r = ring if not target.enemies else 4 * ENLARGE
        pen.ellipse((x - r, y - r, x + r, y + r), outline=(90, 170, 255, 255), width=2 * ENLARGE)

    # The best spots: their best lineup's number (as in the .lineups.txt), and a faint line to the target.
    best = sorted(spots.values(), key=lambda s: s["first"])[:LABELLED]
    for spot in best:
        x, y = to_pixel(spot["feet"])
        pen.line((x, y, tx, ty), fill=(255, 255, 255, 50), width=ENLARGE)
    # Labels go right, left, above or below their marker, wherever they don't cover another label.
    taken: list[tuple[float, float, float, float]] = []
    overlaps = lambda a, b: a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
    for spot in best:
        x, y = to_pixel(spot["feet"])
        label = str(spot["first"])
        w, h = pen.textbbox((0, 0), label, font=font)[2:]
        for dx, dy in ((6 * ENLARGE, -h / 2), (-6 * ENLARGE - w, -h / 2), (-w / 2, -6 * ENLARGE - h), (-w / 2, 6 * ENLARGE)):
            box = (x + dx - 2, y + dy - 2, x + dx + w + 2, y + dy + h + 2)
            if not any(overlaps(box, other) for other in taken):
                taken.append(box)
                pen.text((x + dx, y + dy), label, font=font, fill=(255, 255, 255, 255), stroke_width=ENLARGE + 1,
                         stroke_fill=(0, 0, 0, 255))
                break

    counts = {band: sum(safety_band(s["safety"]) == band for s in spots.values()) for band in COLOURS}
    legend = [f"{target.map} {target.name}: {len(ranked)} lineups from {len(spots)} spots",
              *(f"{band}: {counts[band]} spots" for band in COLOURS),
              "numbers: best lineups (see .lineups.txt); blue ring: the target"]
    pen.rectangle((8, 8, 8 + 330 * ENLARGE, 12 + 17 * ENLARGE * len(legend)), fill=(0, 0, 0, 170))
    for i, text in enumerate(legend):
        colour = COLOURS.get(text.split(":")[0], (255, 255, 255))
        pen.text((14, 12 + 17 * ENLARGE * i), text, font=font, fill=colour + (255,))
    image.save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("candidates", nargs="*", help="*.candidates.json files (default: the target's newest)")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    sources = [Path(a) for a in args.candidates] or [latest(target, "candidates")]
    lineups = [l for source in sources for l in load(source)]
    scorer = scorer_for(target)
    ranked = sorted(((l, scorer.score(l, target)) for l in lineups), key=lambda r: -r[1].total)
    name = sources[0].name.split(".")[0] + ("-merged" if len(sources) > 1 else "")
    text = RESULTS_DIR / f"{name}.lineups.txt"
    grenade, scorer_name = ("HE", "rank.HE_SCORER") if target.grenade == "he" else ("smoke", "rank.SCORER")
    header = [f"{len(ranked)} {target.map} {target.name} {grenade} lineups, best first (score: {scorer_name}), from "
              f"{', '.join(s.name for s in sources)}.",
              "Paste the setpos/setang line into the console of a server with sv_cheats 1; it puts your feet on the "
              "spot. Then throw as described.", ""]
    text.write_text("\n".join(header) + "\n\n".join(entry(n, l, s, target) for n, (l, s) in enumerate(ranked, 1)) + "\n")
    picture = RESULTS_DIR / f"{name}.map.png"
    draw_map(ranked, target, load_radar(target.map), picture)
    print(f"{len(ranked)} lineups -> {text}\nmap -> {picture}")


if __name__ == "__main__":
    main()
