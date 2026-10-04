# HE lineups (`grenadelab/he.py`, `grenadelab/he_search.py`)

An HE target is where enemies stand, not where a grenade lands: a list of enemy spots (feet), what they wear (kevlar
and helmet by default) and the least damage a lineup must do (`min_damage`, 20) - to an enemy at one of the spots, on
average over them (one enemy is at one of them). Targets live in `grenadelab/targets.json` with `"grenade": "he"`
(`HETarget`); the first, `window-he`, is the three spots CTs held in Window 7-17 s into the round in the demo heat-map
(`data/heatmaps/demoparser-test`).

```bash
uv run python -m grenadelab.targets add-he de_mirage window-he --enemy X Y Z --enemy X Y Z [--armor 100] [--min-damage 20]
uv run python -m grenadelab.measure_he --write                      # measure the HE on the server -> he_model.json
uv run python -m grenadelab.he_search --plan fractal --target window-he
uv run python -m grenadelab.rank --target window-he                 # HE_SCORER
```

## Search: as for smokes, but where it goes off

An HE goes off 104 ticks (1.625 s) after it leaves the hand, wherever it is then: in the air or on the floor
(`docs/findings.md`, HE grenades). `grenadelab.he_search` is the smoke search's stages (`docs/searching.md`: the same
plans but the dense one, movements, refine grid, second level, check throws and spot tolerance), as
`grenadelab.flash_search` is for flashes, with three changes.

- **Stand-ins** report where they are when an HE would go off (`fuseTicks` 104, from `he_model.json`) instead of where
  they come to rest - exactly where a real HE goes off (26 of 26, 0.00u). They end at the fuse, so ~530 a second (a
  smoke's ~75). A stand-in "hits" when grenadelab.he expects the HE to do `min_damage` there: the damage measured at
  that distance on open floor (`falloff`), none where the map's geometry hides the enemy's feet, chest and head from
  the explosion - a rough estimate (cover isn't a line of sight to three points), only to tell close from far; "close"
  for the sweep and grow stages is the distance to the nearest enemy.
- **Real throws**: bots really throw HEs, 16 at a time - kept from going off and read where they would have (tick
  103: exactly where the same throws went off alone, 26 of 26). Real explosions among them pushed bots and grenades:
  17 of 32 went off elsewhere.
- **Blasts**: every place a real HE went off is then blasted (`Server.blast`): a real HE, thrown by a bot 800u away,
  frozen, moved there and set off, with one enemy bot (CT) standing at one of the target's spots at a time, healed and
  armored as the target says; the game's own `player_hurt` says how much health it lost. A blast does what the real
  HE did (to 1-2 HP, as much as two identical blasts differ). A throw hits if the damage, on average over the spots,
  is at least `min_damage`; a lineup passes when every exact repeat hits, as for smokes. Nothing about the damage is
  modelled here: falloff, armor, cover, the body's hitboxes are the game's. One spot at a time because players shield
  each other (-25% with one standing halfway).

Range: an HE can only be as far from the thrower as it flies before it goes off (`he_search.ranges`: flat at full speed
plus the player's forward speed, for the whole fuse), plus how far its damage reaches.

## Scoring (`rank.HE_SCORER`, metrics in `metrics.py`)

| Metric | Weight | Meaning |
|---|---|---|
| `damage` (`HEDamage`) | 1 | Damage the real throws did to an enemy at the spots (the worst throw, on average over the spots), as a share of the most an HE does to an enemy with that armor. |
| `warning` (`WarningTime`) | 1 | How little warning enemies get: `1 - seconds / fuse`, where seconds is from the first tick of the real HE's flight an enemy at a spot can see it (a line of sight from their eye, whichever way they look) until it goes off. Over the spots, weighted by the damage done there: an enemy the HE can't hurt has nothing to run from. |
| `safety` (`PositionSafety`) | 1 | As for smokes (`docs/danger.md`): can an enemy reach or see the thrower before the throw. |
| `aim`, `spot`, `orienteer`, `difficulty`, `timing`, `tap` | as for smokes | How repeatable the throw is: a hit is "does `min_damage`". |

A smoke's landing margin and throw distance don't apply: the damage says how well it lands, safety where it's thrown
from.

## Not modelled (yet)

- Where enemies look: an enemy is warned as soon as the HE is anywhere in their line of sight (the worst case for the
  thrower). Sounds (the bounce, the throw) don't warn them.
- Enemies moving: the damage is to an enemy standing on the spot when the HE goes off.
- Health below 100 and armor below 100: the target says what they wear, not what they have left.
