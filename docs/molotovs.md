# Molotov lineups (`grenadelab/molotovs.py`, `grenadelab/molotov_search.py`)

A molotov target is like an HE target: where enemies stand (feet), the spots one may hold from (`MolotovTarget`, in
`grenadelab/targets.json` with `"grenade": "molotov"`). The molotov **clears** them: it works when its fire makes every
spot unholdable for at least `min_burn` seconds (3 by default). The spot that burns least is what counts, not the
average: an enemy driven off every spot but one just stands on that one. A T target is searched with molotovs, a CT
target (`--side CT`) with incendiaries, which burn differently (below). The first target, `window-molly`, is
`window-he`'s three spots in Window.

```bash
uv run python -m grenadelab.targets add-molotov de_mirage window-molly --enemy X Y Z --enemy X Y Z [--min-burn 3] [--side T]
uv run python -m grenadelab.measure_molotov --write             # measure molotovs on the server -> molotov_model.json
uv run python -m grenadelab.molotov_search --plan fractal --target window-molly
uv run python -m grenadelab.rank --target window-molly          # MOLOTOV_SCORER
```

Path-blocking molotovs (fire across a choke, to delay a push) are a different target, not built yet.

## What the game does (measured: `docs/findings.md`, Molotovs)

- A molotov bursts where it first touches a surface at most 30 degrees from flat (`weapon_molotov_maxdetonateslope`), or
  in the air 129 ticks (2 s) after it appears. An air burst lights its fire on the floor below if that's near enough
  (lit 99u above a floor, never from 148u).
- The fire (the game's inferno) lights up to 16 flames within 150u of where it starts (incendiary: 110u), along the way
  the molotov flew and down slopes, most of them within ~0.7 s; every flame goes out at once, 449 ticks (7.02 s) after
  the fire appeared (incendiary: 352, 5.5 s).
- **The burst alone decides the fire, but chaotically.** The same throw burned exactly the same fire, flame for flame
  and tick for tick, five times out of five (thrown 16 at a time or alone; players standing in it change nothing). Where
  two bot throws differed by 0.01u at the feet, their bursts 0.02u apart lit flames up to 75u apart. A player can't
  repeat a throw to 0.01u, so a lineup's exact flames are luck; its real check shows the fires of its repeats and of
  its neighbouring aims (0.5 degrees off), and the aim forgiveness counts the neighbours whose fire still clears every
  spot.
- **Whom the fire hurts:** every 0.2 s from 27 ticks after it appears until it goes out, every player whose box (32u
  wide) is within 60.25u of a lit flame horizontally, feet at most 63u above it. Fitted to enemy bots standing and
  hanging in 7 real fires (2,409 bot-ticks, 33 wrong: one bot hanging 88u up, hurt anyway). A circle around the feet
  or a square do worse. How far *below* a flame it reaches wasn't measured (no fire burned above a bot): taken as a
  player's height (72u). Armor takes nothing: fire damage is the same with and without (8 a tick, ramping up from 1 for
  a player walking in).

## Search: as for HEs, but where it bursts and what burns

`grenadelab.molotov_search` is the HE search's stages (`docs/searching.md`: the same plans but the dense one,
movements, refine grid, second level, check throws and spot tolerance), with three changes.

- **Stand-ins** are flashbangs again: a molotov the plugin creates by name never bursts. A flashbang launched like a
  molotov flies exactly as it does until the molotov bursts (167 of 167, 0.00u). The plugin stops it at its first touch
  of a surface flat enough - the surface's normal is where the velocity turned (`velocity before - velocity after /
  bounce`), the touch where the flight before and after meet - or at the fuse (`BurstSlope`, `FuseTicks` 129): 165 of
  167 on the molotov's own tick, 0.02u from its burst (median; 90% within 7u). A stand-in burns nothing, so what it does
  is an estimate (`molotovs.evaluate`): the burn at a spot is the share of the real fires measured that reach that far
  from where they start (`fires.coverage`: all within 60u, 89% at 100u, 45% at 200u, none at 240u), times a whole
  fire's burn - for a spot it can see (`grenadelab.geometry`) and not more than 63u above. "Close" for the sweep and
  grow stages is the distance from where the fire starts to the *farthest* spot.
- **Real throws**: bots throw real molotovs (incendiaries for CT), 16 at a time; each is followed until its fire burns
  out, and the plugin records every flame and the tick the game lit it (the inferno's `m_firePositions`,
  `m_bFireIsBurning`). A throw hits if the spot that burns least burns `min_burn` (`molotovs.burn_per_spot`: from the
  fire's first damage that reaches a bot standing there until it goes out - the game's flames, the measured reach); a
  lineup passes when every exact repeat hits. Real fires burning together don't change each other (measured).
- **Range**: a molotov can only be as far from the thrower as it flies before it bursts (`molotov_search.ranges`: flat
  at full speed plus the player's forward speed, for 2 s), plus how far its fire spreads and reaches.

First search (window-molly, quick plan, 2.5 min on one server): 17,507 stand-ins, 22 families expected to work, 299
real throws; 13 lineups passed, every spot burning 6.4-6.6 s in every repeat, aim forgiveness 62-100%. As for
window-he, none is from a spot the Window enemies can't see or reach first (safety 0).

## Scoring (`rank.MOLOTOV_SCORER`, metrics in `metrics.py`)

| Metric | Weight | Meaning |
|---|---|---|
| `burn` (`FireBurn`) | 1 | How long the fire makes the spots unholdable: per real repeat the spot that burned least, the worst repeat, as a share of the longest a spot can burn (6.59 s; incendiary 5.08 s). |
| `warning` (`FireWarning`) | 0.5 | How little warning enemies get: `1 - seconds / fuse`, from the first tick of the real molotov's flight an enemy at a spot can see it until its fire reaches them; over the spots, weighted by how long each burned. Half weight: seeing it coming saves an enemy health, not the spot. |
| `safety` (`PositionSafety`) | 1 | As for smokes (`docs/danger.md`). |
| `aim`, `spot`, `orienteer`, `difficulty`, `timing`, `tap` | as for smokes | How repeatable the throw is: a hit is "every spot burns `min_burn`". |

A smoke's landing margin and throw distance don't apply: the burn says how well it lands, safety where it's thrown
from.

## Not modelled (yet)

- Where enemies look: an enemy is warned as soon as the molotov is anywhere in their line of sight. Sounds don't warn.
- Enemies moving: the burn is for an enemy standing on the spot, as the fire spreads.
- Smokes putting fires out, and a fire burning the thrower or teammates who must walk through it.
- Path-blocking targets (how long a route is blocked).
