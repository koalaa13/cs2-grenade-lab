#!/bin/bash
# Build the GrenadeLab plugin on the Mac and copy it, the server config and the
# start script to the gaming PC over SSH. CounterStrikeSharp hot-reloads the
# plugin when its DLL changes.
#
#   GRENADELAB_SSH=you@gaming-pc ./plugin/deploy.sh
set -euo pipefail

SSH_TARGET="${GRENADELAB_SSH:?set GRENADELAB_SSH, e.g. you@gaming-pc}"
SERVER_DIR="${CS2_SERVER_DIR:-D:/cs2-server}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

PLUGIN_DIR="$SERVER_DIR/game/csgo/addons/counterstrikesharp/plugins/GrenadeLab"
CFG_DIR="$SERVER_DIR/game/csgo/cfg"
SCRIPTS_DIR="$SERVER_DIR/grenadelab"

dotnet build "$ROOT/plugin/GrenadeLab" -c Release -v q
OUT="$ROOT/plugin/GrenadeLab/bin/Release/net10.0"

# Windows OpenSSH runs cmd.exe by default; PowerShell makes mkdir -p easy.
ssh "$SSH_TARGET" powershell -NoProfile -Command \
  "\"New-Item -ItemType Directory -Force -Path '$PLUGIN_DIR','$SCRIPTS_DIR' | Out-Null\""

scp -q "$OUT/GrenadeLab.dll" "$OUT/GrenadeLab.pdb" "$OUT/GrenadeLab.deps.json" "$SSH_TARGET:$PLUGIN_DIR/"
scp -q "$ROOT/server/cfg/grenadelab.cfg" "$ROOT/server/cfg/gamemode_competitive_server.cfg" "$SSH_TARGET:$CFG_DIR/"
scp -q "$ROOT/server/start-server.ps1" "$SSH_TARGET:$SCRIPTS_DIR/"

echo "deployed to $SSH_TARGET:$SERVER_DIR"
