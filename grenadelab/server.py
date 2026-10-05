"""Client for the GrenadeLab plugin API on the CS2 test server."""

import http.client
import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from grenadelab.maps import park_point
from grenadelab.slots import Slot, current as current_slot
from grenadelab.throws import Throw, Vec3, default_model

REPO = Path(__file__).resolve().parent.parent


def load_dotenv() -> None:
    """Fill missing environment variables from <repo>/.env (KEY=value lines)."""
    env_file = REPO / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


def on_the_spot(throw: Throw, result: dict, model) -> dict:
    """A bot's result with its startFeet moved forward by the lead it was given (Server.bot_throw): where a player
    stands at the release to throw the same."""
    lead = model.bot_lead(throw)
    start = result.get("startFeet")
    if not lead or not start:
        return result
    y = math.radians(throw.yaw)
    return {**result, "startFeet": [start[0] + lead * math.cos(y), start[1] + lead * math.sin(y), start[2]]}


class ServerUnavailable(Exception):
    """The server kept failing through every retry (and restart, if allowed)."""


class ServerChanged(Exception):
    """The server's CS2 build, plugin or map changed under a run (a deploy, an update, a changelevel): the rest of
    the run wouldn't measure the same thing as the part before."""


class Server:
    # One request stays open until every grenade in it has stopped, so a batch costs as long as its
    # slowest flight (~8 s). Measured: 1000 at once keeps the server near real time (~60 of 64
    # ticks/s) at ~73 throws/s; 2500 overloads it (27 ticks/s).
    BATCH_SIZE = 1000
    # Bots in a batch, all told (throwing and standing in the way): 16 always joined, 18 broke the server (blast).
    MAX_BOTS = 16
    # Waits between attempts of a failing request when retrying; then it gives up.
    RETRY_DELAYS = (5, 15, 30, 60, 120, 300)
    # After this many failed attempts in a row, restart the server (when allowed).
    RESTART_AFTER = 3
    # A bot batch arriving while another one runs is refused as "busy": wait this long, this often.
    BUSY_WAIT, BUSY_TRIES = 15, 40
    # How long a map change may take until the server answers on the new map.
    CHANGE_LEVEL_SECONDS = 180
    # A moving bot's start, settled, may be this far (u) from where it was asked to start; farther, the game pushed it
    # out of a wall or it slid off a slope, and no player starts the throw's run there.
    START_DRIFT = 1.0
    # Settled spots that came back with these statuses weren't really settled (the round restarted, no bot): again.
    SETTLE_TROUBLE = ("pending", "interrupted", "busy", "no_bot", "bot_lost", "stalled")
    # A molotov's fire burns 7.02 s (measure_molotov); its flight is followed until the fire is out.
    FIRE_SECONDS = 8

    def __init__(self, host: str | None = None, slot: Slot | None = None, token: str | None = None,
                 retry: bool = False, restart: bool = False, log: Callable[[str], None] = print):
        """slot: which server on the PC (default: this worktree's own, see slots.py).
        retry: keep retrying failed requests (for long unattended runs) instead of failing at once.
        restart: when retries keep failing, restart the dedicated server on the PC over SSH (needs
        GRENADELAB_SSH and the server's scheduled task)."""
        load_dotenv()
        self.slot = slot or current_slot()
        self.url = f"http://{host or os.environ.get('GRENADELAB_HOST', 'gaming-pc')}:{self.slot.api}"
        self.token = token or os.environ["GRENADELAB_TOKEN"]
        self.retry, self.restart, self.log = retry, restart, log
        # Where the victims of the last request with victims (flashes) really stood; None where one couldn't be placed.
        self.victims: list[Vec3 | None] | None = None
        # The CS2 build, plugin and map the server must keep running (see pin); None: not checked.
        self.pinned: dict | None = None
        # The map the server is on, as last seen (map_name), for the park point every throw request sends.
        self._map: str | None = None
        # The server is on our own network (Tailscale): never use an HTTP proxy from the environment.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _send(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=timeout) as response:
            return json.load(response)

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        if path in ("/throw", "/botthrow") and body is not None and "park" not in body:
            # Where the bots not throwing wait: above everything a grenade can reach on this map (maps.json).
            body = {**body, "park": park_point(self.map_name())}
        if not self.retry:
            return self._send(method, path, body, timeout)
        failures = 0
        for delay in (0, *self.RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                return self._send(method, path, body, timeout)
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError) as error:
                if isinstance(error, urllib.error.HTTPError) and error.code < 500:
                    raise  # our mistake (bad token, bad request): retrying won't help
                failures += 1
                self.log(f"server request {method} {path} failed ({error}); attempt {failures}")
                if self.restart and failures % self.RESTART_AFTER == 0:
                    self.restart_server()
        raise ServerUnavailable(f"{method} {path} kept failing after {failures} attempts")

    def restart_server(self) -> None:
        """Stop this dedicated server (only it: neither the other servers nor a game client) and start it again
        with its scheduled task, then wait until the API answers."""
        ssh = os.environ.get("GRENADELAB_SSH")
        if not ssh:
            self.log("can't restart the server: GRENADELAB_SSH is not set")
            return
        self.log(f"restarting the CS2 server {self.slot.name} on the PC")
        script = (f"Get-Process cs2 -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -eq '{self.slot.exe}' }} "
                  f"| Stop-Process -Force; Start-Sleep 3; schtasks /run /tn {self.slot.task} | Out-Null")
        try:
            subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", ssh, "powershell",
                            "-NoProfile", "-NonInteractive", "-Command", "-"], input=script, text=True,
                           capture_output=True, timeout=90)
        except (subprocess.SubprocessError, OSError) as error:
            self.log(f"restart over SSH failed: {error}")
            return
        self._map = None
        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(10)
            try:
                status = self._send("GET", "/status", None, 5)
            except Exception:
                continue
            self.log(f"server is back: {status['map']}")
            # The scheduled task always starts Mirage: a run on another map goes on there.
            wanted = (self.pinned or {}).get("map")
            if wanted and status["map"] != wanted:
                try:
                    self.change_level(wanted)
                except (ServerUnavailable, OSError, urllib.error.URLError) as error:
                    self.log(f"couldn't load {wanted} again: {error}")
            return
        self.log("server didn't come back within 5 minutes")

    def map_name(self) -> str:
        """The map the server is on (asked once, then remembered until a map change or restart)."""
        if self._map is None:
            self._map = self.status()["map"]
        return self._map

    def change_level(self, map_name: str) -> None:
        """Load map_name on the server and wait until it answers there. Every map load runs grenadelab.cfg again
        (gamemode_competitive_server.cfg), and the plugin goes on as it was."""
        self.log(f"loading {map_name} on server {self.slot.name}")
        self._map = None
        self._send("POST", "/exec", {"command": f"changelevel {map_name}"}, 30)
        deadline = time.time() + self.CHANGE_LEVEL_SECONDS
        while time.time() < deadline:
            time.sleep(5)
            try:
                status = self._send("GET", "/status", None, 5)
            except Exception:
                continue  # still loading
            if status["map"] == map_name:
                # A few seconds for the round to start and the config to apply.
                time.sleep(5)
                self._map = map_name
                return
        raise ServerUnavailable(f"server {self.slot.name} didn't come up on {map_name} within "
                                f"{self.CHANGE_LEVEL_SECONDS} s")

    def use_map(self, map_name: str) -> None:
        """Make sure the server is on map_name (load it if it isn't)."""
        self._map = None
        if self.map_name() != map_name:
            self.change_level(map_name)

    def status(self, timeout: float = 30) -> dict:
        return self._request("GET", "/status", timeout=timeout)

    def identity(self) -> dict:
        """The CS2 build, the plugin (SHA-1 of its DLL) and the map the server runs: {"build", "plugin", "map"};
        without build and plugin from a plugin too old to say."""
        status = self.status()
        return {key: status[key] for key in ("build", "plugin", "map") if key in status}

    def pin(self, identity: dict) -> None:
        """From now on, check after every throw request that the server still runs what identity says (the keys it
        has: a run from before maps were pinned holds only build and plugin). A restart loads the pinned map again."""
        self.pinned = identity

    def _check_pinned(self) -> None:
        if not self.pinned:
            return
        now = self.identity()
        if any(now.get(k) != v for k, v in self.pinned.items()):
            raise ServerChanged(f"server {self.slot.name} now runs {now}, not {self.pinned}: it was deployed to, "
                                f"updated or switched to another map during the run")

    def throw(self, launches: list[tuple[Vec3, Vec3]], max_seconds: float = 20, options: dict | None = None) -> list[dict]:
        """Spawn grenades at (pos, vel) and return where each came to rest.

        Each result is {"status": "rest"|"timeout"|"lost"|"spawn_failed", "rest": [x, y, z] | None, "ticks": n}.
        options: more request fields (see ThrowBatchRequest in the plugin), e.g. for flashes fuseSeconds, elasticity,
        victims and trace: then a flash's status is "detonated", rest is where it went off and blinds says for how long
        it blinded each victim. For HEs fuseTicks: rest is where each is that many ticks after it appeared, status
        "detonated" (where an HE goes off).
        """
        results = []
        for start in range(0, len(launches), self.BATCH_SIZE):
            batch = launches[start : start + self.BATCH_SIZE]
            body = {
                "throws": [{"pos": list(pos), "vel": list(vel)} for pos, vel in batch],
                "maxSeconds": max_seconds,
                **(options or {}),
            }
            # A request with victims first waits for bots to join and settle (5 s after they're added).
            response = self._request("POST", "/throw", body, timeout=max_seconds + 90)
            results += response["results"]
            self.victims = response.get("victims")
            self._check_pinned()
        return results

    def spawns(self) -> dict[str, list[dict]]:
        """{"t": [...], "ct": [...]}: spawn points, each {"pos", "yaw", "priority", "enabled"}."""
        return self._request("GET", "/spawns")

    def settle(self, spots: list[Vec3], bots: int = 16) -> list[dict]:
        """Where the game stands a player put at each spot: a bot is put there and left to come to rest (the plugin's
        settleOnly). Each result is {"status": "settled", "startFeet": [x, y, z]} - "moving" if it didn't come to
        rest; a spot whose bot the server couldn't place is tried again (SETTLE_TROUBLE), up to 3 times.

        Nav areas sit a few units above the floor (Inferno: 3.15u on average, up to 11.5u) and some below it (up to
        5.7u): a stand-in thrown from the nav height starts that far from a player's throw, and a bot put into the floor
        is stuck in it - it neither runs nor jumps (docs/findings.md)."""
        def send(chunk: list[Vec3]) -> list[dict]:
            body = {"throws": [{"feet": list(f), "pitch": 0.0, "yaw": 0.0, "movement": "stand"} for f in chunk],
                    "bots": bots, "settleOnly": True}
            timeout = 60 + math.ceil(len(chunk) / bots) * 3
            for _ in range(self.BUSY_TRIES if self.retry else 1):
                results = self._request("POST", "/botthrow", body, timeout=timeout)["results"]
                self._check_pinned()
                if not (results and all(r["status"] == "busy" for r in results)):
                    return results
                self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
                time.sleep(self.BUSY_WAIT)
            return results

        results = send(spots)
        for _ in range(3):
            again = [i for i, r in enumerate(results) if r["status"] in self.SETTLE_TROUBLE]
            if not again:
                break
            for i, r in zip(again, send([spots[i] for i in again])):
                results[i] = r
        return results

    def bot_throw(self, throws: list[Throw], bots: int = 16, deploy_seconds: float = 0.3,
                  options: dict | None = None) -> list[dict]:
        """Bots really throw smokes (left click) from each throw's feet with its view angles and movement.

        Each result is {"status", "feet", "release", "velocity", "rest", "ticks", "bounces"}: feet is
        where the bot really stood, release and velocity are what the game itself launched.
        options: more request fields (grenade "flash" with victims; grenade "he" - status "detonated", rest where it
        went off, or with fuseTicks where it would have, kept from going off; for experiments team, blockers,
        blockerPatch, grenadePatch, holdThrower, trace; see BotThrowBatchRequest in the plugin).

        A moving bot starts ThrowModel.bot_lead behind the spot, so its grenade starts where a player's would; its
        startFeet are reported as if it stood on the spot, as a player would at the release. That start is settled
        first (settle) and the bot put on the floor there: the floor behind the spot can be higher or lower than at it,
        and a bot put into it can't move. A start the game pushes out of a wall or off a slope is no place a player
        runs from: that throw isn't made (status "blocked_start", a miss).
        """
        model = default_model()
        jump_speed, jump_lift = model.bot_jump()
        starts = []
        for t in throws:
            lead = model.bot_lead(t)
            y = math.radians(t.yaw)
            starts.append((t.feet[0] - lead * math.cos(y), t.feet[1] - lead * math.sin(y), t.feet[2]))
        unmade: dict[int, dict] = {}
        moving = [i for i, t in enumerate(throws) if model.bot_lead(t)]
        if moving:
            for i, r in zip(moving, self.settle([starts[i] for i in moving], bots)):
                if r["status"] == "settled" and math.dist(r["startFeet"][:2], starts[i][:2]) <= self.START_DRIFT:
                    starts[i] = (starts[i][0], starts[i][1], r["startFeet"][2])
                else:
                    status = r["status"] if r["status"] in self.SETTLE_TROUBLE else "blocked_start"
                    unmade[i] = {"status": status, "startFeet": None, "feet": None, "release": None,
                                 "velocity": None, "rest": None}
        made = [i for i in range(len(throws)) if i not in unmade]
        if not made:
            return [unmade[i] for i in range(len(throws))]
        specs = []
        for i in made:
            t = throws[i]
            # A walk-jump is, for the plugin, a jump while moving forward at walking speed: its W-tap movement.
            movement, speed = ("wjump", model.forward_speed(t)) if t.movement == "walkjump" else (t.movement, t.speed)
            specs.append({"feet": list(starts[i]), "pitch": t.pitch, "yaw": t.yaw, "movement": movement, "speed": speed})
        body = {
            "throws": specs,
            "bots": bots,
            "deploySeconds": deploy_seconds,
            # Bots jump-throw like a player (throws.ThrowModel.bot_jump).
            "jumpSpeed": jump_speed,
            "jumpLift": jump_lift,
            **(options or {}),
        }
        # Throws from one spot run one after another (two bots can't share a spot), so the batch takes
        # at least (throws per spot) rounds; allow a few seconds per round plus the last flights. A molotov's flight
        # lasts until its fire burns out (7 s), and a bot told to hold waits for it.
        parallel = max(1, min(bots, len({throws[i].feet for i in made})))
        burning = (options or {}).get("grenade") in ("molotov", "incgrenade") and (options or {}).get("burn", True)
        per_round = deploy_seconds + 5 + (self.FIRE_SECONDS if burning and (options or {}).get("holdThrower") else 0)
        timeout = 60 + math.ceil(len(made) / parallel) * per_round + (self.FIRE_SECONDS if burning else 0)
        reloaded = False
        for _ in range(self.BUSY_TRIES if self.retry else 1):
            response = self._request("POST", "/botthrow", body, timeout=timeout)
            results, self.victims = response["results"], response.get("victims")
            self._check_pinned()
            # No bot could join: removed bots leave their player slots stuck until a map reload (the plugin no longer
            # removes any on an empty server, but a player's visit may have). Reload once and try again.
            if self.retry and not reloaded and results and all(r["status"] == "no_bot" for r in results):
                self.log("no bot could join (stuck player slots?): reloading the map")
                self.change_level(self.map_name())
                reloaded = True
                continue
            # After a client timeout the previous batch may still be running on the server.
            if not (results and all(r["status"] == "busy" for r in results)):
                results = [on_the_spot(throws[i], r, model) for i, r in zip(made, results)]
                break
            self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
            time.sleep(self.BUSY_WAIT)
        thrown = dict(zip(made, results))
        return [thrown[i] if i in thrown else unmade[i] for i in range(len(throws))]

    def blast(self, blasts: list[dict], throwers: list[Vec3], bots: int = 16) -> list[dict]:
        """An HE goes off at each blast's "pos" with enemy bots standing at its "victims" ({"feet", "yaw", "armor",
        "helmet"}), one blast after another.

        Each is a real HE (one the plugin creates never goes off) thrown by a bot standing at one of throwers - spots far
        from every blast and victim: the plugin freezes it where it appears, then moves it to its pos and sets it off.
        Blasts in a row with the same victims share one bot batch, the victims standing there throughout as blockers.
        Each result is {"status": "done"|..., "detonation": [x, y, z], "victims": [{"health", "armor", "hits",
        "killed", "feet"}]}: the health and armor each victim lost, from the game's player_hurt events.
        """
        results: list[dict] = []
        start = 0
        while start < len(blasts):
            victims = blasts[start]["victims"]
            end = start
            while end < len(blasts) and blasts[end]["victims"] == victims:
                end += 1
            group = blasts[start:end]
            # At most MAX_BOTS in all: asked for 18 (16 throwing, 2 victims) the game restarted the round and then
            # kicked every bot, and none joined again until a map reload (2026-10-01).
            throwing = max(1, min(bots, self.MAX_BOTS - len(victims), len(throwers)))
            body = {
                "throws": [{"feet": list(throwers[i % throwing]), "pitch": 0.0, "yaw": 0.0, "blastAt": list(b["pos"])}
                           for i, b in enumerate(group)],
                "bots": throwing,
                "grenade": "he",
                # A bot throws its next HE once its last one went off: never more frozen HEs than bots.
                "holdThrower": True,
                "blockers": [{"feet": list(v["feet"]), "yaw": v.get("yaw", 0.0), "team": "CT", "armor": v["armor"],
                              "helmet": v["helmet"]} for v in victims],
            }
            # One blast at a time, each at its HE's next think (every 0.2 s), and a few seconds a round of throws.
            timeout = 60 + len(group) * 0.25 + math.ceil(len(group) / throwing) * 5
            for _ in range(self.BUSY_TRIES if self.retry else 1):
                raw = self._request("POST", "/botthrow", body, timeout=timeout)["results"]
                self._check_pinned()
                if not (raw and all(r["status"] == "busy" for r in raw)):
                    break
                self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
                time.sleep(self.BUSY_WAIT)
            results += [{"status": "done" if r["status"] == "detonated" else r["status"], "detonation": r["rest"],
                         "victims": r.get("victims")} for r in raw]
            start = end
        return results