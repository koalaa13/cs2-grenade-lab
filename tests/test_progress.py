import json
import shutil
import time

import pytest

from grenadelab.progress import Progress, Stage, bar, open_for_writing, read, render, running

FRACTAL = {"name": "fractal", "fan_yaws": [], "grow_step": 64.0}
TARGET = {"map": "de_mirage", "name": "window"}


def stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def make_run(directory, params, lines, now):
    """A run directory whose progress.log has lines [(seconds before now, message)]."""
    directory.mkdir()
    (directory / "params.json").write_text(json.dumps(params))
    (directory / "progress.log").write_text("".join(f"{stamp(now - ago)}  {m}\n" for ago, m in lines))
    return directory


def test_the_stage_in_progress_counts_chunks_done_before_and_since(tmp_path):
    now = time.time()
    run = make_run(tmp_path / "r", {"target": TARGET, "plan": FRACTAL}, [
        (100, "starting run r"),
        (99, "server slot2: CS2 1.41.8.8, plugin 97f5caf31206"),
        (98, "sweep: 3000 items in 3 chunks, 0 already done"),
        (90, "sweep: chunk 3/3 done, 300.0/s, 0m left in this stage"),
        (80, "refine: 25 pairs landed within 300u (of 300 pairs thrown)"),
        (80, "refine: 10000 items in 10 chunks, 2 already done"),
        (40, "refine: chunk 3/10 done, 100.0/s, 1m left in this stage"),
        (20, "refine: chunk 4/10 done, 100.0/s, 1m left in this stage"),
    ], now)
    p = read(run)
    assert list(p.stages) == ["sweep", "refine"]
    assert p.stages["sweep"].done == 1  # what it logged: one chunk line
    refine = p.stages["refine"]
    assert (refine.done, refine.chunks, refine.items, refine.rate) == (4, 10, 10000, 100.0)
    # 6 chunks of 1000 left at 100/s, 20 s of it gone since the last chunk.
    assert refine.left(now) == pytest.approx(40.0, abs=1)
    assert p.slot == "slot2" and p.note is None and not p.finished
    assert p.planned == ["sweep", "refine", "grow", "refine2", "real", "spot"]


def test_a_resumed_run_shows_the_latest_process(tmp_path):
    now = time.time()
    run = make_run(tmp_path / "r", {"target": TARGET, "plan": FRACTAL}, [
        (900, "starting run r"),
        (890, "sweep: 3000 items in 3 chunks, 0 already done"),
        (880, "sweep: chunk 1/3 done, 300.0/s, 0m left in this stage"),
        (60, "resuming run r"),
        (60, "sweep: 3000 items in 3 chunks, 1 already done"),
        (50, "server request POST /throw failed (timed out); attempt 1"),
    ], now)
    p = read(run)
    assert p.started == pytest.approx(now - 60, abs=1)
    assert p.stages["sweep"].done == 1 and p.stages["sweep"].rate is None  # nothing done by this process yet
    assert p.note == "server request POST /throw failed (timed out); attempt 1"


def test_stages_follow_the_plan_and_the_grenade():
    dense = {"name": "dense", "fan_yaws": [-5.0, 5.0], "grow_step": 0.0}
    assert Progress(None, {"plan": dense}).planned == ["sweep", "fan", "refine", "real", "spot"]
    assert Progress(None, {"grenade": "he", "plan": FRACTAL}).planned == \
        ["sweep", "refine", "grow", "refine2", "real", "blast", "spot"]
    assert Progress(None, {"grenade": "flash", "plan": FRACTAL}).grenade == "flash"
    # A spot tolerance run (grenadelab.spot) has no plan: only the stages it logged.
    spot = Progress(None, {"lineups": "abc"}, stages={"spot": Stage(10, 1, 0)})
    assert (spot.grenade, spot.planned) == ("spot", ["spot"])


def test_only_logs_open_for_writing_count_as_running():
    lsof = "\n".join(["p100", "cPython", "f3", "aw", "n/runs/a/progress.log",
                      "p200", "ctail", "f3", "ar", "n/runs/b/progress.log",
                      "p300", "cPython", "f4", "au", "n/runs/c/progress.log"])
    assert {p.parent.name for p in open_for_writing(lsof)} == {"a", "c"}


@pytest.mark.skipif(shutil.which("lsof") is None, reason="needs lsof")
def test_only_runs_a_process_writes_and_that_havent_finished_are_shown(tmp_path):
    now = time.time()
    lines = [(10, "starting run x"), (9, "sweep: 2000 items in 2 chunks, 0 already done")]
    written = make_run(tmp_path / "written", {"plan": FRACTAL}, lines, now)
    tailed = make_run(tmp_path / "tailed", {"plan": FRACTAL}, lines, now)
    make_run(tmp_path / "stopped", {"plan": FRACTAL}, lines, now)  # no process
    # Its process is still saving the results.
    finishing = make_run(tmp_path / "finishing", {"plan": FRACTAL}, lines + [(1, "done: 3 lineups passed, 3 picked")], now)
    with open(written / "progress.log", "a"), open(tailed / "progress.log"), open(finishing / "progress.log", "a"):
        assert [p.dir.name for p in running(tmp_path)] == ["written"]


def test_no_runs_at_all(tmp_path):
    now = time.time()
    assert running(tmp_path) == []
    assert render([], now, 80, colour=False) == ["no searches running  · " + time.strftime("%H:%M:%S", time.localtime(now))]


def test_the_view_shows_each_runs_stages_and_a_bar_for_the_one_it_is_in(tmp_path):
    now = time.time()
    run = read(make_run(tmp_path / "running", {"grenade": "he", "target": TARGET, "plan": FRACTAL}, [
        (100, "starting run running"),
        (90, "sweep: 4000 items in 4 chunks, 0 already done"),
        (60, "sweep: chunk 1/4 done, 50.0/s, 1m left in this stage"),
        (30, "sweep: chunk 2/4 done, 50.0/s, 1m left in this stage"),
    ], now))
    lines = render([run], now, 100, colour=False)
    text = "\n".join(lines)
    assert lines[0].startswith("1 search running")
    assert lines[2] == "HE    de_mirage window · fractal · running 2m"
    assert "sweep  refine  grow  refine2  real  blast  spot" in text
    # Half the sweep done: 2 chunks of 1000 left at 50/s, 30 s of it gone since.
    assert any(line.startswith("  sweep     ██") and line.endswith("2/4 chunks of 4,000 stand-ins · 50.0/s · <1m left")
               for line in lines)
    assert all(len(line) <= 100 for line in lines)


def test_bar():
    assert bar(0.0, 4) == "░░░░"
    assert bar(0.5, 4) == "██░░"
    assert bar(1 / 16, 2) == "▏░"
    assert bar(1.0, 3) == "███"
