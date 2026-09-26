# /// script
# requires-python = ">=3.12"
# dependencies = ["rcon>=2.4"]
# ///
"""Check the connection from the Mac to the GrenadeLab CS2 server on the gaming PC.

    uv run tools/server_check.py rcon status              # RCON, works without the plugin
    uv run tools/server_check.py status                   # GrenadeLab HTTP API
    uv run tools/server_check.py exec "changelevel de_mirage"

Environment:
    GRENADELAB_HOST     gaming PC name or IP (default: gaming-pc, the Tailscale name)
    GRENADELAB_TOKEN    the Token from the plugin's GrenadeLab.json
    CS2_RCON_PASSWORD   the server's rcon_password
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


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
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"HTTP {error.code}: {error.read().decode()}")
    except urllib.error.URLError as error:
        sys.exit(f"cannot reach {host}:{port}: {error.reason}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("GRENADELAB_HOST", "gaming-pc"))
    parser.add_argument("--api-port", type=int, default=8080)
    parser.add_argument("--rcon-port", type=int, default=27015)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("rcon", help="run a console command over RCON").add_argument("command", nargs="+")
    commands.add_parser("status", help="GET /status from the plugin")
    commands.add_parser("exec", help="run a console command through the plugin").add_argument("command")
    args = parser.parse_args()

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
