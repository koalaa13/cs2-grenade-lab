# Flashbangs (`grenadelab/flash_search.py`, `grenadelab/flashes.py`)

A flash lineup is a throw whose flash **blinds the target's enemies** and gives them **no time to turn away**, from a
**safe spot**. The search is the smoke search (`docs/searching.md`: spots, sweep, refine grid, second level, bot check,
spot tolerance) with a different idea of what a throw does.

```bash
uv run python -m grenadelab.measure_flashes --write                 # once, and after CS2 updates: flash_model.json
uv run python -m grenadelab.flash_search --target flash-window --plan quick --dry-run
uv run python -m grenadelab.flash_search --target flash-window --plan fractal
uv run python -m grenadelab.flash_search --resume                   # an interrupted flash run
uv run python -m grenadelab.rank --target flash-window              # re-rank the last flash run, no throwing
```

## Targets

A flash target is the enemies to blind: where each stands (feet) and where they look. In `grenadelab/targets.json`
with `"grenade": "flash"`:

```bash
uv run python -m grenadelab.targets add-flash de_mirage flash-window --enemy -1130 -640 -164 0 7 --note "..."
```

`--enemy X Y Z PITCH YAW` once per enemy: the `setpos` and `setang` numbers of the demo heat-map's `positions.txt`
(`grenadelab.heatmap`), or of a spot you stand on in-game. `--min-blind` (default 1.5 s) is how long the flash has to
blind them on average to count as working. Name flash targets so they don't start with a smoke target's name and a
dash (`flash-window`, not `window-player`): results files are found by `<map>-<name>-*`.

`flash-window`, the first one: a CT in Window looking down mid, at the window opening - from the map geometry, the
spot of the room that sees the most of the mid floor (156 of 190 points). The heat-map's `SnipersNest` spot from the
test demo (-1175, -751) is behind the wall next to it and sees only ~400u.

## How a flash is emulated

Everything on the server, as for smokes - the game decides the flight, the fuse and the blind:

- **Victims.** Bots stand where the target's enemies are, on the throwers' team (T), so a thrown flash flies past them
  as on an empty map (grenades fly through the thrower's teammates, `docs/findings.md`); the plugin holds their view
  on the enemy's angles every tick. Each flash reports the game's own `player_blind` for each of them (the event names
  the flash, so many flashes at once still say which blinded whom).
- **Stand-ins** are flashbang projectiles already (`docs/findings.md`, Stand-in grenades); for flashes they get the
  real fuse and bounce of a thrown flash (`flash_model.json`) and a bot parked above the map as their thrower, and go
  off for real - exactly where the thrown flash does (measured: 160 of 160 to 0.00u). 1000 at once, with the victims
  standing, in one request (~258 a second). The game reports the longer of a flash's blind and what's left of the
  player's, so the plugin undoes a victim's blind after each flash: every flash reports its own.
- **Bot throws** use `weapon_flashbang`; the thrower stays where it threw, looking along its aim, until its flash goes
  off: how long it blinds the thrower is kept (`real_self_blinds`) and scored, lightly (`self`).
- **What we compute** is only when an enemy first sees the flash coming: its path, tick by tick, against the map's
  visible geometry (`grenadelab.geometry`: glass, fences and foliage are seen through) and the enemy's screen (16:9 at
  CS2's 90 degrees: 106 across, 74 high - the widest view, the worst case for the thrower).

A flash **works** when it blinds the enemies at least `min_blind` on average. Everything else follows the smoke search:
the refine grid keeps each family's aim with the most neighbouring aims that also work (then the best flash), the bot
check throws repeats, neighbouring aims, run-up timing and walk-jumps a little slower, and a lineup counts if every
repeat works. The movements are the smoke search's: standing, jumping, running, run-jumping and walk-jumping.

## Scores (`rank.FLASH_SCORER`)

| Metric | Weight | Meaning |
|---|---|---|
| `blind` (`BlindTime`) | 1 | How long the game blinds the enemies: per enemy the shortest of the real repeats, averaged, relative to `FULL_BLIND` (past it a longer blind hardly matters). |
| `reaction` (`TurnAway`) | 1 | How little time the enemies have to turn away: from the first tick the flash is in their line of sight and on their screen until it goes off. Within `REACT_SECONDS` (0.25 s) nobody can: 1; `ESCAPE_SECONDS` (0.6 s) or more, anyone can: 0; linear between. Per enemy the longest time any repeat gave, weighted by how long it blinds them. |
| `safety` | 1 | The throw spot's safety, as for smokes (`docs/danger.md`). |
| `self` (`SelfFlash`) | 0.5 | How long the flash blinds its own thrower who keeps looking along the aim (the bot that threw it, the longest of the real repeats): 1 for not at all, down to 0.5 at `FULL_BLIND` or longer - never lower, a thrower can always turn away; the cost is having to. |
| `aim`, `spot`, `orienteer`, `difficulty`, `timing`, `tap` | as for smokes | How easy the lineup is to repeat. |

Combined as a weighted product, like smokes: a flash has to be acceptable at everything.

## Measurements (`grenadelab.measure_flashes`, results in `docs/findings.md`, Flashbangs)

The search refuses to run without `flash_model.json`. `measure_flashes` checks what the code relies on (re-run it
after a CS2 update):

- **throws:** bots throw flashes all over the map: the launch against our throw model (measured with smokes), the
  flash's bounce, gravity and fuse as the game sets them, ticks from appearing to going off. `--write` saves fuse and
  bounce.
- **replica:** a stand-in launched with each real flash's release point and velocity: same path, same tick, same place?
- **blind:** a victim in Window: the blind by distance and by angle off its view, behind a wall; a teammate against an
  enemy; one flash alone against the same flash with others going off in the same tick, and right after another; a
  flash a bot threw against a stand-in going off where it did.

What they found sets the numbers: a flash in full view blinds (3000 - distance) / 560 s, so spots are tried as far
from the enemies as a flash flies in its 1.625 s plus the distance at which it still blinds `min_blind` (2160u for
1.5 s). Turning away cuts the blind in steps: x0.7 past 53 degrees, x0.4 past ~72, x0.2 past ~101 - an enemy has to
turn about 100 degrees to escape it, so `ESCAPE_SECONDS` is 0.6. "How long the enemy is blind" is the event's
`blind_duration` (the pawn's `m_blindUntilTime` is always 1.4 times it). Judgement, still: `FULL_BLIND` (3 s),
`REACT_SECONDS` (0.25 s), `ESCAPE_SECONDS`, and the target's `min_blind` (1.5 s).

## Not modelled (yet)

- Sound: an enemy hears the flash bounce and can turn away without seeing it.
- Enemies crouching, moving, or looking anywhere but the target's angle.
- Teammates' blind (the thrower's is measured and scored).
