"""Progress of the lineup searches running now (smokes, flashes, HEs, molotovs): a bar per run, redrawn every few
seconds.

    uv run python -m grenadelab.progress            # until Ctrl-C
    uv run python -m grenadelab.progress --once     # print it once

Every run, from any worktree and server slot, lives in the main checkout's data/runs (worktrees link their data/
there); this reads their progress logs. A run is running while a process has its progress.log open for writing: Run
keeps its own open until the process ends (tail -f only reads it). Finished and stopped runs aren't shown.

A stage's size is known only once it starts (the refine grid is as big as the number of families the sweep brought
close), so a run shows its stages, done and to come, and a bar for the one it is in.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from grenadelab.runs import RUNS_DIR, STAGES, _duration

# A run that logged nothing for this long may be stuck: a bot chunk takes ~30 s, a blast chunk ~80 s.
QUIET = 180.0
REFRESH = 2.0
# What a stage's items are (the others: stand-ins).
UNITS = {"real": "bot throws", "blast": "blasts"}

LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)  (.*)")
HEADER = re.compile(r"(\w+): (\d+) items in (\d+) chunks, (\d+) already done$")
CHUNK = re.compile(r"(\w+): chunk \d+/\d+ done, ([\d.]+)/s, ")
SERVER = re.compile(r"server (\S+): CS2 ")


@dataclass
class Stage:
    items: int
    chunks: int
    done: int  # chunks
    # This process's items per second and when its last chunk finished; None until one has.
    rate: float | None = None
    at: float | None = None

    def left(self, now: float) -> float | None:
        """Seconds until the stage is done, at this process's rate."""
        if self.rate is None or self.at is None or not self.chunks:
            return None
        items = self.items * (self.chunks - self.done) / self.chunks
        return max(0.0, items / self.rate - (now - self.at))


@dataclass
class Progress:
    dir: Path
    params: dict
    # The stages begun by the latest process, in order: the last is the one it is in.
    stages: dict[str, Stage] = field(default_factory=dict)
    started: float = 0.0  # when the latest process (a start or a resume) began
    updated: float = 0.0  # its latest log line
    slot: str | None = None
    finished: bool = False  # it logged "done:" (its process is saving the results)
    note: str | None = None  # the latest message when it isn't about chunks: a server restart, a stage's summary

    @property
    def grenade(self) -> str:
        return self.params.get("grenade") or ("smoke" if "plan" in self.params else "spot")

    @property
    def planned(self) -> list[str]:
        """Every stage the run will go through, in order."""
        plan = self.params.get("plan")
        names = []
        if plan:
            skip = {"fan": not plan.get("fan_yaws"), "grow": not plan.get("grow_step"),
                    "refine2": not plan.get("grow_step"), "blast": self.grenade != "he"}
            names = [s for s in STAGES if not skip.get(s)]
        return names + [s for s in self.stages if s not in names]


def read(directory: Path) -> Progress:
    """A run's progress, from its progress.log."""
    params_file = directory / "params.json"
    p = Progress(directory, json.loads(params_file.read_text()) if params_file.exists() else {})
    for line in (directory / "progress.log").read_text().splitlines():
        m = LINE.match(line)
        if not m:
            continue
        t, message = time.mktime(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")), m[2]
        p.started, p.updated = p.started or t, t
        if message.startswith(("starting run ", "resuming run ")):
            # A resumed run logs every stage again, with how much of it was done before.
            p.started, p.stages, p.finished = t, {}, False
        if h := HEADER.match(message):
            p.stages.pop(h[1], None)
            p.stages[h[1]] = Stage(int(h[2]), int(h[3]), int(h[4]))
            p.note = None
        elif (c := CHUNK.match(message)) and c[1] in p.stages:
            stage = p.stages[c[1]]
            stage.done, stage.rate, stage.at = stage.done + 1, float(c[2]), t
            p.note = None
        else:
            if s := SERVER.match(message):
                p.slot = s[1]
            p.finished = message.startswith("done:")
            p.note = message
    return p


def open_for_writing(lsof_output: str) -> set[Path]:
    """The files `lsof -F an` lists as open for writing ("w") or reading and writing ("u")."""
    found, mode = set(), ""
    for line in lsof_output.splitlines():
        if line.startswith("a"):
            mode = line[1:]
        elif line.startswith("n") and mode in ("w", "u"):
            found.add(Path(line[1:]).resolve())
    return found


def running(runs_dir: Path = RUNS_DIR) -> list[Progress]:
    """The runs a process is working on, the earliest started first (an order that stays put between redraws)."""
    logs = [d.resolve() / "progress.log" for d in runs_dir.iterdir()
            if not d.is_symlink() and (d / "progress.log").exists()]
    if not logs:
        return []  # (lsof without files lists every open file)
    lsof = subprocess.run(["lsof", "-F", "an", "--", *map(str, logs)], capture_output=True, text=True)
    runs = [read(log.parent) for log in open_for_writing(lsof.stdout)]
    return sorted((p for p in runs if not p.finished), key=lambda p: (p.started, p.dir.name))


def bar(fraction: float, width: int) -> str:
    """A bar width characters long, filled to fraction in eighths of a character."""
    eighths = round(max(0.0, min(1.0, fraction)) * width * 8)
    full, part = divmod(eighths, 8)
    return ("█" * full + (" ▏▎▍▌▋▊▉"[part] if part else "")).ljust(width, "░")


def ago(seconds: float) -> str:
    return "<1m" if seconds < 60 else _duration(seconds)


def render(runs: list[Progress], now: float, width: int, colour: bool) -> list[str]:
    paint = (lambda text, *codes: f"\x1b[{';'.join(codes)}m{text}\x1b[0m") if colour else (lambda text, *codes: text)
    labels = {"smoke": "37", "flash": "33", "he": "31", "molotov": "35", "spot": "36"}
    lines = [paint(f"{len(runs) or 'no'} search{'es' * (len(runs) != 1)} running", "1")
             + paint(f"  · {time.strftime('%H:%M:%S', time.localtime(now))}", "2")]
    for p in runs:
        target, plan = p.params.get("target"), p.params.get("plan")
        what = [f"{target['map']} {target['name']}" if target else p.dir.name]
        what += [plan["name"]] if plan else []
        what += [f"server {p.slot}"] if p.slot else []
        what += [f"running {ago(now - p.started)}"]
        lines += ["", paint(f"{p.grenade.upper():6s}", "1", labels.get(p.grenade, "37")) + " · ".join(what)]

        # The stages, done and to come, and a bar for the one the run is in.
        current = next(reversed(p.stages), None)
        names = []
        for name in p.planned:
            if name == current:
                names.append(paint(name, "1", "36"))
            elif name in p.stages:
                names.append(paint(f"{name} ✓", "32"))
            else:
                names.append(paint(name, "2"))
        lines.append("  " + "  ".join(names))
        if current:
            stage = p.stages[current]
            left = stage.left(now)
            stats = (f"  {stage.done}/{stage.chunks} chunks of {stage.items:,} {UNITS.get(current, 'stand-ins')}"
                     + (f" · {stage.rate:.1f}/s · {ago(left)} left" if left is not None else ""))
            # As wide as the terminal leaves room for, the same in every frame (stats this long: "184/184 chunks of
            # 27,501 bot throws · 5.3/s · 1h20m left").
            size = max(10, min(40, width - 12 - 60))
            lines.append(f"  {current:9s} " + paint(bar(stage.done / stage.chunks if stage.chunks else 1.0, size), "36")
                         + stats)
        quiet = now - p.updated
        if quiet > QUIET:
            note = f"nothing logged for {ago(quiet)}" + (f": {p.note}" if p.note else "")
            lines.append(paint(f"  {note}"[:width - 1], "33"))
        elif p.note:
            lines.append(paint(f"  {p.note}"[:width - 1], "2"))
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="print it once instead of redrawing it every few seconds")
    args = parser.parse_args()
    tty = sys.stdout.isatty()
    if args.once or not tty:
        now = time.time()
        print("\n".join(render(running(), now, shutil.get_terminal_size().columns, tty)))
        return
    sys.stdout.write("\x1b[?25l")  # hide the cursor
    try:
        while True:
            now = time.time()
            lines = render(running(), now, shutil.get_terminal_size().columns, True)
            # Over the previous drawing, line by line, without clearing the screen first (no flicker).
            sys.stdout.write("\x1b[H" + "".join(line + "\x1b[K\n" for line in lines) + "\x1b[J")
            sys.stdout.flush()
            time.sleep(REFRESH)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\n")


if __name__ == "__main__":
    main()
