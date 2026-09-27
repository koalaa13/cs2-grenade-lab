import json
from dataclasses import asdict

import pytest

from grenadelab.targets import MIRAGE_WINDOW, Target, add_target, get_target, load_targets


def targets_file(tmp_path, rows):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps(rows))
    return path


def row(map_name, name, pos=(0.0, 0.0, 0.0), **extra):
    return {"map": map_name, "name": name, "pos": list(pos), "radius": 60.0, **extra}


def test_window_is_unchanged_so_saved_runs_still_resume():
    # A run's params hold asdict(target); a different Window would refuse to resume runs started before.
    assert asdict(MIRAGE_WINDOW) == {"map": "de_mirage", "name": "window", "pos": (-1185.0, -647.0, -166.0),
                                     "radius": 60.0, "max_height_diff": 64.0, "side": "T"}


def test_a_target_is_found_by_map_and_name_or_by_name_alone(tmp_path):
    path = targets_file(tmp_path, [row("de_mirage", "jungle", (1, 2, 3), note="by hand"), row("de_inferno", "banana")])
    assert get_target("de_mirage/jungle", path) == Target("de_mirage", "jungle", (1, 2, 3), 60.0)
    assert get_target("banana", path).map == "de_inferno"


def test_an_unknown_or_ambiguous_name_is_refused_with_the_known_ones(tmp_path):
    path = targets_file(tmp_path, [row("de_mirage", "ct"), row("de_inferno", "ct")])
    with pytest.raises(SystemExit, match="unknown; known: de_mirage/ct, de_inferno/ct"):
        get_target("jungle", path)
    with pytest.raises(SystemExit, match="ambiguous"):
        get_target("ct", path)
    assert get_target("de_inferno/ct", path).map == "de_inferno"


def test_adding_a_target_replaces_one_with_the_same_map_and_name(tmp_path):
    path = targets_file(tmp_path, [row("de_mirage", "jungle", (1, 2, 3))])
    add_target(Target("de_mirage", "jungle", (4.0, 5.0, 6.0), 80.0), note="moved", path=path)
    add_target(Target("de_mirage", "stairs", (7.0, 8.0, 9.0), 60.0), path=path)
    assert [(t.name, t.pos, t.radius) for t in load_targets(path)] == [("jungle", (4.0, 5.0, 6.0), 80.0),
                                                                        ("stairs", (7.0, 8.0, 9.0), 60.0)]
    assert json.loads(path.read_text())[0]["note"] == "moved"
