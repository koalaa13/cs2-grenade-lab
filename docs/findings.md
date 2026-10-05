# Findings

Measured facts about CS2 and our tooling that the code relies on. Dates are when they were measured
(CS2 1.41.8.5, CounterStrikeSharp 1.0.375, Windows dedicated server).

## Throwing

- **Launch velocity** (2026-09-26, bot throws on 5 Window lineups + 64 spots): standing left click is
  exactly `675 u/s` along the view direction lifted by the lob correction
  `effective_pitch = pitch - (90 - |pitch|) / 90 * 10`. Our model matched the game to 0.00 u/s every time.
- **Release point** (corrected 2026-09-27): the grenade leaves from **16u in front of the eye along the lobbed aim
  direction**, eye 64.06u above the feet - cs2-smoke-solver's formula. Measured with upright bots at 35 pitches from
  -85 to +85 (704 throws): within 0.10u of the formula; model vs real throws 0.02u median (max ~8u).
- **Retracted:** until 2026-09-27 the bots were placed with `Teleport(pos, (pitch, yaw, 0))`, which gave the whole
  body the aim pitch, so they leaned back or forward (the user saw them standing at an angle). The grenade leaves
  from the hand, so the release point rotated with the body: the "hand offset arc by pitch" measured then was exactly
  one point ~68u from the feet rotated by the pitch (angle change = -pitch within 1 degree), 40-60u off at steep
  aims. The "different bots release from different places" effect (0/13 matched) was mostly this too. Everything
  thrown before the fix - the stand-in model, all real bot checks, the first dense run - used leaning bots; only the
  velocity model (675 u/s, lob, 1.25 share) was unaffected.
- **A player's jump-throw is always taken in one state** (2026-09-28, 10 jump-throws by a player on two lineups): the
  game stashes the throw at the release, and for a jump-throw that's always 25.92u above the take-off, rising at
  218.88 u/s - although the player's real timing varied (30-120 ms from jump to release, judging by their speed when
  the smoke left the hand). So jump-throws are exactly repeatable for a player. A bot has nothing stashed: its state
  6 ticks after the release is used, and a bot simply jumping at the release rises at 226.98 u/s then, 1.13u lower -
  a smoke 10 u/s slower upwards, which moved one lineup's landing 560u. Bots now get a jump (293.88 u/s and a 1.88u
  lift at the release) that puts them in the player's state; they then reproduce the player's throws to 0.03u and
  0.03 u/s. **Every jump, run-jump and W-tap lineup found before 2026-09-28 used the old bot jump and misses for a
  player.**
- **A moving player's throw is taken at the release too** (2026-10-04, 9 W-tap jump-throws by a player on one
  lineup): the smoke starts 16u ahead of the eye where it was the moment the button went up (the stashed position),
  with 675 u/s along the lobbed aim + 1.25 x the stashed velocity (0.01-0.05 u/s off the model). A bot's is taken 6
  ticks later, so a moving bot's smoke started speed x 6/64 s further on: exactly that much in all 9 (to 0.02u; 3-10u
  here, 23u for a run). Until then every run, run-jump and W-tap lineup was that far off for a player. Moving bots now
  start that far behind the spot, so their smoke starts where a player's does (`ThrowModel.bot_lead`).
- **A W tap can't be repeated** (same throws): the lineup needed 72 u/s (+-15 by the bots); the player's speed at the
  release was 30, 30, 34, 43, 53, 96, 99, 99 and 113 u/s - 2 hits (43, 53: the window is wider than the bots tried)
  - and the tap carried them 3-18u forward before the jump. W-tap jumps aren't searched any more; walk-jumps are
  (Shift + W held: the walking speed is the same every time).
- **Walking speed with a smoke: 127.41 u/s** (2026-10-04, 8 walk-jump-throws by a player, Shift + W held, then a
  jump-throw): the speed the game stashed at the release levels off there (3 throws; 52% of running speed), in 4
  others it was still a little short (124.2-126.6) and one was a short hold (92.5). So a walk-jump must also hit
  thrown 4 u/s slower (`search.WALK_SLACK`). Their upward speed was 218.79-219.38 u/s, not quite the standing
  jump-throw's 218.88 (0.5 u/s: ~1u at the landing).
- **Jump / run** (same, 144 throws): the grenade leaves the hand **6 ticks** after the release for every movement,
  and gets exactly **1.25 x the player's velocity** at that moment. Running with a smoke: 245 u/s. Jumping:
  `sv_jump_impulse` 301.99, so 227 u/s up after 6 ticks. Model vs real velocity: 0.00 u/s median. A bot under
  a low ceiling can't jump; then the throw is a standing one (real check catches it).

## Throw spots

- **Published lineup spots are where the game stops a player walking into a wall** (2026-09-27): a bot walking east
  from (1390, 40) by the T spawn trash can stopped at (1422.96, 35.56), 0.9u from CS2Util's trash-can Window smoke
  spot (1422.95, 36.47); walking north it stopped at (1389.38, 70.97), practicalcs2's is (1389.47, 70.97). Neither
  spot is on the nav mesh: nav areas stop short of walls, farther round small props. (Both lineups miss Window in our
  emulation - 466u and 172u off - perhaps changed by a map update; a Steam user reports the first no longer works.)
- A bot walking into open space for 20 ticks at 245 u/s ends up to ~120u away (77u walking, the rest sliding to a
  stop).

## Stand-in grenades (spawned by the plugin)

- A smoke created with `CreateEntityByName` crashes the Windows server on its first think (not fully
  constructed). A flashbang created the same way works; with its fuse moved an hour out and elasticity
  0.45 it flies like a smoke (gravity and bounces matched a drop test; 5 identical spawns landed identically).
- Stand-ins in one batch don't collide with each other, and fly through every player (see below).
- Launched with a real smoke's own release point and velocity, a stand-in lands exactly where that smoke did
  (2026-09-27, 5 throws, 0.00u), so the only difference between the stand-in stage and real throws is the
  throw model's prediction of the launch.

## Grenades and players (2026-09-27, `python -m grenadelab.collisions`)

Five throws traced on an empty map (mid and T spawn: flat, low, into the ground); a bot then stands right on the
path at 13 points (early in the flight, coming down, just after the first bounce, rolling to a stop), and the
landing is compared with the empty map. Throws repeat to 0.00u, so "flew through" means 0.00u.

- A solid **enemy** in the way moves the landing every time (13/13, 24-177u), takes 2 damage, and the game sets
  the grenade's `HasEverHitEnemy`. Smokes that bounced off came within 2.4u of the bot's box.
- **Teammates** of the thrower are not there for its grenades: 13/13 flew through. The thrower itself never
  deflects its own grenade either: three throws that bounce back through the spot land identically (0.00u) with
  the bot staying there or leaving right after the throw.
- `mp_solid_teammates 0` / `mp_solid_enemies 0` only let players walk through each other: an enemy still
  deflects 13/13.
- The smoke's own collision settings play no part (group 16 projectile, `InteractsAs 0x8000020000`,
  `InteractsWith 0x200003001`): re-syncing its collision attribute at spawn or on every tick, the engine's
  `CollisionRulesChanged()` once or every tick, excluding the player/touch/hitbox or team layers, group DEBRIS -
  0/13 each, and walls unchanged. **Retracted:** the earlier "`SetStateChanged(smoke, m_collisionAttribute)` makes
  it fly through players" (one test) had a teammate in the way; it does nothing. It explains the 3 of 640 smokes
  that hurt bots when both teams were used: all were T/CT hits.
- On the bot's side, group DEBRIS or DISSOLVING, `SolidType NONE`, `FSOLID_NOT_SOLID` (each with
  `CollisionRulesChanged()`) and the `DisableCollision` input do nothing (0/13). Two things work (13/13, 0.00u, no
  damage, walls unchanged): `InteractsAs = 0`, or the collision function mask 0, each followed by
  `CollisionRulesChanged()` - without that call `InteractsAs = 0` did nothing (earlier test). It's vtable index 188
  on Windows (ModSharp's gamedata for this build; the plugin checks the function's first bytes before calling it).
- **Stand-ins fly through every player,** teammate or enemy (13/13 each): they have no thrower.
- What the searches do: every bot is on T (the game's own teammate rule, nothing about the bots or smokes is
  changed). Mirage caps a team at 10 (`MaxNumTerrorists`); the plugin raises it and switches CT bots over. A
  thrown smoke that comes within 8u of a non-teammate's box (a human on the other team), or that the game says
  hit an enemy, is reported "collided" and thrown again. Check: 1280 real throws (640, then 640 after a round
  restart), all by T bots: 0 collided, 0 damage.
- After a CS2 update, run `python -m grenadelab.collisions --only solid,solid_teammate`: if teammates start
  deflecting grenades, the real throws are no longer empty-map throws.

## Flashbangs (2026-10-01, `python -m grenadelab.measure_flashes`, server slot2)

- **A thrown flash flies like a smoke** (160 bot throws from 16 spots: standing at 5 pitches, jumping, running,
  run-jumping): our throw model (measured with smokes) gives the game's launch to 0.00 u/s and 0.03u (median; the 7
  outliers were bots that couldn't jump under a ceiling or run into a wall, as with smokes). The game sets elasticity
  0.45 and gravity scale 0.4 (a smoke's), DetonateTime 1.5 s after it appears (`m_flTimeToDetonate` 1.5), and it goes
  off **104 ticks (1.625 s) after appearing**, every one of the 160: the game checks the fuse on its own schedule (a
  0.05 s fuse goes off after 14 ticks).
- **A stand-in flash needs a thrower to report going off:** without one it disappears at the same tick and blinds
  exactly as with one, but the game sends no `flashbang_detonate`. With a T bot parked above the map as its thrower
  (and original thrower) it does; the input `InitializeSpawnFromWorld` changes nothing. A flash spawned by name gets the
  same 1.5 s fuse as a thrown one.
- **Stand-ins go off exactly where real flashes do:** launched with each of the 160 real flashes' release point and
  velocity, given its fuse and bounce, every stand-in went off at the same point (0.00u) after the same flight (paths
  0.000u apart, tick by tick before going off). Our tick count of a stand-in starts one tick before a thrown flash's
  (105 against 104 ticks): a bookkeeping offset, not a different flight.
- **How long the game blinds** (`player_blind`'s `blind_duration`, a victim bot in Window, flashes going off at chosen
  points):
  - **Distance:** in full view, (3000 - distance) / 560 s - 5.24 s at 64u, 4.44 at 512, 2.61 at 1536, to 0.0001 s.
  - **Angle off the view:** steps, as CS:GO's dot-product thresholds - full within 53 degrees, x0.7 to ~72, x0.4 to
    ~101, x0.2 beyond (4.64 / 3.25 / 1.86 / 0.93 s at 400u). Pitch counts the same (60 degrees up: x0.7).
  - Behind a wall: 0. A T victim and a CT victim (the flash's team T): the same, so victims on the throwers' team blind
    like enemies.
  - The pawn's `m_blindUntilTime` is always 1.4 x the event's duration; `m_flFlashDuration` equals it.
  - **The event reports the longer of this flash's blind and what's left of the player's:** a weaker flash going off in
    the same tick after a stronger one reported the stronger one's (3.21 s alone, 5.00 after it). The plugin now undoes
    a victim's blind as soon as a flash's event is recorded (inside the game's flash code, before the next flash):
    then each flash reports its own, whatever goes off before it - 50 others in the same tick, or a stronger one just
    before (re-measured: 5.00 and 3.21 s every time).
  - **A flash a bot threw and a stand-in going off where it did blind alike** (4.9842 / 4.9841 s, 1.0314 / 1.0304 s:
    the victim settles a little differently each time).
- Stand-in flashes: ~258 a second, 1000 at once (smokes ~74-115): they fly only 1.6 s.
- **Flashes going off don't disturb other flashes or bots:** the same 32 lineups thrown by one bot at a time and by 15
  at once (with a victim standing) left the hand within 0.016u at the same velocity, went off within 0.016u and blinded
  the same (unlike HEs, whose blasts push bots and grenades).
- **A bot's run throw used to push its next throw** (found by the HE session, 2026-10-01): its run velocity stayed set
  and moved the bot between the next pin pull and release, so a standing throw left the hand sliding at 147 u/s - 11 of
  the 2,029 real throws of the first flash run; 42 of 64 standing throws thrown right after runs, and 198 of the 44,538
  real throws of two smoke searches (the anchors and fractal runs of 2026-09-28/10-01), had a bot drifting on the ground
  when the grenade appeared. Fixed in StartNext; since then 0 of 24 standing throws slid in a test that threw runs
  first, 0 of 64 in the HE measurements.

## HE grenades (2026-10-01, `python -m grenadelab.measure_he`, CS2 1.41.8.5, server slot1)

- **A thrown HE**: elasticity 0.45, gravity scale 0.4, fuse 1.5 s, damage 99, damage radius 350 - every one of 192
  throws (standing, jumping, running; pitch -45 to 20). It goes off **104 ticks** after it appears (1.625 s: the fuse
  runs out between two of its thinks), every time: 209 of 209. Launched like a smoke: our throw model (measured with
  smokes) predicts it to 0.03u / 0.00 u/s median.
- **Explosions move bots and grenades.** 32 throws thrown 16 at a time with real explosions went off at the same
  place as the same throws alone for only 15 (up to 209u apart); "standing" bots were moving when their HE left the
  hand - pushed by an HE, often their own previous one thrown down at the same spot. So the search's bot throws keep
  HEs from going off: the plugin pushes the fuse out when one appears and reads where it is **103 ticks** after it
  appeared (`fuseTicks`; the spawn callback is a tick later than for stand-ins). 26 of 26, thrown 16 at a time, were
  exactly (0.00u) where the same throws went off alone - one bot waiting for each HE to go off before the next throw.
- **Stand-ins**: a flashbang stand-in with a smoke's 0.45 bounce flies exactly like an HE: launched like one, it is
  exactly where the HE went off 104 ticks after it appeared (26 of 26, 0.00u). An `hegrenade_projectile` created
  by name flies differently (67u off, median): it doesn't get what the game sets when a player throws one.
- **An HE created by name never goes off**: its fuse is set, but it never thinks (8 of 8; with the
  `InitializeSpawnFromWorld` input too). A **blast** is therefore a real HE: a bot far away (800u) throws it, the
  plugin freezes it where it appears (fuse pushed out, held still), then moves it to the blast's point and sets its
  fuse to now - it goes off at its next think (every 0.2 s, ~5 blasts a second) - with enemy bots standing at the
  target's spots, healed and armored before each blast. Blasts one at a time, so every hurt event belongs to one.
- **A blast does what a real HE does**: real HEs thrown with three enemy bots 60-200u away, then blasted at the same
  point with the same enemies: the same damage for 6 of 10, 1-2 HP off for the rest - as much as two identical blasts
  differ.
- **Damage isn't exactly repeatable**: the same blast, same victim (to 0.01u), twice: 70 of 306 differ by 1-5 HP. The
  victim bot looks around; how much of its body the explosion reaches changes with its pose, as a real player's would.
- **Damage by distance** (victim on open floor, HE 2, 40 or 80u above the feet, horizontal distance): with kevlar and
  helmet 56-58 next to it, 50-54 at 50u, 38-40 at 100u, 23-25 at 150u, 12-13 at 200u, 5 at 250u, 2 at 300u, 0 from
  350u; without armor 92-98, 83-89, 64-68, 39-43, 20-22, 9, 3, 0-1. It falls off with the distance to a point ~54u
  above the feet (`he_model.json` falloff, the stand-ins' estimate).
- **Cover isn't a line of sight to a body point**: 97 blasts around victims at corners and walls, sorted by what the
  map's visible geometry says the explosion sees of the victim's feet, chest and head: seeing all three, 53-83
  damage (unarmored); none, 6 of 25 still hurt (up to 75); chest and head only, 7-81. The game traces more of the body,
  and against its own collision geometry. Only the stand-ins' estimate uses line of sight; real checks blast.
- **Players shield each other**: an HE 100/150/200u from a victim did 68/43/22, with another player standing halfway
  51/32/17 (-25%). Each of a target's spots is blasted with one enemy at a time ("one enemy at one of the spots").
- An HE hurts its own thrower (a bot that threw down at its feet lost 47 HP); friendly fire off spares teammates.

## Molotovs (2026-10-05, `python -m grenadelab.measure_molotov`, CS2 1.41.8.5, server slot3)

- **A thrown molotov**: elasticity 0.45, gravity scale 0.4, fuse 2 s (`DetonateTime - SpawnTime`), not an incendiary -
  167 of 167 throws (standing, jumping, running; pitch -45 to 20). Launched like a smoke: our throw model predicts it to
  0.03u / 0.00 u/s median. A T bot can throw an incendiary too (`weapon_incgrenade`: `IsIncGrenade`, inferno type 1).
- **Where it bursts**: on its first touch of a floor (134 of 167, 6-127 ticks after it appeared), or in the air **129
  ticks** after it appeared (33). An air burst lit its fire on the floor below from 8-99u up, none from 148u (the
  heights over the nav mesh's floor); the fire then starts straight below. After a floor burst the fire starts at
  `molotov_detonate`'s point (106 of 134), 15u above it (20: `inferno_surface_offset` is 15) or 2u below it (8).
- **The fire** (`inferno`): up to 16 flames (`inferno_max_flames`), all within 150u of its origin horizontally
  (`inferno_max_range`), and down slopes and steps (up to 184u lower); the first ~13 lit within 53 ticks, the last
  27-443 ticks in. Every flame goes out together **449 ticks** (7.02 s) after the fire appeared, every one of 140 fires.
  The incendiary's: 110u (`inferno_max_range_ct`), lit within 11-47 ticks (`inferno_spread_speed_mult_ct` 10), out
  after **352 ticks** (5.5 s, `inferno_flame_lifetime_incendiary`). `m_nSpreadSeed` was 1632294120 in every fire.
- **The same burst burns the same fire - chaotically.** 16 throws, each thrown five times (16 at a time three times,
  alone once): 13 burned exactly the same fire every time (every flame to 0.01u, lit on the same tick). In the other 3
  the bots' feet differed by 0.01u, their bursts by 0.005-0.07u (the fire's origin by up to 0.01u), and some flames
  landed up to 75u elsewhere; every group of identical fires had identical bursts. Fires burning at the same time don't
  change each other, and players standing in a fire don't change its spread (12 enemy bots: the same fire).
- **A molotov created by name never bursts** (16 of 16, with or without a bot set as its thrower): it flies on until
  the request's 20 s run out, as an HE created by name never goes off. Stand-ins are therefore flashbangs.
- **A flashbang stand-in flies exactly like a molotov until it bursts**: launched with each real molotov's release and
  velocity and the same bounce, 167 of 167 were on the molotov's path to 0.00u, tick for tick (the stand-in's count
  one tick later, as for flashes). With the plugin stopping it at its first touch of a surface within 30 degrees of
  flat (the normal from the velocity before and after the bounce) or at stand-in tick 129 (exactly where the 33 air
  bursts were): 165 of 167 on the molotov's tick, 0.02u from the burst (median), 90% within 7u, the farthest 16u.
- **Whom it hurts** (enemy bots on CT standing in and around 7 fires, hanging still in the air above some flames,
  healed after every hurt): `player_hurt` with weapon `inferno` every 0.2 s (12.81 ticks) from **27 ticks** after the
  fire appeared until it goes out, to every player whose box (32u wide) is within **60.25u** of a lit flame
  horizontally, feet at most **63u** above it: 33 of 2,409 bot-ticks otherwise (one bot hanging 88u above a flame, hurt;
  two others at 68-88u were, one fire with the same flames never). A circle around the feet (79.1u hurt, 79.7u not; but
  77.0-79.3u overlap with more bots) and a square (the larger of |dx| and |dy|) separate worse. Below a flame: not
  measured. 8 health a hit with or without armor, none from the armor; ramping up from 1 for a player who walks in.
- **More than 10 bots on CT**: Mirage caps each team at 10 (`MaxNumCTs` as `MaxNumTerrorists`); the 11th and later
  enemy bots stayed on T and a T molotov never hurt them (friendly fire off). The plugin raises both caps now.
- **Noclip bots** drift away (their own movement) and take no fire damage; bots hanging still are put back every tick
  with normal movement instead.

## Bots

- `bot_stop 1` / `bot_zombie 1` stop walking but not the bot's view or weapon choice: its AI overwrites
  eye angles, look target and active weapon every tick, and bots ignore `use <weapon>`.
- Forcing aim (`EyeAngles`, `V_angle`) and the active weapon in a `CCSPlayerPawnBase::PostThink` pre-hook
  works: throws used exactly the requested angles. Setting `PinPulled` on the held smoke (attack up)
  makes the game throw it.
- With a knife and pistol in its inventory, the bot's AI keeps switching away from the smoke; forcing it back
  re-draws it about once a second, and a smoke mid-draw is thrown up to 43 ticks after the release (the
  player's `NextAttack`). Removing the bot's other weapons fixes it: always 6 ticks, as for a player.
- `bot_add` doesn't raise `bot_quota`, so the bot manager kicks the added bots (reason 39, KICKED) when the
  config's quota is 0. Setting `bot_quota` instead works, but quota bots wait for a human unless
  `bot_join_after_player 0`. A mass kick once left the teams "full" with no players; a map reload fixes it.
- Other players and grenades: see "Grenades and players" above.
- Bots still collide with each other: a bot teleported onto another bot's spot is pushed aside.
- Idle bots must get out of the way: in the first dense run two idle bots next to one spot each kept the other from
  taking the throws there (a deadlock), until the watchdog gave up on the batch, again and again, and the stalled
  throws were saved as misses. Idle bots now wait above the map in noclip; a dead bot frees its spot at once and
  leaves the batch after 10 s dead; bot throws that fail on the server's side are re-thrown individually and, if
  they still fail, count as unknown, not as misses. Re-test: 704 real throws from 16 shared spots, no stall.
- The bots' own AI uses grenades against the other team (`bot_allow_grenades` defaults to on, bots were split into
  T and CT, `mp_buy_anywhere 1`): a player watching the server saw a bot's grenade hit and hurt another bot, and it
  likely caused the 9 bot deaths of the first dense run. Now `bot_allow_grenades 0`, all bots on T, friendly fire
  off; forced throws still work (10/10). Deaths and damage are logged with weapon and position (`GET /events`).
- The server gave at most 19 bots on Mirage with `bot_add` (team/spawn limits); 16 via `bot_quota` is fine.
  One team takes only 10 ("Team is full": the game rules' `MaxNumTerrorists`, from the map's spawn points); with
  it raised, 16 T bots join, and after a round restart all 16 respawn alive on T.
- **Never more than 16 bots** (2026-10-01): a batch asking for 18 (16 throwing, 2 standing in the way on CT) made the
  game restart the round and then kick every bot (reason 39); none joined again until a map reload. 17 worked.
  `Server.MAX_BOTS`.
- Real throws are deterministic: the same bot, same spot, same history repeats to 0.00u.
- **Parked bots drift up** (2026-10-05, CS2 1.41.8.8): in noclip their own AI lifts them ~1050 u/s (no forced input
  touches them), past the world's edge (16384) 15 s after parking, at z 290,000 after a long batch. The plugin now
  puts every parked bot back on its place each tick: 6 bots stayed at z 1945 (park point 1944).
- **Every bot removed leaves its player slot stuck** (2026-10-05): after `bot_quota 0` or `bot_kick`, `status` lists a
  `65535 [NoChan] challenging` entry per bot (6 for 6, still there 30 s later), and they pile up until a map reload.
  They count against the team: with 22 of them, `bot_add_t` said "Team is full" with no players in the game and no
  batch got a bot (on Inferno after an hour of anchors and searching, again on Cache). The likely cause of the "mass
  kick" and 18-bot notes above too. The plugin no longer dismisses idle bots on an empty server; `Server.bot_throw`
  reloads the map once if no bot can join.
- **The last thrower stayed on the map** (2026-10-05): a batch ended without parking its workers, and the one whose
  throw ended it stood on that lineup's spot through the next stand-in stage - a search's spot stage throws from
  there (the Mirage window fractal run's one lineup that "missed even from the spot itself"). Workers are now parked
  when a batch ends.

- A **round restart** (e.g. "game commencing" when bots fill empty teams after a server restart) removes every
  grenade in flight and respawns every bot at a spawn point. Measured after a server restart: a whole chunk of
  150 throws came back "lost", and bots respawned onto T spawn points made other bots teleported onto the same
  spots get stuck, unable to jump (102 of 782 W-tap jumps had no upward speed). The plugin now reports work in
  progress at `round_prestart` as "interrupted" (the client throws it again), treats every bot's real position
  as occupied at batch start, and waits 3 s after a round start and 5 s after adding bots. Re-test: 782/782
  valid, 0 failed jumps.

## Maps (2026-10-05, CS2 1.41.8.8, `python -m grenadelab.maps`)

- **The geometry export's primitives share their mesh's whole vertex buffer**: every primitive's POSITION accessor
  covers all of it, its indices use a range. Read with the whole buffer per primitive, Mirage was 25.8M vertices for
  1.29M triangles and Inferno 884M for 8.6M - its scene cache took all of the Mac's memory. Read by index range:
  Mirage 1.52M vertices, the same triangles corner for corner and the same hits for 200,000 rays, peak 0.50 GB
  (was 1.43); Inferno 8.57M vertices, peak 2.52 GB with both ray-casting scenes; Cache 3.35M triangles, 1.5 GB.
- CS2 Inferno has 7x Mirage's triangles (8.49M vs 1.24M, 799 MB vs 97 MB of glb) - no skybox, LODs or tool meshes to
  speak of, just detail (stone trims, gates, gutters, cables, plants).
- **How high a grenade gets**: a jump-throw straight up leaves at 949 u/s and tops out 1512u above the feet (gravity
  800 x 0.4). Thrown from every nav area, the ones with open sky top out within 0.03u of that on Mirage (1551 of
  2544), Inferno (1383 of 2738) and Cache (1106 of 2209); the highest any got: Mirage 1480, Inferno 1816, Cache 3418
  (Cache's floors are at z 1600-1900). The 24 movement and gravity cvars are the same on all three.
- The first bot batch after a map load is mostly interrupted by the round restart: 315 of 400 anchor walks on
  Inferno, 318 on Cache came back without a stop. Failed walks are now walked again.
- **Stand-ins vs bots on Inferno** (quick plan, the test target at B's CT entrance): of 96 candidates with a stand-in
  hit, the bots' exact-aim repeats hit for 79% (all three or none, every time); Mirage's window runs on the same
  build: 88% (fractal, 553) and 89% (anchors, 229). The bots land over 300u off for 12.5% of Inferno's candidates,
  6-7% of Mirage's: thrown again they agree with themselves. The real check keeps only what the bots confirm (56
  lineups passed). Not the stand-in's flight, as first thought, but its launch - from the nav height - and bots stuck
  in the floor: next section.

## Stand-ins vs bots (2026-10-05, CS2 1.41.8.8, server slot1; Inferno's quick run and Mirage's window fractal and anchors runs of 10-04/05)

- **Launched exactly as a bot's grenade left the hand, a stand-in lands exactly where it does** (0u, the same bounces
  a tick apart) - on every disagreeing candidate tried, 2 on Inferno, 26 Mirage anchors, 31 Mirage fractal. Flight
  and bounces are the same; every disagreement is in the launch.
- **Nav heights aren't the floor.** Of every exact-aim bot throw, the release was 3.47u lower than the model's
  (median, Inferno); for grid spots 3-4u, for anchors 0.04u (bots walked there). A bot put on a spot drops onto the
  floor (or is pushed up out of it); the spot's nav height was 3.15u above where 300 Inferno grid spots' bots came to
  rest (median; from 11.49u above to 5.70u below). The map geometry doesn't say where instead: the floor under the
  32x32 hull from the visible mesh was within 0.1u of the bot's for 43% of Inferno's spots, 72% of Mirage's (clips,
  props without collision). The game does: a bot put there and left to settle (the plugin's settleOnly) - 50 of 52
  spots to 0.01u when settled again, ~30 a second.
- **A bot put into the floor is stuck in it**: its velocity is set, it doesn't move, and it doesn't jump. Moving throws
  where the bot never left its start: Inferno 9 of 114, Mirage fractal 55 of 768 (52 runs that still hit - from 23u
  behind the spot), anchors 6 of 108. Inferno's 4 "failed jumps" (release 16-24u low, 270-330 u/s slow) were these.
- **Thrown again from the settled floor** (stand-ins from there, bots put there, a moving bot's start behind the spot
  settled too) - the same candidates, stand-in vs bot:

  | | bot hits when the stand-in hits | smokes within 10u | over 300u apart |
  |---|---|---|---|
  | Inferno (96), before -> after | 79% -> 97% | 67% -> 97% | 12% -> 1% |
  | Mirage fractal (553) | 88% -> 98% | 75% -> 94% | 7% -> 1% |
  | Mirage anchors (229) | 88% -> 90% | 86% -> 89% | 7% -> 6% |

  ("before": the first exact-aim repeat; 2 Inferno spots and 2 Mirage fractal spots had no bot come to rest.)
  A new Inferno quick run on the test target with it: 95 candidates (96 before), all 3 exact repeats hit for 94% (79%),
  stand-in and bot within 10u 91% (67%), over 300u apart 3% (12%); the bots' release 0.04u from the model's (median;
  3.47u before); 65 lineups passed (56); 8 of 176 spots no bot came to rest on, 2 runs blocked at the start.
- **What still disagrees: the player's own surroundings change the throw**, which the model (open space, a 64u eye)
  doesn't know - the bot is the game here:
  - *Blocked jumps*: the bot rises 1.9u and stops, no upward speed when the smoke leaves the hand (Mirage anchors 6
    jump candidates, Inferno 1) - a ceiling just over head height; a player can't jump there either.
  - *Deflected jumps and run-ups* by walls and slanted surfaces: 85-113 u/s sideways in a standing jump, a run that
    reaches only 15-61 u/s (anchors 10, fractal 7).
  - *A lower eye on slopes*: standing bots' eye 0-7.41u below 63.97 (the view offset, duck amount 0), the same at
    every pitch and facing and after 0.3 or 1.5 s, the same when dropped 8u onto the spot; at most 1.02u on flat floor,
    2.5-7.4u on 6-18 degree slopes. The smoke starts lower by exactly that (forward and sideways the hand is within
    0.01u of the model). 23 of Mirage fractal's 31 remaining disagreements. Not known yet whether a player standing
    there has it too: the plugin now records eyeHeight (and duckAmount) for players' own practice smokes as for bots -
    one throw from `setpos -192 -576 -233.64` (Mirage, a bot's eye 56.56) answers it.
  - *Chaotic throws*: a run-jump 0.03u from the bot's launch lands 70u away (a bounce grazing an edge).
- Render-geometry headroom and the physics mesh export don't explain the lower eye (open sky over the spots; the
  eye-to-hand line blocked for 3 of 15 disagreeing stands and 2 of 135 agreeing ones).

## Speed

- Stand-in throws: a request finishes when its slowest grenade stops (median flight 3.3 s, max ~8 s), so
  throughput depends on how many fly at once. 200 at once: 26/s at real time. 1000: 73/s, server ~60 of 64
  ticks/s. 2500: 84/s but the server drops to 27 ticks/s. 4920: 9 ticks/s. Landings are identical at every
  batch size. The limit is the game simulating the grenades, not the plugin: checking each grenade every
  4th tick instead of every tick left the tick rates unchanged.
- Real bot throws: 16 bots ~5-7/s on distinct spots (0.5/s with one bot); 9/s for 640 throws from 40 spots.

## Infrastructure

- **The grenade preview camera slows the server down** (2026-09-28): with `sv_grenade_trajectory_prac_pipreview 1`, a
  player holding a grenade made single server ticks take 16-20 ms (64 ticks a second allow 15.6), ~47 a minute -
  the game ran in slow motion for them. Turned off: none in the next 20 s. grenadelab.cfg now turns it off.
- **The server must not run below the game's priority** (2026-09-28): the scheduled task started it "below normal"
  (Task Scheduler's default priority 7), the CS2 game on the same PC runs "normal" and used ~4.5 cores. The game
  then showed "slow server tick" warnings and ran in slow motion, although the server needed only ~0.5 cores and its
  log showed few slow ticks. start-server.ps1 now raises the server to high priority; the task runs at normal.
- **Idle bots slow the server once a player is connected** (2026-09-28): 16 bots parked above the map cost nothing on
  an empty server, but with a player on it (even a teammate) their AI kept pushing ticks over budget: 6 slow ticks in
  30 s, none without them. The plugin dismisses bots (bot_quota 0) a minute after the last bot batch while a player
  is connected (only then: removed bots leave stuck player slots, see Bots); the next batch adds them again.

- **CounterStrikeSharp 1.0.375 slowed players' first-person animations** (2026-09-28): drawing and inspecting a weapon
  played in slow motion on our server - with our plugin unloaded too, and not with Metamod removed, nor on a local
  `map de_mirage`. 1.0.376 (released 2026-09-27, same gamedata as ours, native fixes such as passing all four flags
  to `SetPawn`) fixed it. The plugin now builds against 1.0.376; 1.0.375 is backed up on the PC in
  `D:\cs2-server\grenadelab\css-1.0.375-backup`.
- CounterStrikeSharp 1.0.375's `gamedata.json` has stale Windows offsets for CS2 1.41.8.2+
  (`CBaseEntity_Teleport` 163 instead of 165, issue #1442): any teleport crashes the server. Fixed by merging
  the 16 changed entries from master's gamedata.
- awpy 2.0.2 can't read CS2's v36 `.nav` files; `tools/NavDump` (ValveResourceFormat) can.
- Nav area centres can be a few units above the floor; bots placed there drop 0.5-4u.
