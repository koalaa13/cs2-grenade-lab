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
- **Jump / run** (same, 144 throws): the grenade leaves the hand **6 ticks** after the release for every movement,
  and gets exactly **1.25 x the player's velocity** at that moment. Running with a smoke: 245 u/s. Jumping:
  `sv_jump_impulse` 301.99, so 227 u/s up after 6 ticks. Model vs real velocity: 0.00 u/s median. A bot under
  a low ceiling can't jump; then the throw is a standing one (real check catches it).

## Stand-in grenades (spawned by the plugin)

- A smoke created with `CreateEntityByName` crashes the Windows server on its first think (not fully
  constructed). A flashbang created the same way works; with its fuse moved an hour out and elasticity
  0.45 it flies like a smoke (gravity and bounces matched a drop test; 5 identical spawns landed identically).
- Stand-ins in one batch don't collide with each other.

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
- Bots can't be made non-solid to grenades: collision group `DEBRIS` plus `InteractsAs = 0` on the pawn
  still deflected a smoke by 669u. Calling `SetStateChanged(smoke, "CCollisionProperty",
  "m_collisionAttribute")` in the smoke's spawn callback makes it fly through players (0.00u vs no bot),
  with wall bounces unchanged (5 lineups, 0.00u). Why is not understood: the smoke's `InteractsWith`
  (`0x200003001`) never contains the player layers (`0x60000`).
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
- Real throws are deterministic: the same bot, same spot, same history repeats to 0.00u.

- A **round restart** (e.g. "game commencing" when bots fill empty teams after a server restart) removes every
  grenade in flight and respawns every bot at a spawn point. Measured after a server restart: a whole chunk of
  150 throws came back "lost", and bots respawned onto T spawn points made other bots teleported onto the same
  spots get stuck, unable to jump (102 of 782 W-tap jumps had no upward speed). The plugin now reports work in
  progress at `round_prestart` as "interrupted" (the client throws it again), treats every bot's real position
  as occupied at batch start, and waits 3 s after a round start and 5 s after adding bots. Re-test: 782/782
  valid, 0 failed jumps.

## Speed

- Stand-in throws: a request finishes when its slowest grenade stops (median flight 3.3 s, max ~8 s), so
  throughput depends on how many fly at once. 200 at once: 26/s at real time. 1000: 73/s, server ~60 of 64
  ticks/s. 2500: 84/s but the server drops to 27 ticks/s. 4920: 9 ticks/s. Landings are identical at every
  batch size. The limit is the game simulating the grenades, not the plugin: checking each grenade every
  4th tick instead of every tick left the tick rates unchanged.
- Real bot throws: 16 bots ~5-7/s on distinct spots (0.5/s with one bot).

## Infrastructure

- CounterStrikeSharp 1.0.375's `gamedata.json` has stale Windows offsets for CS2 1.41.8.2+
  (`CBaseEntity_Teleport` 163 instead of 165, issue #1442): any teleport crashes the server. Fixed by merging
  the 16 changed entries from master's gamedata.
- awpy 2.0.2 can't read CS2's v36 `.nav` files; `tools/NavDump` (ValveResourceFormat) can.
- Nav area centres can be a few units above the floor; bots placed there drop 0.5-4u.
