"""Have bots really throw the latest search result's lineups and compare with our throw model.

    uv run python -m grenadelab.botcheck [--bots N]

For each lineup a bot stands at the spot, looks along the lineup and throws a real smoke.
The game computes the release point and velocity itself, so comparing them with
Throw.launch() shows whether our throw model still matches CS2.
"""

import argparse
import json
import math
from pathlib import Path

from grenadelab.server import REPO, Server
from grenadelab.targets import MIRAGE_WINDOW
from grenadelab.throws import EYE_HEIGHT_STANDING, Throw


def latest_result(target_name: str) -> Path:
    files = sorted((REPO / "data" / "results").glob(f"*-{target_name}-*.json"))
    if not files:
        raise SystemExit("no search results yet - run: uv run python -m grenadelab.search")
    return files[-1]


def implied_angles(velocity) -> tuple[float, float]:
    """The view angles a throw had, worked back from its launch velocity by inverting
    the lob correction in Throw.launch (effective = pitch - (90 - |pitch|) / 90 * 10)."""
    vx, vy, vz = velocity
    effective = -math.degrees(math.asin(vz / math.hypot(vx, vy, vz)))
    pitch = (effective + 10) * 9 / 8 if effective + 10 <= 0 else (effective + 10) * 0.9
    return pitch, math.degrees(math.atan2(vy, vx))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bots", type=int, default=5)
    args = parser.parse_args()

    target = MIRAGE_WINDOW
    source = latest_result(target.name)
    lineups = json.loads(source.read_text())
    print(f"lineups from {source.relative_to(REPO)}\n")

    throws = [Throw(tuple(l["throw"]["feet"]), l["throw"]["pitch"], l["throw"]["yaw"]) for l in lineups]
    results = Server().bot_throw(throws, bots=args.bots)
    for n, (throw, result) in enumerate(zip(throws, results), 1):
        print(f"{n}. {throw.console()}")
        print(f"   status: {result['status']}")
        if result["release"] is None:
            continue
        # Compare with the model from where the bot really stood.
        model_pos, model_vel = Throw(tuple(result["feet"]), throw.pitch, throw.yaw).launch()
        pitch, yaw = implied_angles(result["velocity"])
        eye = (result["feet"][0], result["feet"][1], result["feet"][2] + EYE_HEIGHT_STANDING)
        offset = [r - e for r, e in zip(result["release"], eye)]
        print(f"   angles   game used ({pitch:7.2f}, {yaw:7.2f})  requested ({throw.pitch:7.2f}, {throw.yaw:7.2f})")
        print(f"   release  game {fmt(result['release'])}  model {fmt(model_pos)}  diff {math.dist(result['release'], model_pos):.2f}u"
              f"  (game release - eye {fmt(offset)})")
        print(f"   velocity game {fmt(result['velocity'])}  model {fmt(model_vel)}  diff {math.dist(result['velocity'], model_vel):.2f}u/s")
        if result["rest"]:
            rest = tuple(result["rest"])
            print(f"   rest     game {fmt(rest)}  target miss {target.distance(rest):.0f}u -> "
                  f"{'HIT' if target.is_hit(rest) else 'MISS'}, bounces {result['bounces']}")
        print()


def fmt(v) -> str:
    return "(" + ", ".join(f"{c:8.2f}" for c in v) + ")"


if __name__ == "__main__":
    main()
