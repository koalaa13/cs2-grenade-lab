"""Checkpointed runs: long searches that save their progress and can be resumed after a crash.

A run lives in data/runs/<name>/ (data/runs/latest points at the newest; from a branch other than main,
data/runs/latest-<branch>: worktrees share data/, and a resume in one must never pick up another's run):
  params.json     what the run searches with; resuming with different parameters is refused
  server.json     the CS2 build, plugin and map of the server it runs on; others are refused (pin_server)
  <stage>.jsonl   one line per finished chunk of work, {"chunk": i, "results": [...]}, flushed to disk
  <decision>.json choices made during the run (e.g. how much the time budget allows), so a resumed
                  run makes the same ones
  progress.log    timestamped progress: chunks done, throughput, time left

Every stage's work list must be built deterministically from the parameters and earlier stages' results.
Then on resume each chunk still means the same work, and finished chunks are read back instead of redone.
"""

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Sequence, TypeVar

from grenadelab.server import REPO, Server
from grenadelab.slots import branch

RUNS_DIR = REPO / "data" / "runs"
# Every stage a search can have, in the order they run (fan: dense smoke plans; grow, refine2: fractal; blast: HEs).
STAGES = ("sweep", "fan", "refine", "grow", "refine2", "real", "blast", "spot")
Item = TypeVar("Item")


class Run:
    def __init__(self, directory: Path, params: dict):
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        params_file = self.dir / "params.json"
        if params_file.exists():
            saved = json.loads(params_file.read_text())
            if saved != params:
                changed = sorted(k for k in saved.keys() | params.keys() if saved.get(k) != params.get(k))
                raise ValueError(f"{directory.name} was started with different parameters ({', '.join(changed)}); "
                                 f"start a new run instead of resuming it")
        else:
            _write_atomically(params_file, json.dumps(params, indent=2))
        self.params = params
        # Throughput of the work done in this process, by stage, for time estimates.
        self.rates: dict[str, float] = {}
        self._log = open(self.dir / "progress.log", "a", buffering=1)

    @classmethod
    def start(cls, name: str, params: dict) -> "Run":
        run = cls(RUNS_DIR / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}", params)
        latest = RUNS_DIR / latest_link()
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        latest.symlink_to(run.dir.name)
        return run

    @staticmethod
    def saved_params(directory: Path) -> dict:
        return json.loads((directory / "params.json").read_text())

    def log(self, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}"
        print(line, flush=True)
        self._log.write(line + "\n")

    def decide(self, name: str, make: Callable[[], Any]) -> Any:
        """make()'s value the first time; the saved value on every later call, also after a resume."""
        path = self.dir / f"{name}.json"
        if path.exists():
            return json.loads(path.read_text())
        value = make()
        _write_atomically(path, json.dumps(value))
        return value

    def chunks(self, stage: str, items: Sequence[Item], work: Callable[[Sequence[Item]], list], size: int) -> list:
        """work() applied to items chunk by chunk, in order; chunks finished earlier (by this or a previous
        process) are read back from <stage>.jsonl instead of worked again. work() must return one
        JSON-serialisable result per item."""
        path = self.dir / f"{stage}.jsonl"
        done = _read_chunks(path)
        count = math.ceil(len(items) / size)
        chunk = lambda i: items[i * size:(i + 1) * size]
        todo = [i for i in range(count) if len(done.get(i, [])) != len(chunk(i))]
        self.log(f"{stage}: {len(items)} items in {count} chunks, {count - len(todo)} already done")

        started, worked = time.time(), 0
        with open(path, "a") as out:
            if path.stat().st_size and not path.read_text().endswith("\n"):
                out.write("\n")  # a line cut off by a crash: keep the next line separate
            for n, i in enumerate(todo, 1):
                results = work(chunk(i))
                if len(results) != len(chunk(i)):
                    raise ValueError(f"{stage} chunk {i}: {len(results)} results for {len(chunk(i))} items")
                out.write(json.dumps({"chunk": i, "results": results}) + "\n")
                out.flush()
                os.fsync(out.fileno())
                done[i] = results
                worked += len(results)
                self.rates[stage] = worked / max(time.time() - started, 1e-6)
                left = sum(len(chunk(j)) for j in todo[n:])
                self.log(f"{stage}: chunk {i + 1}/{count} done, {self.rates[stage]:.1f}/s, "
                         f"{_duration(left / self.rates[stage])} left in this stage")
        return [r for i in range(count) for r in done[i]]


def latest_link() -> str:
    """The name of the link to this branch's newest run in data/runs."""
    b = branch()
    return "latest" if b in ("main", "HEAD") else "latest-" + b.replace("/", "-")


def pin_server(run: Run, server: Server, map_name: str) -> None:
    """Put the server on the run's map (loading it if needed), and hold the run to the CS2 build, plugin and map its
    server ran when the run started, also across resumes: a plugin deployed, a game update or another map in the
    middle would make the rest of the run measure something else."""
    server.use_map(map_name)
    now = server.identity()
    if "build" not in now:
        run.log(f"server {server.slot.name}'s plugin doesn't say which build it is (it predates that): redeploy it, "
                f"so runs can check it stays the same")
        return
    # A run started before maps were pinned holds only build and plugin.
    started = run.decide("server", lambda: now)
    if any(now.get(k) != v for k, v in started.items()):
        raise SystemExit(f"{run.dir.name} started on CS2 {started['build']} with plugin {started['plugin'][:12]}, but "
                         f"server {server.slot.name} now runs CS2 {now['build']} with plugin {now['plugin'][:12]}: "
                         f"start a new run, or deploy that plugin again")
    server.pin({**started, "map": map_name})
    run.log(f"server {server.slot.name}: CS2 {now['build']}, plugin {now['plugin'][:12]}, {map_name}")


def _read_chunks(path: Path) -> dict[int, list]:
    done: dict[int, list] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # cut off by a crash; that chunk runs again
            done[row["chunk"]] = row["results"]
    return done


def _write_atomically(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def timings(directory: Path) -> None:
    """Print how long each stage of a run took, from its progress log."""
    rows = []
    for line in (directory / "progress.log").read_text().splitlines():
        stamp, _, message = line.partition("  ")
        rows.append((time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S")), message))
    if not rows:
        print("no progress yet")
        return
    first, last = rows[0][0], rows[-1][0]
    done = next((t for t, m in rows if m.startswith("done:")), None)
    print(f"run {directory.name}")
    print(f"  started {time.strftime('%Y-%m-%d %H:%M', time.localtime(first))}, "
          f"{'finished' if done else 'last progress'} {time.strftime('%Y-%m-%d %H:%M', time.localtime(done or last))}: "
          f"{_duration((done or last) - first)} in total")
    for stage in STAGES:
        # From the stage's "N items in M chunks" line to its last finished chunk.
        lines = [(t, m) for t, m in rows if m.startswith(f"{stage}: ") and (" items in " in m or " done, " in m)]
        if not lines:
            continue
        start, header = next((t, m) for t, m in lines if " items in " in m)
        items = int(header.split()[1])
        chunks = [t for t, m in lines if " done, " in m]
        seconds = (chunks[-1] if chunks else start) - start
        # Throughput only when this log did the whole stage (not partly resumed from an earlier process).
        rate = f"{items / seconds:6.1f}/s" if seconds and " 0 already done" in header else "      -"
        print(f"  {stage:7s} {items:>10,d} throws  {_duration(seconds):>6s}  {rate}  ({len(chunks)} chunks done)")
    restarts = sum(m.startswith("restarting the CS2 server") for _, m in rows)
    resumes = sum(m.startswith("resuming run") for _, m in rows)
    print(f"  server restarts: {restarts}, resumes: {resumes}")


if __name__ == "__main__":
    import sys
    timings(RUNS_DIR / (sys.argv[1] if len(sys.argv) > 1 else latest_link()))
