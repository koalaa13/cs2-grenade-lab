"""Measure what CS2 really does with an HE grenade, and (with --write) save it as our HE model.

    uv run python -m grenadelab.measure_he [--only throws,alone,unexploded,standins,curve,cover,shield,real] [--write]

  throws      Bots throw real HEs from spots all over the map (standing, jumping, running; level, up and down), 16 at a
              time: what the game sets on the grenade (bounce, gravity, fuse, damage, damage radius), how many ticks
              after it appears it goes off, and whether our throw model (measured with smokes) still predicts it.
  alone       Some of them again, one at a time: where they go off with no other HE around - the reference. Did the
              16 at a time go off at the same places (or did their explosions move each other)?
  unexploded  The same throws, 16 at a time, but kept from going off (the plugin pushes their fuse out) and traced:
              on which tick one is where it went off alone - the fuseTicks the search's bot throws are asked for -
              then a check with it.
  standins    Stand-ins launched exactly like them, traced: on which tick a stand-in is where the HE went off alone -
              the fuseTicks stand-ins are asked for - then a check with it.
  curve       Blasts on open floor, a victim at 0-500u, the HE on the floor and in the air, with and without armor:
              damage by distance, and the point of the body it's measured to.
  cover       Blasts around victims in corners: damage against which of the victim's head, chest and feet the HE
              can see (grenadelab.geometry).
  shield      Does another player standing in between take damage away?
  real        Real HEs thrown (one at a time) with enemy bots standing near where they go off, then the same points
              blasted with the same enemies: a blast must do what the real HE did.

A blast is a real HE set off at a point with enemy bots standing around (Server.blast). Everything is printed and
saved to data/he/<time>.json, after every experiment. --write saves grenadelab/he_model.json (needs throws, alone,
unexploded, standins and curve), which grenadelab.he loads. Re-run after a CS2 update.
"""

import argparse
import json
import math
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from grenadelab.he import thrower_spots
from grenadelab.nav import area_centres, floor_heights, spread_out
from grenadelab.server import REPO, Server
from grenadelab.throws import Throw

MAP = "de_mirage"
MODEL_FILE = Path(__file__).with_name("he_model.json")
OUT_DIR = REPO / "data" / "he"
SPOTS = 16
PITCHES = (-45.0, -20.0, 0.0, 20.0)
MOVEMENTS = ("stand", "jump", "run")
# How many of the throws are thrown again one at a time (one bot, ~2 s each).
ALONE = 32
# Unexploded HEs are followed this long, longer than any fuse.
FAR_FUSE = 200
TICK = 1 / 64
EYE, CHEST = 64.06, 40.0
# Curve: victim to HE distances (horizontal) and the HE's height above the victim's feet.
CURVE_OFFSETS = [float(d) for d in range(0, 501, 10)]
CURVE_HEIGHTS = (2.0, 40.0, 80.0)
ARMORS = ((100, True), (0, False))
STANDIN_ENTITIES = ("flashbang_projectile", "hegrenade_projectile")
# Cover: at most this many blasts for each pattern of what the HE can see of the victim (feet, chest, head).
COVER_PER_PATTERN = 25


def throw_of(row: dict) -> Throw:
    t = row["throw"]
    return Throw(tuple(t["feet"]), t["pitch"], t["yaw"], t["movement"], t["speed"])


def experiment_throws(server: Server) -> dict:
    spots = spread_out(area_centres(MAP), SPOTS * 4)[::4]
    throws = [Throw(s, p, 45.0 * (i % 8), m) for i, s in enumerate(spots) for p in PITCHES for m in MOVEMENTS]
    # Kept from going off: 16 at a time, real explosions pushed bots about to throw (standing ones moving at up to
    # 150 u/s when the HE left the hand) and moved HEs in flight - 17 of 32 went off elsewhere than thrown alone.
    results = server.bot_throw(throws, grenade="he", options={"trace": True, "fuseTicks": FAR_FUSE})
    usable = [(t, r) for t, r in zip(throws, results) if r["release"] and r["startFeet"]]
    print(f"throws: {len(usable)}/{len(throws)} HEs thrown; statuses {dict(Counter(r['status'] for r in results))}")
    infos = Counter(tuple(round(v, 4) for v in r["projectile"].values()) for _, r in usable)
    print(f"  grenade as thrown (elasticity, gravity, fuse s, damage, radius): {dict(infos)}")
    pos_err, vel_err = [], []
    for t, r in usable:
        pos, vel = Throw(tuple(r["startFeet"]), t.pitch, t.yaw, t.movement).launch()
        pos_err.append(math.dist(pos, r["release"]))
        vel_err.append(math.dist(vel, r["velocity"]))
    if usable:
        print(f"  throw model vs the game: release {statistics.median(pos_err):.2f}u median (max {max(pos_err):.2f}), "
              f"velocity {statistics.median(vel_err):.2f} u/s median (max {max(vel_err):.2f})")
    return {"throws": [{"throw": t.__dict__, "result": r} for t, r in zip(throws, results)]}


def experiment_alone(server: Server, thrown: dict) -> list[dict]:
    """ALONE of the throws, spread over every movement and pitch, thrown again by one bot that waits for each HE to
    go off before the next throw: real explosions, none of them near a throw."""
    rows = [row for row in thrown["throws"] if row["result"]["release"]]
    rows = rows[::max(1, len(rows) // ALONE)][:ALONE]
    results = server.bot_throw([throw_of(r) for r in rows], bots=1, grenade="he",
                               options={"trace": True, "holdThrower": True})
    alone = [{"throw": row["throw"], "result": r, "unexploded": row["result"]} for row, r in zip(rows, results)
             if r["status"] == "detonated"]
    ticks = Counter(a["result"]["detonateTicks"] for a in alone)
    print(f"alone: {len(alone)}/{len(rows)} went off, after {dict(sorted(ticks.items()))} ticks; the others: "
          f"{dict(Counter(r['status'] for r in results if r['status'] != 'detonated'))}")
    return alone


def closest_tick(path: list, path_start: int, point) -> tuple[int, float]:
    """The tick (after the grenade appeared) of the path point nearest point, and how near."""
    k = min(range(len(path)), key=lambda i: math.dist(path[i], point))
    return path_start + k, math.dist(path[k], point)


def experiment_unexploded(server: Server, alone: list[dict]) -> dict:
    """The throws experiment's unexploded HEs (16 at a time, traced) against the same throws gone off alone."""
    offsets, misses = [], []
    for a in alone:
        r = a["unexploded"]
        if r.get("path"):
            tick, miss = closest_tick(r["path"], r["pathStart"], a["result"]["rest"])
            offsets.append(tick - a["result"]["detonateTicks"])
            misses.append(miss)
    print(f"unexploded: nearest point to where it went off alone {statistics.median(misses):.2f}u median, max "
          f"{max(misses):.2f}u; on tick (unexploded - alone) {dict(Counter(offsets))}")
    fuse = Counter(a["result"]["detonateTicks"] for a in alone).most_common(1)[0][0] + Counter(offsets).most_common(1)[0][0]
    checked = server.bot_throw([throw_of(a) for a in alone], grenade="he", options={"fuseTicks": fuse})
    misses = [math.dist(r["rest"], a["result"]["rest"]) for a, r in zip(alone, checked) if r["rest"]]
    print(f"unexploded with fuseTicks {fuse}, 16 at a time: {sum(m < 0.01 for m in misses)}/{len(misses)} exactly where "
          f"it went off alone, median {statistics.median(misses):.2f}u, max {max(misses):.2f}u")
    return {"offsets": offsets, "fuse_ticks": fuse, "misses": misses}


def experiment_standins(server: Server, alone: list[dict]) -> dict:
    launches = [(tuple(a["result"]["release"]), tuple(a["result"]["velocity"])) for a in alone]
    elasticity = alone[0]["result"]["projectile"]["elasticity"]
    out: dict = {}
    for entity in STANDIN_ENTITIES:
        results = server.throw(launches, max_seconds=4, options={"entity": entity, "elasticity": elasticity, "trace": True})
        offsets, misses = [], []
        for a, s in zip(alone, results):
            if s.get("path"):
                tick, miss = closest_tick(s["path"], s["pathStart"], a["result"]["rest"])
                offsets.append(tick - a["result"]["detonateTicks"])
                misses.append(miss)
        print(f"standins ({entity}, elasticity {elasticity}): nearest point to where the HE went off "
              f"{statistics.median(misses):.2f}u median, max {max(misses):.2f}u; on tick (stand-in - HE) "
              f"{dict(Counter(offsets))}")
        out[entity] = {"offsets": offsets, "misses": misses}
    best = min(STANDIN_ENTITIES, key=lambda e: statistics.median(out[e]["misses"]))
    fuse = (Counter(a["result"]["detonateTicks"] for a in alone).most_common(1)[0][0]
            + Counter(out[best]["offsets"]).most_common(1)[0][0])
    results = server.throw(launches, max_seconds=4, options={"entity": best, "elasticity": elasticity, "fuseTicks": fuse})
    misses = [math.dist(s["rest"], a["result"]["rest"]) for a, s in zip(alone, results) if s["rest"]]
    print(f"standins with fuseTicks {fuse}: {sum(m < 0.01 for m in misses)}/{len(misses)} exactly where the HE went off, "
          f"median {statistics.median(misses):.2f}u, max {max(misses):.2f}u")
    out["choice"] = {"entity": best, "elasticity": elasticity, "fuse_ticks": fuse, "misses": misses}
    return out


def blast(server: Server, blasts: list[dict]) -> list[dict]:
    """Server.blast, each run of blasts with the same victims thrown from spots far from those blasts and victims."""
    results = []
    start = 0
    while start < len(blasts):
        end = start
        while end < len(blasts) and blasts[end]["victims"] == blasts[start]["victims"]:
            end += 1
        group = blasts[start:end]
        away = [b["pos"] for b in group] + [v["feet"] for v in group[0]["victims"]]
        results += server.blast(group, thrower_spots(MAP, away))
        start = end
    return results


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


def experiment_curve(server: Server) -> dict:
    spot, (dx, dy) = open_floor()
    print(f"curve: victim at ({spot[0]:.0f}, {spot[1]:.0f}, {spot[2]:.0f}), HEs along ({dx:.2f}, {dy:.2f})")
    rows = []
    for armor, helmet in ARMORS:
        victim = {"feet": list(spot), "yaw": 0.0, "armor": armor, "helmet": helmet}
        cells = [(d, h) for h in CURVE_HEIGHTS for d in CURVE_OFFSETS]
        blasts = [{"pos": [spot[0] + d * dx, spot[1] + d * dy, spot[2] + h], "victims": [victim]} for d, h in cells]
        # Twice: the same blast must do the same damage.
        results = blast(server, blasts + blasts)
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


def experiment_cover(server: Server) -> dict:
    """Victims at corner and wall spots, HEs on the floor 60-250u around them, picked so that every pattern of what the
    explosion can see of the victim (feet, chest, head) comes up: up to COVER_PER_PATTERN blasts of each."""
    from grenadelab import geometry
    from grenadelab.anchors import load_anchors
    scene = geometry.load_scene(MAP)
    corners, walls = load_anchors(MAP)
    picked: dict[tuple, list[dict]] = {}
    for spot in spread_out(corners + walls, 40):
        parts = [(spot[0], spot[1], spot[2] + z) for z in (4.0, CHEST, EYE)]
        for r in (60.0, 120.0, 180.0, 250.0):
            for i in range(36):
                a = i * math.pi / 18
                x, y = spot[0] + r * math.cos(a), spot[1] + r * math.sin(a)
                floors = [h for h in floor_heights(MAP, x, y) if abs(h - spot[2]) < 24]
                if not floors:
                    continue
                pos = (x, y, floors[0] + 2.0)
                sees = tuple(bool(s) for s in scene.visible_many([pos] * 3, parts))
                if len(picked.setdefault(sees, [])) < COVER_PER_PATTERN:
                    picked[sees].append({"pos": list(pos), "victims": [{"feet": list(spot), "armor": 0, "helmet": False}]})
    # One victim at a time, spot after spot.
    blasts = sorted((b for bs in picked.values() for b in bs), key=lambda b: b["victims"][0]["feet"])
    rows = []
    for b, res in zip(blasts, blast(server, blasts)):
        if res["status"] != "done":
            continue
        feet = res["victims"][0]["feet"]
        parts = [(feet[0], feet[1], feet[2] + z) for z in (4.0, CHEST, EYE)]
        seen = scene.visible_many([res["detonation"]] * 3, parts)
        rows.append({"spot": b["victims"][0]["feet"], "detonation": res["detonation"], "health": res["victims"][0]["health"],
                     "feet": feet, "sees": [bool(s) for s in seen]})
    print(f"cover: {len(rows)}/{len(blasts)} blasts done around {len({tuple(r['spot']) for r in rows})} corner and wall spots")
    for sees in sorted({tuple(r["sees"]) for r in rows}):
        hurt = [r["health"] for r in rows if tuple(r["sees"]) == sees]
        print(f"  HE sees feet/chest/head {''.join('x' if s else '.' for s in sees)}: {len(hurt):3d} blasts, "
              f"{sum(h > 0 for h in hurt)} hurt (damage {sorted(hurt)})")
    return {"rows": rows}


def experiment_shield(server: Server) -> dict:
    spot, (dx, dy) = open_floor()
    victim = {"feet": list(spot), "armor": 0, "helmet": False}
    blasts = []
    for d in (100.0, 150.0, 200.0):
        pos = [spot[0] + d * dx, spot[1] + d * dy, spot[2] + 40.0]
        between = {"feet": [spot[0] + d / 2 * dx, spot[1] + d / 2 * dy, spot[2]], "armor": 0, "helmet": False}
        blasts += [{"pos": pos, "victims": [victim]}, {"pos": pos, "victims": [victim, between]}]
    results = blast(server, blasts)
    rows = []
    for i, d in enumerate((100.0, 150.0, 200.0)):
        alone, shielded = results[2 * i], results[2 * i + 1]
        if alone["status"] != "done" or shielded["status"] != "done":
            print(f"shield: HE {d:.0f}u away: blasts failed ({alone['status']}, {shielded['status']})")
            continue
        rows.append({"distance": d, "alone": alone["victims"][0]["health"], "shielded": shielded["victims"][0]["health"],
                     "between": shielded["victims"][1]["health"]})
        print(f"shield: HE {d:.0f}u away: {rows[-1]['alone']} damage alone, {rows[-1]['shielded']} with a player halfway "
              f"(who takes {rows[-1]['between']})")
    return {"rows": rows}


HURT = re.compile(r"hurt (?P<who>.+) by .+ with \S*hegrenade\S*: -(?P<hp>\d+) hp -(?P<armor>\d+) armor, (?P<left>-?\d+) hp "
                  r"(?P<armor_left>\d+) armor left at \((?P<x>-?\d+), (?P<y>-?\d+), (?P<z>-?\d+)\)")


def experiment_real(server: Server, alone: list[dict]) -> dict:
    """HEs that went off alone near the floor, thrown again one at a time with three enemy bots standing 60, 120 and
    200u from where they go off (away from the way it came); then the same point blasted with the same enemies."""
    rows = []
    candidates = [a for a in alone if any(abs(h + 2 - a["result"]["rest"][2]) < 6
                                          for h in floor_heights(MAP, *a["result"]["rest"][:2]))]
    for a in candidates[:8]:
        r = a["result"]
        det = r["rest"]
        came = r["path"][-6] if len(r["path"]) > 6 else r["release"]
        away = math.atan2(det[1] - came[1], det[0] - came[0])
        blockers = []
        for d, turn in ((60.0, 1.2), (120.0, -1.2), (200.0, 0.0)):
            x, y = det[0] + d * math.cos(away + turn), det[1] + d * math.sin(away + turn)
            floors = [h for h in floor_heights(MAP, x, y) if abs(h - det[2]) < 30]
            if floors:
                blockers.append({"feet": [x, y, floors[0]], "team": "CT", "armor": 100})
        if not blockers:
            continue
        server._request("GET", "/events")
        [again] = server.bot_throw([throw_of(a)], bots=1, grenade="he", options={"blockers": blockers})
        hurts = [m.groupdict() for e in server._request("GET", "/events")["events"] if (m := HURT.search(e))]
        if again["status"] != "detonated" or math.dist(again["rest"], det) > 0.01:
            print(f"real: an HE went off elsewhere with the enemies there ({again['status']}); skipped")
            continue
        # Every enemy as it stood (hurt ones where the hurt log says), all blasted at once as they stood together.
        victims = []
        for b in blockers:
            hurt = next((h for h in hurts if math.dist((float(h["x"]), float(h["y"])), b["feet"][:2]) < 8), None)
            feet = [float(hurt["x"]), float(hurt["y"]), float(hurt["z"])] if hurt else b["feet"]
            victims.append({"feet": feet, "armor": 100, "helmet": True, "real": int(hurt["hp"]) if hurt else 0})
        [res] = blast(server, [{"pos": det, "victims": [{k: v[k] for k in ("feet", "armor", "helmet")} for v in victims]}])
        for j, v in enumerate(victims):
            v["blast"] = res["victims"][j]["health"] if res["status"] == "done" else None
            rows.append({"detonation": det, **v})
            print(f"real: enemy {math.dist(v['feet'][:2], det[:2]):4.0f}u from the HE: real HE {v['real']}, blast {v['blast']}")
    same = sum(r["real"] == r["blast"] for r in rows)
    print(f"real: a blast did what the real HE did to {same}/{len(rows)} enemies (positions from the hurt log, to 1u)")
    return {"rows": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="throws,alone,unexploded,standins,curve,cover,shield,real")
    parser.add_argument("--write", action="store_true", help=f"save the measured model to {MODEL_FILE.name}")
    args = parser.parse_args()
    only = set(args.only.split(","))
    server = Server()
    if server.status()["map"] != MAP:
        raise SystemExit(f"the server must be on {MAP}")
    out: dict = {"measured": time.strftime("%Y-%m-%d %H:%M")}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.json"

    def run(name: str, experiment):
        if name in only:
            out[name] = experiment()
            # Saved after every experiment: one failing doesn't lose the others.
            path.write_text(json.dumps(out))

    run("throws", lambda: experiment_throws(server)["throws"])
    thrown = {"throws": out.get("throws", [])}
    run("alone", lambda: experiment_alone(server, thrown))
    alone = out.get("alone", [])
    run("unexploded", lambda: experiment_unexploded(server, alone))
    run("standins", lambda: experiment_standins(server, alone))
    run("curve", lambda: experiment_curve(server))
    run("cover", lambda: experiment_cover(server))
    run("shield", lambda: experiment_shield(server))
    run("real", lambda: experiment_real(server, alone))
    print(f"saved {path.relative_to(REPO)}")
    if args.write:
        write_model(out)


def write_model(out: dict) -> None:
    """he_model.json: what grenadelab.he needs, from one run's throws, alone, unexploded, standins and curve."""
    choice = out["standins"]["choice"]
    curve = out["curve"]
    z = curve["reference"]["height"]
    feet = curve["feet"]
    falloff = {}
    for armor, _ in ARMORS:
        points = sorted((round(math.dist(r["detonation"], (feet[0], feet[1], feet[2] + z)), 1), r["victim"]["health"])
                        for r in curve["rows"] if r["armor"] == armor and r["victim"] and r["detonation"])
        falloff["armored" if armor else "unarmored"] = points
    info = next(r["result"]["projectile"] for r in out["throws"] if r["result"].get("projectile"))
    model = {
        "measured": out["measured"],
        "fuse_ticks": Counter(a["result"]["detonateTicks"] for a in out["alone"]).most_common(1)[0][0],
        "bot_fuse_ticks": out["unexploded"]["fuse_ticks"],
        "standin": {"entity": choice["entity"], "elasticity": choice["elasticity"], "fuse_ticks": choice["fuse_ticks"]},
        "damage": info["damage"],
        "radius": info["damageRadius"],
        "reference_height": z,
        "falloff": falloff,
    }
    MODEL_FILE.write_text(json.dumps(model, indent=1) + "\n")
    print(f"saved {MODEL_FILE.name}")


if __name__ == "__main__":
    main()
