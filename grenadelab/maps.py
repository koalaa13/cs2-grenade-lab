"""Maps: everything a search needs about a map, made with one command from the game's files and the server.

    uv run python -m grenadelab.maps                                # the maps and what each one has
    uv run python -m grenadelab.maps prepare de_inferno             # make what's missing, then check it all
    uv run python -m grenadelab.maps prepare de_inferno --force nav # make a step again (see STEPS)
    uv run python -m grenadelab.maps use de_inferno                 # load the map on this worktree's server
    uv run python -m grenadelab.maps check de_inferno               # is everything there, and right
    uv run python -m grenadelab.maps tools                          # build MapDump and RadarDump, copy them to the PC

A map needs (all in data/maps/, except the park point):
  radar      radar/<map>.txt and <map>_radar_psd.png: the overview picture and where it lies (RadarDump, on the PC)
  nav        <map>.nav: the nav mesh, out of the map's package (MapDump --nav, on the PC)
  navmesh    <map>.navareas.json and .navgraph.json: walkable areas and how they connect (tools/NavDump, here)
  geometry   <map>_textured/: every surface a player sees, with its colours (MapDump --textures, on the PC: minutes
             with every core busy, so it waits for no search to be running on another server)
  park       grenadelab/maps.json: where bots wait while others throw - above everything a grenade can reach
  spawns     <map>.spawns.json: the spawn points (the plugin's GET /spawns, the server on the map)
  anchors    <map>.anchors.json: corners and walls bots walked into (anchors.py, the server on the map)
The exports run on the PC where the game files are, from the main install (D:/cs2-server), into its
grenadelab/maps/<map>/, and are copied here. Official maps only: their package is game/csgo/maps/<map>.vpk.

The check: nav areas and spawn points for both sides, a radar, the geometry, the park point out of every grenade's
reach (a stand-in thrown straight up from every nav area), bots parked there alive, and the server's movement and
gravity cvars as on Mirage, where throw_model.json, flash_model.json and he_model.json were measured.
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAPS_FILE = Path(__file__).with_name("maps.json")
MAPS_DIR = REPO / "data" / "maps"
STEPS = ("radar", "nav", "navmesh", "geometry", "park", "spawns", "anchors")

# The console variables a throw, a jump or a walk depends on, as on Mirage when the throw, flash and HE models were
# measured there (2026-10-05, CS2 1.41.8.5, our grenadelab.cfg). Another map must play by the same rules.
RULES = {
    "sv_gravity": "800", "sv_jump_impulse": "301.99338", "sv_maxspeed": "320", "sv_accelerate": "5.5",
    "sv_airaccelerate": "12", "sv_air_max_wishspeed": "30", "sv_friction": "5.2", "sv_stopspeed": "80",
    "sv_maxvelocity": "3500", "sv_standable_normal": "0.7", "sv_walkable_normal": "0.7",
    "sv_ladder_scale_speed": "0.78", "sv_staminamax": "80", "sv_staminajumpcost": "0.08",
    "sv_staminalandcost": "0.05", "sv_staminarecoveryrate": "60", "sv_timebetweenducks": "0.4",
    "sv_accelerate_use_weapon_speed": "1", "sv_enablebunnyhopping": "0", "sv_autobunnyhopping": "0",
    "sv_jump_spam_penalty_time": "0.015625", "sv_bounce": "0", "host_timescale": "1", "phys_timescale": "1",
}
# Parked bots wait this far above the highest a grenade can climb (park_for).
PARK_CLEARANCE = 128.0
# The reach check: a stand-in topping out this close to the model's apex had open sky above it...
OPEN_SKY = 4.0
# ...and none may come closer than this to the parked bots' feet (a grenade is ~2u across).
PARKED_FEET = 8.0
# A parked bot is at its place give or take this (one tick's drift).
PARK_DRIFT = 20.0
# Slots a parked bot can be in (the plugin lines them up 64u apart along x from the park point).
PARK_SPACING, PARK_SLOTS = 64.0, 64


def known() -> dict[str, dict]:
    return json.loads(MAPS_FILE.read_text()) if MAPS_FILE.exists() else {}


def park_point(map_name: str) -> list[float]:
    """Where the plugin parks idle bots on map_name (sent with every throw request)."""
    entry = known().get(map_name)
    if not entry:
        raise SystemExit(f"{map_name} has no park point in {MAPS_FILE.name}: uv run python -m grenadelab.maps "
                         f"prepare {map_name}")
    return entry["park"]


def reach_above_floor() -> float:
    """The highest a grenade climbs above the floor it's thrown from: jump-thrown straight up, the most upward speed a
    throw gets (throws.py), under sv_gravity times the grenades' gravity scale (flash_model.json; smokes, flashes and
    HEs share the flight code). Bounces only take speed away, so nothing thrown from a floor climbs higher."""
    from grenadelab.throws import Throw, default_model

    pos, vel = Throw((0.0, 0.0, 0.0), -89.0, 0.0, "jump").launch(default_model())
    scale = json.loads((REPO / "grenadelab" / "flash_model.json").read_text())["gravity_scale"]
    return pos[2] + vel[2] ** 2 / (2 * float(RULES["sv_gravity"]) * scale)


def park_for(map_name: str) -> dict:
    """A park point for a new map: over the middle of its nav mesh, PARK_CLEARANCE above the highest any grenade
    thrown from its highest floor can climb. Bots wait there in noclip, so they can be inside anything."""
    from grenadelab.nav import _areas

    corners = [c for area in _areas(map_name) for c in area]
    xs, ys, zs = ([c[i] for c in corners] for i in range(3))
    top = max(zs)
    reach = reach_above_floor()
    park = [round((min(xs) + max(xs)) / 2 - PARK_SPACING * PARK_SLOTS / 4), round((min(ys) + max(ys)) / 2),
            round(top + reach + PARK_CLEARANCE)]
    return {"park": [float(v) for v in park],
            "note": f"{PARK_CLEARANCE:.0f}u over the highest nav floor ({top:.0f}) plus the {reach:.0f}u a grenade "
                    f"jump-thrown straight up climbs from it; over the middle of the nav mesh"}


def save_park(map_name: str, entry: dict) -> None:
    maps = known()
    maps[map_name] = entry
    MAPS_FILE.write_text(json.dumps(maps, indent=2) + "\n")


# ---- The PC: the game files and the exporters are there.

def _main_dir() -> str:
    from grenadelab.slots import MAIN_SLOT, slots

    return slots()[MAIN_SLOT].dir


def _ssh_target() -> str:
    from grenadelab.server import load_dotenv

    load_dotenv()
    ssh = os.environ.get("GRENADELAB_SSH")
    if not ssh:
        raise SystemExit("set GRENADELAB_SSH (e.g. you@gaming-pc) in .env: the map files are exported on the PC")
    return ssh


def powershell(script: str, timeout: float = 1800) -> str:
    """Run a PowerShell script on the PC (fed on stdin: cmd.exe mangles quotes and pipes in an argument)."""
    done = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", _ssh_target(), "powershell",
                           "-NoProfile", "-NonInteractive", "-Command", "-"], input=script, text=True,
                          capture_output=True, timeout=timeout)
    if done.returncode != 0:
        raise SystemExit(f"on the PC: {(done.stderr or done.stdout).strip()[-2000:]}")
    return done.stdout


def _fetch(remote: str, local: Path, folder: bool = False) -> None:
    """Copy a file (or a folder, to local as a whole) from the PC."""
    local.parent.mkdir(parents=True, exist_ok=True)
    if folder:
        with tempfile.TemporaryDirectory(dir=local.parent) as tmp:
            subprocess.run(["scp", "-q", "-r", f"{_ssh_target()}:{remote}", tmp], check=True)
            if local.exists():
                shutil.rmtree(local)
            (Path(tmp) / Path(remote).name).rename(local)
    else:
        subprocess.run(["scp", "-q", f"{_ssh_target()}:{remote}", str(local)], check=True)


def _export(tool: str, map_name: str, out: str, flag: str = "") -> str:
    """Run MapDump or RadarDump on the PC: <tool> <game/csgo> <map> <out> [flag]."""
    main = _main_dir()
    exe = f"{main}/grenadelab/{tool.lower()}/{tool}.exe"
    script = (f"$ErrorActionPreference = 'Stop'\n"
              f"if (-not (Test-Path '{main}/game/csgo/maps/{map_name}.vpk')) {{ throw 'no game/csgo/maps/{map_name}.vpk "
              f"on the PC: is {map_name} an official map?' }}\n"
              f"New-Item -ItemType Directory -Force -Path (Split-Path '{out}') | Out-Null\n"
              f"& '{exe}' '{main}/game/csgo' '{map_name}' '{out}' {flag}\n"
              f"if ($LASTEXITCODE -ne 0) {{ throw '{tool} failed ($LASTEXITCODE)' }}\n")
    return powershell(script)


def _remote(map_name: str) -> str:
    return f"{_main_dir()}/grenadelab/maps/{map_name}"


def deploy_tools(log=print) -> None:
    """Build MapDump and RadarDump for Windows and copy them to the PC (D:/cs2-server/grenadelab/mapdump, radardump)."""
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    for tool in ("MapDump", "RadarDump"):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / tool.lower()
            subprocess.run([dotnet, "publish", str(REPO / "tools" / tool), "-c", "Release", "-r", "win-x64",
                            "--self-contained", "-o", str(out), "-v", "q"], check=True)
            target = f"{_main_dir()}/grenadelab"
            powershell(f"New-Item -ItemType Directory -Force -Path '{target}' | Out-Null")
            subprocess.run(["scp", "-q", "-r", str(out), f"{_ssh_target()}:{target}/"], check=True)
            log(f"{tool} -> {target}/{tool.lower()}")


# ---- The steps.

def _radar_files(map_name: str) -> list[Path]:
    return [MAPS_DIR / "radar" / f"{map_name}.txt", MAPS_DIR / "radar" / f"{map_name}_radar_psd.png"]


def _done(step: str, map_name: str) -> bool:
    files = {
        "radar": _radar_files(map_name),
        "nav": [MAPS_DIR / f"{map_name}.nav"],
        "navmesh": [MAPS_DIR / f"{map_name}.navareas.json", MAPS_DIR / f"{map_name}.navgraph.json"],
        "geometry": [MAPS_DIR / f"{map_name}_textured" / f"{map_name}.glb"],
        "spawns": [MAPS_DIR / f"{map_name}.spawns.json"],
        "anchors": [MAPS_DIR / f"{map_name}.anchors.json"],
    }
    if step == "park":
        return map_name in known()
    return all(f.exists() for f in files[step])


def radar(map_name: str, log) -> None:
    out = f"{_remote(map_name)}/radar"
    log(_export("RadarDump", map_name, out).strip().splitlines()[-1])
    # RadarDump writes every overview of the map (some have a lower level too) into the folder.
    listing = powershell(f"Get-ChildItem '{out}' | ForEach-Object {{ $_.Name }}").split()
    for name in listing:
        _fetch(f"{out}/{name}", MAPS_DIR / "radar" / name)
    missing = [f.name for f in _radar_files(map_name) if not f.exists()]
    if missing:
        raise SystemExit(f"RadarDump gave {listing}, not {missing}")


def nav(map_name: str, log) -> None:
    out = f"{_remote(map_name)}/{map_name}.nav"
    log(_export("MapDump", map_name, out, "--nav").strip().splitlines()[-1])
    _fetch(out, MAPS_DIR / f"{map_name}.nav")


def navmesh(map_name: str, log) -> None:
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    done = subprocess.run([dotnet, "run", "--project", str(REPO / "tools" / "NavDump"), "--",
                           str(MAPS_DIR / f"{map_name}.nav"), str(MAPS_DIR / f"{map_name}.navareas.json"),
                           str(MAPS_DIR / f"{map_name}.navgraph.json")], capture_output=True, text=True, check=True)
    log(done.stdout.strip().replace("\n", "; "))


def geometry(map_name: str, log, anyway: bool = False) -> None:
    from grenadelab.progress import running

    busy = running()
    if busy and not anyway:
        raise SystemExit(f"{len(busy)} search(es) running ({', '.join(p.dir.name for p in busy)}): MapDump --textures "
                         f"keeps every core of the PC busy for minutes and would slow them. Run again when they're "
                         f"done, or with --anyway")
    out = f"{_remote(map_name)}/textured"
    started = time.time()
    log(f"exporting {map_name}'s geometry and textures on the PC (minutes)")
    log(_export("MapDump", map_name, f"{out}/{map_name}.glb", "--textures").strip().splitlines()[-1])
    _fetch(out, MAPS_DIR / f"{map_name}_textured", folder=True)
    from grenadelab.geometry import load_scene

    scene = load_scene(map_name)
    log(f"geometry: {len(scene.triangles):,} triangles ({time.time() - started:.0f} s)")


def park(map_name: str, log) -> None:
    entry = park_for(map_name)
    save_park(map_name, entry)
    log(f"park point {entry['park']}: {entry['note']}")


def spawns(map_name: str, server, log) -> None:
    found = server.spawns()
    (MAPS_DIR / f"{map_name}.spawns.json").write_text(json.dumps(found, indent=1))
    log(f"spawns: {len(found['t'])} T, {len(found['ct'])} CT")


def prepare(map_name: str, force: set[str], anyway: bool = False, log=print) -> list[str]:
    """Make every missing piece of map_name (and those in force again), then check it all; the check's problems."""
    from grenadelab import anchors
    from grenadelab.server import Server

    server = None
    for step in STEPS:
        if _done(step, map_name) and step not in force:
            log(f"{step}: there")
            continue
        log(f"{step}: making it")
        if step in ("spawns", "anchors") and server is None:
            server = Server(retry=True, restart=True, log=log)
            server.use_map(map_name)
        if step == "radar":
            radar(map_name, log)
        elif step == "nav":
            nav(map_name, log)
        elif step == "navmesh":
            navmesh(map_name, log)
        elif step == "geometry":
            geometry(map_name, log, anyway)
        elif step == "park":
            park(map_name, log)
        elif step == "spawns":
            spawns(map_name, server, log)
        elif step == "anchors":
            anchors.find(map_name, server)
    return check(map_name, log)


# ---- The check.

def rule_differences(values: dict[str, str | None]) -> list[str]:
    """The rules a server breaks, given its cvars (POST /cvars): "sv_gravity 600, not 800"."""
    def same(a: str | None, b: str) -> bool:
        try:
            return a is not None and math.isclose(float(a), float(b), rel_tol=1e-6)
        except ValueError:
            return a == b
    return [f"{name} {values.get(name)}, not {want}" for name, want in RULES.items() if not same(values.get(name), want)]


def reach_check(map_name: str, server) -> dict:
    """Stand-ins thrown straight up as hard as a jump-throw does, one from every nav area, each reported where it is
    when a free flight tops out: the highest any got (a roof above only keeps one lower), and how many had open sky -
    those must top out exactly where reach_above_floor puts it, or the map's gravity isn't what it seems."""
    import statistics

    from grenadelab.nav import area_centres
    from grenadelab.throws import Throw, default_model

    pos, vel = Throw((0.0, 0.0, 0.0), -89.0, 0.0, "jump").launch(default_model())
    reach = reach_above_floor()
    gravity = vel[2] ** 2 / (2 * (reach - pos[2]))
    spots = area_centres(map_name)
    launches = [((x, y, z + pos[2]), (0.0, 0.0, vel[2])) for x, y, z in spots]
    results = server.throw(launches, max_seconds=12, options={"fuseTicks": round(vel[2] / gravity * 64)})
    tops = [(r["rest"][2], z + reach) for r, (_, _, z) in zip(results, spots) if r.get("rest")]
    open_sky = [top - apex for top, apex in tops if abs(top - apex) < OPEN_SKY]
    return {"top": max((t for t, _ in tops), default=math.nan), "thrown": len(tops), "open": len(open_sky),
            "off": statistics.median(open_sky) if open_sky else math.nan}


def parked_bots(server, park: list[float]) -> tuple[int, int, int]:
    """(bots alive and parked at the park point, of them at full health, players in the game)."""
    players = server._request("GET", "/collision")["players"]
    # The plugin puts each one back every tick (their AI lifts them ~16u a tick in noclip).
    parked = [p for p in players if p["moveType"] == "MOVETYPE_NOCLIP" and p.get("origin")
              and abs(p["origin"][2] - park[2]) < PARK_DRIFT and abs(p["origin"][1] - park[1]) < PARK_DRIFT]
    return len(parked), sum(p.get("health") == 100 for p in parked), server.status()["players"]


def check(map_name: str, log=print, server=None) -> list[str]:
    """Report what map_name has; the problems found (none: ready to search)."""
    problems = []

    def report(ok: bool, what: str) -> None:
        log(f"  {'ok ' if ok else 'BAD'} {what}")
        if not ok:
            problems.append(what)

    log(f"{map_name}:")
    navareas = MAPS_DIR / f"{map_name}.navareas.json"
    areas = json.loads(navareas.read_text())["areas"] if navareas.exists() else []
    graph_file = MAPS_DIR / f"{map_name}.navgraph.json"
    ladders = len(json.loads(graph_file.read_text()).get("ladders", [])) if graph_file.exists() else 0
    report(len(areas) > 0, f"nav mesh: {len(areas)} areas, {ladders} ladders")
    spawn_file = MAPS_DIR / f"{map_name}.spawns.json"
    found = json.loads(spawn_file.read_text()) if spawn_file.exists() else {"t": [], "ct": []}
    t, ct = (sum(s.get("enabled", True) for s in found[side]) for side in ("t", "ct"))
    report(t > 0 and ct > 0, f"spawn points: {t} T, {ct} CT (enabled)")
    report(all(f.exists() for f in _radar_files(map_name)), "radar picture and overview")
    report(_done("geometry", map_name), "geometry with textures")
    anchor_file = MAPS_DIR / f"{map_name}.anchors.json"
    a = json.loads(anchor_file.read_text()) if anchor_file.exists() else {"corners": [], "walls": []}
    report(bool(a["corners"] or a["walls"]), f"anchors: {len(a['corners'])} corners, {len(a['walls'])} wall spots")
    if map_name not in known():
        report(False, "park point")
        return problems
    park = park_point(map_name)

    from grenadelab.server import Server

    server = server or Server()
    if server.map_name() != map_name:
        log(f"  (the server is on {server.map_name()}: the rules, the park point's reach and parked bots weren't "
            f"checked; `uv run python -m grenadelab.maps use {map_name}` first)")
        return problems
    names = list(RULES)
    differences = rule_differences(server._request("POST", "/cvars", {"names": names})["values"])
    report(not differences, "rules as on Mirage" + (f": {'; '.join(differences)}" if differences else
                                                    f" ({len(names)} cvars: gravity, jump, movement)"))
    r = reach_check(map_name, server)
    report(r["open"] > 0 and abs(r["off"]) < 1, f"gravity: {r['open']} of {r['thrown']} stand-ins thrown straight up "
                                                f"had open sky and topped out {r['off']:+.2f}u from the model's apex")
    report(r["top"] < park[2] - PARKED_FEET, f"park point {park}: no stand-in climbed above {r['top']:.0f}, "
                                             f"{park[2] - r['top']:.0f}u under the parked bots' feet")
    alive, healthy, players = parked_bots(server, park)
    if players:
        report(alive == players and healthy == alive, f"bots parked there: {alive} of {players} players, "
                                                      f"{healthy} at full health")
    return problems


def listing() -> None:
    names = sorted(set(known()) | {p.name.removesuffix(".navareas.json") for p in MAPS_DIR.glob("*.navareas.json")})
    for name in names:
        have = [step for step in STEPS if _done(step, name)]
        print(f"{name}: {', '.join(have) or 'nothing'}{'' if len(have) == len(STEPS) else ' (missing: ' + ', '.join(s for s in STEPS if s not in have) + ')'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    p = commands.add_parser("prepare", help="make what the map is missing, then check it")
    p.add_argument("map")
    p.add_argument("--force", nargs="+", choices=STEPS, default=[], help="make these steps again")
    p.add_argument("--anyway", action="store_true", help="export the geometry even while searches are running")
    commands.add_parser("use", help="load the map on this worktree's server").add_argument("map")
    commands.add_parser("check", help="check the map's files, rules and park point").add_argument("map")
    commands.add_parser("tools", help="build MapDump and RadarDump and copy them to the PC")
    args = parser.parse_args()
    if args.command == "prepare":
        problems = prepare(args.map, set(args.force), args.anyway)
    elif args.command == "use":
        from grenadelab.server import Server

        Server().use_map(args.map)
        print(f"the server is on {args.map}")
        return
    elif args.command == "check":
        problems = check(args.map)
    elif args.command == "tools":
        deploy_tools()
        return
    else:
        listing()
        return
    print(f"{args.map}: {'ready to search' if not problems else f'{len(problems)} problem(s)'}")
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
