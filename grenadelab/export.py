"""Every found lineup as console commands, their spots on the map's radar, and a practice list.

    uv run python -m grenadelab.export [data/results/<run>.candidates.json ...]    # default: the newest
      -> data/results/<name>.lineups.txt   best first: how to throw, setpos/setang to paste into the console
         data/results/<name>.map.png       the radar with every spot, coloured by safety, the best ones numbered
         data/results/<name>.practice/     the best lineup of each of the best 30 positions, at least 256u apart
                                           (--practice N, --apart U): <map>-<target>-smokes.txt (hes, flashes) and a cfg each,
                                           gl_<target>_NN.cfg, for the game's cfg folder

setpos puts the feet at the spot (needs sv_cheats 1; a player's own getpos prints the eye, 64u higher). The radar
picture and where it lies in the world come from the game (tools/RadarDump -> data/maps/radar/).
"""

import argparse
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from grenadelab import molotovs
from grenadelab.he import mean_damages, warning_seconds
from grenadelab.lineups import HOW_TO_THROW, RESULTS_DIR, RUNS, Lineup, horizontal, latest, load
from grenadelab.nav import MAPS_DIR
from grenadelab.orienteer import describe
from grenadelab.rank import ORIENTEER, POSITION_APART, SPOT, best_per_position, scorer_for
from grenadelab.scoring import Score
from grenadelab.spot import describe_spot
from grenadelab.targets import FlashTarget, HETarget, MolotovTarget, Target, add_target_argument, get_target
from grenadelab.throws import Throw, default_model

# What a target's lineups are, for titles and file names: one, several, and the scorer (rank.py) that ranks them.
SMOKES = ("smoke", "smokes", "SCORER")
GRENADES = {FlashTarget: ("flash", "flashes", "FLASH_SCORER"), HETarget: ("HE", "HEs", "HE_SCORER"),
            MolotovTarget: ("molotov", "molotovs", "MOLOTOV_SCORER")}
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
                     f"+-{lineup.timing_window:.0f}u = +-{lineup.timing_window / default_model().forward_speed(t):.2f} s")
    o = ORIENTEER.assess(lineup, target)
    lines.append(f"    {horizontal(t.feet, target.pos):.0f}u from {target.name}, safety {score.parts['safety']:.2f}, "
                 f"aim forgiveness {lineup.real_forgiveness:.0%}; aim point: {describe(o, t.pitch, t.yaw)}")
    lines.append(f"    spot: {describe_spot(SPOT.assess(lineup, target))}")
    if isinstance(target, HETarget) and lineup.real_damage:
        lines.append(f"    damage to an enemy at the spots: {min(mean_damages(lineup)):.0f} on average "
                     f"({', '.join(f'{d:.0f}' for d in lineup.real_damage[0])}); they see it coming "
                     f"{warning_seconds(lineup, target):.2f} s before it goes off")
    if isinstance(target, MolotovTarget) and lineup.real_burns:
        lines.append(f"    the fire burns the spot that burns least {min(min(b) for b in lineup.real_burns):.1f} s "
                     f"({', '.join(f'{b:.1f}' for b in lineup.real_burns[0])}); they see it coming "
                     f"{molotovs.warning_seconds(lineup, target):.2f} s before it reaches them")
    return "\n".join(lines)


def practice(ranked: list[tuple[Lineup, Score]], target: Target, wanted: int, apart: float, out: Path) -> Path:
    """The best lineup of each of the wanted best positions (rank.best_per_position: at least apart units from each
    other) as a practice list, and a cfg per lineup that puts a player there and prints how to throw it (exec
    gl_<target>_NN). The list is what grenadelab.practice reads."""
    chosen = best_per_position(ranked, wanted, apart)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob(f"gl_{target.name}_*.cfg"):
        old.unlink()
    grenade, grenades, _ = GRENADES.get(type(target), SMOKES)
    title = f"{target.map.removeprefix('de_').capitalize()} - {grenades} for {target.name.capitalize()}"
    header = [f"{title}: the best lineup of each of the best {len(chosen)} positions (at least {apart:.0f}u apart), of "
              f"{len(ranked):,} lineups that bots threw and landed, {time.strftime('%d %b %Y')}.",
              "Needs a server with sv_cheats 1 (the GrenadeLab server has it). Paste the setpos line into the console, or "
              f"type exec gl_{target.name}_NN (e.g. exec gl_{target.name}_01): it puts you there and prints how to throw. "
              "setpos puts your feet on the spot. Run-up throws: the cfg puts you at the run-up start; go straight ahead "
              "and release at the spot.", ""]
    blocks = []
    for n, (lineup, score) in enumerate(chosen, 1):
        t = lineup.practice
        aim = describe(ORIENTEER.assess(lineup, target), t.pitch, t.yaw)
        spot = describe_spot(SPOT.assess(lineup, target))
        lines = [f"#{n:02d}  {HOW_TO_THROW[t.movement]}  (score {score.total:.2f}, {safety_band(score.parts['safety'])}, "
                 f"{horizontal(t.feet, target.pos):.0f}u from {target.name.capitalize()}, aim forgiveness "
                 f"{lineup.real_forgiveness:.0%})",
                 f"    {t.console()}"]
        cfg = [f"// GrenadeLab: {title} #{n:02d} (score {score.total:.2f})"]
        if t.movement == "wjump":
            lines.append(f"    W tap: about {t.speed:.0f} u/s forward at the jump (full running is 245), hits within "
                         f"+-{lineup.speed_window or 0:.0f} u/s")
        if t.movement in RUNS and lineup.run_up:
            start = Throw(lineup.run_up, t.pitch, t.yaw, t.movement)
            lines.append(f"    run-up start ({horizontal(lineup.run_up, t.feet):.0f}u back): {start.console()}; release "
                         f"+-{lineup.timing_window:.0f}u = +-{lineup.timing_window / default_model().forward_speed(t):.2f} s")
            cfg.append(start.console())
        else:
            cfg.append(t.console())
        lines += [f"    aim point: {aim}", f"    spot: {spot}"]
        blocks.append("\n".join(lines))
        cfg += [f'echo "#{n:02d} {target.name} {grenade}: {HOW_TO_THROW[t.movement]}"', f'echo "aim point: {aim}"',
                f'echo "spot: {spot}"']
        (out / f"gl_{target.name}_{n:02d}.cfg").write_text("\n".join(cfg) + "\n")
    listing = out / f"{target.map.removeprefix('de_')}-{target.name}-{grenades.lower()}.txt"
    listing.write_text("\n".join(header) + "\n" + "\n\n".join(blocks) + "\n")
    return listing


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
    # A smoke target: its hit radius; a flash or HE target: a small ring at each enemy.
    if isinstance(target, Target):
        rings = [(tx, ty, target.radius / radar.units_per_pixel * image.width / 1024)]
    else:
        rings = [(*to_pixel(e.pos if isinstance(target, FlashTarget) else e), 4 * ENLARGE) for e in target.enemies]
    for x, y, r in rings:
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
    parser.add_argument("--practice", type=int, default=30, metavar="N",
                        help="also a practice list of the best N positions, with a cfg each (0: none)")
    parser.add_argument("--apart", type=float, default=POSITION_APART,
                        help="how far apart (u) the practice list's positions are at least")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    sources = [Path(a) for a in args.candidates] or [latest(target, "candidates")]
    lineups = [l for source in sources for l in load(source)]
    scorer = scorer_for(target)
    ranked = sorted(((l, scorer.score(l, target)) for l in lineups), key=lambda r: -r[1].total)
    name = sources[0].name.split(".")[0] + ("-merged" if len(sources) > 1 else "")
    text = RESULTS_DIR / f"{name}.lineups.txt"
    grenade, _, scorer_name = GRENADES.get(type(target), SMOKES)
    header = [f"{len(ranked)} {target.map} {target.name} {grenade} lineups, best first (score: rank.{scorer_name}), "
              f"from {', '.join(s.name for s in sources)}.",
              "Paste the setpos/setang line into the console of a server with sv_cheats 1; it puts your feet on the "
              "spot. Then throw as described.", ""]
    text.write_text("\n".join(header) + "\n\n".join(entry(n, l, s, target) for n, (l, s) in enumerate(ranked, 1)) + "\n")
    picture = RESULTS_DIR / f"{name}.map.png"
    draw_map(ranked, target, load_radar(target.map), picture)
    print(f"{len(ranked)} lineups -> {text}\nmap -> {picture}")
    if args.practice:
        listing = practice(ranked, target, args.practice, args.apart, RESULTS_DIR / f"{name}.practice")
        print(f"practice list -> {listing} (with its cfgs)")


if __name__ == "__main__":
    main()
