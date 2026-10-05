# Searching for lineups

```bash
uv run python -m grenadelab.search --plan quick            # ~30 min: 160 spread-out spots + spawn points
uv run python -m grenadelab.search --plan spawns           # ~5 min: spawn points only
uv run python -m grenadelab.search --plan fractal          # sparse grid, then denser only where it came close
uv run python -m grenadelab.anchors                        # find corner and wall spots (bots walk into them;
                                                           # --map M or --target T for another map)
uv run python -m grenadelab.search --plan anchors          # search only those
uv run python -m grenadelab.search --plan dense --dry-run  # size and duration of a plan, nothing thrown
tools/overnight.sh                                         # dense plan (~7.5 h) in the background
tools/overnight.sh --fan-hours 3                           # ...with a longer aim-fan stage
uv run python -m grenadelab.progress                       # a progress bar for every search running (smokes, flashes,
                                                           # HEs, molotovs), from any worktree; Ctrl-C to stop watching
uv run python -m grenadelab.rank                           # re-rank the last run's lineups, no throwing
uv run python -m grenadelab.export <run>.candidates.json   # every lineup as setpos/setang + a radar map of the spots,
                                                           # and a practice list: the best lineup of each of the best
                                                           # 30 positions, 256u+ apart, a cfg each (--practice, --apart)
```

Flashbangs have their own search with the same plans and stages: `docs/flashes.md`. So do HEs (`docs/he.md`) and
molotovs (`docs/molotovs.md`). Heavy local jobs (searches, rank, export, pytest) run best under
`uv run python tools/capped.py -- <command>`: a memory cap (6 GB) and one heavy job at a time, from any worktree.

## Maps

A search runs on any official map once it's prepared - one command, from the game's files and the server:

```bash
uv run python -m grenadelab.maps prepare de_inferno     # ~5 min; then targets on it, and search as on Mirage
uv run python -m grenadelab.maps                        # the maps and what each has
uv run python -m grenadelab.maps check de_inferno       # everything there, and right
```

`prepare` makes whatever the map is missing, in `data/maps/`: the radar (RadarDump) and the nav mesh (MapDump
`--nav`, out of `game/csgo/maps/<map>.vpk`), exported on the PC; the nav areas and connections (NavDump); the
geometry with textures (MapDump `--textures`, minutes of every core on the PC, so it refuses while a search runs
anywhere - `--anyway` overrides; Inferno's scene then takes 2.5 GB of memory to build, Cache's 1.5); the park point;
the spawn points and anchors, on this worktree's server, which it switches to the map. The anchor walks take ~10-25
minutes and are saved chunk by chunk: interrupted, run `prepare` again and it goes on. `--force <step>` makes a step
again. Then it checks: nav areas, spawns for both sides, the server's gravity and movement cvars as on Mirage (where
the throw models were measured), the park point, and that bots parked there are alive. Prepared: de_mirage,
de_inferno, de_cache.

**Park point** (`grenadelab/maps.json`): where the plugin parks the bots not throwing, in noclip, sent with every
throw request. It must be above everything a grenade can reach: a new map's is 128u over its highest nav floor plus
the 1512u a grenade jump-thrown straight up climbs. The check throws a stand-in straight up from every nav area: the
ones with open sky must top out at the model's apex (that checks the map's gravity), and none may come within 8u of
the parked bots. Mirage keeps its old point (0, -800, 1500): the highest any of its 2544 got is 1480.

A search puts its server on its target's map by itself (`changelevel`), and a run holds to its map as to its CS2 build
and plugin: a server restarted in the middle (the scheduled task starts Mirage) loads the run's map again.

If the PC's exporters are older than `tools/` (e.g. without `--nav`): `uv run python -m grenadelab.maps tools`.

## Targets

Every command takes `--target` (default `window`): a target from `grenadelab/targets.json`, by name or as
`map/name`. A target is the spot on the ground where the smoke should rest, a radius (60u) and how much higher or
lower it may rest (64u), and which side throws it (T: its spawn points are tried as throw spots, CT is the enemy).

```bash
uv run python -m grenadelab.targets                                       # list them
uv run python -m grenadelab.targets add de_mirage jungle X Y Z --note "where it comes from"
uv run python -m grenadelab.search --plan fractal --target jungle         # then rank / export with --target jungle
```

The position: stand where the smoke should rest and type `getpos` in the console - it prints the eye, so take 64 off
the height. Everything else a search needs is per map and shared by all its targets (nav mesh, geometry, radar,
corner and wall spots: Maps above).

**Targets from demos** (`grenadelab/demo_targets.py`): where the throwing side really smokes and its enemies really
hold, from any number of demos of any maps (each map on its own; several demos of one map count together):

```bash
uv run python -m grenadelab.targets from-demos demos/*.dem              # --side CT, --top N, --during FROM TO
# -> data/heatmaps/<map>-<side>-targets/suggestions.txt, .json, .png; the top 3 of each kind into targets.json
```

| Kind | From | Target |
|---|---|---|
| `smoke-landing` | where the side's smokes popped (`smokegrenade_detonate`), grouped like held spots (96u) | the group's median |
| `smoke-on` | the enemies' held spots: `grenadelab.heatmap`'s stops of every enemy player, grouped as one list | on the spot |
| `smoke-front` | the same spots | on the nearest floor they see along the way they look most, 144-421u ahead |
| `flash` | the same spots | the enemy there, looking that way |
| `he` | the same spots | the enemy somewhere on it: its middle and up to 2 stops farther than 64u from it |

Held spots and landings are ranked by the rounds they were seen in; only those seen in 2+ rounds are written. Held
spots the enemies leave before the throwing side's grenades can get anywhere (before the earliest 5% of its smokes
in the demos pop: 0:07 on Mirage, 0:09 on Inferno) are left out: CTs standing in their spawn while they buy. Names
come from the game's place there (`snipers-nest-smoke-landing`, `ct-spawn-2-flash`: the second held spot in CTSpawn;
`-by-ct` for CT throws), and the note says the kind, the demos, the rounds and when in the round. A new run replaces
the targets it wrote before for that map and side and never touches hand-made ones. `smoke-front` needs the map's nav
mesh (else none) and its built scene cache (else it stays on the spot's own floor, unchecked for being in view: the
command never builds the cache, which takes far more memory than the demos); the picture
needs the radar. Its rule: nearer than a smoke cloud's radius (144u, CS:GO's: not measured in CS2) the smoke would be
on them, and beyond 421u it covers less than the +-20 degrees around the way they look. A spot overlooking a drop
gets none (the floor below is out of view behind the sill: Mirage's SnipersNest).

On the 9-round Mirage test demo: T's most common smoke landing (5 smokes in 4 rounds, SnipersNest) is 12u from the
hand-made `window` target; the held SnipersNest spot is 82u from it and 98u from `flash-window`'s enemy (looking 13
degrees, that one 7), and its HE spot 12u from one of `window-he`'s.

## Plans

| Plan | Spots | Aim |
|---|---|---|
| `quick` | spawn points + 160 area centres spread over the range | straight at the target |
| `spawns` | the throwing side's spawn points | straight at the target |
| `dense` | spawn points + every nav-area centre and corner (~5,600) | straight, then +-5/10/15 deg on pairs that came within 400u, for `--fan-hours` |
| `fractal` | spawn points + a 128u grid (~360 spots); then, around every family that came within 150u, the 8 spots 64u away | straight at the target; the second level starts from the family's best throw |
| `anchors` | corners and wall spots a player can find again (`python -m grenadelab.anchors` first) | straight at the target |

**On the floor**: every spot a plan picks - spawn points, nav-area centres, the grid, the second level's neighbours,
the run-ups' early and late releases - is first put where the game stands a player put there (a bot dropped there and
left to settle, ~30 spots a second), and a moving bot's start behind the spot too. Nav heights are 3u above the floor
on average and up to 11u above or 6u below it: from there a stand-in started that far from a player's throw, and a bot
put into the floor was stuck in it, neither running nor jumping (`docs/findings.md`, Stand-ins vs bots). A spot no bot
comes to rest on is left out; a run whose start the game pushes out of a wall is a miss (status `blocked_start`).
Runs from before this (no `floor` in their `params.json`) can't be resumed with it.

**Anchors**: a grid spot is somewhere in the open, which a player can't find again to the unit; real lineups start
backed into a corner or pressed against a wall. Nav areas stop short of walls (farther round small props), so those
spots are rarely on the nav mesh. `grenadelab.anchors` walks a bot into every wall near a nav area corner, in the
game - into corners diagonally, against each wall straight - and keeps where the game's collision stopped it: one spot
per corner, one per 64u of wall. Walking east and north from a spot by the T spawn trash can stopped 0.9u from and
exactly on the two published trash-can Window smoke spots. Rank the anchors run together with a fractal run:
`python -m grenadelab.rank <fractal>.candidates.json <anchors>.candidates.json`.

**Fractal**: lineups come in families. Around a published T spawn Window smoke, every spot 32u away hits after a
small pitch/speed correction, 3 in 4 at 64u, 3 in 5 at 128u, so a sparse grid finds a family and the second level
fills it in, instead of throwing from every spot on the map. The first level is ~200k stand-ins (~40 min); the rest
depends on how many families come close.

Every (spot, movement) pair whose best landing came within 300u of the target is refined, and every candidate with a
stand-in hit is thrown by the bots - no top-N caps. Lineups cluster (T spawn alone has dozens of Window smokes), and
all of them are kept in `*.candidates.json` so metrics can rank them later. The refine and real-check stages grow
with how many pairs land close, which only the sweep reveals; a long run may need a second night (`--resume`).

All plans try every movement: standing, jump, run, run-jump and walk-jump (Shift + W held at walking speed, then a
jump-throw at the spot) - the run-ups only with a straight walkable line behind the spot. Run-ups are also released
early and late: 16 / 32 / 48u at running speed, the same times (about half the distances) walking. W-tap jumps
(a quick W tap from standstill) aren't searched any more: a player's tap speed varies far more than any lineup allows
(`docs/findings.md`); older results with them still load and rank.

Last, every lineup that passed and isn't on a spawn point or in a corner gets its spot tolerance: stand-ins from its
spot shifted 2-32u in 8 directions (~40 per lineup, ~10 min per 1,000), how far off the spot it still hits - which
decides whether a mark on the floor near the spot helps a player find it (`docs/orienteer.md`, Spot). Candidates from
older runs: `uv run python -m grenadelab.spot data/results/<run>.candidates.json`.

## Long runs

Every run lives in `data/runs/<map>-<target>-<plan>-<time>/` (`data/runs/latest` points at the newest; from a branch
other than main, `data/runs/latest-<branch>`, since worktrees share `data/`):

- `progress.log`: what happened when, throughput and time left per stage. `tail -f data/runs/latest/progress.log`.
  `uv run python -m grenadelab.progress` reads every run's log and shows each running search (smoke, flash, HE or molotov, from
  any worktree) with its stages, done and to come, and a bar for the one it's in, redrawn every 2 s. The total can't
  be shown: a stage's size is known only once the stages before it finish. Only running searches are shown: a run
  counts as running while a process has its `progress.log` open for writing (lsof).
- `<stage>.jsonl`: results saved after every chunk (1,000 stand-ins or 150 bot throws), flushed to disk.
- `params.json`: what the run searches with.
- `server.json`: the CS2 build and plugin of the server it runs on (`docs/server-setup.md`, Part C).

**If a run stops** (Mac slept, network gone, process killed): `tools/overnight.sh --resume` (or
`uv run python -m grenadelab.search --resume`) continues where it stopped; finished chunks aren't thrown again.
A run can't be resumed after changing its parameters, e.g. re-measuring `throw_model.json` - start a new one. Nor
on another CS2 build or plugin: a run stops at once when its server's plugin is redeployed or the game updated.

**Server trouble is handled without you:** failed requests are retried with growing waits; after 3 failures in a row
the client restarts the dedicated server on the PC over SSH (`GrenadeLabServer` scheduled task; your CS2 game is
left alone) and continues. Work interrupted by a round restart is thrown again instead of counted as a miss.

**Before leaving it overnight:**

- Mac: plugged in (`caffeinate` keeps it awake, but on battery closing the lid still sleeps it).
- Gaming PC: CS2 game closed (the server wants the CPU), power plan never sleeps, server running
  (`ssh <user>@gaming-pc schtasks /run /tn GrenadeLabServer`).
- Check the plan fits the night: `--dry-run`.

Results land in `data/results/<run>.candidates.json` (everything that passed) and `<run>.picks.json` (ranked pick).
