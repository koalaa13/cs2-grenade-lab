# /// script
# requires-python = ">=3.12"
# dependencies = ["rcon>=2.4"]
# ///
"""Check the connection from the Mac to the GrenadeLab CS2 server on the gaming PC.

    uv run tools/server_check.py rcon status              # RCON, works without the plugin
    uv run tools/server_check.py status                   # GrenadeLab HTTP API
    uv run tools/server_check.py exec "changelevel de_mirage"

It talks to this worktree's own server (grenadelab/slots.py; main's on branch main), unless --api-port and
--rcon-port say otherwise.

Environment (or a .env file in the repo root, which git ignores):
    GRENADELAB_HOST     gaming PC name or IP (default: gaming-pc, the Tailscale name)
    GRENADELAB_TOKEN    the Token from the plugin's GrenadeLab.json
    CS2_RCON_PASSWORD   the server's rcon_password
    GRENADELAB_SLOT     another server than this worktree's (a name from server/slots.json)
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# The repo, for grenadelab.slots (standard library only, so it runs in this script's own environment).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from grenadelab.slots import NoSlot, current  # noqa: E402


def load_dotenv() -> None:
    """Fill missing environment variables from <repo>/.env (KEY=value lines)."""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"set {name} first")
    return value


def api(host: str, port: int, method: str, path: str, body: dict | None = None) -> dict:
    token = require_env("GRENADELAB_TOKEN")
    request = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    # The server is on our own network (Tailscale), so never route through an
    # HTTP proxy from the environment - a corporate proxy can't resolve gaming-pc.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"HTTP {error.code}: {error.read().decode(errors='replace')[:500]}")
    except urllib.error.URLError as error:
        sys.exit(f"cannot reach {host}:{port}: {error.reason}")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("GRENADELAB_HOST", "gaming-pc"))
    parser.add_argument("--api-port", type=int, help="default: this worktree's server's")
    parser.add_argument("--rcon-port", type=int, help="default: this worktree's server's")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("rcon", help="run a console command over RCON").add_argument("command", nargs="+")
    commands.add_parser("status", help="GET /status from the plugin")
    commands.add_parser("exec", help="run a console command through the plugin").add_argument("command")
    args = parser.parse_args()
    if args.api_port is None or args.rcon_port is None:
        try:
            slot = current()
        except NoSlot as error:
            sys.exit(str(error))
        args.api_port = args.api_port or slot.api
        args.rcon_port = args.rcon_port or slot.port

    if args.cmd == "rcon":
        from rcon.source import Client

        with Client(args.host, args.rcon_port, passwd=require_env("CS2_RCON_PASSWORD"), timeout=5) as client:
            print(client.run(*args.command))
    elif args.cmd == "status":
        print(json.dumps(api(args.host, args.api_port, "GET", "/status"), indent=2))
    else:
        print(json.dumps(api(args.host, args.api_port, "POST", "/exec", {"command": args.command}), indent=2))


if __name__ == "__main__":
    main()
