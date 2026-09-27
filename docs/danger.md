# Danger of a throw spot (`grenadelab/danger.py`)

`PositionSafety` (metric name `safety`, 1 - danger) says how likely the thrower is to be caught while throwing:
can an enemy walk up to the spot, or see it, before the smoke is out?

```bash
uv run python -m grenadelab.danger                                   # newest candidates file
uv run python -m grenadelab.danger data/results/<run>.candidates.json
```

## Model

Every time is counted from the end of freeze time, when both teams start moving.

- **When the smoke is thrown** (`t_throw`): the thrower runs from the nearest own spawn point to the spot along the nav
  mesh at 245 u/s (running with a smoke in hand, measured), then takes `SETUP_SECONDS` = 3 s to settle on the exact
  spot and aim and throw. From a spawn point that's the setup alone.
- **When an enemy can be somewhere** (`t_enemy`): from their spawn points at 250 u/s, the knife-out speed, the fastest
  a player runs: the worst case for the thrower. Every enemy is assumed to go straight there: this measures what the
  enemy *can* do, not what they usually do.
- **Territory**: an enemy walks up to the spot. Margin = `t_enemy(spot) - t_throw`.
- **Exposure**: an enemy stands anywhere with a line of sight to the thrower's head (64.06u) or chest (40u), from
  their eye, at the centre or an inset corner of any nav area. Margin = the smallest `t_enemy(place) - t_throw` over
  those places. Line of sight comes from `grenadelab.geometry` (the map's visible meshes; glass, fences and foliage
  don't block it). Without the map geometry only territory counts, which misses long sightlines such as Window
  across mid.
- **Danger from a margin** (`danger_of`): a logistic, 0.5 at `NEEDED_MARGIN` = 2 s, scale 1.5 s. The thrower doesn't
  vanish at the release, and 2 s at 250 u/s is 500u, about a corner away. Times are rough (players leave spawn late,
  clear corners, carry slower weapons), so there's no hard cut: 3 s beyond the needed margin is 0.12 danger, 6 s is
  0.02. Danger = the larger of territory and exposure.

## Paths

`tools/NavDump` also writes `data/maps/<map>.navgraph.json`: each area's connections per polygon edge (one-way; a drop
has no way back up), its flags, and the ladders with their end areas.

```bash
dotnet run --project tools/NavDump -- data/maps/de_mirage.nav data/maps/de_mirage.navareas.json data/maps/de_mirage.navgraph.json
```

On Mirage: 2544 areas, 6381 connections, 2 ladders. Of the 2636 pairs of areas that share a whole edge, all but 17
tiny slivers are connected, and none only one way, so the export is complete.

Paths run in straight lines between the points where they cross from one area into the next (areas are convex).
Going through area centres instead made paths 10-20% longer than a player runs. Ladders are climbed at ~200 u/s.

124 areas have no walkable path leading to them (box tops, ledges). A spot on one is climbed onto from a lower area at
most a crouch-jump (66u) below and 64u away, taking 0.6 s. Higher than that (roofs, boost spots): no timing, no
safety credit.

Spawn points come from the plugin's `GET /spawns`, cached in `data/maps/<map>.spawns.json`.

## Numbers (Mirage, throwing as T)

| Spot | Thrown at | Enemy can stand there | Worst sightline | Safety |
|---|---|---|---|---|
| T spawn (any of the 17) | 3.0 s | 20.6-23.7 s | none in time | 1.00 |
| Near T ramp (1086, -1208) | 8.4 s | 19.1 s | 7.3 s after the throw | 0.97 |
| North of top mid (185, 105) | 12.7 s | 17.2 s | 1.4 s after | 0.41 |
| Top mid (451, -348) | 12.8 s | 15.8 s | the mid floor under Window, 5.5 s before | 0.01 |
| Mid (-89, -512) | 14.5 s | 13.8 s | the same, 7.2 s before | 0.00 |
| Under Window | 23.1 s | 7.6 s | - | 0.00 |

T reaches top mid at 10 s and CTs can reach T spawn from 20.6 s. The 605 T spawn Window smokes of the fractal test
run all score 1.00; the whole file takes 3.4 s, line of sight included.

## Not modelled (yet)

- Enemy utility (their smokes and flashes), economy, and what enemies usually do: this is the worst case.
- Standing still vs. moving, crouching, the jump of a jump-throw (the head rises ~50u).
- How long a sightline is: an AWP makes distance matter little.
