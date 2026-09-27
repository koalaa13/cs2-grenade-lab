"""Keeping players out of the grenades' way: which ways of making them non-solid to grenades work?

A real lineup flies over an empty map, but our smokes fly while other bots stand around throwing their own, and a
smoke that touches one bounces off it. This throws smokes through a bot standing right in their path and compares
where each lands with the same throw on an empty map, for every way we know of to make the bot (or the smoke)
ignore the other. A method works when every smoke lands exactly where it does on an empty map, while the same
bot left solid moves it.

    uv run python -m grenadelab.collisions                        # every method
    uv run python -m grenadelab.collisions --only solid,gren_resync_tick
    uv run python -m grenadelab.collisions --list

Results go to data/collisions/<method>.json; the test cases (throws traced on an empty map, and where a bot
stands in each one's path) to data/collisions/cases.json.
"""

import argparse
import json
import math
import time
from dataclasses import dataclass

from grenadelab import nav
from grenadelab.search import TROUBLE
from grenadelab.server import REPO, Server
from grenadelab.throws import Throw

OUT = REPO / "data" / "collisions"
MAP = "de_mirage"

# Interaction layers (CounterStrikeSharp's Contents).
HITBOX, TOUCH_ALL, PLAYER = 1 << 1, 1 << 17, 1 << 18
TEAM1, TEAM2 = 1 << 31, 1 << 32

MID = (-411.25, -521.12, -143.97)
T_SPAWN = (1296.0, -256.0, -144.0)
THROWS = {
    "mid_down20": Throw(MID, 20, -172.26),   # fast and low, bounces down stairs
    "mid_flat": Throw(MID, 0, -172.26),      # a long flat throw
    "mid_lob": Throw(MID, -30, -172.26),     # high, comes down steeply
    "tspawn_down45": Throw(T_SPAWN, 45, 180.0),  # straight into the ground, then rolls
    "tspawn_down10": Throw(T_SPAWN, 10, 180.0),
}

# The worker throws as T; the bot in the way is an enemy unless the method says otherwise.
ENEMY, TEAMMATE = "CT", "T"


@dataclass
class Method:
    name: str
    what: str
    blocker_team: str = ENEMY
    blocker_patch: dict | None = None
    grenade_patch: dict | None = None  # None: nothing done to the smoke ({} in the request)
    cvars: tuple[str, ...] = ()
    undo_cvars: tuple[str, ...] = ()


def crc(**fields) -> dict:
    """A patch applied the thorough way: fields set, re-synced and the engine's CollisionRulesChanged() called."""
    return {**fields, "resync": True, "rulesChanged": True}


METHODS = [
    # References: what a bot in the way does with nothing done about it.
    Method("solid", "nothing done, enemy in the way"),
    Method("solid_teammate", "nothing done, teammate in the way", blocker_team=TEAMMATE),
    # What the plugin does now: re-sync the smoke's collision attribute once, at spawn.
    Method("gren_resync", "smoke: SetStateChanged(m_collisionAttribute) at spawn", grenade_patch={"resync": True}),
    Method("gren_resync_teammate", "smoke: re-sync at spawn, teammate in the way", blocker_team=TEAMMATE,
           grenade_patch={"resync": True}),
    Method("gren_resync_tick", "smoke: re-sync on every tick", grenade_patch={"resync": True, "everyTick": True}),
    Method("gren_crc", "smoke: CollisionRulesChanged() at spawn", grenade_patch={"rulesChanged": True}),
    Method("gren_crc_tick", "smoke: CollisionRulesChanged() every tick",
           grenade_patch={"rulesChanged": True, "everyTick": True}),
    Method("gren_exclude_players", "smoke: player, touch-all and hitbox layers excluded",
           grenade_patch=crc(addExclude=PLAYER | TOUCH_ALL | HITBOX)),
    Method("gren_exclude_players_tick", "smoke: player layers excluded, every tick",
           grenade_patch={**crc(addExclude=PLAYER | TOUCH_ALL | HITBOX), "everyTick": True}),
    Method("gren_exclude_teams", "smoke: both team layers excluded", grenade_patch=crc(addExclude=TEAM1 | TEAM2)),
    Method("gren_debris", "smoke: collision group DEBRIS", grenade_patch=crc(group=5)),
    # The bot in the way, made non-solid.
    Method("pawn_debris", "bot: group DEBRIS, re-synced (the usual noblock)", blocker_patch={"group": 5, "resync": True}),
    Method("pawn_debris_crc", "bot: group DEBRIS + CollisionRulesChanged()", blocker_patch=crc(group=5)),
    Method("pawn_dissolving_crc", "bot: group DISSOLVING + CollisionRulesChanged()", blocker_patch=crc(group=19)),
    Method("pawn_solid_none_crc", "bot: SolidType NONE + CollisionRulesChanged()", blocker_patch=crc(solidType=0)),
    Method("pawn_not_solid_crc", "bot: FSOLID_NOT_SOLID + CollisionRulesChanged()", blocker_patch=crc(solidFlags=1 | 4)),
    Method("pawn_as0_crc", "bot: InteractsAs 0 + CollisionRulesChanged()", blocker_patch=crc(interactsAs=0)),
    Method("pawn_funcmask0_crc", "bot: collision function mask 0 + CollisionRulesChanged()",
           blocker_patch=crc(functionMask=0)),
    Method("pawn_input", "bot: DisableCollision input", blocker_patch={"input": "DisableCollision"}),
    # The game's own switches for players passing through each other.
    Method("cvars", "mp_solid_teammates 0, mp_solid_enemies 0",
           cvars=("mp_solid_teammates 0", "mp_solid_enemies 0"), undo_cvars=("mp_solid_teammates 1", "mp_solid_enemies 1")),
    Method("cvars_teammate", "mp_solid_* 0, teammate in the way", blocker_team=TEAMMATE,
           cvars=("mp_solid_teammates 0", "mp_solid_enemies 0"), undo_cvars=("mp_solid_teammates 1", "mp_solid_enemies 1")),
]

# Where a path makes a good test: the smoke there is between a standing bot's feet and head.
MIN_HEIGHT, MAX_HEIGHT = 4.0, 68.0
# Keep the bot in the way off the thrower (hulls are 32u wide).
MIN_FROM_THROWER = 56.0


def dist(a, b) -> float:
    return math.dist(a, b)


def floor_under(point) -> float | None:
    """The highest nav floor at most MAX_HEIGHT below the point."""
    below = [h for h in nav.floor_heights(MAP, point[0], point[1]) if MIN_HEIGHT < point[2] - h < MAX_HEIGHT]
    return max(below) if below else None


def bounce_ticks(path: list) -> list[int]:
    zs = [p[2] for p in path]
    return [i for i in range(2, len(zs)) if zs[i - 1] - zs[i - 2] < 0 <= zs[i] - zs[i - 1]]


def pick_points(path: list, feet) -> dict[str, int]:
    """Ticks of the path to stand a bot on: early in the flight, coming down before the first bounce,
    just after it, and while rolling to a stop."""
    bounces = bounce_ticks(path)
    first = bounces[0] if bounces else len(path) - 1

    def usable(i):
        p = path[i]
        return (floor_under(p) is not None and math.dist(p[:2], feet[:2]) >= MIN_FROM_THROWER)

    picks = {}
    early = [i for i in range(first) if usable(i)]
    if early:
        picks["early"] = early[0]
    down = [i for i in range(first) if usable(i) and path[i][2] - floor_under(path[i]) < 40]
    if down and (not early or down[-1] - early[0] > 8):
        picks["landing"] = down[-1]
    after = [i for i in range(first + 6, min(len(path), first + 30)) if usable(i)]
    if after:
        picks["after_bounce"] = after[0]
    late = [i for i in range(len(path) // 2, len(path) - 12) if usable(i) and dist(path[i], path[-1]) > 40]
    if late:
        picks["rolling"] = late[-1]
    return picks


def throw(server: Server, t: Throw, method: Method | None = None, blocker=None, trace=False) -> dict:
    options = {"team": "T", "trace": trace,
               "grenadePatch": (method.grenade_patch if method and method.grenade_patch else {})}
    if blocker is not None:
        options["blockers"] = [{"feet": list(blocker), "yaw": 90.0, "team": method.blocker_team if method else ENEMY}]
        if method and method.blocker_patch:
            options["blockerPatch"] = method.blocker_patch
    for _ in range(3):
        result = server.bot_throw([t], bots=1, options=options)[0]
        # "collided" is expected here: the bot in the way is the point.
        if result["status"] not in TROUBLE - {"collided"}:
            return result
        print(f"    retrying: {result['status']}")
    return result


def make_cases(server: Server) -> list[dict]:
    path = OUT / "cases.json"
    if path.exists():
        return json.loads(path.read_text())
    cases = []
    for name, t in THROWS.items():
        result = throw(server, t, trace=True)
        trail = result["path"]
        for label, tick in pick_points(trail, t.feet).items():
            point = trail[tick]
            cases.append({"throw": name, "label": label, "tick": tick, "point": point,
                          "blocker": [point[0], point[1], floor_under(point)],
                          "empty_rest": result["rest"]})
    OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cases, indent=1))
    return cases


def run(server: Server, method: Method, cases: list[dict]) -> dict:
    for command in method.cvars:
        server._request("POST", "/exec", {"command": command})
    try:
        server._request("GET", "/events")
        # The same throws on an empty map with this method: the reference, and a check that walls still work.
        empty = {name: throw(server, t, method)["rest"] for name, t in THROWS.items()}
        rows = []
        for case in cases:
            result = throw(server, THROWS[case["throw"]], method, blocker=case["blocker"])
            rows.append({**case, "rest": result["rest"], "status": result["status"],
                         "nearest": result.get("nearest"), "hit_enemy": result.get("hitEnemy", False),
                         "moved": dist(result["rest"], empty[case["throw"]]) if result["rest"] else None})
        events = server._request("GET", "/events")["events"]
    finally:
        for command in method.undo_cvars:
            server._request("POST", "/exec", {"command": command})
    walls = {name: dist(rest, next(c["empty_rest"] for c in cases if c["throw"] == name))
             for name, rest in empty.items() if any(c["throw"] == name for c in cases)}
    return {"method": method.name, "what": method.what, "empty": empty, "walls_moved": walls, "cases": rows,
            "hurt": [e for e in events if " hurt " in e], "events": events}


def summary(report: dict) -> str:
    moved = [c["moved"] for c in report["cases"] if c["moved"] is not None]
    through = sum(m < 0.5 for m in moved)
    walls = max(report["walls_moved"].values(), default=0)
    return (f"{report['method']:26s} {through:2d}/{len(moved)} flew through   "
            f"worst {max(moved, default=0):7.1f}u   walls {'same' if walls < 0.01 else f'moved {walls:.2f}u'}   "
            f"hurt {len(report['hurt'])}  hitEnemy {sum(c['hit_enemy'] for c in report['cases'])}")


def standin_test(server: Server, cases: list[dict]) -> None:
    """Stand-ins (flashbangs the plugin spawns, with no thrower) launched exactly like the real smokes: where
    they land on an empty map, and whether a teammate or an enemy in the way moves them."""
    launches = {name: throw(server, t) for name, t in THROWS.items()}
    def standin(name, blocker=None, team=None):
        body = {"throws": [{"pos": launches[name]["release"], "vel": launches[name]["velocity"]}]}
        if blocker:
            body["blockers"] = [{"feet": blocker, "yaw": 90.0, "team": team}]
        return server._request("POST", "/throw", body, timeout=60)["results"][0]
    empty = {name: standin(name)["rest"] for name in THROWS}
    for name in THROWS:
        print(f"  {name:14s} stand-in lands {dist(empty[name], launches[name]['rest']):6.2f}u from the real smoke")
    for team in (TEAMMATE, ENEMY):
        moved = []
        for case in cases:
            result = standin(case["throw"], case["blocker"], team)
            moved.append(dist(result["rest"], empty[case["throw"]]))
        print(f"  {'teammate' if team == TEAMMATE else 'enemy':8s} in the way: {sum(m < 0.5 for m in moved)}/{len(moved)} "
              f"flew through, worst {max(moved):.1f}u")


def owner_test(server: Server) -> None:
    """Can a smoke hit its own thrower? Ours leave the spot the moment the smoke is out; a player stays there.
    Throws that come back down onto the thrower, with the bot staying (holdThrower) and without."""
    tests = {"straight_up": Throw(T_SPAWN, -89, 180.0), "up_80": Throw(T_SPAWN, -80, 180.0),
             "up_85_jump": Throw(T_SPAWN, -85, 180.0, "jump")}
    for name, t in tests.items():
        rests = {}
        for hold in (False, True):
            result = server.bot_throw([t], bots=1, options={"team": "T", "holdThrower": hold, "trace": True})[0]
            path = result.get("path") or []
            closest = min((dist(p, (t.feet[0], t.feet[1], t.feet[2] + 36)) for p in path[20:]), default=None)
            rests[hold] = result["rest"]
            print(f"  {name:12s} hold={hold!s:5s} rest {[round(x, 1) for x in result['rest']]}  "
                  f"closest to the spot's chest {closest and round(closest, 1)}u  bounces {result['bounces']}")
        print(f"  {name:12s} staying moved the landing by {dist(rests[False], rests[True]):.2f}u")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated method names")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--owner", action="store_true", help="only the own-thrower test")
    parser.add_argument("--standins", action="store_true", help="only the stand-in test")
    args = parser.parse_args()
    if args.list:
        for m in METHODS:
            print(f"{m.name:26s} {m.what}")
        return
    methods = [m for m in METHODS if not args.only or m.name in args.only.split(",")]
    server = Server()
    if args.owner:
        owner_test(server)
        return
    if args.standins:
        standin_test(server, make_cases(server))
        return
    cases = make_cases(server)
    print(f"{len(cases)} cases: " + ", ".join(f"{c['throw']}/{c['label']}" for c in cases))
    for method in methods:
        started = time.time()
        report = run(server, method, cases)
        (OUT / f"{method.name}.json").write_text(json.dumps(report, indent=1))
        print(summary(report) + f"   ({time.time() - started:.0f}s)", flush=True)
        for c in report["cases"]:
            print(f"    {c['throw']:14s} {c['label']:12s} moved {c['moved'] if c['moved'] is None else round(c['moved'], 2):>8}"
                  f"  nearest {c['nearest']}  {c['status']}")


if __name__ == "__main__":
    main()
