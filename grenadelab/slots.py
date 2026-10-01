"""The CS2 servers on the gaming PC, and which git branch uses which.

Every worktree develops against a server of its own, so a plugin deployed from one branch never replaces another
branch's plugin, or the plugin under a running search. CounterStrikeSharp loads whatever plugin is in its install's
plugins folder, so each server is its own copy of the server install on the PC, with its own ports
(server/slots.json; `setup` makes the copies from the main install).

main always uses the server "main". Any other branch gets a free server the first time it deploys (plugin/deploy.sh
claims it) and keeps it until the branch is deleted or released. Until then the branch can't talk to a server at
all, so nothing ever runs on a server that holds another branch's plugin. The claims are kept in the main checkout's
data/slot-claims.json, one file for every worktree. GRENADELAB_SLOT=<name> picks a server explicitly instead.

    python -m grenadelab.slots                      # the servers, who uses which, and what each one runs
    python -m grenadelab.slots claim                # this branch's server, claiming a free one (plugin/deploy.sh)
    python -m grenadelab.slots release [BRANCH]     # give a branch's server back
    python -m grenadelab.slots setup NAME... | --all  # create or re-sync server copies on the PC (after a CS2 update)
"""

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

REPO = Path(__file__).resolve().parent.parent
SLOTS_FILE = REPO / "server" / "slots.json"
MAIN_SLOT = "main"
LOCAL_PLUGIN = REPO / "plugin" / "GrenadeLab" / "bin" / "Release" / "net10.0" / "GrenadeLab.dll"


class NoSlot(Exception):
    """This branch has no server (yet), or none is free."""


@dataclass(frozen=True)
class Slot:
    name: str
    # The server install on the PC, e.g. D:/cs2-slots/slot1.
    dir: str
    # Game port (RCON too) and the GrenadeLab API port.
    port: int
    api: int
    # The scheduled task that starts it in the user's desktop session.
    task: str

    @property
    def exe(self) -> str:
        """This install's cs2.exe, as Windows reports a process's path."""
        return str(PureWindowsPath(self.dir) / "game" / "bin" / "win64" / "cs2.exe")


def slots() -> dict[str, Slot]:
    return {name: Slot(name, **fields) for name, fields in json.loads(SLOTS_FILE.read_text()).items()}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def branch() -> str:
    """This worktree's branch ("HEAD" when detached)."""
    return _git("rev-parse", "--abbrev-ref", "HEAD")


def _branch_exists(name: str) -> bool:
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{name}"], cwd=REPO).returncode == 0


def claims_file() -> Path:
    """data/slot-claims.json of the main checkout, whether or not this worktree links its data/ there."""
    return (REPO / _git("rev-parse", "--git-common-dir")).resolve().parent / "data" / "slot-claims.json"


@contextmanager
def _claims():
    """The claims {branch: server}, locked against another worktree claiming at the same time; saved if changed."""
    path = claims_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claims = json.loads(path.read_text()) if path.exists() else {}
        before = dict(claims)
        yield claims
        if claims != before:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(claims, indent=2) + "\n")
            tmp.replace(path)


def current(claim: bool = False) -> Slot:
    """The server this worktree works with. claim: take a free one if its branch has none yet."""
    known = slots()
    name = os.environ.get("GRENADELAB_SLOT")
    if name:
        if name not in known:
            raise NoSlot(f"GRENADELAB_SLOT={name}: no such server in {SLOTS_FILE.name} ({', '.join(known)})")
        return known[name]
    b = branch()
    if b == "main":
        return known[MAIN_SLOT]
    if b == "HEAD":
        raise NoSlot("detached HEAD: check out a branch, or pick a server with GRENADELAB_SLOT")
    with _claims() as claims:
        if claims.get(b) in known:
            return known[claims[b]]
        if not claim:
            raise NoSlot(f"branch {b} has no server of its own yet: ./plugin/deploy.sh claims one and puts this "
                         f"branch's plugin on it (or pick one with GRENADELAB_SLOT)")
        # A deleted branch's server is free again.
        for gone in [other for other in claims if not _branch_exists(other)]:
            del claims[gone]
        taken = set(claims.values())
        free = [s for s in known if s != MAIN_SLOT and s not in taken]
        if not free:
            raise NoSlot(f"every server is taken ({', '.join(f'{s}: {br}' for br, s in claims.items())}); "
                         f"give one back with: python -m grenadelab.slots release BRANCH")
        claims[b] = free[0]
        return known[free[0]]


def release(name: str) -> str | None:
    """Give a branch's server back; the name of the server it had, if any."""
    with _claims() as claims:
        return claims.pop(name, None)


def show() -> None:
    """Print every server, the branch using it, and what it runs (map, CS2 build, plugin)."""
    from grenadelab.server import Server

    with _claims() as claims:
        users = {s: b for b, s in claims.items()} | {MAIN_SLOT: "main"}
    local = hashlib.sha1(LOCAL_PLUGIN.read_bytes()).hexdigest() if LOCAL_PLUGIN.exists() else None
    builds = set()
    for slot in slots().values():
        try:
            status = Server(slot=slot).status(timeout=5)
            builds.add(status.get("build"))
            plugin = status.get("plugin")
            if not plugin:
                plugin_note = "a plugin too old to say which"
            else:
                plugin_note = f"plugin {plugin[:12]}" + (" (this worktree's build)" if plugin == local else "")
            running = f"{status['map']}, CS2 {status.get('build', '?')}, {plugin_note}, {status['players']} players"
        except Exception as error:
            running = f"not answering ({error})"
        print(f"{slot.name:6s} {slot.dir:20s} {slot.port}/{slot.api}  {users.get(slot.name, '(free)'):24s} {running}")
    if len(builds - {None}) > 1:
        print(f"the servers run different CS2 builds ({', '.join(sorted(builds - {None}))}): update the main install, "
              f"then re-sync the copies with: python -m grenadelab.slots setup --all")
    try:
        print(f"this worktree ({branch()}) uses {current().name}")
    except NoSlot as error:
        print(error)


def setup(names: list[str]) -> None:
    """Create the server copies on the PC, or bring them up to date after a CS2 update (server/make-slot.ps1)."""
    from grenadelab.server import load_dotenv

    load_dotenv()
    ssh = os.environ.get("GRENADELAB_SSH") or sys.exit("set GRENADELAB_SSH (docs/server-setup.md, B2)")
    known = slots()
    main = known[MAIN_SLOT]
    scripts = f"{main.dir}/grenadelab"
    subprocess.run(["scp", "-q", str(REPO / "server" / "make-slot.ps1"), str(REPO / "server" / "register-server-task.ps1"),
                    f"{ssh}:{scripts}/"], check=True)
    for name in names:
        slot = known[name]
        subprocess.run(["ssh", ssh, "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", f"{scripts}/make-slot.ps1", "-Name", slot.name, "-Dir", slot.dir, "-From", main.dir,
                        "-Port", str(slot.port), "-ApiPort", str(slot.api), "-Task", slot.task], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="cmd")
    commands.add_parser("claim", help="print this branch's server (claiming a free one): name, dir, API port, task")
    commands.add_parser("release", help="give a branch's server back").add_argument("branch", nargs="?")
    make = commands.add_parser("setup", help="create or re-sync server copies on the PC")
    make.add_argument("names", nargs="*")
    make.add_argument("--all", action="store_true", help="every server but main")
    args = parser.parse_args()

    try:
        if args.cmd == "claim":
            slot = current(claim=True)
            print(slot.name, slot.dir, slot.api, slot.task)
        elif args.cmd == "release":
            name = args.branch or branch()
            freed = release(name)
            print(f"{name} gave back {freed}" if freed else f"{name} had no server")
        elif args.cmd == "setup":
            names = [s for s in slots() if s != MAIN_SLOT] if args.all else args.names
            if not names or MAIN_SLOT in names:
                sys.exit("name the copies to set up (not main: that's the install they're copied from), or --all")
            setup(names)
        else:
            show()
    except NoSlot as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
