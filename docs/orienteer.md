# Orienteer of a lineup (`grenadelab/orienteer.py`)

`HasOrienteer` (metric name `orienteer`) says how well a player can repeat a lineup from what they see: a **point to
put the crosshair on** within the lineup's aim tolerance, and a **spot they can find again**. Score = aim x spot, each
0 to 1.

```bash
uv run python -m grenadelab.orienteer                                   # newest candidates file
uv run python -m grenadelab.orienteer data/results/<run>.candidates.json --pictures 20
```

It prints every lineup's score and where to aim ("a corner (sky) 0.24 deg off (0.24 left, 0.04 up), tolerance
0.62"), and writes pictures of the best ones to `data/results/<run>.orienteer/`.

## What a player sees

`tools/MapDump` exports the map's visible geometry - world meshes and every placed prop - from the game files with
ValveResourceFormat, the library `tools/NavDump` uses (it runs on the PC: most props are in the game's 50 GB shared
package). `grenadelab/geometry.py` turns it into 1.29M triangles in game units and casts rays with Embree (1M rays in
~2 s). Checked: the floors under the T spawn points, the mid spot and the published T spawn lineups are where the game
puts bots (to 0.03u; nav areas sit up to 4u above them).

Surfaces are sorted by material: light blockers and decals are dropped (never drawn / flat on a wall), and so are the
retake mode's entities; glass, fences and foliage are see-through (rays stop on them, but their edges are poor aim
points and they don't block a line of sight).

## Aim point

From the eye (64.06u above the feet), rays on a 0.02-degree angle grid +-2 degrees around the aim (finer than a screen
pixel) give each pixel a depth, a surface orientation, or sky. Edges:

| Edge | Where | Strength |
|---|---|---|
| sky | a surface next to the sky | 1.0 |
| outline | the depth jumps by more than 10%: the edge of something in front of something farther | 0.8 |
| crease | the surface turns by more than 30 degrees: a wall corner, a roof edge | 0.5 |

Edges of see-through surfaces count 0.3 as much. Corners (a Harris corner detector on the edge map) are where edges
meet or turn: points a player can put the crosshair on exactly.

The lineup's **aim tolerance** comes from its neighbouring aims 0.5 degrees away that also hit (really thrown if the
bots threw them): 0.25 degrees + 0.5 x the share that hit. An aim point's value is its strength x closeness: 1 on the
aim, 0.75 at the tolerance, 0 at twice it. A plain edge is worth half a corner: it fixes one direction only.

## Spot

- **spawn**: within 2u of a spawn point of the throwing side - the game puts you there (1.0),
- **corner**: walls touching the player's hull from two directions at least 60 degrees apart (1.0),
- **wall**: one wall - fixes one direction (0.6),
- **open**: nothing to back into; a ground mark might do, but textures aren't exported (0.3).

## Results (2026-09-27, the fractal plan's 605 T spawn lineups)

- 90 lineups start on a spawn point, 515 in the open (the second level's spots 64u away); 45 have an aim point
  worth at least 0.5.
- The best are steeper versions of the spawn smokes (pitch -53 instead of the published -42): aimed higher, the
  crosshair is near the roofline, where the sky shows between roof beams - e.g. the bottom tip of a sky gap 0.24
  degrees from the aim.
- The published T spawn smoke (1296/-352, -42.46, -173.25) aims at a bare wall: the nearest edge (a window's side)
  is 0.93 degrees away, twice its tolerance, so it scores 0.03 - players presumably aim at a mark on the wall.

## Limits

- **Textures aren't exported**, so marks drawn on a wall (bricks, stains, painted signs) and on the ground are
  invisible here: a low score doesn't mean a player can't learn the lineup. The export could include materials (more
  gigabytes, and each hit would look up its texture).
- No lighting: a corner in shadow counts as much as one in the sun.
- A row of identical corners (roof tiles) makes one hard to tell from the next; that isn't penalized yet.
- The spot's needed precision isn't measured: open floor is 0.3 whether the lineup still hits 30u off or only 3u off.
  Stand-ins thrown from shifted feet would tell.
- The aim tolerance is estimated from the stand-in grid (0.5-degree steps); throwing stand-ins aimed exactly at the
  chosen point would confirm it.
