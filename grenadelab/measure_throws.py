"""Measure what CS2 really does when a smoke is thrown, and (with --write) save it as our throw model.

    uv run python -m grenadelab.measure_throws [--write]

Bots throw real smokes from spots all over the map:
  - standing, at every pitch in 5 degree steps: where the grenade leaves the hand, relative to the
    player's feet, depends on the pitch (the throwing arm follows the aim);
  - jumping, running and run-jumping at a few pitches: when the grenade appears after the release and
    how much of the player's velocity it gets.
It prints the measurements and a check of the current model against them. --write saves the
measured model to grenadelab/throw_model.json, which throws.py loads. Re-run after a CS2 update.
"""

import argparse
import json
import math
import statistics
import time
from collections import defaultdict

from grenadelab.nav import area_centres, spread_out
from grenadelab.server import Server
from grenadelab.throws import MODEL_FILE, THROW_SPEED_LEFT_CLICK, Throw, ThrowModel, lobbed_direction

MAP = "de_mirage"
SPOTS = 16
HAND_PITCHES = [float(p) for p in range(-85, 90, 5)]
MOVEMENT_PITCHES = (-40.0, 0.0, 40.0)
# The fixed movements. A W-tap jump is a jump plus a forward speed, both covered by these.
MOVEMENTS = ("stand", "jump", "run", "runjump")
TICK = 1 / 64


def along_side_up(v, yaw: float) -> tuple[float, float, float]:
    """Split a vector into forward-along-yaw, to-the-left and up components."""
    y = math.radians(yaw)
    return (v[0] * math.cos(y) + v[1] * math.sin(y), -v[0] * math.sin(y) + v[1] * math.cos(y), v[2])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help=f"save the measured model to {MODEL_FILE.name}")
    args = parser.parse_args()

    spots = spread_out(area_centres(MAP), SPOTS * 4)[::4]
    # A different facing per spot, so nothing depends on one direction.
    throws = [Throw(s, p, 45.0 * (i % 8)) for i, s in enumerate(spots) for p in HAND_PITCHES]
    throws += [Throw(s, p, 45.0 * (i % 8), m) for i, s in enumerate(spots) for p in MOVEMENT_PITCHES for m in MOVEMENTS[1:]]
    status = Server().status()
    results = Server().bot_throw(throws)
    usable = [(t, r) for t, r in zip(throws, results) if r["release"] and r["startFeet"] and r["playerVelocity"]]
    print(f"{len(usable)}/{len(throws)} usable real throws\n")
    med = statistics.median

    # Hand offset per pitch, from standing throws (the player isn't moving, so it's all hand).
    hand = {}
    for pitch in HAND_PITCHES:
        offs = [along_side_up([a - b for a, b in zip(r["release"], r["startFeet"])], t.yaw)
                for t, r in usable if t.movement == "stand" and t.pitch == pitch]
        if offs:
            hand[pitch] = (med([o[0] for o in offs]), med([o[2] for o in offs]))
    print("hand offset from the feet when the grenade leaves it (forward, up), standing:")
    for pitch, (fwd, up) in hand.items():
        print(f"  pitch {pitch:5.0f}: ({fwd:6.1f}, {up:5.1f})")

    # Movement: emit delay, player velocity at that moment, and the share of it the grenade gets.
    emit = defaultdict(list)
    shares = []
    player = defaultdict(list)
    for t, r in usable:
        emit[t.movement].append(r["emitDelayTicks"])
        pv = along_side_up(r["playerVelocity"], t.yaw)
        player[t.movement].append(pv)
        plain = [c * THROW_SPEED_LEFT_CLICK for c in lobbed_direction(t.pitch, t.yaw)]
        added = along_side_up([a - b for a, b in zip(r["velocity"], plain)], t.yaw)
        for a, p in ((added[0], pv[0]), (added[2], pv[2])):
            if abs(p) > 50:
                shares.append(a / p)
    print()
    for m in MOVEMENTS:
        pv = player[m]
        print(f"{m:8s}: grenade appears {med(emit[m]):.0f} ticks after the release "
              f"(range {min(emit[m])}..{max(emit[m])}); player velocity then (forward, up) "
              f"({med([v[0] for v in pv]):6.1f}, {med([v[2] for v in pv]):6.1f})")
    print(f"grenade gets {med(shares):.4f} x the player's velocity (range {min(shares):.4f}..{max(shares):.4f})")

    run_speed = med([v[0] for v in player["run"]])
    jump_speed_at_emit = med([v[2] for v in player["jump"]])
    emit_ticks = med(emit["stand"])
    model = {
        "measured": time.strftime("%Y-%m-%d"),
        "map": status["map"],
        "emit_ticks": emit_ticks,
        "player_velocity_share": round(med(shares), 4),
        "run_speed": round(run_speed, 2),
        # Player's upward speed right after a jump: back out gravity over the emit delay.
        "jump_speed": round(jump_speed_at_emit + 800 * emit_ticks * TICK, 2),
        "player_gravity": 800,
        "hand_offset": [[p, round(f, 2), round(u, 2)] for p, (f, u) in hand.items()],
    }

    # Bots don't show what's measured from a player's throws (the jump-throw state, the walking speed): keep it.
    kept = json.loads(MODEL_FILE.read_text()) if MODEL_FILE.exists() else {}
    model = {**kept, **model}

    # Check the model (as it would be with these numbers) against every real throw.
    check = ThrowModel.from_dict(model)
    errors = defaultdict(list)
    for t, r in usable:
        pos, vel = Throw(tuple(r["startFeet"]), t.pitch, t.yaw, t.movement).launch(check)
        errors[t.movement].append((math.dist(pos, r["release"]), math.dist(vel, r["velocity"])))
    print("\nmodel vs real throws (median / max): release point, velocity")
    for m in MOVEMENTS:
        e = errors[m]
        print(f"  {m:8s}: {med([x[0] for x in e]):5.2f} / {max(x[0] for x in e):5.2f} u   "
              f"{med([x[1] for x in e]):5.2f} / {max(x[1] for x in e):6.2f} u/s")

    if args.write:
        MODEL_FILE.write_text(json.dumps(model, indent=2) + "\n")
        print(f"\nwrote {MODEL_FILE}")


if __name__ == "__main__":
    main()
