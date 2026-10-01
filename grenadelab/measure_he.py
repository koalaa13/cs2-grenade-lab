"""Measure what CS2 really does with an HE grenade, and (with --write) save it as our HE model.

    uv run python -m grenadelab.measure_he [--only throws,standins,push,curve,cover,shield,real] [--write]

  throws    Bots throw real HEs from spots all over the map (standing, jumping, running; level, up and down): what
            the game sets on the grenade (bounce, gravity, fuse, damage, damage radius), how many ticks after it
            appears it goes off, and whether our throw model (measured with smokes) still predicts its launch.
  standins  Stand-ins launched exactly like those HEs, tracing their path: on which tick a stand-in is where the HE
            went off - the fuseTicks stand-ins are asked for - then a check with it.
  push      Do explosions move grenades in flight? (Bots throw HEs 16 at a time, so one can go off near another.)
  curve     Blasts on open floor, a victim at 0-500u, the HE on the floor and in the air, with and without armor:
            damage by distance, and the point of the body it's measured to.
  cover     Blasts around a victim next to a wall: damage against which of the victim's head, chest and feet the HE
            can see (grenadelab.geometry).
  shield    Does another player standing in between take damage away?
  real      Real HEs thrown with enemy bots standing near where they go off, then the same points blasted with the
            same enemies: a blast must do what the real HE did.

Everything is printed and saved to data/he/<time>.json. --write saves grenadelab/he_model.json (needs throws,
standins and curve in the same run), which grenadelab.he loads. Re-run after a CS2 update.
"""

import argparse
import json
import math
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from grenadelab.nav import area_centres, floor_heights, spread_out
from grenadelab.server import REPO, Server
from grenadelab.throws import Throw

MAP = "de_mirage"
MODEL_FILE = Path(__file__).with_name("he_model.json")
OUT_DIR = REPO / "data" / "he"
SPOTS = 16
PITCHES = (-45.0, -20.0, 0.0, 20.0)
MOVEMENTS = ("stand", "jump", "run")
TICK = 1 / 64
EYE, CHEST = 64.06, 40.0
# Curve: victim to HE distances (horizontal) and the HE's height above the victim's feet.
CURVE_OFFSETS = [float(d) for d in range(0, 501, 10)]
CURVE_HEIGHTS = (2.0, 40.0, 80.0)
ARMORS = ((100, True), (0, False))
STANDIN_ENTITIES = ("flashbang_projectile", "hegrenade_projectile")
# Push: how far into the stand-ins' flight the HEs beside them go off.
PUSH_TICK = 40


def experiment_throws(server: Server) -> dict:
    spots = spread_out(area_centres(MAP), SPOTS * 4)[::4]
    throws = [Throw(s, p, 45.0 * (i % 8), m) for i, s in enumerate(spots) for p in PITCHES for m in MOVEMENTS]
    results = server.bot_throw(throws, grenade="he", options={"trace": True})
    usable = [(t, r) for t, r in zip(throws, results) if r["status"] == "detonated" and r["release"] and r["startFeet"]]
    print(f"throws: {len(usable)}/{len(throws)} HEs went off; statuses {dict(Counter(r['status'] for r in results))}")
    infos = Counter(tuple(round(v, 4) for v in r["projectile"].values()) for _, r in usable)
    print(f"  grenade as thrown (elasticity, gravity, fuse s, damage, radius): {dict(infos)}")
    ticks = Counter(r["detonateTicks"] for _, r in usable)
    print(f"  went off this many ticks after it appeared: {dict(sorted(ticks.items()))}")
    pos_err, vel_err = [], []
    for t, r in usable:
        pos, vel = Throw(tuple(r["startFeet"]), t.pitch, t.yaw, t.movement).launch()
        pos_err.append(math.dist(pos, r["release"]))
        vel_err.append(math.dist(vel, r["velocity"]))
    if usable:
        print(f"  throw model vs the game: release {statistics.median(pos_err):.2f}u median (max {max(pos_err):.2f}), "
              f"velocity {statistics.median(vel_err):.2f} u/s median (max {max(vel_err):.2f})")
        heights = [r["rest"][2] - r["path"][-2][2] for _, r in usable if len(r.get("path") or []) > 1]
        print(f"  last tick before going off it moved {statistics.median(heights):+.2f}u up (median)")
    return {"throws": [{"throw": t.__dict__, "result": r} for t, r in zip(throws, results)]}


def experiment_standins(server: Server, thrown: dict) -> dict:
    real = [(row["throw"], row["result"]) for row in thrown["throws"] if row["result"]["status"] == "detonated"]
    launches = [(tuple(r["release"]), tuple(r["velocity"])) for _, r in real]
    out: dict = {}
    for entity in STANDIN_ENTITIES:
        elasticity = real[0][1]["projectile"]["elasticity"]
        options = {"entity": entity, "elasticity": elasticity, "trace": True}
        results = server.throw(launches, max_seconds=4, options=options)
        offsets, misses = [], []
        for (_, r), s in zip(real, results):
            path = s.get("path") or []
            if not path:
                continue
            k = min(range(len(path)), key=lambda i: math.dist(path[i], r["rest"]))
            offsets.append(s["pathStart"] + k - r["detonateTicks"])
            misses.append(math.dist(path[k], r["rest"]))
        print(f"standins ({entity}, elasticity {elasticity}): closest point to the real detonation "
              f"{statistics.median(misses):.2f}u median, max {max(misses):.2f}u; on tick (stand-in - real) "
              f"{dict(Counter(offsets))}")
        out[entity] = {"offsets": offsets, "misses": misses}
    best = min(STANDIN_ENTITIES, key=lambda e: statistics.median(out[e]["misses"]))
    offset = Counter(out[best]["offsets"]).most_common(1)[0][0]
    # Stand-ins asked for the real fuse plus that offset; one fuse for every throw, or they differ.
    fuses = Counter(r["detonateTicks"] for _, r in real)
    fuse = fuses.most_common(1)[0][0] + offset
    results = server.throw(launches, max_seconds=4, options={"entity": best, "elasticity": real[0][1]["projectile"]["elasticity"],
                                                             "fuseTicks": fuse})
    misses = [math.dist(s["rest"], r["rest"]) for (_, r), s in zip(real, results) if s["rest"]]
    print(f"standins with fuseTicks {fuse}: {sum(m < 0.01 for m in misses)}/{len(misses)} exactly where the HE went off, "
          f"median {statistics.median(misses):.2f}u, max {max(misses):.2f}u")
    out["choice"] = {"entity": best, "elasticity": real[0][1]["projectile"]["elasticity"], "fuse_ticks": fuse,
                     "misses": misses}
    return out


def open_floor() -> tuple[tuple[float, float, float], tuple[float, float]]:
    """A spot and a direction along which the floor is flat (one floor, within 2u) for the curve's offsets, and the HE
    sees the victim's chest from every offset and height: (spot, unit direction)."""
    from grenadelab import geometry
    scene = geometry.load_scene(MAP)
    for c in sorted(area_centres(MAP)):
        for a in (i * math.pi / 8 for i in range(16)):
            dx, dy = math.cos(a), math.sin(a)
            if not all(any(abs(h - c[2]) < 2 for h in floor_heights(MAP, c[0] + d * dx, c[1] + d * dy)) for d in CURVE_OFFSETS):
                continue
            line = [(c[0] + d * dx, c[1] + d * dy, c[2] + h) for d in CURVE_OFFSETS for h in CURVE_HEIGHTS]
            if all(scene.visible_many(line, [(c[0], c[1], c[2] + CHEST)] * len(line))):
                return c, (dx, dy)
    raise SystemExit("no open floor found")


def experiment_curve(server: Server, damage: float, radius: float) -> dict:
    spot, (dx, dy) = open_floor()
    print(f"curve: victim at ({spot[0]:.0f}, {spot[1]:.0f}, {spot[2]:.0f}), HEs along ({dx:.2f}, {dy:.2f})")
    rows = []
    for armor, helmet in ARMORS:
        victim = {"feet": list(spot), "yaw": 0.0, "armor": armor, "helmet": helmet}
        cells = [(d, h) for h in CURVE_HEIGHTS for d in CURVE_OFFSETS]
        blasts = [{"pos": [spot[0] + d * dx, spot[1] + d * dy, spot[2] + h], "victims": [victim]} for d, h in cells]
        # Twice: the same blast must do the same damage.
        results = server.blast(blasts + blasts, damage, radius)
        n = len(blasts)
        for (d, h), first, again in zip(cells, results[:n], results[n:]):
            v = first["victims"][0] if first["status"] == "done" else None
            rows.append({"armor": armor, "offset": d, "height": h, "status": first["status"], "detonation": first["detonation"],
                         "victim": v, "again": again["victims"][0]["health"] if again["status"] == "done" else None})
    differ = sum(r["victim"] is not None and r["victim"]["health"] != r["again"] for r in rows)
    print(f"  {sum(r['status'] == 'done' for r in rows)}/{len(rows)} blasts done "
          f"({dict(Counter(r['status'] for r in rows))}); {differ} did different damage the second time")
    feet = Counter(tuple(round(v, 2) for v in r["victim"]["feet"]) for r in rows if r["victim"])
    print(f"  the victim stood at {dict(feet)}")
    if not any(r["victim"] for r in rows):
        return {"spot": spot, "rows": rows}
    for armor, _ in ARMORS:
        print(f"  armor {armor}: health taken by horizontal distance (rows), HE height above the feet {CURVE_HEIGHTS}")
        for d in CURVE_OFFSETS[::5]:
            cells = [next(r for r in rows if r["armor"] == armor and r["offset"] == d and r["height"] == h) for h in CURVE_HEIGHTS]
            print(f"    {d:5.0f}u: " + " ".join(f"{r['victim']['health'] if r['victim'] else '-':>4}" for r in cells))
    feet = next(r["victim"]["feet"] for r in rows if r["victim"])
    return {"spot": spot, "feet": feet, "rows": rows, "reference": reference_height(rows, feet)}


def reference_height(rows: list[dict], feet) -> dict:
    """The point of the body damage falls off from: the height above the (real) feet that makes damage the same
    function of distance whatever the HE's height (least spread of damage between rows at about the same distance)."""
    best = None
    for z in range(0, 73, 2):
        spread = 0.0
        for armor, _ in ARMORS:
            points = sorted((math.dist(r["detonation"], (feet[0], feet[1], feet[2] + z)), r["victim"]["health"])
                            for r in rows if r["armor"] == armor and r["victim"] and r["detonation"])
            spread += sum(abs(a[1] - b[1]) for a, b in zip(points, points[1:]))
        if best is None or spread < best[1]:
            best = (z, spread)
    print(f"  damage falls off with the distance to the point {best[0]}u above the feet (spread {best[1]:.0f})")
    return {"height": best[0], "spread": best[1]}


def experiment_cover(server: Server, damage: float, radius: float) -> dict:
    from grenadelab import geometry
    from grenadelab.anchors import load_anchors
    scene = geometry.load_scene(MAP)
    corners, walls = load_anchors(MAP)
    rows = []
    for spot in spread_out(corners, 4):
        blasts = []
        for r in (80.0, 160.0):
            for i in range(24):
                a = i * math.pi / 12
                x, y = spot[0] + r * math.cos(a), spot[1] + r * math.sin(a)
                floors = [h for h in floor_heights(MAP, x, y) if abs(h - spot[2]) < 24]
                if floors:
                    blasts.append({"pos": [x, y, floors[0] + 2.0], "victims": [{"feet": list(spot), "armor": 0, "helmet": False}]})
        results = server.blast(blasts, damage, radius)
        for b, res in zip(blasts, results):
            if res["status"] != "done":
                continue
            feet = res["victims"][0]["feet"]
            parts = [(feet[0], feet[1], feet[2] + z) for z in (4.0, CHEST, EYE)]
            seen = scene.visible_many([res["detonation"]] * 3, parts)
            rows.append({"spot": spot, "detonation": res["detonation"], "health": res["victims"][0]["health"],
                         "feet": feet, "sees": [bool(s) for s in seen]})
    print(f"cover: {len(rows)} blasts around {len({tuple(r['spot']) for r in rows})} corner spots")
    groups = Counter()
    for r in rows:
        groups[(tuple(r["sees"]), r["health"] > 0)] += 1
    for (sees, hurt), n in sorted(groups.items()):
        print(f"  HE sees feet/chest/head {''.join('x' if s else '.' for s in sees)}: {n:3d} blasts {'hurt' if hurt else 'did nothing'}")
    return {"rows": rows}


def experiment_shield(server: Server, damage: float, radius: float) -> dict:
    spot, (dx, dy) = open_floor()
    victim = {"feet": list(spot), "armor": 0, "helmet": False}
    rows = []
    for d in (100.0, 150.0, 200.0):
        pos = [spot[0] + d * dx, spot[1] + d * dy, spot[2] + 40.0]
        between = {"feet": [spot[0] + d / 2 * dx, spot[1] + d / 2 * dy, spot[2]], "armor": 0, "helmet": False}
        alone, shielded = server.blast([{"pos": pos, "victims": [victim]}, {"pos": pos, "victims": [victim, between]}],
                                       damage, radius)
        rows.append({"distance": d, "alone": alone["victims"][0]["health"], "shielded": shielded["victims"][0]["health"],
                     "between": shielded["victims"][1]["health"]})
        print(f"shield: HE {d:.0f}u away: {rows[-1]['alone']} damage alone, {rows[-1]['shielded']} with a player halfway "
              f"(who takes {rows[-1]['between']})")
    return {"rows": rows}


HURT = re.compile(r"hurt (?P<who>.+) by .+ with \S*hegrenade\S*: -(?P<hp>\d+) hp -(?P<armor>\d+) armor, (?P<left>-?\d+) hp "
                  r"(?P<armor_left>\d+) armor left at \((?P<x>-?\d+), (?P<y>-?\d+), (?P<z>-?\d+)\)")


def experiment_real(server: Server, thrown: dict, damage: float, radius: float) -> dict:
    """Real HEs from the throws experiment that went off near the floor, thrown again one at a time with three enemy
    bots standing 60, 120 and 200u from where they went off (away from the way it came); then the same point blasted."""
    rows = []
    candidates = [row for row in thrown["throws"] if row["result"]["status"] == "detonated"
                  and any(abs(h + 2 - row["result"]["rest"][2]) < 6 for h in floor_heights(MAP, *row["result"]["rest"][:2]))]
    for row in candidates[:8]:
        r, t = row["result"], row["throw"]
        det = r["rest"]
        came = r["path"][-6] if len(r["path"]) > 6 else r["release"]
        away = math.atan2(det[1] - came[1], det[0] - came[0])
        blockers = []
        for d, turn in ((60.0, 1.2), (120.0, -1.2), (200.0, 0.0)):
            x, y = det[0] + d * math.cos(away + turn), det[1] + d * math.sin(away + turn)
            floors = [h for h in floor_heights(MAP, x, y) if abs(h - det[2]) < 30]
            if floors:
                blockers.append({"feet": [x, y, floors[0]], "team": "CT"})
        if not blockers:
            continue
        server._request("GET", "/events")
        throw = Throw(tuple(t["feet"]), t["pitch"], t["yaw"], t["movement"], t["speed"])
        [again] = server.bot_throw([throw], bots=1, grenade="he", options={"blockers": blockers})
        events = server._request("GET", "/events")["events"]
        hurts = [m.groupdict() for e in events if (m := HURT.search(e))]
        if again["status"] != "detonated" or math.dist(again["rest"], det) > 0.5:
            print(f"real: a throw went off elsewhere with the enemies there ({again['status']}); skipped")
            continue
        # Every enemy as it stood (hurt ones where the hurt log says, with the armor they had), all blasted at once
        # like they stood together for the real HE.
        victims = []
        for b in blockers:
            hurt = next((h for h in hurts if math.dist((float(h["x"]), float(h["y"])), b["feet"][:2]) < 8), None)
            if hurt:
                victims.append({"feet": [float(hurt["x"]), float(hurt["y"]), float(hurt["z"])],
                                "armor": int(hurt["armor_left"]) + int(hurt["armor"]), "helmet": True, "real": int(hurt["hp"])})
            else:
                victims.append({"feet": b["feet"], "armor": 100, "helmet": True, "real": 0})
        [res] = server.blast([{"pos": again["rest"], "victims": [{k: v[k] for k in ("feet", "armor", "helmet")}
                                                                 for v in victims]}], damage, radius)
        for j, v in enumerate(victims):
            v["blast"] = res["victims"][j]["health"] if res["status"] == "done" else None
            rows.append({"detonation": again["rest"], **v})
            print(f"real: enemy {math.dist(v['feet'][:2], det[:2]):4.0f}u from the HE, armor {v['armor']}: "
                  f"real HE {v['real']}, blast {v['blast']}")
    same = sum(r["real"] == r["blast"] for r in rows)
    print(f"real: blast did what the real HE did for {same}/{len(rows)} enemies (positions from the hurt log, to 1u)")
    return {"rows": rows}


def experiment_push(server: Server, thrown: dict, choice: dict, damage: float, radius: float) -> dict:
    """Do explosions move grenades in flight? Stand-ins launched like the real HEs, once on their own and once with an
    HE going off beside each one's path (0 and 40u to the side) PUSH_TICK ticks into the flight."""
    real = [row["result"] for row in thrown["throws"] if row["result"]["status"] == "detonated"]
    launches = [(tuple(r["release"]), tuple(r["velocity"])) for r in real]
    options = {"entity": choice["entity"], "elasticity": choice["elasticity"], "fuseTicks": choice["fuse_ticks"]}
    alone = server.throw(launches, max_seconds=4, options={**options, "trace": True})
    out = {}
    for side in (0.0, 40.0):
        blasts = []
        for s in alone:
            path = s.get("path") or []
            if len(path) > PUSH_TICK + 1:
                (x0, y0, _), (x1, y1, z1) = path[PUSH_TICK - 1], path[PUSH_TICK]
                h = math.hypot(x1 - x0, y1 - y0) or 1.0
                blasts.append({"pos": [x1 - (y1 - y0) / h * side, y1 + (x1 - x0) / h * side, z1], "ticks": PUSH_TICK})
        pushed = server.throw(launches, max_seconds=4, options={**options, "blasts": blasts, "blastDamage": damage,
                                                                "blastRadius": radius})
        moved = [math.dist(a["rest"], b["rest"]) for a, b in zip(alone, pushed) if a["rest"] and b["rest"]]
        print(f"push: HEs going off {side:.0f}u beside {len(blasts)} stand-ins' paths: {sum(m > 0.01 for m in moved)}/"
              f"{len(moved)} ended up elsewhere (max {max(moved):.2f}u)")
        out[side] = moved
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="throws,standins,push,curve,cover,shield,real")
    parser.add_argument("--write", action="store_true", help=f"save the measured model to {MODEL_FILE.name}")
    args = parser.parse_args()
    only = set(args.only.split(","))
    server = Server()
    if server.status()["map"] != MAP:
        raise SystemExit(f"the server must be on {MAP}")
    out: dict = {"measured": time.strftime("%Y-%m-%d %H:%M")}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    # Saved after every experiment: one failing doesn't lose the others.
    save = lambda: path.write_text(json.dumps(out))
    thrown = experiment_throws(server)
    out["throws"] = thrown["throws"]
    save()
    info = next(r["result"]["projectile"] for r in thrown["throws"] if r["result"].get("projectile"))
    damage, radius = info["damage"], info["damageRadius"]
    if "standins" in only:
        out["standins"] = experiment_standins(server, thrown)
        save()
    if "push" in only and "standins" in out:
        out["push"] = experiment_push(server, thrown, out["standins"]["choice"], damage, radius)
        save()
    if "curve" in only:
        out["curve"] = experiment_curve(server, damage, radius)
        save()
    if "cover" in only:
        out["cover"] = experiment_cover(server, damage, radius)
        save()
    if "shield" in only:
        out["shield"] = experiment_shield(server, damage, radius)
        save()
    if "real" in only:
        out["real"] = experiment_real(server, thrown, damage, radius)
        save()
    print(f"saved {path.relative_to(REPO)}")
    if args.write:
        write_model(out, damage, radius)


def write_model(out: dict, damage: float, radius: float) -> None:
    """he_model.json: what grenadelab.he needs, from one run's throws, stand-ins and curve."""
    choice = out["standins"]["choice"]
    curve = out["curve"]
    z = curve["reference"]["height"]
    feet = curve["feet"]
    falloff = {}
    for armor, _ in ARMORS:
        points = sorted((round(math.dist(r["detonation"], (feet[0], feet[1], feet[2] + z)), 1), r["victim"]["health"])
                        for r in curve["rows"] if r["armor"] == armor and r["victim"] and r["detonation"])
        falloff["armored" if armor else "unarmored"] = points
    ticks = Counter(r["result"]["detonateTicks"] for r in out["throws"] if r["result"]["status"] == "detonated")
    model = {
        "measured": out["measured"],
        "fuse_ticks": ticks.most_common(1)[0][0],
        "standin": {"entity": choice["entity"], "elasticity": choice["elasticity"], "fuse_ticks": choice["fuse_ticks"]},
        "damage": damage,
        "radius": radius,
        "reference_height": z,
        "falloff": falloff,
    }
    MODEL_FILE.write_text(json.dumps(model, indent=1) + "\n")
    print(f"saved {MODEL_FILE.name}")


if __name__ == "__main__":
    main()
