import pytest

from grenadelab import runs, slots
from grenadelab.runs import Run, latest_link, pin_server
from grenadelab.server import Server, ServerChanged
from grenadelab.slots import NoSlot, Slot, current, release

BRANCHES = {"main", "flashbangs", "he-grenades", "smokes"}


@pytest.fixture
def git(tmp_path, monkeypatch):
    """A fake repo: the checked-out branch is git.branch, the branches that exist are git.branches."""
    class Git:
        branch = "main"
        branches = set(BRANCHES)
    monkeypatch.delenv("GRENADELAB_SLOT", raising=False)
    monkeypatch.setattr(slots, "branch", lambda: Git.branch)
    monkeypatch.setattr(slots, "_branch_exists", lambda name: name in Git.branches)
    monkeypatch.setattr(slots, "claims_file", lambda: tmp_path / "slot-claims.json")
    return Git


def on(git, branch: str, claim: bool = False) -> str:
    git.branch = branch
    return current(claim=claim).name


def test_main_always_uses_the_main_server(git):
    assert on(git, "main") == "main"


def test_a_branch_must_claim_a_server_before_using_one(git):
    with pytest.raises(NoSlot, match="deploy.sh"):
        on(git, "flashbangs")
    assert on(git, "flashbangs", claim=True) == "slot1"
    assert on(git, "flashbangs") == "slot1"


def test_each_branch_gets_its_own_free_server_and_keeps_it(git):
    assert on(git, "flashbangs", claim=True) == "slot1"
    assert on(git, "he-grenades", claim=True) == "slot2"
    assert on(git, "flashbangs", claim=True) == "slot1"
    assert on(git, "smokes", claim=True) == "slot3"


def test_when_every_server_is_taken_a_claim_is_refused(git):
    git.branches |= {"fourth"}
    for branch in ("flashbangs", "he-grenades", "smokes"):
        on(git, branch, claim=True)
    with pytest.raises(NoSlot, match="release"):
        on(git, "fourth", claim=True)


def test_a_deleted_or_released_branch_gives_its_server_back(git):
    for branch in ("flashbangs", "he-grenades", "smokes"):
        on(git, branch, claim=True)
    git.branches -= {"he-grenades"}
    git.branches |= {"fourth", "fifth"}
    assert on(git, "fourth", claim=True) == "slot2"
    assert release("flashbangs") == "slot1"
    assert on(git, "fifth", claim=True) == "slot1"


def test_a_server_can_be_picked_explicitly(git, monkeypatch):
    monkeypatch.setenv("GRENADELAB_SLOT", "slot3")
    assert on(git, "flashbangs") == "slot3"
    monkeypatch.setenv("GRENADELAB_SLOT", "nope")
    with pytest.raises(NoSlot):
        on(git, "flashbangs")


def test_a_detached_head_has_no_server(git):
    with pytest.raises(NoSlot, match="detached"):
        on(git, "HEAD", claim=True)


def test_the_restart_kills_only_this_servers_exe():
    assert slots.slots()["slot1"].exe == r"D:\cs2-slots\slot1\game\bin\win64\cs2.exe"


def test_each_branch_has_its_own_latest_run(monkeypatch):
    monkeypatch.setattr(runs, "branch", lambda: "main")
    assert latest_link() == "latest"
    monkeypatch.setattr(runs, "branch", lambda: "feature/flash")
    assert latest_link() == "latest-feature-flash"


SLOT = Slot("slot1", "D:/cs2-slots/slot1", 27016, 8081, "GrenadeLabServer-slot1")
FIRST = {"build": "1.41.8.5", "plugin": "aaaa" * 10}
DEPLOYED = {"build": "1.41.8.5", "plugin": "bbbb" * 10}


def fake_server(statuses: list[dict]) -> Server:
    """A server whose /status answers each of statuses in turn (the last one from then on)."""
    server = Server(slot=SLOT, token="t", log=lambda message: None)

    def send(method, path, body, timeout):
        if path == "/status":
            return {"map": "de_mirage", "tick": 1, "players": 0, **(statuses.pop(0) if len(statuses) > 1 else statuses[0])}
        return {"results": [{"status": "rest", "rest": [0, 0, 0], "ticks": 1} for _ in body["throws"]]}
    server._send = send
    return server


def test_a_run_stops_when_its_server_gets_another_plugin(tmp_path):
    # Statuses asked: the map (use_map), the identity to pin, then one after each throw.
    server = fake_server([FIRST, FIRST, FIRST, DEPLOYED])
    pin_server(Run(tmp_path, {}), server, "de_mirage")
    server.throw([((0, 0, 0), (1, 0, 0))])
    with pytest.raises(ServerChanged):
        server.throw([((0, 0, 0), (1, 0, 0))])


def test_a_run_stops_when_its_server_is_switched_to_another_map(tmp_path):
    server = fake_server([FIRST, FIRST, FIRST, {**FIRST, "map": "de_dust2"}])
    pin_server(Run(tmp_path, {}), server, "de_mirage")
    server.throw([((0, 0, 0), (1, 0, 0))])
    with pytest.raises(ServerChanged, match="another map"):
        server.throw([((0, 0, 0), (1, 0, 0))])


def test_a_run_cant_be_resumed_on_another_plugin(tmp_path):
    pin_server(Run(tmp_path, {}), fake_server([FIRST]), "de_mirage")
    pin_server(Run(tmp_path, {}), fake_server([FIRST]), "de_mirage")
    with pytest.raises(SystemExit, match="new run"):
        pin_server(Run(tmp_path, {}), fake_server([DEPLOYED]), "de_mirage")


def test_a_run_from_before_maps_were_pinned_resumes_and_holds_to_its_map(tmp_path):
    run = Run(tmp_path, {})
    run.decide("server", lambda: FIRST)  # server.json of an older run: build and plugin only
    server = fake_server([FIRST])
    pin_server(run, server, "de_mirage")
    assert server.pinned == {**FIRST, "map": "de_mirage"}


def test_a_plugin_too_old_to_say_isnt_checked(tmp_path):
    server = fake_server([{}])
    pin_server(Run(tmp_path, {}), server, "de_mirage")
    assert server.pinned is None
    assert not (tmp_path / "server.json").exists()
