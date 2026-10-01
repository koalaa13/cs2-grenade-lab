#!/bin/bash
# Build the GrenadeLab plugin on the Mac and copy it, the server config and the
# start script to this branch's own server on the gaming PC over SSH (main: the
# main install; any other branch claims a free copy the first time, see
# grenadelab/slots.py). CounterStrikeSharp hot-reloads the plugin when its DLL
# changes.
#
#   ./plugin/deploy.sh      (reads GRENADELAB_SSH from the environment or .env)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "${GRENADELAB_SSH:-}" && -f "$ROOT/.env" ]]; then
  GRENADELAB_SSH="$(grep '^GRENADELAB_SSH=' "$ROOT/.env" | cut -d= -f2- || true)"
fi
SSH_TARGET="${GRENADELAB_SSH:?set GRENADELAB_SSH, e.g. you@gaming-pc}"
PY=("$ROOT/.venv/bin/python")
[[ -x "${PY[0]}" ]] || PY=(uv run -q python)
# Never another branch's server: that would replace its plugin, maybe under a running search.
SLOT_LINE="$(cd "$ROOT" && "${PY[@]}" -m grenadelab.slots claim)"
read -r SLOT SERVER_DIR API_PORT TASK <<< "$SLOT_LINE"
# The .NET SDK may be installed per-user by dotnet-install.sh instead of system-wide.
export PATH="$HOME/.dotnet:$PATH"

PLUGIN_DIR="$SERVER_DIR/game/csgo/addons/counterstrikesharp/plugins/GrenadeLab"
CFG_DIR="$SERVER_DIR/game/csgo/cfg"
SCRIPTS_DIR="$SERVER_DIR/grenadelab"

dotnet build "$ROOT/plugin/GrenadeLab" -c Release -v q
OUT="$ROOT/plugin/GrenadeLab/bin/Release/net10.0"

# Windows OpenSSH runs commands through cmd.exe, which mangles quotes and pipes
# in a command-line argument. Feeding PowerShell the script on stdin avoids it.
ssh "$SSH_TARGET" powershell -NoProfile -NonInteractive -Command - <<EOF
New-Item -ItemType Directory -Force -Path '$PLUGIN_DIR','$SCRIPTS_DIR' | Out-Null
EOF

scp -q "$OUT/GrenadeLab.dll" "$OUT/GrenadeLab.pdb" "$OUT/GrenadeLab.deps.json" "$SSH_TARGET:$PLUGIN_DIR/"
scp -q "$ROOT/server/cfg/grenadelab.cfg" "$ROOT/server/cfg/gamemode_competitive_server.cfg" "$SSH_TARGET:$CFG_DIR/"
scp -q "$ROOT/server/start-server.ps1" "$SSH_TARGET:$SCRIPTS_DIR/"

echo "deployed to $SSH_TARGET:$SERVER_DIR (server $SLOT, API port $API_PORT)"
echo "if it isn't running: ssh $SSH_TARGET schtasks /run /tn $TASK"
