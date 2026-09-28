# Orienteer of a lineup (`grenadelab/orienteer.py`)

Two metrics say how well a player can repeat a lineup from what they see, each 0 to 1:

- `HasOrienteer` (`orienteer`): how easy it is to **aim** - a point to put the crosshair on within the lineup's aim
  tolerance.
- `SpotFindability` (`spot`): how easy it is to **find the spot** - a corner easily, a wall a little harder, open
  floor next to impossible.

The CLI below also prints their product, aim x spot, as one "how repeatable" number.

```bash
uv run python -m grenadelab.orienteer                                   # newest candidates file
uv run python -m grenadelab.orienteer data/results/<run>.candidates.json --pictures 20
```

It prints every lineup's score and where to aim ("a corner (sky) 0.24 deg off (0.24 left, 0.04 up), tolerance
0.62"), and writes pictures of the best ones to `data/results/<run>.orienteer/`: the textured view +-2 degrees around
the aim, with its edges (red: sky, orange: outlines, yellow: creases, magenta: painted), corners (green), the aim
(red cross), its tolerance (white ring) and the chosen aim point (cyan).

## What a player sees

`tools/MapDump` exports the map's visible geometry - world meshes and every placed prop - from the game files with
ValveResourceFormat, the library `tools/NavDump` uses (it runs on the PC: most props are in the game's 50 GB shared
package). `grenadelab/geometry.py` turns it into 1.29M triangles in game units and casts rays with Embree (1M rays in
~2 s). Checked: the floors under the T spawn points, the mid spot and the published T spawn lineups are where the game
puts bots (to 0.03u; nav areas sit up to 4u above them).

**Textures** (`tools/MapDump ... --textures`, into `data/maps/<map>_textured/`): each material's colour texture, as it
is in the game files (alpha included), shrunk to 256 px - Mirage: 349 images, 31 MB, 10 s to export (the textures are
not adapted to glTF's channels: that needs the game's compiled shaders, which this ValveResourceFormat can't read (VCS
version 72), and the adapted export lost every cut-out mask). Each triangle keeps its texture coordinates and
material; a ray's hit looks its colour up (bilinear, as the game filters). With the textured export, `load_scene`
uses it automatically (the cache builds once in ~16 s, then loads in 2 s, 81 MB of images); without it everything
works on geometry alone. The textured Mirage looks like Mirage: the round plastered building at T spawn with the
pink-shuttered window, the straw roof, the hanging rug, the wrought-iron balcony.

Surfaces are sorted by material: light blockers and decals are dropped (never drawn / flat on a wall), and so are the
retake mode's entities; glass, fences and foliage are see-through (their edges are poor aim points and they don't
block a line of sight). In a view, a ray that meets a hole of a cut-out or translucent material (texel alpha below
the material's cutoff: railings, fences, leaves, glass) goes on to what's behind, through up to 4 of them.

## Aim point

From the eye (64.06u above the feet), rays on a 0.02-degree angle grid +-2 degrees around the aim (finer than a screen
pixel) give each pixel a depth, a surface orientation and colour, or sky. Edges:

| Edge | Where | Strength |
|---|---|---|
| sky | a surface next to the sky | 1.0 |
| outline | the depth jumps by more than 10%: the edge of something in front of something farther | 0.8 |
| painted | the colour's luminance steps by 1.35x (counts from there) to 2x (full) | up to 0.6 |
| crease | the surface turns by more than 30 degrees: a wall corner, a roof edge | 0.5 |

Painted edges: the texture colours are blurred at about one screen pixel (0.05 degrees) - finer detail isn't visible
at the crosshair - and thinned to the line where the colour changes fastest (as Canny does), so a painted corner is
found where it is. Measured on Mirage views: plaster's own variation stays under a 0.25 step in log luminance (99th
percentile), the border of a shutter panel reaches 0.7-0.96. Edges of see-through surfaces count 0.3 as much.

Corners (a Harris corner detector on where the edges are) are where edges meet or turn: points a player can put the
crosshair on exactly. A corner is worth the strength of its edges x how clean a corner it is.

**One of many alike isn't an aim point**: a corner with more than 3 others of its kind at least 60% as clear within 0.5
degrees (a rectangle has 4 corners) loses value - half at 7 of them. A tile among dozens, the fifth slat of a shutter
or one curl of a railing can't be told from the next. An edge point loses value the same way once more than 8% of the
pixels around it are edges (a straight line through the circle is ~4%): a line among many parallel ones.

The lineup's **aim tolerance** comes from its neighbouring aims 0.5 degrees away that also hit (really thrown if the
bots threw them): 0.25 degrees + 0.5 x the share that hit. An aim point's value is its strength x closeness: 1 on the
aim, 0.75 at the tolerance, 0 at twice it. A plain edge is worth half a corner: it fixes one direction only.

## Spot (`spot`)

- **spawn**: within 2u of a spawn point of the throwing side - the game puts you there (1.0),
- **corner**: walls touching the player's hull from two directions at least 60 degrees apart - back into it (1.0),
- **wall**: one wall - fixes one direction, the other needs something to line up with (0.7),
- **open**: nothing to back into; only marks on the ground, which this doesn't see (0.1).

Not measured yet: how exactly a lineup needs its spot. One that still hits 20u off is findable in open floor too;
stand-ins thrown from shifted feet would tell.

## Results (2026-09-27, the fractal run's 1,119 Window lineups)

| | aim point >= 0.5 | >= 0.3 | mean aim value |
|---|---|---|---|
| geometry only (first version) | 66 | | |
| geometry only (corners from edge shape, repeats penalized) | 96 (79 outline, 17 sky) | 286 | 0.165 |
| textured | **141** (106 outline, 19 sky, 16 painted) | **360** | **0.209** |

Textures raise 234 lineups' aim point by more than 0.05 and lower 10 (through fences and railings, the corners geometry
found on them are gone - the textured view is the real one). Spots are unchanged: 1,032 open, 85 spawn, 2 wall. The
whole file takes ~33 s.

The published T spawn smokes (+-0.5 tolerance): from 1216/-16, 1216/-115 and 1216/-211 the geometry saw no aim point
(0.00-0.05); textured, 0.37-0.47 - the rug hanging over a balcony (its stepped pattern 0.36 degrees from the crosshair),
and the wrought-iron railing, seen through against the wall behind. 1296/32 already had a crease on its crosshair;
1296/-352 aims at bare plaster (the nearest edge, a window's side, 0.93 degrees away): nothing sharp in the texture
either. The run's own lineup closest to the published 1216/-211 one (-46.5, -170.2) gets a railing corner 0.22
degrees off: 0.78, fourth of all.

## Limits

- Colours are the textures' own: no lighting, shadows or normal maps - a corner in shadow counts as much as one in
  the sun, and a mark that's a dent rather than paint is missed.
- Textures are shrunk to 256 px: near the aim a texel is ~0.1-0.2 degrees, coarser than the game's, so a painted
  corner can't be placed better than about half of one (0.1 degrees).
- Blend materials (Mirage's plaster worn through to brick, painted per vertex) show their first layer only: the
  second layer is exported for 11 of them, but the per-vertex blend isn't applied.
- Decals (graffiti, the bombsite signs) are dropped with the other flat overlays, though many are marks players aim
  at; with the textured export they could come back as view-only surfaces.
- A busy pattern (the rug's ornament) makes many small corners; its large shape - what a player would name - isn't
  recognised as such (one scale only).
- The spot's needed precision isn't measured: open floor is 0.3 whether the lineup still hits 30u off or only 3u off.
  Stand-ins thrown from shifted feet would tell.
- The aim tolerance is estimated from the stand-in grid (0.5-degree steps); throwing stand-ins aimed exactly at the
  chosen point would confirm it.
