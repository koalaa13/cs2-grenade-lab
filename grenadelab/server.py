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
        options: more request fields (entity, elasticity, fuseTicks: where each is that many ticks after it appeared,
        status "detonated" - where an HE goes off; trace; see ThrowBatchRequest in the plugin).
        """
        results = []
        for start in range(0, len(launches), self.BATCH_SIZE):
            batch = launches[start : start + self.BATCH_SIZE]
            body = {
                "throws": [{"pos": list(pos), "vel": list(vel)} for pos, vel in batch],
                "maxSeconds": max_seconds,
                **(options or {}),
            }
            results += self._request("POST", "/throw", body, timeout=max_seconds + 60)["results"]
            self._check_pinned()
        return results

    def spawns(self) -> dict[str, list[dict]]:
        """{"t": [...], "ct": [...]}: spawn points, each {"pos", "yaw", "priority", "enabled"}."""
        return self._request("GET", "/spawns")

    def bot_throw(self, throws: list[Throw], bots: int = 16, deploy_seconds: float = 0.3,
                  options: dict | None = None, grenade: str = "smoke") -> list[dict]:
        """Bots really throw smokes (or grenade="he") with a left click from each throw's feet, with its view angles
        and movement.

        Each result is {"status", "feet", "release", "velocity", "rest", "ticks", "bounces"}: feet is
        where the bot really stood, release and velocity are what the game itself launched. An HE's status is
        "detonated", rest is where it went off and detonateTicks when (ticks after it appeared).
        options: more request fields for experiments (team, blockers, blockerPatch, grenadePatch, holdThrower,
        trace; see BotThrowBatchRequest in the plugin).
        """
        jump_speed, jump_lift = default_model().bot_jump()
        body = {
            "throws": [{"feet": list(t.feet), "pitch": t.pitch, "yaw": t.yaw, "movement": t.movement, "speed": t.speed}
                       for t in throws],
            "bots": bots,
            "deploySeconds": deploy_seconds,
            # Bots jump-throw like a player (throws.ThrowModel.bot_jump).
            "jumpSpeed": jump_speed,
            "jumpLift": jump_lift,
            "grenade": grenade,
            **(options or {}),
        }
        # Throws from one spot run one after another (two bots can't share a spot), so the batch takes
        # at least (throws per spot) rounds; allow a few seconds per round plus the last flights.
        parallel = max(1, min(bots, len({t.feet for t in throws})))
        timeout = 60 + math.ceil(len(throws) / parallel) * (deploy_seconds + 5)
        for _ in range(self.BUSY_TRIES if self.retry else 1):
            results = self._request("POST", "/botthrow", body, timeout=timeout)["results"]
            self._check_pinned()
            # After a client timeout the previous batch may still be running on the server.
            if not (results and all(r["status"] == "busy" for r in results)):
                return results
            self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
            time.sleep(self.BUSY_WAIT)
        return results

    def blast(self, blasts: list[dict], damage: float, radius: float, settle_ticks: int = 4) -> list[dict]:
        """An HE goes off at each blast's "pos" with enemy bots standing at its "victims" ({"feet", "yaw", "armor",
        "helmet"}), one blast after another. damage and radius are a thrown HE's (the game doesn't set them on a
        spawned one).

        Each result is {"status": "done"|..., "detonation": [x, y, z], "victims": [{"health", "armor", "hits",
        "killed", "feet"}]}: the health and armor each victim lost, from the game's player_hurt events.
        """
        body = {"blasts": blasts, "damage": damage, "damageRadius": radius, "settleTicks": settle_ticks}
        # A few ticks a blast (more when the victims move: they settle first), after waiting for the bots.
        timeout = 60 + len(blasts) * (settle_ticks + 8) / 64
        for _ in range(self.BUSY_TRIES if self.retry else 1):
            results = self._request("POST", "/blast", body, timeout=timeout)["results"]
            self._check_pinned()
            if not (results and all(r["status"] == "busy" for r in results)):
                return results
            self.log(f"bots are busy with an earlier batch; waiting {self.BUSY_WAIT}s")
            time.sleep(self.BUSY_WAIT)
        return results
