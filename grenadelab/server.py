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
    """The server's CS2 build or plugin changed under a run (a deploy, an update): the rest of the run wouldn't
    measure the same thing as the part before."""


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
        # The CS2 build and plugin the server must keep running (see pin); None: not checked.
        self.pinned: dict | None = None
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
        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(10)
            try:
                status = self._send("GET", "/status", None, 5)
                self.log(f"server is back: {status['map']}")
                return
            except Exception:
                pass
        self.log("server didn't come back within 5 minutes")

    def status(self, timeout: float = 30) -> dict:
        return self._request("GET", "/status", timeout=timeout)

    def identity(self) -> dict:
        """The CS2 build and the plugin (SHA-1 of its DLL) the server runs: {"build", "plugin"}, or {} from a
        plugin too old to say."""
        status = self.status()
        return {key: status[key] for key in ("build", "plugin") if key in status}

    def pin(self, identity: dict) -> None:
        """From now on, check after every throw request that the server still runs this build and plugin."""
        self.pinned = identity

    def _check_pinned(self) -> None:
        if self.pinned and (now := self.identity()) != self.pinned:
            raise ServerChanged(f"server {self.slot.name} now runs {now}, not {self.pinned}: it was deployed to or "
                                f"updated during the run")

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

    def bot_throw(self, throws: list[Throw], bots: int = 16, deploy_seconds: float = 0.3,
                  options: dict | None = None) -> list[dict]:
        """Bots really throw smokes (left click) from each throw's feet with its view angles and movement.

        Each result is {"status", "feet", "release", "velocity", "rest", "ticks", "bounces"}: feet is
        where the bot really stood, release and velocity are what the game itself launched.
        options: more request fields (grenade "flash" with victims; grenade "he" - status "detonated", rest where it
        went off, or with fuseTicks where it would have, kept from going off; for experiments team, blockers,
        blockerPatch, grenadePatch, holdThrower, trace; see BotThrowBatchRequest in the plugin).

        A moving bot starts ThrowModel.bot_lead behind the spot, so its grenade starts where a player's would; its
        startFeet are reported as if it stood on the spot, as a player would at the release.
        """
        model = default_model()
        jump_speed, jump_lift = model.bot_jump()
        specs = []
        for t in throws:
            lead = model.bot_lead(t)
            y = math.radians(t.yaw)
            feet = (t.feet[0] - lead * math.cos(y), t.feet[1] - lead * math.sin(y), t.feet[2])
            # A walk-jump is, for the plugin, a jump while moving forward at walking speed: its W-tap movement.
            movement, speed = ("wjump", model.forward_speed(t)) if t.movement == "walkjump" else (t.movement, t.speed)
            specs.append({"feet": list(feet), "pitch": t.pitch, "yaw": t.yaw, "movement": movement, "speed": speed})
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
        # at least (throws per spot) rounds; allow a few seconds per round plus the last flights.
        parallel = max(1, min(bots, len({t.feet for t in throws})))
        timeout = 60 + math.ceil(len(throws) / parallel) * (deploy_seconds + 5)
        for _ in range(self.BUSY_TRIES if self.retry else 1):
            response = self._request("POST", "/botthrow", body, timeout=timeout)
            results, self.victims = response["results"], response.get("victims")
            self._check_pinned()
            # After a client timeout the previous batch may still be running on the server.
            if not (results and all(r["status"] == "busy" for r in results)):
                return [on_the_spot(t, r, model) for t, r in zip(throws, results)]
            self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
            time.sleep(self.BUSY_WAIT)
        return results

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