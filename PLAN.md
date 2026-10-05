# CS2 Grenade Finder: Plan

A tool that takes a **target** you define (e.g. "smoke off Window on Mirage as T by 0:20") and
finds **useful** grenade lineups for it (smoke, flashbang, HE, molotov). It checks them in a real
CS2 server, and you practice them in-game.

## Decisions so far

- **Grenade types:** smoke, flashbang, HE, molotov.
- **Audience:** personal practice for now, maybe shared publicly later. Store lineups as data
  (not hardcoded) so a web UI can be added later.
- **Languages:** Python for analysis, simulation and tooling. C# for the server plugin
  (CounterStrikeSharp).
- **Machines:**
  - **Mac:** the development machine. Runs the Python project and builds the C# plugin
    (.NET output works on any OS, so the `.dll` built on the Mac runs on Windows).
  - **Gaming PC (Windows):** runs the CS2 dedicated server + plugin, and the CS2 game for practice.
  - **Connection:** Tailscale, so the Mac reaches the PC from any network.
  - **Optional later:** a cloud Linux VM running extra CS2 servers for bulk test throws.
- **First map:** Mirage.
- **Demo mining is optional.** You define the targets. Enemy territory and timing come from the
  map's navigation mesh, not from match demos.

## Architecture

```
Mac (dev box)                               Gaming PC (Windows)
─────────────────────────                   ──────────────────────────────
Python project                              CS2 dedicated server (SteamCMD)
 ├─ map data: geometry + nav mesh            ├─ Metamod:Source
 ├─ territory / timing model                 └─ CounterStrikeSharp plugin "GrenadeLab"
 ├─ visibility checks                            ├─ throw API (HTTP)
 ├─ search + scoring                             ├─ bots as dummy targets
 ├─ fast trajectory simulator (later)            ├─ zone marking in-game
 ├─ lineup database (SQLite)                     └─ practice commands
 └─ visualization (radar + lineups)
            └──────────── Tailscale / LAN (HTTP) ────────────┘
```

## Core idea: target → search → filter → rank → check

```
You define a target  ──▶  search throws  ──▶  filter (must pass)  ──▶  rank (score)  ──▶  check on server  ──▶  lineups
(zone / sightline,        (spot × angles ×      hits target,             timing, distance,      (real game)
 side, timing)             throw type)          safe spot, robust        simplicity, ...
```

### Example request

```
Map:        de_mirage
Grenade:    smoke
Side:       T
Target:     Window (zone, or sightline Window → Mid)
Timing:     must be up by 0:20 into the round
Throw from: T territory (auto from nav mesh), or a custom area / "near T spawn"
```

Output: throw position, aim point + aim anchor screenshot, throw type (stand/jump/run ×
left/right/both mouse buttons), timing margin, robustness, score.

---

## Usefulness scoring

A grenade that lands in the zone is not automatically useful. A right-click smoke thrown from
next to the spot is useless: the thrower is visible to the enemy, could have just walked there,
and the smoke goes up too late. **Usefulness depends on where the throw comes from and when, not
only where it lands.**

### Filters (a throw that fails any of these is dropped)

1. **Hits the target**
   - Smoke: settles in the zone, and **blocks the target sightline**, measured as the share of lines
     from enemy spots to the zone that the cloud cuts. A smoke that leaves a gap at the side fails.
   - Molotov: the fire covers the zone (the share of the zone's floor that burns).
   - Flash: blinds enemies at the target spots (see the flash notes below).
   - HE: does meaningful damage to enemies at the target spots.
2. **Safe throw spot:** enemy spots can't see the thrower while they throw (a line-of-sight check).
3. **Easy enough:** Ease (see below) ≥ a minimum, e.g. 70%. Throws a person can't repeat are dropped.

### Ranking (a score for the throws that pass)

| Factor | Meaning |
|---|---|
| **Ease** | The chance the grenade still does its job when a person throws it (see below). One of the main factors. |
| **Timing margin** | (time for enemies to reach the zone) − (time for you to reach the throw spot + flight/pop time). Bigger is better. |
| **Distance / cover** | The farther or safer the throw spot is from the zone, the more the throw is worth. Handles the "could just walk there" case. |
| **On a natural route** | Little or no detour from the usual path between spawn and the target area. |
| **Several grenades from one spot** | Bonus for spots with lineups for several targets or grenade types. |

Final score = a weighted sum of the factors. The weights are set in a config, so you can tune them.

### Ease: how easy the throw is to repeat

A number for "how easy is this grenade to throw, and does it have a clear reference point
(where to stand, what to aim at)". Lineups the game allows but no human can repeat under
pressure are useless.

**Definition: the chance of success, not the expected miss.** Whether a miss of X units matters
depends on the target. A smoke on a wide sightline may still work 60u off. A smoke for a narrow
gap fails at 10u off. So Ease is the **probability that the grenade still does its job** when
thrown with realistic human error:

```
Repeat N times (~100, only for final candidates):
  feet     += random error  (size from the foot anchor)
  aim      += random error  (size from the aim anchor)
  movement += random error  (size from the throw type: jump/run timing)
  simulate → does it still work?
              smoke: still blocks the target sightline
              molotov: still covers the zone
              flash: still blinds the enemy spots
              HE: still does enough damage
Ease = share of successful throws   → e.g. 94% = "works 9 times out of 10"
```

This combines precision and target size in one number: a sloppy lineup to a big target scores
high, and a precise lineup to a tiny gap scores low.

**What sets the error sizes**

| Factor | Measured by | Starting error guesses |
|---|---|---|
| **Foot anchor** | How the geometry pins the throw spot: wedged in a corner / against a wall / a visible ground mark / open ground | corner ~2u · wall ~8u (can slide along it) · open ground ~24u |
| **Aim anchor** | Ray casts around the crosshair and along the grenade crosshair's arms: the nearest visible edge (depth jump or wall/sky border) and how far it is from the center | edge ≤1° from the crosshair ~0.5° · ≤3° ~1° · edge only on the crosshair arms ~1.5–2.5° · blank wall ~2.5° · sky with nothing ~5° (unusable) |
| **Throw type** | Stand / crouch / walk / jump / run-jump, and the click (left, right, both) | stand 0 · jump: timing error · run-jump: timing + speed error (largest) |
| **Margin** | How far the landing can drift and still work. Comes out of the simulation automatically. | n/a |

Starting values are borrowed from cs2-smoke-solver (`HumanError.cs`, `AimReference.cs`) and
replaced by measured values over time (see personal error model below).

**Extra factors (later)**
- **Setup time:** how long lining up takes (instant vs. several seconds of careful aiming). Matters when enemies are near.
- **Screen dependence:** anchors far out on the grenade crosshair's arms may be off-screen on 4:3 or stretched
  resolutions. Record which screen formats the lineup works on.
- **Can it be described in words:** "aim at the top-left corner of the antenna" beats "aim 2° left of an edge".
- **Stability against the simulator's own error:** throws with many bounces (≥8) are less predictable.
  Add the simulator's measured miss per bounce count as extra error.

**Personal error model**
- In practice mode (Phase 4) the plugin records every throw of a known lineup: real feet position,
  real view angles, throw timing vs. the ideal lineup, and the real landing spot.
- From that, fit **your own** error sizes per anchor type and throw type. They replace the starting guesses.
- Then Ease becomes personal ("for you this works 85% of the time"), and you can track your progress on each lineup.

**How it's shown:** `Ease 94% · anchor: edge at the crosshair (antenna top-left corner) · wedged in a corner · standing left-click`.

### Scoring notes for each grenade type

- **Smoke:** coverage uses an approximate smoke volume (a blob around the settle point, clipped by walls).
  Stretch goal: the server's own "is this line blocked by smoke" function.
- **Flash:** blind time on enemy spots depends on line of sight, distance and the angle between the
  enemy's view and the flash. Minus blind time on the thrower and teammates. Pop-flashes the enemy
  can't turn away from score higher. Needs enemy spots **plus which way they look**.
  Built (`docs/flashes.md`): bots stand at the enemy spots looking their way, and the game itself reports each flash's
  blind; scored by blind time, time to turn away (when the enemy first sees it coming) and spot safety. Stand-in
  flashes go off exactly where thrown ones do, and the game's blind is measured (`docs/findings.md`, Flashbangs).
- **HE:** damage from distance falloff + armor + line of sight, to enemy spots.
  Built (`docs/he.md`): stand-ins report where an HE goes off; every place a real HE goes off is blasted with an enemy
  bot at each spot in turn, and the game itself reports the damage; scored by damage, how long the enemies see it coming
  (warning) and spot safety. Real HEs thrown together are kept from going off: explosions push bots and grenades.
- **Molotov:** floor coverage of the zone. Must burst on the ground (not bounce away or burst in the air).
  Built (`docs/molotovs.md`) for clearing spots: the target is enemy spots, as for HEs; bots throw real molotovs and the
  plugin records the game's fire flame by flame; how long each spot burns comes from the measured reach of a flame
  (`docs/findings.md`, Molotovs). Scored by the burn at the spot that burns least, how long the enemies see it coming
  (half weight) and spot safety. Stand-ins are flashbangs stopped where a molotov bursts.
  Later: **path-blocking** molotovs - a target that is a route or choke, scored by how long the fire blocks it (a push
  delayed), not by spots cleared.

---

## Territory and timing (where "enemy" and "safe" come from)

The filters and the timing score need to know which parts of the map are yours and which are the
enemy's at a given round time. Three sources, in order of priority:

1. **Navigation mesh (automatic, the main method):** CS2 maps include a nav mesh (the walkable-area
   map bots use).
   - Compute each team's run time from its spawn to every nav area (shortest path / running speed).
   - **Your territory at time t** = areas your team reaches before the enemy.
   - **Enemy spots at time t** = the edge of enemy territory (where they could be holding).
   - The timing margin uses the same run times.
2. **Manual (override or supplement):** draw areas on the radar or mark spots in-game:
   "our side", "enemy spot (+ look direction)", "target zone", "target sightline".
3. **Demos (optional, later):** real enemy positions from match demos, for more realism.

---

## Phases

### Phase 0: Setup

**Mac**
- [ ] Create the Python project with `uv` (Python 3.12+). Dependencies: `numpy`, `polars`, `matplotlib`, `trimesh` (or similar).
- [ ] `git init`, plus a private GitHub repo (optional, handy for syncing to the PC).
- [ ] Install the .NET SDK (for building the plugin).
- [ ] Install Tailscale and log in.

**Gaming PC**
- [ ] Install Tailscale (same account). Note the machine name/IP.
- [ ] Turn on the Windows OpenSSH Server, then test `ssh <user>@<pc-name>` from the Mac.
- [ ] Power: never sleep while working on the project, or a smart plug + BIOS "power on after AC loss".
  Wake-on-LAN also works if something inside the home network can send the wake signal.
- [ ] Allow the plugin's HTTP port (e.g. TCP 8080) through Windows Firewall.

### Phase 1: Server + GrenadeLab plugin (Gaming PC)

Goal: a real CS2 server that throws any grenade on request and reports exactly what happened.

Step-by-step setup guide: `docs/server-setup.md`.

**Server**
1. [ ] Install SteamCMD → download the CS2 dedicated server.
2. [ ] Launch script: `-dedicated -insecure +map de_mirage +sv_cheats 1 ...` (local test server only).
3. [ ] Install Metamod:Source + CounterStrikeSharp. Check the example plugin loads.
4. [ ] Server config for testing: infinite warmup, no round end, infinite ammo, bot control,
   `host_timescale` for speed.
5. [ ] Join from the CS2 client to check it works.

**Plugin (C#, built on the Mac, `.dll` copied over SSH/scp)**
1. [ ] Plugin skeleton + a small HTTP server inside it.
2. [ ] `POST /throw`: `{map, grenade, pos, angles, strength (1.0/0.5/0.0), movement (stand/crouch/walk/run/jump)}`
   - Method A: teleport a bot, set its view angles, make it throw.
   - Method B: spawn the grenade projectile directly with the computed velocity
     (a smoke helper exists. HE, flash and molotov may need some engine-level work).
3. [ ] Record events and return them: trajectory points, detonation/settle position,
   `player_blind` durations, `player_hurt` damage, inferno area, smoke settle position.
4. [ ] A throw ID + `GET /result/{id}`, since a throw takes a few seconds to resolve.
5. [ ] **Mass-throw test:** check whether many grenades can fly at once without hitting each other.
   If so, add `POST /throw_batch` (hundreds of throws, record settle positions, remove the
   projectiles before they pop if only the landing spot matters). This decides how far a
   real-server-only search can go.
6. [ ] Dummy targets: place bots at enemy spots, frozen, facing given directions.
7. [ ] In-game zone marking: `!zone add <name>` (at the crosshair or player position),
   `!spot add <name>` (enemy spot + look direction), `!sightline add`. Saved and readable from Python.
8. [ ] Python client (`grenadelab.client`) on the Mac.

**Checking against the real game**
9. [ ] Throw a handful of **known lineups** through the API. The landing spots must match normal play
   in-game exactly. Covers every throw type (stand/jump/run × left/right/both).

**Result:** a trusted "ground truth" throw service + target marking.

### Phase 2: Map data + territory model (Mac)

Goal: everything the filters and scoring need that doesn't come from throwing.

1. [x] Export Mirage's geometry from the game files with ValveResourceFormat (`tools/MapDump`, run on the PC: props
   come from the game's 50 GB shared package): the visible meshes, 1.29M triangles. Loaded in Python with Embree
   (`grenadelab/geometry.py`, 1M rays in ~2 s).
2. [x] Get and parse Mirage's nav mesh (`tools/NavDump`: areas, and their connections for paths).
3. [x] Run time from each spawn to every nav area (shortest path / running speed). Done in `grenadelab/danger.py`
   (nav connections from `tools/NavDump`).
4. [x] Territory model: your territory vs the enemy's at time t, plus enemy spots on the territory edge. Done as the
   `safety` metric: can an enemy walk up to the throw spot, or see it, before the throw (`docs/danger.md`).
5. [x] Visibility checks: can spot A see spot B. Done against the map's *visible* meshes (`grenadelab/geometry.py`,
   exported by `tools/MapDump`), not the collision mesh: sight is what matters. Not yet cross-checked with the server.
6. [ ] Radar image + coordinate conversion (in-game units → radar pixels) for drawing.
7. [ ] Draw territory at t = 0:05 / 0:10 / 0:20 on the radar to sanity-check it.

**Result:** territory, timing and visibility lookups for any map point and round time.

### Phase 3: Search + scoring v1 (Mac + server)

Goal: first working version of "give target → get useful lineups", using the real server for throws.

1. [ ] Target definition format (YAML/JSON): map, grenade, side, zone/sightline/enemy spots, timing, throw-from area.
2. [ ] Candidate standing spots: nav-mesh points inside your territory (+ throw-from area), which
   the enemy can't see from their spots.
3. [ ] For each spot: sweep aim angles × throw strength × movement in coarse steps (server, batch
   throws if possible), then refine around the hits.
4. [ ] Apply the filters: hits target → safe spot (cheap filters first).
5. [x] Foot anchor: classify each standing spot (spawn / corner / wall / open ground), find marks on the floor under
   the crosshair looking down, and measure how far off the spot each lineup still hits (stand-ins) - the `spot`
   metric, `grenadelab/spot.py`.
6. [x] Aim anchor: ray casts around the crosshair → edges and corners, the best one within the lineup's aim
   tolerance, and a picture of the view (`docs/orienteer.md`). Geometry only so far: marks drawn on walls (textures)
   aren't seen; the grenade crosshair's arms aren't used yet.
7. [ ] Ease: simulate with human error (Monte Carlo) on final candidates only. Drop those below the minimum.
   In the server-only version (before the fast simulator exists) use a smaller sample: ± aim and position
   rethrows on the server.
8. [ ] Compute the ranking factors + weighted score. Weights in a config.
9. [ ] Save the results to the lineup database (SQLite).
10. [ ] Report: a radar picture of the top N lineups with a score breakdown (including Ease and its anchors).
11. [ ] Test on targets with known good answers (e.g. standard Mirage Window/CT/Stairs smokes).
   The tool should find them, or better ones. Well-known community lineups should get a high Ease.

**Result:** working lineup finder (slower, but exact).

### Phase 4: Practice mode (Gaming PC)

Goal: practice the found lineups in-game on your own server.

1. [ ] Chat commands:
   - `!lineups [grenade] [target]`: list lineups.
   - `!lineup <id|next|prev>`: teleport to the throw spot with the crosshair on the aim point.
   - `!rethrow`: throw your last grenade again.
   - `!result`: show the outcome of the last throw (landed in zone? blinded X for Ys?).
2. [ ] Draw the expected trajectory/landing spot (beams or particles), if possible.
3. [ ] Show the aim anchor hint (text + screenshot link).
4. [ ] Record every practice throw of a known lineup (real feet position, view angles, throw timing,
   landing spot vs. the ideal) → fit your personal error model → personal Ease + progress per lineup.
5. [ ] **Practice map for found lineups** (idea from testing run-throws: without a marker you can't tell
   when to release at full speed):
   - Draw in-game markers for the selected lineup: a line on the floor across the run path at the release
     spot, a marker at the run-up start, the landing target.
   - After each of your throws, report in chat how you did, from your real smoke: where you released vs.
     the release spot ("released 18u late = 0.07 s"), feet offset for standing throws, jump timing for
     jump-throws, and where it landed ("22u from Window").
   - Load all lineups found for a map (`data/results/*.json`) with `!lineup next/prev`.
6. [ ] Later: a world cue for run releases ("release when the lamp passes the top of your screen"), found
   from the map geometry like the aim anchor.
7. [ ] Fit W-tap lineups to the player: measure your own tap (speed at the jump, and how much it varies over ~20
   taps), then offer each spawn's variant made for your speed. A T spawn point has Window smokes for W speeds from
   10 to 95 u/s, each hitting only in a 6-12 u/s band - learnable if the band is yours.

**Result:** a personal practice tool.

### Phase 5: Fast simulator + full-map search (Mac + server)

Goal: search the whole map quickly and use the server only to check the best results.

1. [ ] Copy the grenade physics in Python: throw velocity from throw strength + player movement,
   gravity scaling, bounce elasticity/friction, fuse and detonation rules (molotovs burst on floors,
   flashes and HEs on a timer, smokes when they settle).
2. [ ] **Tune it against the server:** throw the same inputs in both and compare trajectories.
   Adjust constants until they match closely.
3. [ ] Approximate effect models (smoke volume, molotov fire spread, flash blind, HE damage).
4. [ ] Full search: all candidate spots × a fine angle grid × all throw types → filter → score.
5. [ ] Check the top candidates on the server. Save the survivors.
6. [ ] (Optional) several server instances (PC or cloud VM) for bulk checking. Done so far: one server per git worktree, each its own copy of the install (`docs/server-setup.md`, Part C); one run on several servers at once is next.

**Result:** new lineups from anywhere on the map, found in minutes.

### Phase 6 (optional): Demo mining

Demos aren't needed to find lineups. They improve the inputs and give a way to check the results.

**What the data is used for**
- **Real enemy spots:** where enemies actually stand at time t, weighted by how often
  (the nav mesh only says where they *could* be). Used for flash/HE expected effect, the
  safe-throw-spot filter (check only spots enemies really use), and smoke sightlines.
- **Enemy view directions:** needed for flash scoring. Only demos have them.
- **Target + timing suggestions:** group pro smokes/molotovs by landing spot → a ready list of
  targets with realistic timings (e.g. "Window smoke, up by ~0:17").
- **Testing and tuning the scoring:** known pro lineups should rank at or near the top for their
  targets. Real outcomes (blinds, damage, enemies leaving fire) can be compared with predictions.
  Pro throws (known input → known landing spot) are also free test data for the simulator.
- **Own-level data:** your own / FACEIT demos show where players *at your level* stand.
- **Heat-map of positions to smoke off (the user's plan for later):** from real demos, where enemies stand and fight
  (kills, damage, time spent, view directions) at each moment of the round → the spots and sightlines worth
  smoking off → targets for the search (`grenadelab/targets.json`, `--target`).
  The tool could let you pick "pro" or "my level" for enemy spots.

**Steps**
1. [ ] Collect demos (see Data sources below). Keep them out of git (~100–300 MB per map demo).
2. [x] Parse with `demoparser2` (or `awpy`, built on top of it: radar coordinates, map data, plotting):
   positions + view angles per tick, and grenade events (`player_blind`, `player_hurt`,
   inferno, smoke detonate). Positions and views: `grenadelab/heatmap.py`; smoke detonations:
   `grenadelab/demo_targets.py` (the other grenade events not yet).
3. [ ] Enemy spots at time t (weighted, with view directions) → feed into the territory model (Phase 2).
4. [ ] Group pro grenades by throw spot / landing spot → known lineups + target/timing list. Done for smoke landing
   spots → targets with timings, and held enemy spots → flash, HE and smoke targets
   (`python -m grenadelab.targets from-demos`); throw spots (known lineups) not yet.
5. [ ] Compare the tool's rankings with known pro lineups. Tune the scoring weights.

#### Data sources

| Source | What you get | Access | Notes |
|---|---|---|---|
| **HLTV** (pro matches) | Archives with one `.dem` per map | Manual download from match pages | No official API, behind Cloudflare, terms forbid scraping. Downloading ~30–50 Mirage demos by hand is enough to start. |
| **Own Premier/matchmaking matches** | Your matches | In-game Watch → Your Matches, or CS Demo Manager | Valve download links expire ~1 month after the match. **Collect regularly.** |
| **FACEIT** | Matches at any skill level | Data API (free key) + Downloads API (**needs approval**) | See below. Manual download works without approval. |
| Public datasets | Parsed data | Free | Mostly CS:GO, not CS2. Only good for trying out code. |

**Tools:** `demoparser2` (fast, Rust core, Python API), `awpy`, CS Demo Manager (akiver, a desktop app for
managing and watching demos).

#### FACEIT API details (researched 2026-09)

Two separate APIs:

| | Data API (v4) | Downloads API |
|---|---|---|
| Gives | Players, match history, match details/stats, demo **resource URL** | A **temporary signed download link** for that demo file |
| Access | Free: FACEIT Developer Portal → create app → server-side API key | **Application form** (3 sections about intended use): https://fce.gg/downloads-api-application, ~**30 days** for a reply |
| Endpoint | `https://open.faceit.com/data/v4/...` | `POST /download/v2/demos/download` with `{"resource_url": "..."}` → `{"payload": {"download_url": "..."}}` |
| Auth | `Authorization: Bearer <api_key>` | A separate access token with the Downloads scope |

- The Data API's `demo_url` is a **private address and can't be downloaded directly**. It must be turned
  into a temporary link through the Downloads API. (This is why CS Demo Manager's in-app FACEIT downloads
  are currently disabled.)
- The pipeline if approved:
  1. Find players at the target skill level (rankings / hub members / player search).
  2. `GET /players/{id}/history?game=cs2&from=<unix>&to=<unix>&offset=0&limit=100`.
     Without `from` it returns **only the last month**. Pages go up to 100 matches.
  3. `GET /matches/{match_id}` → map + `demo_url`. Keep only the maps you want.
  4. `POST /download/v2/demos/download` → temporary link.
  5. Download `.dem.zst` → unpack (Python `zstandard`) → `.dem` → parser.
- **Rate limit:** not documented officially. The community reports ~10,000 requests/hour. FACEIT can raise it per app.
  Retry on `429` and `503` with backoff (FACEIT staff say 503s happen unpredictably).
- **No batch endpoint:** one request per match, so cache results locally.
- **"Match Demo Ready" webhook:** notifies when a new demo is uploaded (only useful with a server that receives it).
- **How long demos are kept:** the manual "Watch Demo" download works for matches **within the last 30 days**,
  so old matches can't be collected.
- **Without approval:** manual download from the match page (Watch Demo → `.dem.zst`). The Data API can still be
  used to *choose* matches (e.g. Mirage, level 8–10) and output a list of match-page links.
- **To do:**
  - [ ] Apply for the Downloads API early (free, the 30-day wait runs in the background). Suggested use-case
    wording: personal practice tool, demos parsed locally, no redistribution of raw data.
  - [ ] Create a Data API key and try match search/filtering.
  - [ ] Read FACEIT API terms before any public release (Phase 7).

Sources: [Downloads API guide](https://docs.faceit.com/getting-started/Guides/download-api/),
[Data API docs](https://docs.faceit.com/docs/data-api/data/),
[API keys](https://docs.faceit.com/getting-started/authentication/api-keys/),
[FACEIT support: downloading demos](https://support.faceit.com/hc/en-us/articles/10622392832412-How-to-download-and-watch-a-CS2-demo),
[FACEIT forum: match history params](https://forums.faceit.com/t/data-api-v4-player-match-history-bug/11089),
[CS Demo Manager downloads](https://cs-demo-manager.com/docs/guides/downloads),
[5Stack FACEIT integration](https://docs.5stack.gg/advanced/faceit-integration).

### Phase 7: Sharing (later)

1. [x] Export lineups: `python -m grenadelab.export` writes every lineup as setpos/setang and a radar map.
0. [ ] **A Workshop practice map (the user's goal for later)**: anyone subscribes and practises offline, no server.
   A copy of the map with the lineups built in - markers on the spots and aim points, a menu, feedback from the
   map's own scripts (CS2 maps can run scripts). Generated from our lineup data, so it can be rebuilt after every
   Valve update of the map (lineups change with it). Open: redistributing Valve's map (Yprac's practice maps do
   it), and how much feedback a map script can measure (tap speed, release point) compared with the plugin.
2. [ ] A static web page: radar with lineups, filters (map, grenade, side, target), screenshots or clips.
3. [ ] Public release of the practice plugin + lineup packs.
4. [ ] More maps (Inferno, Nuke, Ancient, Anubis, Dust2, Train, ...).

---

## Open questions / risks

- Spawning HE, flash and molotov projectiles from a plugin may need engine-level work in CounterStrikeSharp.
- Whether grenades can fly in large batches at once (Phase 1 mass-throw test). This decides how
  practical a server-only search is.
- Nav mesh extraction/parsing for CS2 maps: check existing tools first.
- Reading exact smoke volumes from the server may not be possible → use the approximate model.
- CS2 updates can break CounterStrikeSharp or change the physics → re-run the Phase 1 known-lineup check after updates.
- Throw types (jump-throw, run-throw) must match how CS2 handles them right now.
- FACEIT Downloads API approval for a personal project is not guaranteed → fall back to HLTV + manual downloads.
- Scoring weights are subjective and need tuning against lineups you already know are good or bad.
