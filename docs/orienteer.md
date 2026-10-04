# Orienteer of a lineup (`grenadelab/orienteer.py`)

Two metrics say how well a player can repeat a lineup from what they see, each 0 to 1:

- `HasOrienteer` (`orienteer`): how easy it is to **aim** - a point to put the crosshair on within the lineup's aim
  tolerance.
- `SpotFindability` (`spot`, `grenadelab/spot.py`): how easy it is to **find the spot** - a corner easily, a wall a
  little harder, open floor next to impossible unless there's a mark on the floor right under the crosshair (looking
  down) or the lineup doesn't mind being off the spot.

Both see the map as a player does and find edges and corners in it the same way: around the aim for one, on the floor
under the feet for the other. The CLI below also prints their product, aim x spot, as one "how repeatable" number.

```bash
uv run python -m grenadelab.orienteer                                   # newest candidates file
uv run python -m grenadelab.orienteer data/results/<run>.candidates.json --pictures 20
```

It prints every lineup's score, where to aim ("a corner (sky) 0.24 deg off (0.24 left, 0.04 up), tolerance 0.62") and
how to find the spot, and writes pictures of the best ones to `data/results/<run>.orienteer/`: `NNN.png` is the
textured view +-2 degrees around the aim, with its edges (red: sky, orange: outlines, yellow: creases, magenta:
painted), corners (green), the aim (red cross), its tolerance (white ring) and the chosen aim point (cyan);
`NNN-floor.png` is the floor as the player sees it looking straight down, facing the throw (up), with its edges and
corners, where the crosshair belongs (red), how far off the spot the lineup still hits (white) and the chosen mark
(cyan).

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

## Spot (`spot`, `grenadelab/spot.py`)

What the player can back into. The player's hull is a 32u square facing the world's axes; a side is stopped when a
wall is within 4u of it, tested with level rays straight out from 9 points across each side, at knee and chest height:

| Spot | Value |
|---|---|
| **spawn**: within 2u of a spawn point of the throwing side - the game puts you there | 1.0 |
| **corner**: the player can't move at least two ways - two sides stopped by walls that close in on it (one at least 1u in front of the other's face): a corner of any angle, a niche, a narrow passage. Back into them | 1.0 |
| **wall**: one side stopped - or two by one slanted wall pressing on the hull's corner, or by a round wall curving away (the player slides along them); along it needs something to line up with | 0.7 |
| **open** floor, nothing to line up with | 0.1 |

Until 2026-10-04 a corner was any two touched faces pointing at least 60 degrees apart, with rays from the hull's
centre: the outside edge of a block just reaching the hull's corner counted, while an obtuse corner (walls 40 degrees
apart) didn't. Of Mirage Window's 144 "corner" spots then, 105 are walls (540 lineups) and 1 is open; 38 stay corners,
and 1 former wall is one. Now: 39 corners (216 lineups), 163 walls (894), 422 open (1,074), 12 spawn points (64).

**Marks on the floor.** How a player finds a spot in the open: look straight down and step until the crosshair is on
a mark on the floor - the corner of a slab, where two materials meet, the edge of a step. The game stops the pitch at
89 degrees, so the crosshair meets the floor 1.1u ahead of the feet. The floor within 34u of the feet is seen as from
the eye: rays from the eye through a 0.2u grid on the floor's plane (341 x 341; a floor texel is 0.5-1u), textured,
through holes in railings and leaves. Its edges and corners are found as for the aim point, except:

- one of many alike (cobblestones, bricks, slabs) counts less when others are within 16u - about as far as a player
  knows where to stand without a mark; a line among many parallel ones at as many lines around it as for the aim point;
- a ray that meets nothing slipped through a seam between two meshes: that edge counts as an outline, not the sky's.

A mark is worth its strength (as a share of a full-contrast painted edge's, 0.6: a clean painted right angle comes out
at ~0.8 of it, a step's outline at all of it) x how close it is to where the crosshair belongs, against the spot's
tolerance that way: 1 on it, 0.75 at the tolerance, 0 at twice it, as for the aim point. The spot's value is the best
of:

| Way | Value |
|---|---|
| what the player can back into (above) | 0.1 - 1.0 |
| open floor, a corner mark | 0.7 x mark |
| open floor, a line: fixes one direction only | 0.35 x mark |
| against a wall, a corner mark, or a line crossing the way along the wall at 30 degrees or more (slide along the wall until the crosshair is on it) | 0.9 x mark |
| "about here" is enough: the lineup still hits 16u (half the player's width) off in every direction the player can be off | 1 - (16 / tolerance)^2 / 4: 0.75 at 16u, 0.94 at 32u |

**Spot tolerance.** How far the feet may be off the spot with the lineup still hitting, towards 8 directions (the
throw's forward, then every 45 degrees): stand-ins thrown from the spot shifted 2, 4, 8, 16 and 32u, standing on the
floor there - the throw model matches a player's throws to 0.03u. A direction holds up to its first miss; a wall, or
a step more than 18u up or down, that stops the player first means it can't be missed that way. Standing on a mark
puts the feet off the spot the way the mark is: that direction's tolerance counts (between two measured ones, the
smaller). Measured by the search's last stage for new runs, and for older candidates files by

```bash
uv run python -m grenadelab.spot data/results/<run>.candidates.json [...]    # server; saved into the files
```

~40 stand-ins per lineup off spawn points and corners (those don't need it): Mirage Window's 1,370 wall and open
lineups are ~56k, ~13 min. Resumable: the same files measured again go on where the last attempt stopped.

Until measured, a lineup counts as needing its exact spot (1u: a sharp floor mark puts the feet about that close), so
only a mark right where the crosshair belongs helps. How far inside the target the bots' smokes came to rest is no
estimate: for 731 open-floor lineups it said 32u or more, but a smoke through a window clips the frame long before it
lands outside the target.

**Mirage Window, 2,233 lineups (fractal + anchors runs), tolerances not measured yet** (43 s for the 633 spots): 778
corner, 85 spawn, 336 wall - one with a painted line on the floor across the way along it (0.82) - and 1,034 open:
71 with a mark right under the crosshair (0.10-0.34), 963 with nothing (0.1). On their pictures: the grid spots at
x=448 in mid stand at the top of a long step, its edge under the crosshair; at (0, -512) the crosshair is on the
corner where a kerb meets a step; at (-1121, -1112), backed into the wall, a slab's seam crosses the way along it. T
spawn's cobblestone joints show in the picture but are too faint in the bare texture colours (log luminance steps
under 0.3), and one joint among dozens alike wouldn't count anyway.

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
- The floor too is seen in its textures' own colours, without normal maps or ambient occlusion: joints and cracks a
  player sees as dark lines are fainter here, and decals (cracks, stains, painted arrows) are dropped.
- How far off "about here" puts a player (16u), the ways' values (0.7, 0.9, 0.35) and the 16u within which alike
  marks are confused are judgment, not measured. `grenadelab/practice.py` records where players really stand.
- The player is taken to look down facing the throw; facing elsewhere, the crosshair meets the floor 1.1u from the
  feet in that direction instead.
- The aim tolerance is estimated from the stand-in grid (0.5-degree steps); throwing stand-ins aimed exactly at the
  chosen point would confirm it.
