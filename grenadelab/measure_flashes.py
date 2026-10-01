"""Measure what CS2 does with a flashbang, and (with --write) save what a stand-in needs to be one: flash_model.json.

    uv run python -m grenadelab.measure_flashes [--write] [--only throws,replica,blind]

throws   Bots really throw flashes from spots all over the map (standing at several pitches, jumping, running): the
         launch against our throw model (measured with smokes), the flash's bounce, gravity and fuse as the game sets
         them, and how many ticks after appearing it goes off.
replica  A stand-in launched with each real flash's own release point and velocity, given the measured fuse and bounce:
         does it fly the same path and go off at the same tick and place?
blind    Flashes going off at chosen points around a victim bot in Window looking down mid: how long the game blinds it
         by distance and by angle off its view, behind a wall; a teammate (T) against an enemy (CT); a flash alone
         against the same flash with others going off in the same tick, or right after another; a flash a bot really
         threw against a stand-in going off where it did. Between tests the victim gets BLIND_WAIT to see again.

Results also go to data/flashes/<experiment>.json.
"""

import argparse
import json
import math
import statistics
import time

from grenadelab.geometry import load_scene
from grenadelab.nav import area_centres, spread_out
from grenadelab.server import REPO, Server
from grenadelab.throws import Throw, yaw_towards

OUT = REPO / "data" / "flashes"
MAP = "de_mirage"
SPOTS = 16
PITCHES = (-60.0, -40.0, -20.0, 0.0, 20.0)
MOVING = (("jump", -40.0), ("jump", 0.0), ("run", -40.0), ("run", 0.0), ("runjump", -20.0))
FLASH_MODEL = REPO / "grenadelab" / "flash_model.json"
# The victim: a CT in Window looking down mid (grenadelab/targets.json, flash-window).
VICTIM = (-1130.0, -640.0, -164.0)
VICTIM_YAW = 7.0
EYE = 64.06
# Stand-ins that are only there to go off somewhere: almost at once where they appear.
QUICK_FUSE = 0.05
# Long enough for any blind to wear off (the victim must see again before the next test).
BLIND_WAIT = 8.0
MID = (-411.25, -521.12, -143.97)
med = statistics.median


def save(name: str, data) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=1))


def ahead(origin, yaw: float, pitch: float, distance: float) -> list[float]:
    p, y = math.radians(pitch), math.radians(yaw)
    return [origin[0] + distance * math.cos(p) * math.cos(y), origin[1] + distance * math.cos(p) * math.sin(y),
            origin[2] - distance * math.sin(p)]


def throws_experiment(server: Server) -> tuple[list[Throw], list[dict]]:
    spots = spread_out(area_centres(MAP), SPOTS * 4)[::4]
    throws = [Throw(s, p, 45.0 * (i % 8)) for i, s in enumerate(spots) for p in PITCHES]
    throws += [Throw(s, p, 45.0 * (i % 8), m) for i, s in enumerate(spots) for m, p in MOVING]
    results = server.bot_throw(throws, options={"grenade": "flash", "trace": True})
    usable = [(t, r) for t, r in zip(throws, results) if r.get("release") and r.get("startFeet")]
    print(f"throws: {len(usable)}/{len(throws)} usable real flashes; statuses "
          f"{ {s: sum(r['status'] == s for r in results) for s in {r['status'] for r in results}} }")
    errors = [(math.dist(pos, r["release"]), math.dist(vel, r["velocity"]))
              for t, r in usable for pos, vel in [Throw(tuple(r["startFeet"]), t.pitch, t.yaw, t.movement).launch()]]
    print(f"  our throw model vs the game's launch: release point {med(e[0] for e in errors):.2f} / "
          f"{max(e[0] for e in errors):.2f}u, velocity {med(e[1] for e in errors):.2f} / {max(e[1] for e in errors):.2f} "
          f"u/s (median / max)")
    for field in ("elasticity", "gravityScale", "fuse", "timeToDetonate", "detonateTicks", "emitDelayTicks"):
        values = [r.get(field) for _, r in usable if r.get(field) is not None]
        if values:
            print(f"  {field}: median {med(values):.4f}, range {min(values):.4f}..{max(values):.4f} ({len(values)})")
    save("throws", [{"throw": t.__dict__, "result": r} for t, r in zip(throws, results)])
    return [t for t, _ in usable], [r for _, r in usable]


def replica_experiment(server: Server, results: list[dict], fuse: float, elasticity: float) -> None:
    launches = [(r["release"], r["velocity"]) for r in results]
    standins = server.throw(launches, 5.0, {"fuseSeconds": fuse, "elasticity": elasticity, "trace": True, "thrower": True})
    pops, ticks, paths = [], [], []
    for real, standin in zip(results, standins):
        if real["status"] != "detonated" or standin["status"] != "detonated":
            continue
        pops.append(math.dist(real["rest"], standin["rest"]))
        ticks.append(standin["detonateTicks"] - real["detonateTicks"])
        # Path points by ticks before it went off: a stand-in's ticks are counted from one tick earlier than a thrown
        # flash's (it's created in our tick handler, the thrown one seen in the spawn callback).
        r_at = {real["detonateTicks"] - real["pathStart"] - i: p for i, p in enumerate(real["path"][:-1])}
        s_at = {standin["detonateTicks"] - standin["pathStart"] - i: p for i, p in enumerate(standin["path"][:-1])}
        common = r_at.keys() & s_at.keys()
        paths.append(max((math.dist(r_at[k], s_at[k]) for k in common), default=math.nan))
    print(f"replica: {len(pops)} of {len(results)} pairs both went off; stand-in vs real: where it went off "
          f"{med(pops):.2f} / {max(pops):.2f}u, path {med(paths):.2f} / {max(paths):.2f}u (median / max), "
          f"tick difference {dict((d, ticks.count(d)) for d in sorted(set(ticks)))}")
    default = server.throw(launches[:20], 5.0, {"keepGameFuse": True, "elasticity": elasticity, "thrower": True})
    fuses = [r.get("fuse") for r in default if r.get("fuse") is not None]
    print(f"  a spawned flash left with the game's own fuse: {sorted(set(round(f, 3) for f in fuses))}, statuses "
          f"{sorted(set(r['status'] for r in default))}, detonate ticks {sorted(set(r.get('detonateTicks') for r in default))}")
    save("replica", {"fuse": fuse, "elasticity": elasticity, "standins": standins, "default_fuse": default})


def pop(server: Server, points: list[list[float]], victims: list[dict], wait: bool = True) -> list[dict]:
    """Stand-ins going off at once at the points, with the victims standing; then wait for the blind to wear off."""
    results = server.throw([(p, [0.0, 0.0, 0.0]) for p in points], 3.0,
                           {"fuseSeconds": QUICK_FUSE, "victims": victims, "thrower": True})
    if wait:
        time.sleep(BLIND_WAIT)
    return results


def victim(yaw: float = VICTIM_YAW, pitch: float = 0.0, team: str = "T") -> dict:
    return {"feet": list(VICTIM), "pitch": pitch, "yaw": yaw, "team": team}


def describe(r: dict) -> str:
    blinds = r.get("blinds") or []
    details = "; ".join(f"flashDuration {d['flashDuration']:.3f} maxAlpha {d['flashMaxAlpha']:.0f} blindFor "
                        f"{d['blindFor']:.3f}" for d in r.get("blindDetails") or [])
    return f"{r['status']} after {r.get('detonateTicks')} ticks, blind {blinds} ({details or 'not blinded'})"


def blind_experiment(server: Server) -> None:
    scene = load_scene(MAP)
    eye = (VICTIM[0], VICTIM[1], VICTIM[2] + EYE)
    log: dict[str, list] = {}

    def test(name: str, points: list[list[float]], victims: list[dict], wait: bool = True) -> list[dict]:
        results = pop(server, points, victims, wait)
        log.setdefault(name, []).append({"points": points, "victims": victims, "results": results})
        return results

    print("blind: distance, flash straight ahead at eye height")
    for d in (64, 128, 256, 512, 768, 1024, 1280, 1536):
        point = ahead(eye, VICTIM_YAW, 0.0, d)
        seen = scene.visible(eye, tuple(point))
        r = test("distance", [point], [victim()])[0]
        print(f"  {d:5d}u ({'seen' if seen else 'BLOCKED'}): {describe(r)}")
    print("blind: angle off the view, flash 400u ahead, the victim turned away")
    point = ahead(eye, VICTIM_YAW, 0.0, 400)
    for off in (0, 20, 40, 53, 60, 75, 90, 105, 120, 150, 180):
        r = test("angle", [point], [victim(VICTIM_YAW + off)])[0]
        print(f"  {off:4d} deg: {describe(r)}")
    for off in (-30, 30, 60):
        r = test("angle_pitch", [point], [victim(VICTIM_YAW, pitch=off)])[0]
        print(f"  pitch {off:+d} deg: {describe(r)}")
    print("blind: behind a wall")
    candidates = [ahead(eye, VICTIM_YAW + a, 0.0, d) for d in (200, 300, 400, 600) for a in (-90, -60, 120, 150, 180)]
    blocked = next((p for p in candidates if not scene.visible(eye, tuple(p))), None)
    if blocked:
        r = test("wall", [blocked], [victim(yaw_towards(VICTIM, blocked))])[0]
        print(f"  ({blocked[0]:.0f}, {blocked[1]:.0f}, {blocked[2]:.0f}), victim looking at it: {describe(r)}")
    print("blind: teammate (T) against enemy (CT) of the flash's team (T)")
    for team in ("T", "CT", "T"):
        r = test("team", [point], [victim(team=team)])[0]
        print(f"  {team:2s}: {describe(r)}")
    print("blind: one flash alone, and with others going off in the same tick (the weaker one after the stronger)")
    strong, weak = ahead(eye, VICTIM_YAW, 0.0, 200), ahead(eye, VICTIM_YAW, 0.0, 1200)
    strong_alone = test("together", [strong], [victim()])[0]
    weak_alone = test("together", [weak], [victim()])[0]
    both = test("together", [strong, weak], [victim()])
    crowd_points = [strong] + [ahead(eye, VICTIM_YAW + a, 0.0, 300 + 20 * (a % 7)) for a in range(-50, 50, 2)] + [weak]
    crowd = test("together", crowd_points, [victim()])
    print(f"  strong alone {strong_alone.get('blinds')}, weak alone {weak_alone.get('blinds')}; together: strong "
          f"{both[0].get('blinds')}, weak {both[1].get('blinds')}; among {len(crowd) - 2} others: strong "
          f"{crowd[0].get('blinds')}, weak {crowd[-1].get('blinds')}")
    print("blind: a weaker flash right after a stronger one (the victim still blind from it)")
    first = test("again", [strong], [victim()], wait=False)[0]
    second = test("again", [weak], [victim()])[0]
    print(f"  first {describe(first)}\n  right after: {describe(second)}")
    print("blind: a flash a bot threw against a stand-in going off where it did")
    yaw = yaw_towards(MID, VICTIM)
    for pitch in (-20.0, -10.0, 0.0):
        real = server.bot_throw([Throw(MID, pitch, yaw)], bots=1, options={"grenade": "flash", "victims": [victim()],
                                                                            "holdThrower": True})[0]
        time.sleep(BLIND_WAIT)
        if real["status"] != "detonated":
            print(f"  pitch {pitch}: the real flash {real['status']}")
            continue
        standin = test("real_vs_standin", [real["rest"]], [victim()])[0]
        log["real_vs_standin"][-1]["real"] = real
        print(f"  pitch {pitch:+.0f}: real {describe(real)}, self blind {real.get('selfBlind')}\n"
              f"             stand-in there: {describe(standin)}")
    save("blind", log)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help=f"save the measured fuse and bounce to {FLASH_MODEL.name}")
    parser.add_argument("--only", default="throws,replica,blind", help="experiments to run, comma-separated")
    args = parser.parse_args()
    only = set(args.only.split(","))
    server = Server()
    status = server.status()
    if status["map"] != MAP:
        raise SystemExit(f"the server is on {status['map']}, these measurements need {MAP}")

    if only & {"throws", "replica"} or args.write:
        throws, results = throws_experiment(server)
        fuse = med(r["fuse"] for r in results)
        elasticity = med(r["elasticity"] for r in results)
        if "replica" in only:
            replica_experiment(server, results, fuse, elasticity)
        if args.write:
            model = {"measured": time.strftime("%Y-%m-%d"), "map": status["map"], "fuse": round(fuse, 4),
                     "elasticity": round(elasticity, 4), "detonate_ticks": med(r["detonateTicks"] for r in results),
                     "gravity_scale": med(r["gravityScale"] for r in results)}
            FLASH_MODEL.write_text(json.dumps(model, indent=2) + "\n")
            print(f"wrote {FLASH_MODEL.relative_to(REPO)}: {model}")
    if "blind" in only:
        blind_experiment(server)


if __name__ == "__main__":
    main()
