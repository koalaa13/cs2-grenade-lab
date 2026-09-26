"""Have a bot really throw found lineups and compare with our throw model.

    uv run python -m grenadelab.botcheck [--method pin|buttons] [--only N]

For each lineup of the latest search result, a bot stands at the spot, looks along the
lineup and throws a real smoke. The game computes the release point and velocity itself,
so comparing them with Throw.launch() shows whether our throw model still matches CS2.
"""

import argparse
import json
import math
from pathlib import Path

from grenadelab.server import REPO, Server
from grenadelab.targets import MIRAGE_WINDOW
from grenadelab.throws import Throw


def latest_result(target_name: str) -> Path:
    files = sorted((REPO / "data" / "results").glob(f"*-{target_name}-*.json"))
    if not files:
        raise SystemExit("no search results yet - run: uv run python -m grenadelab.search")
    return files[-1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--method", choices=["pin", "buttons"], default="pin")
    parser.add_argument("--only", type=int, help="check only lineup number N (1-based)")
    args = parser.parse_args()

    target = MIRAGE_WINDOW
    source = latest_result(target.name)
    lineups = json.loads(source.read_text())
    print(f"lineups from {source.relative_to(REPO)}, method {args.method}\n")

    server = Server()
    for n, lineup in enumerate(lineups, 1):
        if args.only and n != args.only:
            continue
        throw = Throw(tuple(lineup["throw"]["feet"]), lineup["throw"]["pitch"], lineup["throw"]["yaw"])
        result = server.bot_throw(throw.feet, throw.pitch, throw.yaw, args.method)
        print(f"{n}. {throw.console()}")
        print(f"   status: {result['status']}")
        for line in result["diagnostics"]:
            print(f"   {line}")
        if result["release"] is None:
            continue
        model_pos, model_vel = throw.launch()
        pitch, yaw = implied_angles(result["velocity"])
        print(f"   angles   game used ({pitch:7.2f}, {yaw:7.2f})  requested ({throw.pitch:7.2f}, {throw.yaw:7.2f})")
        print(f"   release  game {fmt(result['release'])}  model {fmt(model_pos)}  diff {math.dist(result['release'], model_pos):.2f}u")
        print(f"   velocity game {fmt(result['velocity'])}  model {fmt(model_vel)}  diff {math.dist(result['velocity'], model_vel):.2f}u/s")
        if result["rest"]:
            rest = tuple(result["rest"])
            print(f"   rest     game {fmt(rest)}  stand-in {fmt(lineup['rest'])}  "
                  f"target miss {target.distance(rest):.0f}u -> {'HIT' if target.is_hit(rest) else 'MISS'}, bounces {result['bounces']}")
        print()


def implied_angles(velocity) -> tuple[float, float]:
    """The view angles a throw had, worked back from its launch velocity by inverting
    the lob correction in Throw.launch (effective = pitch - (90 - |pitch|) / 90 * 10)."""
    vx, vy, vz = velocity
    effective = -math.degrees(math.asin(vz / math.hypot(vx, vy, vz)))
    pitch = (effective + 10) * 9 / 8 if effective + 10 <= 0 else (effective + 10) * 0.9
    return pitch, math.degrees(math.atan2(vy, vx))


def fmt(v) -> str:
    return "(" + ", ".join(f"{c:8.2f}" for c in v) + ")"


if __name__ == "__main__":
    main()
