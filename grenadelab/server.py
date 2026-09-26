"""Client for the GrenadeLab plugin API on the CS2 test server."""

import json
import os
import urllib.request
from pathlib import Path

from grenadelab.throws import Vec3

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


class Server:
    # One request stays open until every grenade in it has stopped, so keep
    # batches small enough to finish well inside the HTTP timeout.
    BATCH_SIZE = 200

    def __init__(self, host: str | None = None, port: int = 8080, token: str | None = None):
        load_dotenv()
        self.url = f"http://{host or os.environ.get('GRENADELAB_HOST', 'gaming-pc')}:{port}"
        self.token = token or os.environ["GRENADELAB_TOKEN"]
        # The server is on our own network (Tailscale): never use an HTTP proxy from the environment.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=timeout) as response:
            return json.load(response)

    def status(self) -> dict:
        return self._request("GET", "/status")

    def throw(self, launches: list[tuple[Vec3, Vec3]], max_seconds: float = 20) -> list[dict]:
        """Spawn grenades at (pos, vel) and return where each came to rest.

        Each result is {"status": "rest"|"timeout"|"lost"|"spawn_failed", "rest": [x, y, z] | None, "ticks": n}.
        """
        results = []
        for start in range(0, len(launches), self.BATCH_SIZE):
            batch = launches[start : start + self.BATCH_SIZE]
            body = {
                "throws": [{"pos": list(pos), "vel": list(vel)} for pos, vel in batch],
                "maxSeconds": max_seconds,
            }
            results += self._request("POST", "/throw", body, timeout=max_seconds + 60)["results"]
        return results

    def bot_throw(self, feet: Vec3, pitch: float, yaw: float, method: str = "pin") -> dict:
        """A bot really throws a smoke from feet with these view angles (standing, left click).

        Returns {"status", "release", "velocity", "rest", "ticks", "bounces", "diagnostics"};
        release and velocity are what the game itself launched.
        """
        body = {"feet": list(feet), "pitch": pitch, "yaw": yaw, "method": method}
        return self._request("POST", "/botthrow", body, timeout=60)
