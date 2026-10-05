"""Measure what CS2 really does with a molotov (and the CT incendiary): where it bursts, the fire it makes, and whom
the fire hurts. With --write, save it as our molotov model.

    uv run python -m grenadelab.measure_molotov [--only throws,repeat,incendiary,hurt,reach,standins,byname] [--write]
                                                [--load data/molotov/<time>.json]

  throws      Bots throw real molotovs from spots all over the map (standing, jumping, running; level, up and down), 16
              at a time: what the game sets on the grenade (bounce, gravity, fuse), when and where it bursts (on a
              floor, or in the air when its timer runs out), the fire it makes (flames, how far, how long), and whether
              our throw model (measured with smokes) still predicts the launch.
  repeat      Some of them again, 16 at a time three times and one at a time once: does the same throw always burst at
              the same place and burn exactly the same fire? Do fires burning together change each other?
  incendiary  The same throws with incendiaries (the CT molotov): the same burst? Its fire's flames, reach and life.
  hurt        Real molotovs thrown one at a time with enemy bots standing in and around where their fire burns: which
              flames hurt a player (how near, in which direction), from when, and how much.
  reach       The same, with the enemies placed where the shape of the reach matters (a circle around a player's feet, or
              around a player's box), and hanging in the air above the flames: how high it reaches.
  standins    Flashbangs (a smoke's stand-ins) launched exactly like the throws' molotovs, traced: do they fly the same
              way until the molotov burst? With the plugin finding their first touch of a surface flat enough (BurstSlope)
              and the molotov's fuse in the air: how near is that to where the molotov really burst?
  byname      (last) Molotovs created by the plugin (not thrown), launched exactly like the real ones, with and without a
              bot as their thrower: do they burst and burn as the real ones did? (Measured: they never burst.)

Everything is printed and saved to data/molotov/<time>.json after every experiment. --write saves
grenadelab/molotov_model.json (needs throws, incendiary, hurt, reach and standins). Re-run after a CS2 update.
"""

import argparse
import json
import math
import random
import statistics
import time
from collections import Counter

from grenadelab.nav import area_centres, floor_heights, spread_out
from grenadelab.server import REPO, Server
from grenadelab.throws import Throw

MAP = "de_mirage"
OUT_DIR = REPO / "data" / "molotov"
MODEL_FILE = REPO / "grenadelab" / "molotov_model.json"
SPOTS = 16
PITCHES = (-45.0, -20.0, 0.0, 20.0)
MOVEMENTS = ("stand", "jump", "run")
# What the plugin says the game set on a thrown molotov (bot throws).
GRENADE_FIELDS = ("elasticity", "gravityScale", "fuse", "incGrenade")
# Repeat: this many throws (from different spots), thrown again REPEATS times 16 at a time, then once alone.
REPEAT = 16
REPEATS = 3
# Hurt: fires to stand victims around, and victims a fire (the batch also needs a bot to throw; 16 bots at most).
HURT_FIRES = 6
VICTIMS = 12
# Two bots closer than this push each other (hull 32u wide).
VICTIM_GAP = 40.0
# Victims stand this far (horizontally) from a flame: where the line between hurt and not hurt should be.
VICTIM_OFFSETS = (0.0, 16.0, 24.0, 32.0, 40.0, 48.0, 56.0, 64.0, 80.0, 100.0)


def throw_of(row: dict) -> Throw:
    t = row["throw"]
    return Throw(tuple(t["feet"]), t["pitch"], t["yaw"], t["movement"], t["speed"])


def burned(r: dict) -> bool:
    return r.get("status") == "burned" and bool((r.get("fire") or {}).get("flames"))


def flames_of(fire: dict) -> list[tuple[tuple[float, ...], int]]:
    """A fire's flames: position (to 0.01u) and start tick after the fire appeared, in order."""
    return sorted((tuple(round(c, 2) for c in f["pos"]), f["start"] - fire["start"]) for f in fire["flames"])


def fire_gap(a: dict, b: dict) -> float:
    """How far apart two fires are: the farthest any flame of one is from the nearest flame of the other (u)."""
    pa, pb = [f["pos"] for f in a["flames"]], [f["pos"] for f in b["flames"]]
    if not pa or not pb:
        return math.inf
    return max(max(min(math.dist(p, q) for q in pb) for p in pa), max(min(math.dist(p, q) for q in pa) for p in pb))


def same_fire(a: dict | None, b: dict | None) -> bool:
    return bool(a and b) and flames_of(a) == flames_of(b) and a["end"] - a["start"] == b["end"] - b["start"]


def fire_summary(fires: list[dict]) -> str:
    durations = Counter(f["end"] - f["start"] for f in fires)
    counts = Counter(len(f["flames"]) for f in fires)
    reach = [max(math.dist(fl["pos"][:2], f["origin"][:2]) for fl in f["flames"]) for f in fires]
    drop = [min(fl["pos"][2] - f["origin"][2] for fl in f["flames"]) for f in fires]
    spread = [max(fl["start"] for fl in f["flames"]) - f["start"] for f in fires]
    return (f"{len(fires)} fires: burned {dict(sorted(durations.items()))} ticks; flames {dict(sorted(counts.items()))}; "
            f"reach {min(reach):.0f}-{max(reach):.0f}u (median {statistics.median(reach):.0f}); lowest flame "
            f"{min(drop):.0f}-{max(drop):.0f}u below the origin; last flame lit {min(spread)}-{max(spread)} ticks in; "
            f"types {dict(Counter(f['infernoType'] for f in fires))}, flame lifetime {dict(Counter(f['flameLifetime'] for f in fires))}, "
            f"max flames {dict(Counter(f['maxFlames'] for f in fires))}, seeds {dict(Counter(f.get('seed') for f in fires))}")


def floor_below(point) -> float | None:
    """Height of the floor under a point (nav mesh), None if there is none below it."""
    below = [h for h in floor_heights(MAP, point[0], point[1]) if h <= point[2] + 1]
    return max(below) if below else None


def experiment_throws(server: Server, grenade: str = "molotov") -> list[dict]:
    spots = spread_out(area_centres(MAP), SPOTS * 4)[::4]
    throws = [Throw(s, p, 45.0 * (i % 8), m) for i, s in enumerate(spots) for p in PITCHES for m in MOVEMENTS]
    results = server.bot_throw(throws, options={"grenade": grenade, "trace": True})
    report_throws(throws, results)
    return [{"throw": t.__dict__, "result": r} for t, r in zip(throws, results)]


def report_throws(throws: list[Throw], results: list[dict]) -> None:
    usable = [(t, r) for t, r in zip(throws, results) if r.get("release") and r.get("startFeet")]
    print(f"throws: {len(usable)}/{len(throws)} thrown; statuses {dict(Counter(r['status'] for r in results))}")
    print(f"  grenade as thrown (elasticity, gravity, fuse s, incendiary): "
          f"{dict(Counter(tuple(r.get(k) for k in GRENADE_FIELDS) for _, r in usable))}")
    pos_err, vel_err = [], []
    for t, r in usable:
        pos, vel = Throw(tuple(r["startFeet"]), t.pitch, t.yaw, t.movement).launch()
        pos_err.append(math.dist(pos, r["release"]))
        vel_err.append(math.dist(vel, r["velocity"]))
    if usable:
        print(f"  throw model vs the game: release {statistics.median(pos_err):.2f}u median (max {max(pos_err):.2f}), "
              f"velocity {statistics.median(vel_err):.2f} u/s median (max {max(vel_err):.2f})")
    ticks = Counter(r["detonateTicks"] for _, r in usable if r.get("detonateTicks") is not None)
    print(f"  burst after (ticks: count) {dict(sorted(ticks.items()))}")
    late = max(ticks) if ticks else None
    for label, rows in (("on the timer", [r for _, r in usable if r.get("detonateTicks") == late]),
                        ("before it", [r for _, r in usable if r.get("detonateTicks") not in (None, late)])):
        heights = []
        for r in rows:
            floor = floor_below(r["rest"]) if r.get("rest") else None
            fire = r.get("fire")
            heights.append((round(r["rest"][2] - floor, 1) if floor is not None else None,
                            round(r["rest"][2] - fire["origin"][2], 1) if fire else None, r["status"]))
        print(f"  burst {label}: {len(rows)}; (height above the nav floor, above its fire's origin, status): "
              f"{sorted(heights, key=lambda h: (h[0] is None, h[0] or 0))}")
    fires = [r["fire"] for _, r in usable if burned(r)]
    if fires:
        print(f"  {fire_summary(fires)}")
        gaps = [math.dist(r["rest"], r["fire"]["origin"]) for _, r in usable if burned(r)]
        print(f"  molotov_detonate's point to its fire's origin: {statistics.median(gaps):.1f}u median, max {max(gaps):.1f}u")


def pick_repeats(thrown: list[dict]) -> list[dict]:
    """REPEAT throws that burned a fire, one per spot, as many on-the-timer bursts as other ones."""
    by_spot: dict[tuple, list[dict]] = {}
    for row in thrown:
        if burned(row["result"]):
            by_spot.setdefault(tuple(row["throw"]["feet"]), []).append(row)
    picked = []
    for i, rows in enumerate(by_spot.values()):
        rows = sorted(rows, key=lambda r: r["result"]["detonateTicks"])
        picked.append(rows[0] if i % 2 else rows[-1])
    return picked[:REPEAT]


def experiment_repeat(server: Server, thrown: list[dict]) -> dict:
    rows = pick_repeats(thrown)
    throws = [throw_of(r) for r in rows]
    rounds = [server.bot_throw(throws, options={"grenade": "molotov"}) for _ in range(REPEATS)]
    alone = server.bot_throw(throws, bots=1, options={"grenade": "molotov", "holdThrower": True})
    print(f"repeat: {len(rows)} throws, {REPEATS} times 16 at a time, once alone")
    same, gaps, origins, seeds = 0, [], [], Counter()
    for i, row in enumerate(rows):
        runs = [row["result"]] + [rnd[i] for rnd in rounds] + [alone[i]]
        fires = [r.get("fire") for r in runs]
        ok = all(same_fire(fires[0], f) for f in fires[1:])
        same += ok
        seeds.update(f.get("seed") for f in fires if f)
        origins.append(max(math.dist(fires[0]["origin"], f["origin"]) if f else math.inf for f in fires[1:]))
        gaps.append(max(fire_gap(fires[0], f) if f else math.inf for f in fires[1:]))
        if not ok:
            print(f"  throw {i}: fires differ - statuses {[r['status'] for r in runs]}, origins up to {origins[-1]:.2f}u "
                  f"apart, flames up to {gaps[-1]:.1f}u, flame counts {[len(f['flames']) if f else None for f in fires]}")
    print(f"repeat: {same}/{len(rows)} burned exactly the same fire every time (flames to 0.01u and tick); fire origins "
          f"up to {max(origins):.2f}u apart; seeds {dict(seeds)}")
    return {"rows": rows, "rounds": rounds, "alone": alone}


def experiment_incendiary(server: Server, rows: list[dict]) -> dict:
    throws = [throw_of(r) for r in rows]
    results = server.bot_throw(throws, options={"grenade": "incgrenade"})
    print(f"incendiary: statuses {dict(Counter(r['status'] for r in results))}; grenade as thrown "
          f"{dict(Counter(tuple(r.get(k) for k in GRENADE_FIELDS) for r in results))}")
    bursts = [math.dist(r["rest"], row["result"]["rest"]) for row, r in zip(rows, results) if r.get("rest")]
    print(f"  burst where the molotov did: {sum(b < 0.01 for b in bursts)}/{len(bursts)} (max {max(bursts):.2f}u off)")
    fires = [r["fire"] for r in results if burned(r)]
    if fires:
        print(f"  {fire_summary(fires)}")
    return {"results": results}


def experiment_byname(server: Server, repeat: dict) -> dict:
    """Molotovs created by name, launched like the alone throws of repeat, with the grenade's bounce, gravity and fuse."""
    alone = [r for r in repeat["alone"] if r.get("release") and burned(r)]
    first = alone[0]
    launches = [(tuple(r["release"]), tuple(r["velocity"])) for r in alone]
    out = {}
    for label, thrower in (("with a thrower", True), ("without one", False)):
        options = {"grenade": "molotov", "elasticity": first["elasticity"], "gravityScale": first["gravityScale"],
                   "fuseSeconds": first["fuse"], "thrower": thrower, "trace": True}
        results = server.throw(launches, max_seconds=20, options=options)
        same = sum(same_fire(r.get("fire"), a["fire"]) for r, a in zip(results, alone))
        bursts = [math.dist(r["rest"], a["rest"]) for r, a in zip(results, alone) if r.get("rest")]
        ticks = Counter(r.get("detonateTicks", -1) - a["detonateTicks"] for r, a in zip(results, alone) if r.get("rest"))
        gaps = [fire_gap(r["fire"], a["fire"]) for r, a in zip(results, alone) if r.get("fire")]
        print(f"byname {label}: statuses {dict(Counter(r['status'] for r in results))}; burst where the real one did "
              f"{sum(b < 0.01 for b in bursts)}/{len(bursts)} (max {max(bursts, default=0):.2f}u off), burst tick (stand-in - "
              f"real) {dict(ticks)}; the same fire {same}/{len(alone)}"
              + (f", flames up to {max(gaps):.1f}u off" if gaps else ""))
        out["thrower" if thrower else "no_thrower"] = results
    return out


def real_flights(thrown: list[dict]) -> list[dict]:
    """The throws that burst (with or without a fire) and were traced: their launch, flight and burst."""
    return [r["result"] for r in thrown
            if r["result"].get("release") and r["result"].get("path") and r["result"].get("detonateTicks")
            and r["result"]["status"] in ("burned", "nofire")]


def experiment_standins(server: Server, thrown: list[dict]) -> dict:
    """Flashbang stand-ins launched like the throws' real molotovs: first only traced (does a stand-in fly as the
    molotov did until it burst?), then with BurstSlope and the molotov's fuse (where does the plugin say it bursts?)."""
    real = real_flights(thrown)
    first = real[0]
    launches = [(tuple(r["release"]), tuple(r["velocity"])) for r in real]
    traced = server.throw(launches, max_seconds=3, options={"elasticity": first["elasticity"], "trace": True})
    offsets, gaps = Counter(), []
    for r, s in zip(real, traced):
        if not s.get("path"):
            continue
        # The stand-in's path point matching each of the molotov's (same tick after appearing, up to an offset).
        by_tick = {s["pathStart"] + k: p for k, p in enumerate(s["path"])}
        best = min(range(-3, 4), key=lambda o: sum(math.dist(p, by_tick.get(r["pathStart"] + k + o, (1e9,) * 3))
                                                   for k, p in enumerate(r["path"][:-1])))
        offsets[best] += 1
        gaps.append(max(math.dist(p, by_tick[r["pathStart"] + k + best]) for k, p in enumerate(r["path"][:-1])
                        if r["pathStart"] + k + best in by_tick))
    offset = offsets.most_common(1)[0][0]
    print(f"standins: {len(gaps)}/{len(real)} traced; stand-in tick - molotov tick {dict(offsets)}; the farthest a "
          f"stand-in was from its molotov until the burst: {statistics.median(gaps):.2f}u median, max {max(gaps):.2f}u, "
          f"{sum(g < 0.01 for g in gaps)} exactly on it")
    air = Counter(r["detonateTicks"] for r in real).most_common(1)[0][0]
    fuse = air + offset
    bursts = server.throw(launches, max_seconds=3, options={"elasticity": first["elasticity"], "burstSlope": 30.0,
                                                            "fuseTicks": fuse})
    report_bursts(real, bursts, offset)
    return {"traced": traced, "offset": offset, "fuse_ticks": fuse, "bursts": bursts}


def report_bursts(real: list[dict], bursts: list[dict], offset: int) -> None:
    """How near the stand-ins' bursts are to the molotovs': on the same tick, how far from the burst (molotov_detonate)
    and from where its fire started."""
    same_tick, off, from_fire, on_timer = 0, [], [], Counter()
    for r, b in zip(real, bursts):
        if b.get("status") != "detonated" or not b.get("rest"):
            continue
        same_tick += b["detonateTicks"] - offset == r["detonateTicks"]
        off.append(math.dist(b["rest"], r["rest"]))
        if r.get("fire"):
            from_fire.append(math.dist(b["rest"][:2], r["fire"]["origin"][:2]))
        on_timer[(r["detonateTicks"] == max(x["detonateTicks"] for x in real), b.get("normal") is None)] += 1
    print(f"  bursts: {len(off)}/{len(real)} detonated, {same_tick} on the molotov's tick; from the molotov's burst "
          f"{statistics.median(off):.2f}u median, 90% within {sorted(off)[int(len(off) * 0.9)]:.1f}u, max {max(off):.1f}u; "
          f"from its fire's origin (horizontally) {statistics.median(from_fire):.2f}u median, max {max(from_fire):.1f}u")
    print(f"  (molotov burst on its timer, stand-in on its fuse): {dict(on_timer)}")
    worst = sorted(zip(real, bursts), key=lambda rb: -math.dist(rb[1]["rest"], rb[0]["rest"]) if rb[1].get("rest") else 0)
    for r, b in worst[:5]:
        print(f"    molotov tick {r['detonateTicks']} at {[round(v) for v in r['rest']]}; stand-in tick "
              f"{b.get('detonateTicks')} at {[round(v) for v in b.get('rest') or []]}, normal "
              f"{[round(v, 2) for v in b.get('normal') or []]}")


def victim_spots(fire: dict, rng: random.Random) -> list[list[float]]:
    """VICTIMS feet around a fire: each at one of VICTIM_OFFSETS from a flame (horizontally, any direction), on a floor
    at most 32u above or below it, VICTIM_GAP from each other."""
    spots: list[list[float]] = []
    flames = [f["pos"] for f in fire["flames"]]
    offsets = list(VICTIM_OFFSETS) * 3
    rng.shuffle(offsets)
    for d in offsets:
        if len(spots) == VICTIMS:
            break
        flame = rng.choice(flames)
        a = rng.uniform(0, 2 * math.pi)
        x, y = flame[0] + d * math.cos(a), flame[1] + d * math.sin(a)
        floors = [h for h in floor_heights(MAP, x, y) if abs(h - flame[2]) < 32]
        if floors and all(math.dist((x, y), s[:2]) >= VICTIM_GAP for s in spots):
            spots.append([x, y, min(floors, key=lambda h: abs(h - flame[2]))])
    return spots


def experiment_hurt(server: Server, repeat: dict) -> dict:
    """HURT_FIRES throws whose fire repeated exactly, thrown one at a time with VICTIMS enemies standing around where
    their fire burns (armor on every other one)."""
    rng = random.Random(7)
    rows = []
    candidates = [(row, a) for row, a in zip(repeat["rows"], repeat["alone"])
                  if burned(a) and same_fire(row["result"]["fire"], a["fire"])]
    for row, known in candidates[:HURT_FIRES]:
        spots = victim_spots(known["fire"], rng)
        blockers = [{"feet": s, "yaw": rng.uniform(-180, 180), "team": "CT", "armor": 100 if i % 2 else 0, "helmet": False}
                    for i, s in enumerate(spots)]
        [r] = server.bot_throw([throw_of(row)], bots=1, options={"grenade": "molotov", "holdThrower": True,
                                                                 "blockers": blockers})
        fire = r.get("fire")
        print(f"hurt: {r['status']}, {len(blockers)} victims; the fire is "
              f"{'the same as without them' if same_fire(fire, known['fire']) else 'different'}"
              + (f" ({fire_gap(fire, known['fire']):.1f}u)" if fire and not same_fire(fire, known["fire"]) else ""))
        rows.append({"throw": row["throw"], "blockers": blockers, "result": r})
    analyse_hurt(rows)
    return {"rows": rows}


def damage_ticks(fire: dict) -> list[int]:
    """The ticks the fire did damage on: whenever any player took some."""
    return sorted({h["tick"] for h in fire.get("hurts") or []})


def nearest_flames(fire: dict, feet, tick: int) -> dict:
    """At tick, the flame lit by then nearest to feet in each sense: horizontally (circle), by the larger of |dx| and
    |dy| (square), and among those within 80u horizontally the one nearest in height; with how far and how high."""
    lit = [f["pos"] for f in fire["flames"] if f["start"] <= tick]
    if not lit:
        return {}
    circle = min(lit, key=lambda p: math.dist(p[:2], feet[:2]))
    square = min(lit, key=lambda p: max(abs(p[0] - feet[0]), abs(p[1] - feet[1])))
    return {"circle": math.dist(circle[:2], feet[:2]), "circle_dz": feet[2] - circle[2],
            "square": max(abs(square[0] - feet[0]), abs(square[1] - feet[1])), "square_dz": feet[2] - square[2],
            "flames": [(math.dist(p[:2], feet[:2]), feet[2] - p[2]) for p in lit]}


def damage_samples(rows: list[dict]) -> list[dict]:
    """Every victim of every fire at every tick the fire did damage: hurt or not, where it stood, and every flame lit by
    then. A fire records where its victims stood (standing: null for one not placed, or not on CT); runs before it did
    (the first hurt runs) only count victims hurt at least once - more than 10 left some on T, never hurt - standing."""
    samples = []
    for n, row in enumerate(rows):
        fire = row["result"].get("fire")
        if not fire or not fire["flames"] or row["result"]["status"] == "collided":
            continue  # a molotov that touched a victim: fine, but not the fire it was thrown for
        hurts = fire.get("hurts") or []
        recorded = fire.get("standing") is not None
        standing = fire["standing"] if recorded else [b["feet"] for b in row["blockers"]]
        for i, (b, at) in enumerate(zip(row["blockers"], standing)):
            mine = {h["tick"]: h for h in hurts if h["victim"] == i}
            if at is None or (not recorded and (not mine or b.get("float"))):
                continue
            for t in damage_ticks(fire):
                feet = mine[t]["feet"] if t in mine and mine[t]["feet"] else at
                near = nearest_flames(fire, feet, t)
                if near:
                    lit = [f["pos"] for f in fire["flames"] if f["start"] <= t]
                    samples.append({"row": n, "victim": i, "tick": t, "hurt": t in mine, "float": b.get("float", False),
                                    "feet": feet, "box": [box_distance(q, feet) for q in lit],
                                    "dz": [feet[2] - q[2] for q in lit], **near})
    return samples


# Not measured: a victim below a flame (no fire burned above one). Taken as the player's height - a flame touching the
# player's box from above - which is what the reach in height above a flame suggests (the flame's own box, 0 to ~64u up).
BELOW = 72.0


def reach_errors(samples: list[dict], reach: float, above: float, below: float = BELOW) -> int:
    """How many victim-ticks the rule gets wrong: hurt when a lit flame is within reach of the player's box horizontally,
    at most above under their feet and at most below over them."""
    wrong = 0
    for s in samples:
        hit = any(b <= reach and -below <= dz <= above for b, dz in zip(s["box"], s["dz"]))
        wrong += hit != s["hurt"]
    return wrong


def fit_reach(samples: list[dict]) -> dict:
    """The reach rule that gets the fewest victim-ticks wrong (reach_errors): the middle of the best ranges of reach and
    height. Also how well a circle around the feet or a square (the larger of |dx| and |dy|) do among victims level with
    the flames."""
    level = [s for s in samples if all(abs(dz) <= 16 for h, dz in s["flames"] if h <= 90)]
    for shape in ("circle", "square"):
        hurt = [s[shape] for s in level if s["hurt"]]
        unhurt = [s[shape] for s in level if not s["hurt"]]
        print(f"  level with the flames ({len(level)} victim-ticks), by {shape} around the feet: hurt up to "
              f"{max(hurt, default=0):.1f}u, not hurt from {min(unhurt, default=math.inf):.1f}u")
    grid = [(reach_errors(samples, r / 4, a), r / 4, a) for r in range(200, 281) for a in range(40, 101, 2)]
    fewest = min(g[0] for g in grid)
    best = [(r, a) for e, r, a in grid if e == fewest]
    reach = (min(r for r, _ in best) + max(r for r, _ in best)) / 2
    above = float(round((min(a for r, a in best if r == min(best)[0]) + max(a for r, a in best if r == min(best)[0])) / 2))
    print(f"  the player's box within {min(r for r, _ in best):.2f}-{max(r for r, _ in best):.2f}u of a lit flame, its "
          f"feet at most {min(a for _, a in best)}-{max(a for _, a in best)}u above it: {fewest} of {len(samples)} "
          f"victim-ticks wrong")
    wrong: dict[tuple, int] = {}
    for s in samples:
        hit = any(b <= reach and -BELOW <= dz <= above for b, dz in zip(s["box"], s["dz"]))
        if hit != s["hurt"]:
            wrong[(s["row"], s["victim"], s["hurt"])] = wrong.get((s["row"], s["victim"], s["hurt"]), 0) + 1
    for (row, victim, hurt), n in sorted(wrong.items()):
        print(f"    fire {row}, victim {victim}: {n} ticks {'hurt' if hurt else 'not hurt'} against the rule")
    return {"reach": reach, "above": above, "below": BELOW, "wrong": fewest, "samples": len(samples)}


def reach_candidates(fire: dict) -> list[list[float]]:
    """Floor points (an 8u grid, on any floor within 100u of the fire's height) up to 130u from its flames."""
    flames = [f["pos"] for f in fire["flames"]]
    xs = [p[0] for p in flames]
    ys = [p[1] for p in flames]
    points = []
    for x in range(int(min(xs)) - 128, int(max(xs)) + 129, 8):
        for y in range(int(min(ys)) - 128, int(max(ys)) + 129, 8):
            if min(math.dist((x, y), p[:2]) for p in flames) > 130:
                continue
            for h in floor_heights(MAP, x, y):
                if abs(h - fire["origin"][2]) <= 100:
                    points.append([float(x), float(y), h])
    return points


def box_distance(flame, feet) -> float:
    """Horizontal distance from a flame to a player's 32u-wide box standing at feet."""
    return math.hypot(max(abs(flame[0] - feet[0]) - 16, 0), max(abs(flame[1] - feet[1]) - 16, 0))


# Hanging victims: this high above the flames the fire starts with (the first run: hurt 56u above a flame, not 92u).
HANG_HEIGHTS = (40.0, 52.0, 60.0, 68.0, 76.0, 88.0)


def reach_victims(fire: dict, rng: random.Random, ground: int = 9) -> list[dict]:
    """Victims for the reach experiment around a fire repeated exactly. On the floor where the two shapes the first runs
    left open disagree - within 79u of a lit flame's centre but more than 60u from a player's box there (straight along
    an axis) - or else near that edge; and hanging above the flames lit before the fire first does damage, one each."""
    ticks = [fire["start"] + 27 + round(12.8 * k) for k in range(33)]
    disagree, edge = [], []
    for p in reach_candidates(fire):
        lits = [[f["pos"] for f in fire["flames"] if f["start"] <= t] for t in ticks]
        cases = [(min(math.dist(q[:2], p[:2]) for q in lit), min(box_distance(q, p) for q in lit),
                  min(abs(q[2] - p[2]) for q in lit if math.dist(q[:2], p[:2]) < 90) if any(
                      math.dist(q[:2], p[:2]) < 90 for q in lit) else 999) for lit in lits if lit]
        if any(c <= 79 and b >= 60.5 and dz <= 8 for c, b, dz in cases):
            disagree.append(p)
        elif any(74 <= c <= 86 and dz <= 8 for c, b, dz in cases):
            edge.append(p)
    chosen: list[list[float]] = []
    for pool in (disagree, edge):
        pool = pool[:]
        rng.shuffle(pool)
        for p in pool:
            if len(chosen) >= ground:
                break
            if all(math.dist(p[:2], c[:2]) >= VICTIM_GAP or abs(p[2] - c[2]) > 72 for c in chosen):
                chosen.append(p)
    victims = [{"feet": p, "yaw": 0.0, "team": "CT", "armor": 0, "helmet": False} for p in chosen]
    early = [f["pos"] for f in fire["flames"] if f["start"] < fire["start"] + 27]
    victims += [{"feet": [q[0], q[1], q[2] + h], "yaw": 0.0, "team": "CT", "armor": 0, "helmet": False, "float": True}
                for q, h in zip(early, HANG_HEIGHTS)]
    return victims


def experiment_reach(server: Server, repeat: dict) -> dict:
    """Fires that repeated exactly, thrown again one at a time with reach_victims standing (and hanging) around."""
    rng = random.Random(11)
    rows = []
    candidates = [(row, a) for row, a in zip(repeat["rows"], repeat["alone"])
                  if burned(a) and same_fire(row["result"]["fire"], a["fire"])]
    for row, known in candidates[:HURT_FIRES]:
        blockers = reach_victims(known["fire"], rng)
        [r] = server.bot_throw([throw_of(row)], bots=1, options={"grenade": "molotov", "holdThrower": True,
                                                                 "blockers": blockers})
        fire = r.get("fire")
        placed = sum(f is not None for f in (fire or {}).get("standing") or [])
        print(f"reach: {r['status']}, {placed}/{len(blockers)} victims placed; the fire is "
              f"{'the same as without them' if same_fire(fire, known['fire']) else 'different'}")
        rows.append({"throw": row["throw"], "blockers": blockers, "result": r})
    samples = damage_samples(rows)
    floating = [s for s in samples if s["float"]]
    print(f"reach: {len(samples)} victim-ticks, {sum(s['hurt'] for s in samples)} hurt; hanging victims hurt "
          f"{sum(s['hurt'] for s in floating)}/{len(floating)}")
    fit_reach(samples)
    return {"rows": rows}


def victim_cases(rows: list[dict]) -> list[dict]:
    """Per victim of every burned fire: where it stood, whether and when it was hurt, and how near the nearest flame was
    (horizontal distance, the larger of |dx| and |dy|, and the height of the victim's feet above the flame)."""
    cases = []
    for row in rows:
        fire = row["result"].get("fire")
        if not fire or not fire["flames"]:
            continue
        hurts = fire.get("hurts") or []
        for i, b in enumerate(row["blockers"]):
            mine = [h for h in hurts if h["victim"] == i]
            feet = mine[0]["feet"] if mine and mine[0]["feet"] else b["feet"]
            near = min(fire["flames"], key=lambda f: math.dist(f["pos"][:2], feet[:2]))
            box = min(fire["flames"], key=lambda f: max(abs(f["pos"][0] - feet[0]), abs(f["pos"][1] - feet[1])))
            cases.append({
                "armor": b["armor"], "feet": feet, "hurt": len(mine), "health": sum(h["health"] for h in mine),
                "armor_taken": sum(h["armor"] for h in mine), "weapons": sorted({h["weapon"] for h in mine}),
                "first": min((h["tick"] for h in mine), default=None), "last": max((h["tick"] for h in mine), default=None),
                "distance": math.dist(near["pos"][:2], feet[:2]), "dz": feet[2] - near["pos"][2], "near_start": near["start"],
                "box": max(abs(box["pos"][0] - feet[0]), abs(box["pos"][1] - feet[1])), "box_dz": feet[2] - box["pos"][2],
                "fire_start": fire["start"], "fire_end": fire["end"],
            })
    return cases


def analyse_hurt(rows: list[dict]) -> None:
    cases = victim_cases(rows)
    if not cases:
        print("hurt: no victims around a fire")
        return
    print("hurt: victims by distance to the nearest flame (horizontal), hurt or not:")
    for c in sorted(cases, key=lambda c: c["distance"]):
        print(f"  {c['distance']:6.1f}u (box {c['box']:5.1f}u, {c['dz']:+5.1f}u up), armor {c['armor']:3d}: "
              + (f"hurt {c['hurt']} times, -{c['health']} hp -{c['armor_taken']} armor, ticks {c['first']}-{c['last']} "
                 f"(flame lit {c['near_start']}, fire {c['fire_start']}-{c['fire_end']}) {c['weapons']}" if c["hurt"] else "not hurt"))
    for key in ("distance", "box"):
        hurt = [c[key] for c in cases if c["hurt"]]
        unhurt = [c[key] for c in cases if not c["hurt"]]
        print(f"  by {key}: hurt up to {max(hurt, default=0):.1f}u, not hurt from {min(unhurt, default=math.inf):.1f}u")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="throws,repeat,incendiary,hurt,reach,standins,byname")
    parser.add_argument("--write", action="store_true", help=f"save the measured model to {MODEL_FILE.name}")
    parser.add_argument("--load", help="a data/molotov/<time>.json to take earlier experiments from")
    args = parser.parse_args()
    only = set(args.only.split(",")) - {"", "none"}
    # Waits out a bot batch still running from an earlier, interrupted run. None needed to --write from --load alone.
    server = Server(retry=True) if only else None
    if server and server.status()["map"] != MAP:
        raise SystemExit(f"the server must be on {MAP}")
    out: dict = json.loads((REPO / args.load).read_text()) if args.load else {}
    # The first runs called the molotovs created by name "standins".
    if "thrower" in out.get("standins", {}):
        out["byname"] = out.pop("standins")
    if only or "measured" not in out:
        out["measured"] = time.strftime("%Y-%m-%d %H:%M")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.json"

    def run(name: str, experiment):
        if name in only:
            out[name] = experiment()
            # Saved after every experiment: one failing doesn't lose the others.
            path.write_text(json.dumps(out))

    run("throws", lambda: experiment_throws(server))
    run("repeat", lambda: experiment_repeat(server, out["throws"]))
    run("incendiary", lambda: experiment_incendiary(server, out["repeat"]["rows"]))
    run("hurt", lambda: experiment_hurt(server, out["repeat"]))
    run("reach", lambda: experiment_reach(server, out["repeat"]))
    run("standins", lambda: experiment_standins(server, out["throws"]))
    # Last: a molotov the plugin creates might take the server down (a smoke created so crashes it).
    run("byname", lambda: experiment_byname(server, out["repeat"]))
    if only:
        print(f"saved {path.relative_to(REPO)}")
    if args.write:
        write_model(out)


def coverage(fires: list[dict], damage: dict, distances=range(0, 261, 20), directions: int = 24) -> list[list[float]]:
    """How likely a point that far (horizontally, level with the fire's origin) from where a fire starts is to come
    within its reach (damage), over the given real fires: (distance, share), for the stand-ins' estimate."""
    curve = []
    for d in distances:
        hits = total = 0
        for f in fires:
            o = f["origin"]
            for k in range(directions):
                a = 2 * math.pi * k / directions
                feet = (o[0] + d * math.cos(a), o[1] + d * math.sin(a), o[2])
                total += 1
                hits += any(box_distance(fl["pos"], feet) <= damage["reach"]
                            and -damage["below"] <= feet[2] - fl["pos"][2] <= damage["above"] for fl in f["flames"])
        curve.append([float(d), round(hits / total, 3)])
    return curve


def write_model(out: dict) -> None:
    """molotov_model.json: what grenadelab.molotovs needs, from throws, incendiary, hurt, reach and standins."""
    thrown = [r["result"] for r in out["throws"] if r["result"].get("release")]
    fires = [r["fire"] for r in thrown if burned(r)]
    fires += [r["fire"] for rnd in out.get("repeat", {}).get("rounds", []) for r in rnd if burned(r)]
    incendiary = [r["fire"] for r in out["incendiary"]["results"] if burned(r)]
    air = Counter(r["detonateTicks"] for r in thrown if r.get("detonateTicks")).most_common(1)[0][0]
    on_timer = [r for r in thrown if r.get("detonateTicks") == air]
    lit = [r["rest"][2] - r["fire"]["origin"][2] for r in on_timer if r.get("fire")]
    unlit = [r["rest"][2] - h for r in on_timer if not r.get("fire") and (h := floor_below(r["rest"])) is not None]
    rows = out["hurt"]["rows"] + out["reach"]["rows"]
    hurt_fires = [r["result"]["fire"] for r in rows if r["result"].get("fire") and damage_ticks(r["result"]["fire"])]
    first = Counter(damage_ticks(f)[0] - f["start"] for f in hurt_fires).most_common(1)[0][0]
    spans = [(damage_ticks(f)[-1] - damage_ticks(f)[0]) / (len(damage_ticks(f)) - 1) for f in hurt_fires
             if len(damage_ticks(f)) > 10]
    damage = {"first_ticks": first, "interval_ticks": round(statistics.median(spans), 2), **fit_reach(damage_samples(rows))}
    standins = out["standins"]
    real = real_flights(out["throws"])
    fuse = Counter(s["pathStart"] + min(range(len(s["path"])), key=lambda k: math.dist(s["path"][k], r["rest"]))
                   for r, s in zip(real, standins["traced"]) if r["detonateTicks"] == air and s.get("path")).most_common(1)[0][0]

    def fire_ticks(fs):
        return Counter(f["end"] - f["start"] for f in fs).most_common(1)[0][0]

    def spread(fs):
        return round(max(math.dist(fl["pos"][:2], f["origin"][:2]) for f in fs for fl in f["flames"]), 1)

    model = {
        "measured": out["measured"],
        "elasticity": thrown[0]["elasticity"],
        "gravity_scale": thrown[0]["gravityScale"],
        "fuse_seconds": thrown[0]["fuse"],
        "air_ticks": air,
        # An air burst lights its fire on the floor below if that is this near (lit at most, unlit at least: between).
        "air_fire": {"lit_up_to": round(max(lit), 1), "unlit_from": round(min(unlit), 1) if unlit else None},
        "fires": {
            "molotov": {"ticks": fire_ticks(fires), "spread": spread(fires), "coverage": coverage(fires, damage)},
            "incgrenade": {"ticks": fire_ticks(incendiary), "spread": spread(incendiary),
                           "coverage": coverage(incendiary, damage)},
        },
        "damage": damage,
        "standin": {"elasticity": thrown[0]["elasticity"], "burst_slope": 30.0, "fuse_ticks": fuse,
                    "tick_offset": standins["offset"]},
    }
    MODEL_FILE.write_text(json.dumps(model, indent=1) + "\n")
    print(f"saved {MODEL_FILE.name}")


if __name__ == "__main__":
    main()
