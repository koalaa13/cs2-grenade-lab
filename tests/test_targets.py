import json

import pytest

from grenadelab.targets import MIRAGE_WINDOW, Target, add_target, get_target, load_targets


def targets_file(tmp_path, rows):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps(rows))
    return path


def row(map_name, name, pos=(0.0, 0.0, 0.0), **extra):
    return {"map": map_name, "name": name, "pos": list(pos), "radius": 60.0, **extra}


def test_window_is_unchanged_so_saved_runs_still_resume():
    # A run's params hold target.params(); a different Window would refuse to resume runs started before.
    assert MIRAGE_WINDOW.params() == {"map": "de_mirage", "name": "window", "pos": (-1185.0, -647.0, -166.0),
                                      "radius": 60.0, "max_height_diff": 64.0, "side": "T"}


def test_an_he_target_keeps_its_enemies_through_a_file_and_a_run(tmp_path):
    enemies = ((-1240.0, -720.0, -100.0), (-1170.0, -750.0, -168.0))
    target = Target("de_mirage", "window-he", (-1205.0, -735.0, -134.0), grenade="he", enemies=enemies, armor=0,
                    helmet=False, min_damage=30.0)
    path = targets_file(tmp_path, [])
    add_target(target, path=path)
    assert load_targets(path) == [target]
    # As a run saves and resumes it.
    assert Target.from_dict(json.loads(json.dumps(target.params()))) == target
    assert target.params()["enemies"] == enemies


def test_an_he_target_needs_enemy_spots():
    with pytest.raises(ValueError, match="needs enemy spots"):
        Target("de_mirage", "nothing", (0.0, 0.0, 0.0), grenade="he")
    with pytest.raises(ValueError, match="unknown grenade"):
        Target("de_mirage", "flash", (0.0, 0.0, 0.0), grenade="flash")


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
