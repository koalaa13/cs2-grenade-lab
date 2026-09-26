"""Experiment: do non-solid bots let grenades pass through?

    uv run python -m grenadelab.exp_noblock

A bot throws downwards across open mid so the smoke crosses a standing player's height
about 100u ahead. A second bot stands there (or far away), solid or not:

  baseline       blocker far away             -> where the smoke lands untouched
  solid          blocker in the path          -> should differ (smoke bounces off the bot)
  non-solid      blocker in the path, debris group + no player layers
  grenade-ignores  blocker solid, but the smoke's collision drops the player layers
  baseline again                              -> real throws repeat exactly?

Result (2026-09-26): solid and non-solid both 669u off (the smoke bounces off the bot either
way); grenade-ignores 0.00u; baseline again 0.00u. So bots can't be made non-solid to
grenades from the bot side, but the grenade can be made to ignore players.
"""

import math

from grenadelab.server import Server

THROWER = (-411.25, -521.12, -143.97)
PITCH, YAW = 20.0, -172.26
# 100u ahead along the throw, dropped from a little above the floor.
AHEAD = 100.0
IN_PATH = (
    THROWER[0] + AHEAD * math.cos(math.radians(YAW)),
    THROWER[1] + AHEAD * math.sin(math.radians(YAW)),
    THROWER[2] + 10,
)
FAR_AWAY = (-1178.5, -1185.0, -164.0)

# (name, blocker feet, blocker solid, grenade ignores players)
RUNS = [
    ("baseline", FAR_AWAY, True, False),
    ("solid", IN_PATH, True, False),
    ("non-solid", IN_PATH, False, False),
    ("grenade-ignores", IN_PATH, True, True),
    ("baseline again", FAR_AWAY, True, False),
]


def main() -> None:
    server = Server()
    rests = {}
    for name, blocker_feet, solid, ignores in RUNS:
        body = {
            "feet": list(THROWER), "pitch": PITCH, "yaw": YAW, "method": "pin",
            "blocker": {"feet": list(blocker_feet), "solid": solid},
            "grenadeIgnoresPlayers": ignores,
        }
        result = server._request("POST", "/botthrow", body, timeout=60)
        rest = result["rest"]
        rests[name] = rest
        print(f"{name:15s} status {result['status']:6s} rest {fmt(rest)} bounces {result['bounces']}")
        for line in result["diagnostics"]:
            if line.startswith("blocker"):
                print(f"{'':15s} {line}")

    base = rests["baseline"]
    print()
    for name in ("solid", "non-solid", "grenade-ignores", "baseline again"):
        if base and rests[name]:
            print(f"{name:15s} vs baseline: {math.dist(base, rests[name]):7.2f}u")


def fmt(v) -> str:
    return "(" + ", ".join(f"{c:8.2f}" for c in v) + ")" if v else "(none)"


if __name__ == "__main__":
    main()
