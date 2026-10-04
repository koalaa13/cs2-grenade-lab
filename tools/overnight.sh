#!/bin/bash
# Start a long lineup search in the background, detached from this terminal:
#   tools/overnight.sh [--fan-hours H]     # a dense search (see: uv run python -m grenadelab.search --help)
#   tools/overnight.sh --resume            # continue this branch's latest run after an interruption
# The Mac is kept awake while it runs (caffeinate). Keep it plugged in: on battery, closing the lid
# still sleeps it. On the gaming PC, close CS2 so the server gets the CPU.
# Progress: uv run python -m grenadelab.progress (every running search), or
#           tail -f data/runs/latest/progress.log (from a branch other than main: latest-<branch>)
set -eo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/runs
out="data/runs/overnight-$(date +%Y%m%d-%H%M%S).out"
args=("$@")
if [[ " ${args[*]} " != *" --resume"* && " ${args[*]} " != *" --plan"* ]]; then
  args=(--plan dense "${args[@]}")
fi
nohup caffeinate -ims uv run -q python -m grenadelab.search "${args[@]}" > "$out" 2>&1 &
echo "started (pid $!); output in $out"
echo "progress: uv run python -m grenadelab.progress"
echo "log: tail -f data/runs/$(uv run -q python -c 'from grenadelab.runs import latest_link; print(latest_link())')/progress.log"
