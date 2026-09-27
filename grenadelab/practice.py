"""Practice feedback: watch a player's own smokes on the server and say how each differs from the lineup.

    uv run python -m grenadelab.practice data/results/<list>.txt     # a list written by export (or the best-30 list)

For every smoke a player throws, the plugin records what the game launched it with and where it came to rest
(GET /practice). The lineup meant is the one in the list whose launch - by the throw model, which matches the bots'
throws to 0.01u - starts closest to this one. Then, from the player's own launch:
  - where they stood (the release point, compared with the lineup's),
  - where they aimed (the launch direction without the player's own velocity, back through the lob correction),
  - their jump: how fast they rose when the smoke left the hand, 6 ticks after the release. A perfect jump-throw
    (jump and release in the same tick) rises at 227 u/s then; faster means the jump came after the release, slower
    that it came before - gravity takes 12.5 u/s off per tick (800 u/s^2 / 64), so the difference is the timing.
"""

import argparse
import json
import math
import re
import time
from pathlib import Path

from grenadelab.lineups import HOW_TO_THROW
from grenadelab.server import Server
from grenadelab.targets import add_target_argument, get_target
from grenadelab.throws import JUMPING, THROW_SPEED_LEFT_CLICK, Throw, default_model, lobbed_direction

# A lineup is the one meant if its release point is this close to the player's.
SAME_LINEUP = 120.0
TICK = 1 / 64


def read_list(path: Path) -> list[tuple[str, Throw]]:
    """(number, throw) for every lineup in a list written by grenadelab.export (or the best-30 list): the throw kind
    from its instructions, the release spot from its first setpos, the W speed from its "W tap" line."""
    found = []
    for block in re.split(r"\n(?=#\d+ )", path.read_text()):
        number = re.match(r"#(\d+)", block)
        spot = re.search(r"setpos (\S+) (\S+) (\S+); setang (\S+) (\S+) 0", block)
        movement = next((m for m, how in HOW_TO_THROW.items() if how in block.splitlines()[0]), None)
        if not (number and spot and movement):
            continue
        x, y, z, pitch, yaw = (float(v) for v in spot.groups())
        speed = re.search(r"W tap: \D*?(\d+(?:\.\d+)?) u/s", block)
        found.append((number.group(1), Throw((x, y, z), pitch, yaw, movement, float(speed.group(1)) if speed else None)))
    return found


def aim_of(direction) -> tuple[float, float]:
    """The view angles that throw along direction (the lob correction undone)."""
    yaw = math.degrees(math.atan2(direction[1], direction[0]))
    low, high = -89.0, 89.0  # pitch up is negative; the lobbed direction's height falls as pitch grows
    for _ in range(60):
        mid = (low + high) / 2
        if lobbed_direction(mid, yaw)[2] > direction[2]:
            low = mid
        else:
            high = mid
    return (low + high) / 2, yaw


def feedback(record: dict, lineups: list[tuple[str, Throw]], target) -> str:
    rest = record.get("rest")
    landed = (f"landed {target.distance(tuple(rest)):.0f}u from {target.name}"
              f" ({'HIT' if target.is_hit(tuple(rest)) else 'miss'}, height {rest[2] - target.pos[2]:+.0f}u)" if rest
              else f"didn't come to rest ({record['status']})")
    release, velocity, moving = record["release"], record["velocity"], record["playerVelocity"]
    model = default_model()
    best = min(lineups, key=lambda item: math.dist(item[1].launch()[0], release), default=None)
    if best is None or math.dist(best[1].launch()[0], release) > SAME_LINEUP:
        return f"{record['player']}: {landed}; no lineup in the list starts near here"
    n, lineup = best
    want_release, want_velocity = lineup.launch()
    # A player's throw is taken from what the game stashes at the release: the aim, the throw position, the player's
    # velocity - for a jump-throw always the same state, however the jump and release are timed (throw_model.json).
    # Bots have nothing stashed; they're given a jump that puts them in that state (ThrowModel.bot_jump).
    if record.get("stashed"):
        pitch, yaw = record["stashedAngles"][0], record["stashedAngles"][1]
        moving = record["stashedVelocity"]
    else:
        share = model.player_velocity_share
        own = [(v - share * m) / THROW_SPEED_LEFT_CLICK for v, m in zip(velocity, moving)]
        pitch, yaw = aim_of(own)
    lines = [f"#{n} {lineup.movement}: {landed}",
             f"   stood: release point {math.dist(release[:2], want_release[:2]):.1f}u across, "
             f"{release[2] - want_release[2]:+.1f}u in height from the lineup's",
             f"   aim: pitch {pitch - lineup.pitch:+.2f} deg, yaw {(yaw - lineup.yaw + 180) % 360 - 180:+.2f} deg off"]
    if lineup.movement in JUMPING:
        rising = moving[2]
        if abs(rising - model.jump_throw_speed) < 1:
            lines.append("   jump: a jump-throw, as it should be")
        elif rising <= 0:
            lines.append("   jump: no jump-throw - thrown standing (or falling)")
        else:
            lines.append(f"   jump: rising at {rising:.0f} u/s at the release, not the {model.jump_throw_speed:.0f} of a jump-throw")
    if lineup.movement in ("run", "runjump", "wjump"):
        forward = math.hypot(moving[0], moving[1])
        lines.append(f"   forward speed at the release: {forward:.0f} u/s (the lineup: "
                     f"{lineup.speed if lineup.speed is not None else model.run_speed:.0f})")
    lines.append(f"   launch vs the bot's: {math.dist(velocity, want_velocity):.1f} u/s apart")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("list", help="a lineup list written by grenadelab.export (or the best-30 list)")
    parser.add_argument("--raw", help="also append every throw's raw record to this file (JSON lines)")
    add_target_argument(parser)
    args = parser.parse_args()
    target = get_target(args.target)
    lineups = read_list(Path(args.list))
    server = Server()
    print(f"{len(lineups)} lineups from {args.list}; watching your smokes (Ctrl+C to stop)")
    server._request("GET", "/practice")  # start fresh
    while True:
        for record in server._request("GET", "/practice")["throws"]:
            print(feedback(record, lineups, target), flush=True)
            if args.raw:
                with open(args.raw, "a") as raw:
                    raw.write(json.dumps(record) + "\n")
        time.sleep(1)


if __name__ == "__main__":
    main()
