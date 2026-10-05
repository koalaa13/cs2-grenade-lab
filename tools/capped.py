"""Run a heavy local job (a search, rank, export, a scene build, pytest) with a memory cap, one at a time.

    uv run python tools/capped.py [--gb 6] -- uv run python -m grenadelab.molotov_search --target window-molly

The Mac is shared with the user's own work and other agents: a scene built from a big map export once took all of its
RAM. The job runs in its own process group; when the group's memory (resident, all processes) passes the cap, the whole
group is killed. A lock shared by every worktree (/tmp) keeps two capped jobs from running at once: the second waits.
Standard library only.
"""

import argparse
import fcntl
import os
import signal
import subprocess
import sys
import time

LOCK = "/tmp/grenadelab-heavy-job.lock"
POLL_SECONDS = 0.5


def group_rss_kb(pgid: int) -> int:
    """Resident memory of every process in the group (kB)."""
    out = subprocess.run(["ps", "-A", "-o", "pgid=,rss="], capture_output=True, text=True).stdout
    total = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == str(pgid):
            total += int(parts[1])
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gb", type=float, default=6.0, help="memory cap for the job's processes (GB)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="the job, after --")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given")
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"capped: another heavy job holds {LOCK}; waiting", file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        job = subprocess.Popen(command, start_new_session=True)
        cap_kb = int(args.gb * 1024 * 1024)
        peak = 0
        try:
            while job.poll() is None:
                rss = group_rss_kb(job.pid)
                peak = max(peak, rss)
                if rss > cap_kb:
                    os.killpg(job.pid, signal.SIGKILL)
                    job.wait()
                    print(f"capped: killed the job at {rss / 1024 / 1024:.1f} GB (cap {args.gb:g} GB)", file=sys.stderr)
                    sys.exit(137)
                time.sleep(POLL_SECONDS)
        except KeyboardInterrupt:
            os.killpg(job.pid, signal.SIGTERM)
            job.wait()
            raise
        print(f"capped: done, peak {peak / 1024 / 1024:.2f} GB", file=sys.stderr)
        sys.exit(job.returncode)


if __name__ == "__main__":
    main()
