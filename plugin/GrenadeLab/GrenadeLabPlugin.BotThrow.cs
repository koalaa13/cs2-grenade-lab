using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Cvars;
using CounterStrikeSharp.API.Modules.Memory;
using CounterStrikeSharp.API.Modules.Memory.DynamicFunctions;
using CounterStrikeSharp.API.Modules.Utils;

namespace GrenadeLab;

// Movement at the moment the attack button is released (a standing left click otherwise):
//   "jump"    jump and release together (a jump-throw)
//   "run"     running forward along Yaw at full speed, released while passing Feet
//   "runjump" both: running, then jump and release together at Feet
//   "wjump"   a W-tap jump-throw: jump and release while moving forward at only Speed (a quick W tap)
// Speed is the forward speed for "run"/"runjump"/"wjump"; running defaults to full speed.
// Push: a horizontal direction the bot first walks along for a moment from Feet - into a corner or against a wall,
// as a player does to find a spot again - before standing still and throwing from wherever that left it.
// BlastAt (an HE): the throw is a blast - its HE is set off at this point instead of flying (GrenadeLabPlugin.HE.cs),
// and the result says the damage each blocker took (Victims).
public record BotThrowSpec(float[] Feet, float Pitch, float Yaw, string Movement = "stand", float? Speed = null,
    float[]? Push = null, float[]? BlastAt = null);

// DeploySeconds: minimum time with the smoke in hand; the throw also waits until the bot stands still.
// For experiments with players in the grenades' way (by default every other bot waits above the map):
//   Team          throw only with bots of this team ("T" or "CT")
//   Blockers      more bots, made to stand at these spots for the whole batch
//   BlockerPatch  collision changes for the blockers (put back when the batch ends)
//   GrenadePatch  collision changes for every thrown smoke, at its spawn (none by default)
//   HoldThrower   the bot stays where it threw until its smoke has landed, as a player would
//   Trace         report each smoke's path and collision settings
// JumpSpeed, JumpLift: a jumping bot's upward speed at the release (default sv_jump_impulse) and how far it's lifted
// then, so that when the smoke leaves its hand it's in the state a player's jump-throw is taken in (the game stashes a
// player's; a bot's is taken 6 ticks after the release). The client sets them from its throw model.
// SettleOnly: don't throw; report where each bot came to stand (StartFeet, status "settled") - with Push, where the
// game's collision stops a player walking into that corner or wall. SpotClearance: how far apart bots must start
// (a pushed bot moves; two walking into one corner would stop on each other).
// Park: where idle bots wait, above everything a grenade can reach on this map (default: Mirage's).
// Grenade: "smoke", "flash" or "he". Victims: bots standing where the enemies are, looking their way, for the flashes to
// blind (see GrenadeLabPlugin.Flash.cs). With HoldThrower a flash's thrower also keeps looking along its aim until the
// flash goes off, so SelfBlind is what a player who keeps looking gets. An HE is followed until it goes off (status
// "detonated", Rest where) - or, with FuseTicks, kept from going off: Rest is where it is that many ticks after it
// appeared, as for stand-ins. Then HEs thrown together can't move each other (and bots) with their explosions.
// "molotov" or "incgrenade": followed until it bursts and its fire burns out, the fire recorded flame by flame with the
// damage it does to blockers (Fire; GrenadeLabPlugin.Molotov.cs) - or, Burn false, put out at once (only the burst).
public record BotThrowBatchRequest(List<BotThrowSpec> Throws, int Bots = 8, float DeploySeconds = 0.3f,
    string? Team = null, List<BlockerSpec>? Blockers = null, CollisionPatch? BlockerPatch = null,
    CollisionPatch? GrenadePatch = null, bool HoldThrower = false, bool Trace = false, bool SettleOnly = false,
    float SpotClearance = 40f, float? JumpSpeed = null, float JumpLift = 0f, string Grenade = "smoke",
    List<FlashVictimSpec>? Victims = null, int? FuseTicks = null, float[]? Park = null, bool Burn = true);

// Armor (0-100) and Helmet: what the blocker wears, set again before every blast (null: whatever it has). Float: it
// hangs at Feet in the air, put back there every tick (HoldFloating), instead of standing - for measuring how high a
// fire reaches. Not noclip: a noclip bot drifts away (its own movement), and noclip players aren't hurt by fire.
public record BlockerSpec(float[] Feet, float Yaw = 0f, string? Team = null, int? Armor = null, bool Helmet = true,
    bool Float = false);

public class BotThrowResult
{
    // "rest"/"timeout"/"lost" once the smoke was followed, or why no smoke was thrown.
    public string Status { get; set; } = "pending";
    // Which bot threw it: "name (T|CT)".
    public string? Bot { get; set; }
    // Where the bot stood when it released the attack button (before any jump or run moved it).
    public float[]? StartFeet { get; set; }
    // Ticks from pulling the pin until the game started the throw (our stand-in for the button release),
    // and from then until the grenade appeared; plus the bot's velocity at that moment.
    public int ReleaseDelayTicks { get; set; }
    public int EmitDelayTicks { get; set; }
    public float[]? PlayerVelocity { get; set; }
    // Where the bot really stood when it threw (it can settle a little below the requested spot).
    public float[]? Feet { get; set; }
    // What the game itself launched: the smoke's InitialPosition and InitialVelocity.
    public float[]? Release { get; set; }
    public float[]? Velocity { get; set; }
    public float[]? Rest { get; set; }
    public int Ticks { get; set; }
    public int Bounces { get; set; }
    // The grenade as the game made it: its bounce and gravity, and (flashes) its fuse - DetonateTime - SpawnTime, and
    // the flash's own m_flTimeToDetonate - and the ticks from it appearing to going off.
    public float Elasticity { get; set; }
    public float GravityScale { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? Fuse { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? TimeToDetonate { get; set; }
    // As ThrowResult's: ticks from appearing to going off, and to the first point of Path.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? DetonateTicks { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? PathStart { get; set; }
    // Flashes, as ThrowResult's: how long it blinded each victim and the thrower, and the details.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float?[]? Blinds { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? SelfBlind { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<BlindDetail>? BlindDetails { get; set; }
    // HEs: the damage and damage radius the game gave it, and a blast's damage to each blocker, in the request's order.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? Damage { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? DamageRadius { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<VictimDamage>? Victims { get; set; }
    // Molotovs: whether the game made it an incendiary, and its fire (as ThrowResult's).
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public bool? IncGrenade { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public FireRecord? Fire { get; set; }
    // As ThrowResult's: how close the smoke came to another player, and whether the game saw it hit an enemy.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? Nearest { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? NearestPlayer { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public bool? HitEnemy { get; set; }
    // With Trace: the path, and the smoke's collision settings as spawned, after GrenadePatch, and at the end.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<float[]>? Path { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public CollisionState? CollisionAtSpawn { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public CollisionState? CollisionPatched { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public CollisionState? CollisionAtEnd { get; set; }
    // What the game stashed at the release and launched (as for a player's own throws, GET /practice).
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public ThrowRecord? Record { get; set; }
}

/// <summary>
/// Real throws: bots stand at the requested spots, look along the requested angles and throw a
/// smoke with the game's own grenade code. Several bots work through a batch in parallel.
/// </summary>
// What makes it work (all measured, see docs/findings.md):
// - The bots' own AI overwrites view angles and weapon choice every tick, even with bot_stop or
//   bot_zombie. PostThink runs the held weapon's logic after the bot's input for the tick, so aim
//   and weapon are forced there.
// - Marking the smoke's pin as pulled while attack is up makes the game throw it.
// - A grenade flies through its thrower's teammates as if they weren't there, but bounces off enemies
//   (measured, grenadelab/collisions.py), so every bot is on T and no bot can get in the way of another's
//   smoke. Bots still collide with each other, so two bots never stand on the same spot at once.
public partial class GrenadeLabPlugin
{
    const float ThrowWaitSeconds = 4f;
    // Top running speed with a grenade in hand.
    const float GrenadeRunSpeed = 245f;
    const int MaxBots = 32;
    // Player hull is 32x32x72: closer than this (BotThrowBatchRequest.SpotClearance, 40 by default), two bots on one
    // spot push each other away.
    const float SpotHeightClearance = 72f;
    // Walking into a corner or wall (BotThrowSpec.Push): at the running speed with a grenade out, for 20 ticks
    // (0.31 s, up to 77u), then friction stops the bot.
    const int PushTicks = 20;

    BotBatch? _botBatch;
    readonly List<BotWorker> _workers = [];
    // Bots standing in the way for an experiment (BotThrowBatchRequest.Blockers).
    readonly List<(CCSPlayerController Bot, BlockerSpec Spec)> _blockers = [];
    // The blockers as asked for, in order (some may not have been placed): what a blocker's index means to the client.
    List<BlockerSpec> _blockerSpecs = [];

    sealed class BotBatch
    {
        public required BotThrowBatchRequest Request { get; init; }
        public required BotThrowResult[] Results { get; init; }
        public required TaskCompletionSource<BotThrowResult[]> Done { get; init; }
        public required List<int> Pending { get; init; }
        // The grenade the bots hold and the projectile it becomes (Request.Grenade).
        public required string Weapon { get; init; }
        public required string ProjectileName { get; init; }
        public int Remaining;
        // Server time of the last throw started or finished; the watchdog ends a batch stuck longer.
        public float LastProgress;
        // Where each victim stood, read when the batch ends.
        public List<float[]?>? VictimFeet;
    }

    const float StallSeconds = 30f;
    // A bot still dead after this many respawn attempts (0.5 s apart) leaves the batch.
    const int MaxDeadChecks = 20;

    // Recent deaths, team changes and disconnects of players, for GET /events.
    readonly List<string> _events = [];

    void LogEvent(string text)
    {
        _events.Add($"{Server.TickCount} {text}");
        if (_events.Count > 500)
        {
            _events.RemoveAt(0);
        }
    }

    List<string> TakeEvents()
    {
        var events = _events.ToList();
        _events.Clear();
        return events;
    }

    void RegisterBotEvents()
    {
        RegisterEventHandler<EventPlayerDeath>((e, _) =>
        {
            var at = e.Userid?.PlayerPawn.Value?.AbsOrigin;
            LogEvent($"death {e.Userid?.PlayerName} killed by {e.Attacker?.PlayerName ?? "world"} with {e.Weapon}" +
                     (at is null ? "" : $" at ({at.X:F0}, {at.Y:F0}, {at.Z:F0})"));
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerHurt>((e, _) =>
        {
            var at = e.Userid?.PlayerPawn.Value?.AbsOrigin;
            LogEvent($"hurt {e.Userid?.PlayerName} by {e.Attacker?.PlayerName ?? "world"} with {e.Weapon}: -{e.DmgHealth} hp, " +
                     $"{e.Health} left" + (at is null ? "" : $" at ({at.X:F0}, {at.Y:F0}, {at.Z:F0})"));
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerTeam>((e, _) =>
        {
            LogEvent($"team {e.Userid?.PlayerName} {e.Oldteam} -> {e.Team}{(e.Disconnect ? " (disconnect)" : "")}");
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerDisconnect>((e, _) =>
        {
            LogEvent($"disconnect {e.Name} reason {e.Reason}");
            return HookResult.Continue;
        });
        // round_prestart comes before the game removes the grenades, so none is seen as "lost" first.
        RegisterEventHandler<EventRoundPrestart>((_, _) =>
        {
            LogEvent("round prestart");
            InterruptForRoundStart();
            return HookResult.Continue;
        });
        RegisterEventHandler<EventRoundStart>((_, _) =>
        {
            LogEvent("round start");
            _lastRoundStart = Server.CurrentTime;
            return HookResult.Continue;
        });
    }

    // Server time of the last round start; bot batches wait a little after one.
    float _lastRoundStart = -1000f;
    const float RoundSettleSeconds = 3f;
    // After asking for more bots, wait this long: a team going from empty to filled makes the game
    // restart the round ("game commencing"), which would hit the first throws.
    const float BotJoinSettleSeconds = 5f;

    // A round start removes every grenade in flight and respawns the bots at spawn points, so nothing
    // that was in progress can be trusted: report it as "interrupted" (the client throws it again)
    // instead of as a miss. Measured: after a server restart, a whole chunk came back "lost", and bots
    // respawned onto spawn points made others teleported there get stuck and unable to jump.
    void InterruptForRoundStart()
    {
        _lastRoundStart = Server.CurrentTime;
        if (_botBatch is { } batch)
        {
            LogEvent($"round restart interrupted a bot batch with {batch.Remaining} throws unfinished");
            foreach (var result in batch.Results.Where(r => r.Status == "pending"))
            {
                result.Status = "interrupted";
            }
            batch.Pending.Clear();
            batch.Remaining = 0;
            FinishBatch(batch);
        }
        var flights = _flights.ToList();
        _flights.Clear();
        _detonating.Clear();
        foreach (var flight in flights)
        {
            flight.Result.Status = "interrupted";
            flight.OnDone();
        }
    }

    static string Position(float[]? p) => p is null ? "-" : $"({p[0]:F0},{p[1]:F0},{p[2]:F0})";

    // With a player connected, bots are only kept while bot batches need them: their AI kept pushing ticks over budget
    // (6 slow ticks in 30 s, none without them; 2026-09-28). A batch adds them again (EnsureBots). On an empty server
    // they stay (parked, they cost almost nothing): every bot removed - bot_quota 0 or bot_kick - leaves its player
    // slot stuck ("challenging" in status) until a map reload, and enough of them make the team "full": no bot for
    // any batch (2026-10-05: 22 stuck slots after an hour of searching on Inferno and again on Cache).
    const float IdleBotSeconds = 60f;
    float _lastBatchEnd = -1000f;
    bool _botsDismissed;

    // Called every tick: end a batch that has made no progress for StallSeconds; dismiss bots nobody needs.
    void WatchBatch()
    {
        if (_botBatch == null && !_victimThrows && !_botsDismissed && Server.CurrentTime - _lastBatchEnd > IdleBotSeconds
            && Utilities.GetPlayers().Any(p => p is { IsValid: true, IsBot: false, IsHLTV: false }))
        {
            _botsDismissed = true;
            if (Bots().Count > 0)
            {
                LogEvent("no bot batch for a minute: dismissing the bots");
                Server.ExecuteCommand("bot_quota 0");
            }
        }
        if (_botBatch is not { } batch || Server.CurrentTime - batch.LastProgress < StallSeconds)
        {
            return;
        }
        LogEvent($"batch stalled with {batch.Remaining} throws unfinished; waiting spots " +
                 string.Join(" ", batch.Pending.Take(5).Select(i => Position(batch.Request.Throws[i].Feet))) + "; bots " +
                 string.Join(" ", _workers.Select(w => $"{w.Bot.PlayerName}:{(w.Bot.PawnIsAlive ? "alive" : "dead")}@{Position(w.Spot)}#{w.Throw}")));
        foreach (var result in batch.Results.Where(r => r.Status == "pending"))
        {
            result.Status = "stalled";
        }
        batch.Pending.Clear();
        batch.Remaining = 0;
        FinishBatch(batch);
    }

    sealed class BotWorker
    {
        public required CCSPlayerController Bot { get; init; }
        // Index into the batch of the throw this bot is doing, -1 when idle.
        public int Throw = -1;
        // While set, OnPostThink holds the bot's aim and puts the grenade in its hand.
        public bool Aiming;
        public bool WaitingForProjectile;
        public CBasePlayerWeapon? Grenade;
        public int PinTick;
        // When the game started the throw (ThrowTime set): the moment a player releases the button.
        public int ReleaseTick;
        // For "run": the ground velocity kept up (as if holding forward) until the grenade is out.
        public Vector? RunVelocity;
        // Where the bot stands now; other bots keep off it.
        public float[]? Spot;
        // How many times in a row StartNext found this bot dead.
        public int DeadChecks;
        // Waiting above the map in noclip (see Park).
        public bool Parked;
        // Walking into a corner or wall for this many more ticks (BotThrowSpec.Push).
        public int PushTicks;
        public Vector? PushVelocity;
    }

    async Task<(BotThrowResult[] Results, List<float[]?>? Victims)> BotThrowBatchAsync(BotThrowBatchRequest request)
    {
        var names = GrenadeNames(request.Grenade);
        var batch = new BotBatch
        {
            Request = request,
            Results = request.Throws.Select(_ => new BotThrowResult()).ToArray(),
            Done = new TaskCompletionSource<BotThrowResult[]>(TaskCreationOptions.RunContinuationsAsynchronously),
            Pending = Enumerable.Range(0, request.Throws.Count).ToList(),
            Remaining = request.Throws.Count,
            Weapon = names.Weapon,
            ProjectileName = names.Projectile,
        };
        _mainThread.Enqueue(() =>
        {
            if (_botBatch != null || _victimThrows)
            {
                FailPending(batch, "busy");
                return;
            }
            if (batch.Remaining == 0)
            {
                batch.Done.SetResult(batch.Results);
                return;
            }
            _botBatch = batch;
            UsePark(request.Park);
            batch.LastProgress = Server.CurrentTime;
            var count = request.Bots + (request.Blockers?.Count ?? 0) + (request.Victims?.Count ?? 0);
            EnsureBots(Math.Clamp(count, 1, MaxBots), () => _botBatch == batch, () => StartWorkers(batch),
                () => FailPending(batch, "no_bot"));
        });
        var results = await batch.Done.Task;
        return (results, batch.VictimFeet);
    }

    // The weapon a bot holds and the projectile it throws, for BotThrowBatchRequest.Grenade.
    static (string Weapon, string Projectile) GrenadeNames(string grenade) => grenade switch
    {
        "smoke" => ("weapon_smokegrenade", "smokegrenade_projectile"),
        "flash" => ("weapon_flashbang", "flashbang_projectile"),
        "he" => ("weapon_hegrenade", "hegrenade_projectile"),
        "molotov" => ("weapon_molotov", "molotov_projectile"),
        "incgrenade" => ("weapon_incgrenade", "molotov_projectile"),
        _ => throw new ArgumentException($"unknown grenade {grenade}"),
    };

    static List<CCSPlayerController> Bots() =>
        Utilities.GetPlayers().Where(p => p is { IsValid: true, IsBot: true }).OrderBy(p => p.Slot).ToList();

    // When we last asked for more bots (-1000: not yet).
    float _botsAddedAt = -1000f;

    // Get count bots into the game, alive, on T and settled after any round restart, then call ready() - or failed()
    // if none came. Gives up quietly once wanted() is false (the batch was ended meanwhile).
    void EnsureBots(int count, Func<bool> wanted, Action ready, Action failed, int attempt = 0)
    {
        if (!wanted())
        {
            return;
        }
        const int maxAttempts = 20;
        // Added bots show up within half a second. If there are still too few after that, the
        // server won't take more (team/spawn limits: 19 on Mirage), so go on with what we have.
        const int addAttempts = 3;
        var bots = Bots();
        if (bots.Count < count && attempt < addAttempts)
        {
            if (attempt == 0)
            {
                // Ask the game's bot manager for the bots. Adding them with bot_add doesn't raise
                // bot_quota, and the manager kicks everything above the quota (grenadelab.cfg sets 0).
                // Quota bots also wait for a human to join unless bot_join_after_player is off.
                Server.ExecuteCommand("bot_join_after_player 0");
                // No grenades of their own: the bots' AI otherwise attacks the other team's bots with grenades
                // it buys (a player saw one hit another bot mid-run).
                Server.ExecuteCommand("bot_allow_grenades 0");
                RaiseTeamCap();
                Server.ExecuteCommand("bot_join_team T");
                Server.ExecuteCommand("mp_limitteams 0");
                Server.ExecuteCommand("mp_autoteambalance 0");
                Server.ExecuteCommand("bot_quota_mode normal");
                Server.ExecuteCommand($"bot_quota {count}");
                _botsAddedAt = Server.CurrentTime;
                _botsDismissed = false;
            }
            AddTimer(0.5f, () => EnsureBots(count, wanted, ready, failed, attempt + 1));
            return;
        }
        // Stop the bots walking and shooting each other. Aim and weapon are forced in OnPostThink.
        Server.ExecuteCommand("bot_stop 1");
        Server.ExecuteCommand("bot_dont_shoot 1");
        // Bots put on CT earlier (an experiment, or T was full) move over; they stay alive.
        foreach (var bot in bots.Where(b => b.TeamNum != (byte)CsTeam.Terrorist))
        {
            RaiseTeamCap();
            bot.SwitchTeam(CsTeam.Terrorist);
        }
        var dead = bots.Where(b => !b.PawnIsAlive).ToList();
        if (dead.Count > 0 && attempt < maxAttempts)
        {
            dead.ForEach(b => b.Respawn());
            AddTimer(0.5f, () => EnsureBots(count, wanted, ready, failed, attempt + 1));
            return;
        }

        if (Server.CurrentTime - _lastRoundStart < RoundSettleSeconds
            || Server.CurrentTime - _botsAddedAt < BotJoinSettleSeconds)
        {
            AddTimer(0.5f, () => EnsureBots(count, wanted, ready, failed, attempt));
            return;
        }
        if (!bots.Any(b => b.PawnIsAlive))
        {
            failed();
            return;
        }
        ready();
    }

    void StartWorkers(BotBatch batch)
    {
        _workers.Clear();
        _blockers.Clear();
        var request = batch.Request;
        var alive = Bots().Where(b => b.PawnIsAlive).ToList();
        // Where each bot really stands counts as taken, so no other bot is teleported onto it.
        _workers.AddRange(alive.Where(b => OnTeam(b, request.Team)).Take(Math.Clamp(request.Bots, 1, MaxBots)).Select(b => new BotWorker
        {
            Bot = b,
            Spot = b.PlayerPawn.Value?.AbsOrigin is { } at ? [at.X, at.Y, at.Z] : null,
        }));
        if (_workers.Count == 0)
        {
            FailPending(batch, "no_bot");
            return;
        }
        PlaceBlockers(request.Blockers, request.BlockerPatch, _workers.Select(w => w.Bot).ToList());
        PlaceVictims(request.Victims, _workers.Select(w => w.Bot).ToList());
        // Everyone else waits above the map, out of the way of every grenade.
        ParkBystanders(_workers.Select(w => w.Bot).Concat(_blockers.Select(b => b.Bot)).Concat(VictimBots()).ToList());
        foreach (var worker in _workers.ToList())
        {
            StartNext(batch, worker);
        }
    }

    void StartNext(BotBatch batch, BotWorker worker)
    {
        if (_botBatch != batch)
        {
            return;
        }
        worker.Throw = -1;
        worker.Aiming = false;
        worker.WaitingForProjectile = false;
        // A run throw's velocity is kept up until its grenade is out; left set, OnPostThink pushed the bot along the old
        // run between the next pin pull and release, and a standing throw then left the hand at up to 147 u/s
        // (2026-10-01: 42 of 64 standing throws after runs; 198 of 44,538 throws of two smoke searches).
        worker.RunVelocity = null;
        if (worker.Bot is not { IsValid: true } bot)
        {
            _workers.Remove(worker);
            if (_workers.Count == 0)
            {
                FailPending(batch, "bot_lost");
            }
            return;
        }
        if (!bot.PawnIsAlive || bot.PlayerPawn.Value is not { } pawn)
        {
            // A dead bot isn't standing anywhere: free its spot at once. Keeping it blocked stalled every
            // throw at and near that spot until the watchdog gave up on the batch (dense run, 464 throws).
            worker.Spot = null;
            if (++worker.DeadChecks > MaxDeadChecks)
            {
                LogEvent($"{bot.PlayerName} stays dead; dropping it from the batch");
                _workers.Remove(worker);
                if (_workers.Count == 0)
                {
                    FailPending(batch, "bot_lost");
                }
                return;
            }
            bot.Respawn();
            AddTimer(0.5f, () => StartNext(batch, worker));
            return;
        }
        worker.DeadChecks = 0;
        var next = batch.Pending.FindIndex(i => SpotFree(batch.Request.Throws[i].Feet, worker, batch.Request.SpotClearance));
        if (next < 0)
        {
            // Nothing free for this bot now: get it out of the way, then try again shortly.
            Park(worker);
            if (batch.Pending.Count > 0)
            {
                AddTimer(0.1f, () => StartNext(batch, worker));
            }
            return;
        }

        var index = batch.Pending[next];
        batch.Pending.RemoveAt(next);
        batch.LastProgress = Server.CurrentTime;
        var spec = batch.Request.Throws[index];
        worker.Throw = index;
        worker.Spot = spec.Feet;
        // The body only turns (yaw); the aim pitch goes on the eyes (OnPostThink). Giving the body the pitch
        // too leaned the whole bot back or forward, and its hand - where the grenade leaves from - with it.
        SetMoveType(pawn, MoveType_t.MOVETYPE_WALK);
        worker.Parked = false;
        pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, spec.Yaw, 0), new Vector(0, 0, 0));
        worker.PushTicks = 0;
        if (spec.Push is { Length: >= 2 } push && MathF.Sqrt(push[0] * push[0] + push[1] * push[1]) is > 0 and var length)
        {
            worker.PushVelocity = new Vector(push[0] / length * GrenadeRunSpeed, push[1] / length * GrenadeRunSpeed, 0);
            worker.PushTicks = PushTicks;
        }
        worker.Grenade = FindWeapon(bot, batch.Weapon) ?? bot.GiveNamedItem<CBasePlayerWeapon>(batch.Weapon);
        // With anything else in its inventory the bot's AI keeps switching to it; forcing the grenade
        // back re-draws it about once a second, and a smoke mid-draw is thrown up to 43 ticks late.
        foreach (var other in Weapons(bot).Where(w => w.DesignerName != batch.Weapon).ToList())
        {
            other.Remove();
        }
        worker.Aiming = true;
        AddTimer(batch.Request.DeploySeconds, () => PullPin(batch, worker, index));
    }

    bool SpotFree(float[] feet, BotWorker worker, float clearance) =>
        _workers.All(w => w == worker || w.Spot == null
            || MathF.Sqrt(Square(w.Spot[0] - feet[0]) + Square(w.Spot[1] - feet[1])) > clearance
            || MathF.Abs(w.Spot[2] - feet[2]) > SpotHeightClearance);

    static float Square(float x) => x * x;

    // Idle bots wait high above the map with collisions off (noclip), so they never block a spot, can't
    // fall, and can't deadlock: in the dense run two idle bots next to one spot each kept the other from
    // taking the throws there, until the watchdog gave up on the batch - again and again.
    // Where: the request's Park, which the client sends for each map (grenadelab/maps.json), else Mirage's.
    static readonly float[] MiragePark = [0f, -800f, 1500f];
    static float[] _park = MiragePark;
    const float ParkSpacing = 64f;

    static void UsePark(float[]? park) => _park = park is { Length: 3 } ? park : MiragePark;

    void Park(BotWorker worker)
    {
        if (worker.Parked || worker.Bot.PlayerPawn.Value is not { } pawn)
        {
            return;
        }
        ParkPawn(pawn, worker.Bot.Slot);
        worker.Spot = null;
        worker.Parked = true;
    }

    // Each player slot has its own place, so parked bots never touch.
    static void ParkPawn(CCSPlayerPawn pawn, int slot)
    {
        SetMoveType(pawn, MoveType_t.MOVETYPE_NOCLIP);
        pawn.Teleport(ParkSpot(slot), new QAngle(0, 0, 0), new Vector(0, 0, 0));
    }

    static Vector ParkSpot(int slot) => new(_park[0] + slot * ParkSpacing, _park[1], _park[2]);

    // Parked bots don't stay put by themselves: in noclip their AI lifts them ~1050 u/s, past the world's edge (16384)
    // within 15 s and to z 290,000 within minutes. Every tick, each one drifted off its place goes back.
    void HoldParked()
    {
        foreach (var bot in Bots())
        {
            if (bot.PawnIsAlive && bot.PlayerPawn.Value is { MoveType: MoveType_t.MOVETYPE_NOCLIP } pawn
                && pawn.AbsOrigin is { } at)
            {
                var spot = ParkSpot(bot.Slot);
                if (MathF.Abs(at.X - spot.X) + MathF.Abs(at.Y - spot.Y) + MathF.Abs(at.Z - spot.Z) > 1f)
                {
                    pawn.Teleport(spot, null, new Vector(0, 0, 0));
                }
            }
        }
    }

    static bool OnTeam(CCSPlayerController bot, string? team) =>
        team == null || bot.TeamNum == (team == "CT" ? 3 : 2);

    // Mirage has spawn points for 10 players a team, and the game refuses an 11th ("Team is full"): on CT too, so more
    // than 10 enemy blockers left the rest on T (2026-10-05: never hurt by a T molotov, friendly fire being off).
    static void RaiseTeamCap()
    {
        var rules = Utilities.FindAllEntitiesByDesignerName<CCSGameRulesProxy>("cs_gamerules").FirstOrDefault()?.GameRules;
        if (rules != null && rules.MaxNumTerrorists < MaxBots)
        {
            rules.MaxNumTerrorists = MaxBots;
        }
        if (rules != null && rules.MaxNumCTs < MaxBots)
        {
            rules.MaxNumCTs = MaxBots;
        }
    }

    // Stand bots at the given spots (an experiment), taking bots not in `busy`. A blocker asked to be on the
    // other team is switched over (the next batch switches it back).
    void PlaceBlockers(List<BlockerSpec>? specs, CollisionPatch? patch, ICollection<CCSPlayerController> busy)
    {
        _blockerSpecs = specs ?? [];
        foreach (var spec in specs ?? [])
        {
            var free = Bots().Where(b => b.PawnIsAlive && !busy.Contains(b) && _blockers.All(k => k.Bot != b)).ToList();
            var bot = free.FirstOrDefault(b => OnTeam(b, spec.Team)) ?? free.FirstOrDefault();
            if (bot?.PlayerPawn.Value is not { } pawn)
            {
                LogEvent($"no bot left to block at {Position(spec.Feet)}");
                continue;
            }
            if (!OnTeam(bot, spec.Team))
            {
                RaiseTeamCap();
                bot.SwitchTeam(spec.Team == "CT" ? CsTeam.CounterTerrorist : CsTeam.Terrorist);
            }
            SetMoveType(pawn, MoveType_t.MOVETYPE_WALK);
            pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, spec.Yaw, 0), new Vector(0, 0, 0));
            Arm(pawn, spec);
            if (patch != null)
            {
                ApplyPatch(pawn, patch, save: true);
            }
            _blockers.Add((bot, spec));
            _blockersReadyTick = Server.TickCount + BlockerSettleTicks;
        }
    }

    // Blockers get their collision back and go above the map.
    void ReleaseBlockers()
    {
        foreach (var (bot, _) in _blockers)
        {
            if (bot.IsValid && bot.PlayerPawn.Value is { } pawn)
            {
                RestoreCollision(pawn);
                if (bot.PawnIsAlive)
                {
                    ParkPawn(pawn, bot.Slot);
                }
            }
        }
        _blockers.Clear();
    }

    static void SetMoveType(CCSPlayerPawn pawn, MoveType_t type)
    {
        pawn.MoveType = type;
        pawn.ActualMoveType = type;
        Utilities.SetStateChanged(pawn, "CBaseEntity", "m_MoveType");
    }

    const uint OnGround = 1; // FL_ONGROUND
    const float ReadyCheckSeconds = 0.05f;
    const int MaxReadyChecks = 60;

    // Release only once the bot stands still on the ground (it can still be dropping onto a nav-area
    // centre, and a moving player's velocity goes into the grenade) and the smoke is ready to throw.
    void PullPin(BotBatch batch, BotWorker worker, int index, int check = 0)
    {
        if (_botBatch != batch || worker.Throw != index)
        {
            return;
        }
        // A molotov's enemies stand in its fire: each throw waits until they're all alive and on their spots again.
        var blockersReady = !IsMolotov(batch.Request.Grenade) || _blockers.Count == 0 || BlockersReady();
        if (worker.Bot.PlayerPawn.Value is { } pawn
            && (worker.PushTicks > 0 || !(StandingStill(pawn) && WeaponReady(pawn)) || !blockersReady)
            && check < MaxReadyChecks)
        {
            AddTimer(ReadyCheckSeconds, () => PullPin(batch, worker, index, check + 1));
            return;
        }
        if (batch.Request.SettleOnly)
        {
            var settled = batch.Results[index];
            if (worker.Bot.PlayerPawn.Value?.AbsOrigin is { } at)
            {
                settled.StartFeet = [at.X, at.Y, at.Z];
                settled.Status = check < MaxReadyChecks ? "settled" : "moving";
            }
            else
            {
                settled.Status = "bot_lost";
            }
            worker.Aiming = false;
            ThrowFinished(batch);
            StartNext(batch, worker);
            return;
        }
        var weapon = worker.Bot.PlayerPawn.Value?.WeaponServices?.ActiveWeapon.Value;
        if (weapon?.DesignerName != batch.Weapon)
        {
            FailThrow(batch, worker, "no_grenade_in_hand");
            return;
        }
        // With the pin pulled and attack not held, the smoke's own logic starts the throw a tick or two
        // later; the jump or run starts at that moment (OnPostThink), like a player releasing the button.
        var grenade = weapon.As<CBaseCSGrenade>();
        grenade.ThrowStrength = 1f;
        grenade.PinPulled = true;
        worker.PinTick = Server.TickCount;
        worker.ReleaseTick = 0;
        worker.WaitingForProjectile = true;
        AddTimer(ThrowWaitSeconds, () =>
        {
            if (_botBatch == batch && worker.Throw == index && worker.WaitingForProjectile)
            {
                FailThrow(batch, worker, "no_throw");
            }
        });
    }

    // Give the bot the velocity a player would have when releasing: running at full speed along
    // the view direction and/or leaving the ground with a jump. The game adds the player's
    // velocity to the grenade itself, so this is all a jump- or run-throw needs.
    void StartMovement(CCSPlayerPawn pawn, BotWorker worker, BotThrowSpec spec, float? jumpSpeed, float jumpLift)
    {
        worker.RunVelocity = null;
        if (spec.Movement == "stand")
        {
            return;
        }
        var running = spec.Movement is "run" or "runjump" or "wjump";
        var jumping = spec.Movement is "jump" or "runjump" or "wjump";
        var yaw = spec.Yaw * MathF.PI / 180;
        var speed = spec.Speed ?? GrenadeRunSpeed;
        var velocity = new Vector(
            running ? MathF.Cos(yaw) * speed : 0,
            running ? MathF.Sin(yaw) * speed : 0,
            jumping ? jumpSpeed ?? ConVar.Find("sv_jump_impulse")!.GetPrimitiveValue<float>() : 0);
        if (jumping && jumpLift != 0 && pawn.AbsOrigin is { } at)
        {
            pawn.Teleport(new Vector(at.X, at.Y, at.Z + jumpLift), null, velocity);
        }
        else
        {
            pawn.Teleport(null, null, velocity);
        }
        // On the ground friction would slow the bot down; keep it running until the grenade is out.
        // In the air nothing slows it, as for a player.
        worker.RunVelocity = running && !jumping ? velocity : null;
    }

    // A smoke still being drawn can't be thrown before NextAttack; released after that, the grenade
    // leaves the hand 6 ticks later, as for a player (measured; 31-43 ticks when released mid-draw).
    static bool WeaponReady(CCSPlayerPawn pawn) =>
        pawn.WeaponServices?.As<CCSPlayer_WeaponServices>() is { } services && services.NextAttack <= Server.CurrentTime;

    static bool StandingStill(CCSPlayerPawn pawn)
    {
        var v = pawn.AbsVelocity;
        return (pawn.Flags & OnGround) != 0 && v.X * v.X + v.Y * v.Y + v.Z * v.Z < 0.01f;
    }

    void FailThrow(BotBatch batch, BotWorker worker, string status)
    {
        batch.Results[worker.Throw].Status = status;
        ThrowFinished(batch);
        StartNext(batch, worker);
    }

    void FailPending(BotBatch batch, string status)
    {
        foreach (var index in batch.Pending)
        {
            batch.Results[index].Status = status;
        }
        batch.Remaining -= batch.Pending.Count;
        batch.Pending.Clear();
        if (batch.Remaining <= 0)
        {
            FinishBatch(batch);
        }
    }

    void ThrowFinished(BotBatch batch)
    {
        batch.LastProgress = Server.CurrentTime;
        if (--batch.Remaining == 0)
        {
            FinishBatch(batch);
        }
    }

    void FinishBatch(BotBatch batch)
    {
        if (_botBatch == batch)
        {
            _botBatch = null;
            // Every grenade has landed: the bots go back up, as blockers do. The one whose throw ended the batch used
            // to stay where it threw (StartNext stops once the batch is over) - on a lineup's spot, in the way of the
            // stand-ins thrown from there next (a search's spot stage: "missed even from the spot itself").
            foreach (var worker in _workers)
            {
                worker.Aiming = false;
                if (worker.Bot is { IsValid: true, PawnIsAlive: true })
                {
                    Park(worker);
                }
            }
            ReleaseBlockers();
            if (batch.Request.Victims is { Count: > 0 })
            {
                batch.VictimFeet = VictimFeet();
            }
            ReleaseVictims();
            _lastBatchEnd = Server.CurrentTime;
            _botsDismissed = false;
        }
        batch.Done.TrySetResult(batch.Results);
    }

    static IEnumerable<CBasePlayerWeapon> Weapons(CCSPlayerController bot) =>
        bot.PlayerPawn.Value?.WeaponServices?.MyWeapons
            .Select(h => h.Value)
            .Where(w => w is { IsValid: true })
            .Select(w => w!) ?? [];

    static CBasePlayerWeapon? FindWeapon(CCSPlayerController bot, string name) =>
        Weapons(bot).FirstOrDefault(w => w.DesignerName == name);

    void HookBotThink() =>
        VirtualFunctions.CCSPlayerPawnBase_PostThinkFunc.Hook(OnPostThink, HookMode.Pre);

    void UnhookBotThink() =>
        VirtualFunctions.CCSPlayerPawnBase_PostThinkFunc.Unhook(OnPostThink, HookMode.Pre);

    // PostThink runs the held weapon's logic - including the grenade throw - after the bot's own
    // input for this tick has been applied, so aim and weapon set here are what the throw reads.
    HookResult OnPostThink(DynamicHook hook)
    {
        if (_botBatch == null && _victims.Count == 0)
        {
            return HookResult.Continue;
        }
        var handle = hook.GetParam<CCSPlayerPawnBase>(0).Handle;
        if (HoldVictimView(handle) || _botBatch is not { } batch)
        {
            return HookResult.Continue;
        }
        foreach (var worker in _workers)
        {
            if (!worker.Aiming || worker.Bot.PlayerPawn.Value is not { } pawn || pawn.Handle != handle)
            {
                continue;
            }
            var spec = batch.Request.Throws[worker.Throw];
            if (worker.PushTicks > 0 && worker.PushVelocity is { } walk)
            {
                pawn.Teleport(null, null, walk);
                worker.PushTicks--;
            }
            pawn.EyeAngles.X = pawn.V_angle.X = spec.Pitch;
            pawn.EyeAngles.Y = pawn.V_angle.Y = spec.Yaw;
            pawn.EyeAngles.Z = pawn.V_angle.Z = 0;
            if (worker.Grenade is { IsValid: true } grenade && pawn.WeaponServices is { } weapons)
            {
                weapons.ActiveWeapon.Raw = grenade.EntityHandle.Raw;
            }
            if (worker.WaitingForProjectile && worker.ReleaseTick == 0
                && worker.Grenade?.As<CBaseCSGrenade>() is { ThrowTime: > 0 })
            {
                // The game has started the throw: this is where a player releases the button.
                var result = batch.Results[worker.Throw];
                worker.ReleaseTick = Server.TickCount;
                result.ReleaseDelayTicks = worker.ReleaseTick - worker.PinTick;
                if (pawn.AbsOrigin is { } start)
                {
                    result.StartFeet = [start.X, start.Y, start.Z];
                }
                StartMovement(pawn, worker, spec, batch.Request.JumpSpeed, batch.Request.JumpLift);
            }
            else if (worker.WaitingForProjectile && worker.RunVelocity is { } run)
            {
                pawn.Teleport(null, null, run);
            }
            break;
        }
        return HookResult.Continue;
    }

    void OnEntitySpawned(CEntityInstance entity)
    {
        if (entity.DesignerName == "inferno")
        {
            OnInfernoSpawned(entity.As<CInferno>());
            return;
        }
        var smoke = entity.DesignerName == "smokegrenade_projectile";
        if (!smoke && entity.DesignerName is not ("flashbang_projectile" or "hegrenade_projectile" or "molotov_projectile"))
        {
            return;
        }
        var projectile = entity.As<CBaseCSGrenadeProjectile>();
        if (_botBatch is not { } batch)
        {
            if (smoke)
            {
                TrackPlayerSmoke(projectile);
            }
            return;
        }
        // Our stand-ins are flashbang projectiles too; they have no thrower and are told apart below.
        if (entity.DesignerName != batch.ProjectileName)
        {
            if (smoke)
            {
                TrackPlayerSmoke(projectile);
            }
            return;
        }
        var spawnTick = Server.TickCount;
        var trace = batch.Request.Trace;
        var atSpawn = trace ? CollisionState.Of(projectile) : null;
        if (batch.Request.GrenadePatch is { } grenadePatch)
        {
            ApplyPatch(projectile, grenadePatch);
        }
        var patched = trace ? CollisionState.Of(projectile) : null;

        // The launch fields and the thrower are filled in after the spawn callback.
        Server.NextFrame(() =>
        {
            if (!projectile.IsValid || _botBatch != batch || projectile.Thrower.Value is not { } thrower)
            {
                return;
            }
            var worker = _workers.FirstOrDefault(w => w.WaitingForProjectile && w.Bot.PlayerPawn.Value?.Handle == thrower.Handle);
            if (worker == null)
            {
                if (smoke)
                {
                    TrackPlayerSmoke(projectile);
                }
                return;
            }
            var result = batch.Results[worker.Throw];
            var flash = batch.Request.Grenade == "flash";
            var he = batch.Request.Grenade == "he";
            var molotov = IsMolotov(batch.Request.Grenade);
            var hold = batch.Request.HoldThrower;
            worker.WaitingForProjectile = false;
            // A flash's thrower held there keeps looking along its aim until the flash goes off (SelfBlind).
            worker.Aiming = flash && hold;
            result.CollisionAtSpawn = atSpawn;
            result.CollisionPatched = patched;
            result.Bot = $"{worker.Bot.PlayerName} ({(worker.Bot.TeamNum == 2 ? "T" : "CT")})";
            // Read a frame after the spawn callback, so this can be one tick late.
            result.EmitDelayTicks = Server.TickCount - worker.ReleaseTick;
            var v = thrower.AbsVelocity;
            result.PlayerVelocity = [v.X, v.Y, v.Z];
            if (thrower.AbsOrigin is { } feet)
            {
                result.Feet = [feet.X, feet.Y, feet.Z];
            }
            result.Release = [projectile.InitialPosition.X, projectile.InitialPosition.Y, projectile.InitialPosition.Z];
            result.Velocity = [projectile.InitialVelocity.X, projectile.InitialVelocity.Y, projectile.InitialVelocity.Z];
            result.Record = Record(thrower, projectile, worker.Bot.PlayerName, bot: true);
            result.Elasticity = projectile.Elasticity;
            result.GravityScale = projectile.GravityScale;
            if (flash)
            {
                result.Fuse = projectile.DetonateTime - projectile.SpawnTime;
                result.TimeToDetonate = projectile.As<CFlashbangProjectile>().TimeToDetonate;
            }
            // An HE is a blast (set off elsewhere, its damage measured: HE file), or with FuseTicks followed without going
            // off, or followed until it does.
            var blastAt = he ? batch.Request.Throws[worker.Throw].BlastAt : null;
            var fuseTicks = he && blastAt == null ? batch.Request.FuseTicks : null;
            if (he)
            {
                result.Fuse = projectile.DetonateTime - projectile.SpawnTime;
                result.Damage = projectile.Damage;
                result.DamageRadius = projectile.DmgRadius;
            }
            if (fuseTicks != null)
            {
                projectile.DetonateTime = Server.CurrentTime + FrozenFuseSeconds;
            }
            if (molotov)
            {
                result.Fuse = projectile.DetonateTime - projectile.SpawnTime;
                result.IncGrenade = projectile.As<CMolotovProjectile>().IsIncGrenade;
            }

            var flight = new ThrowResult();
            Flight? tracked = null;
            tracked = new Flight
            {
                Projectile = projectile,
                Result = flight,
                MaxTicks = 20 * TicksPerSecond,
                Thrower = thrower.Handle,
                PassesTeam = projectile.TeamNum,
                // A blast goes off among players on purpose.
                HitsPlayers = blastAt == null,
                Patch = batch.Request.GrenadePatch,
                Trace = trace,
                SpawnTick = spawnTick,
                FuseTicks = fuseTicks,
                Molotov = molotov ? new MolotovWatch { Burn = batch.Request.Burn } : null,
                OnDone = () =>
                {
                    result.Status = flight.Status;
                    result.Rest = flight.Rest;
                    result.Ticks = flight.Ticks;
                    result.Bounces = flight.Bounces;
                    result.Nearest = flight.Nearest;
                    result.NearestPlayer = flight.NearestPlayer;
                    result.HitEnemy = flight.HitEnemy;
                    result.Path = flight.Path;
                    result.PathStart = flight.PathStart;
                    result.CollisionAtEnd = flight.CollisionAtEnd;
                    result.DetonateTicks = flight.DetonateTicks;
                    result.Blinds = flight.Blinds;
                    result.SelfBlind = flight.SelfBlind;
                    result.BlindDetails = flight.BlindDetails;
                    result.Victims = tracked!.Victims?.ToList();
                    result.Fire = flight.Fire;
                    if (hold)
                    {
                        StartNext(batch, worker);
                    }
                    ThrowFinished(batch);
                },
            };
            if (flash || (he && blastAt == null && fuseTicks == null))
            {
                TrackDetonation(tracked, projectile);
            }
            _flights.Add(tracked);
            if (blastAt != null)
            {
                QueueBlast(tracked, projectile, blastAt);
            }
            // Unless told to hold, the bot doesn't wait for its smoke to land.
            if (!hold)
            {
                StartNext(batch, worker);
            }
        });
    }
}
