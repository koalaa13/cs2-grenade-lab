import json

import pytest

from grenadelab.runs import Run

PARAMS = {"plan": "test", "pitches": [1, 2, 3]}


class Crash(Exception):
    pass


def squares(calls, crash_after=None):
    """work() for Run.chunks: squares the items, remembering which chunks it was asked for."""
    def work(chunk):
        if crash_after is not None and len(calls) == crash_after:
            raise Crash
        calls.append(list(chunk))
        return [x * x for x in chunk]
    return work


def test_all_chunks_run_once_and_come_back_in_order(tmp_path):
    calls = []
    results = Run(tmp_path, PARAMS).chunks("sweep", list(range(10)), squares(calls), size=3)
    assert results == [x * x for x in range(10)]
    assert calls == [[0, 1, 2], [3, 4, 5], [6, 7, 8], [9]]


def test_a_crashed_stage_resumes_with_only_the_unfinished_chunks(tmp_path):
    items = list(range(10))
    with pytest.raises(Crash):
        Run(tmp_path, PARAMS).chunks("sweep", items, squares([], crash_after=2), size=3)

    calls = []
    results = Run(tmp_path, PARAMS).chunks("sweep", items, squares(calls), size=3)
    assert results == [x * x for x in items]
    assert calls == [[6, 7, 8], [9]]


def test_a_finished_stage_is_read_back_without_any_work(tmp_path):
    Run(tmp_path, PARAMS).chunks("sweep", list(range(5)), squares([]), size=2)
    calls = []
    assert Run(tmp_path, PARAMS).chunks("sweep", list(range(5)), squares(calls), size=2) == [0, 1, 4, 9, 16]
    assert calls == []


def test_a_line_cut_off_by_a_crash_is_redone(tmp_path):
    Run(tmp_path, PARAMS).chunks("sweep", list(range(4)), squares([]), size=2)
    path = tmp_path / "sweep.jsonl"
    lines = path.read_text().splitlines()
    path.write_text(lines[0] + "\n" + lines[1][:10])  # second chunk half written, no newline

    calls = []
    assert Run(tmp_path, PARAMS).chunks("sweep", list(range(4)), squares(calls), size=2) == [0, 1, 4, 9]
    assert calls == [[2, 3]]
    # The redone chunk went on a line of its own, not glued to the cut-off one.
    lines = path.read_text().splitlines()
    assert lines[1] == '{"chunk": 1'[:10]
    assert json.loads(lines[2]) == {"chunk": 1, "results": [4, 9]}


def test_resuming_with_different_parameters_is_refused(tmp_path):
    Run(tmp_path, PARAMS)
    with pytest.raises(ValueError, match="pitches"):
        Run(tmp_path, {**PARAMS, "pitches": [1, 2]})


def test_decisions_are_made_once_and_kept_across_resumes(tmp_path):
    assert Run(tmp_path, PARAMS).decide("fan_pairs", lambda: 42) == 42
    assert Run(tmp_path, PARAMS).decide("fan_pairs", lambda: 7) == 42
