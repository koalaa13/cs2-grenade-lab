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
public record BotThrowSpec(float[] Feet, float Pitch, float Yaw, string Movement = "stand", float? Speed = null);

// DeploySeconds: minimum time with the smoke in hand; the throw also waits until the bot stands still.
public record BotThrowBatchRequest(List<BotThrowSpec> Throws, int Bots = 8, float DeploySeconds = 0.3f);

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
// - Bots can't be made non-solid to grenades, but each smoke is made to ignore players at spawn,
//   so bots never block each other's throws. Bots still collide with each other, so two bots
//   never stand on the same spot at once.
public partial class GrenadeLabPlugin
{
    const float ThrowWaitSeconds = 4f;
    // Top running speed with a grenade in hand.
    const float GrenadeRunSpeed = 245f;
    const int MaxBots = 32;
    // Player hull is 32x32x72: closer than this, two bots on one spot push each other away.
    const float SpotClearance = 40f;
    const float SpotHeightClearance = 72f;

    BotBatch? _botBatch;
    readonly List<BotWorker> _workers = [];

    sealed class BotBatch
    {
        public required BotThrowBatchRequest Request { get; init; }
        public required BotThrowResult[] Results { get; init; }
        public required TaskCompletionSource<BotThrowResult[]> Done { get; init; }
        public required List<int> Pending { get; init; }
        public int Remaining;
        // Server time of the last throw started or finished; the watchdog ends a batch stuck longer.
        public float LastProgress;
        // When this batch asked for more bots (-1000: it didn't).
        public float BotsAddedAt = -1000f;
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
        foreach (var flight in flights)
        {
            flight.Result.Status = "interrupted";
            flight.OnDone();
        }
    }

    static string Position(float[]? p) => p is null ? "-" : $"({p[0]:F0},{p[1]:F0},{p[2]:F0})";

    // Called every tick: end a batch that has made no progress for StallSeconds.
    void WatchBatch()
    {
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
        // While set, OnPostThink holds the bot's aim and puts the smoke in its hand.
        public bool Aiming;
        public bool WaitingForProjectile;
        public CBasePlayerWeapon? Smoke;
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
    }

    Task<BotThrowResult[]> BotThrowBatchAsync(BotThrowBatchRequest request)
    {
        var batch = new BotBatch
        {
            Request = request,
            Results = request.Throws.Select(_ => new BotThrowResult()).ToArray(),
            Done = new TaskCompletionSource<BotThrowResult[]>(TaskCreationOptions.RunContinuationsAsynchronously),
            Pending = Enumerable.Range(0, request.Throws.Count).ToList(),
            Remaining = request.Throws.Count,
        };
        _mainThread.Enqueue(() =>
        {
            if (_botBatch != null)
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
            batch.LastProgress = Server.CurrentTime;
            EnsureBots(batch, Math.Clamp(request.Bots, 1, MaxBots), attempt: 0);
        });
        return batch.Done.Task;
    }

    static List<CCSPlayerController> Bots() =>
        Utilities.GetPlayers().Where(p => p is { IsValid: true, IsBot: true }).OrderBy(p => p.Slot).ToList();

    void EnsureBots(BotBatch batch, int count, int attempt)
    {
        if (_botBatch != batch)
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
                // All on one team and no grenades of their own: the bots' AI otherwise attacks the other
                // team's bots with grenades it buys (a player saw one hit another bot mid-run).
                Server.ExecuteCommand("bot_join_team T");
                Server.ExecuteCommand("bot_allow_grenades 0");
                Server.ExecuteCommand("bot_quota_mode normal");
                Server.ExecuteCommand($"bot_quota {count}");
                batch.BotsAddedAt = Server.CurrentTime;
            }
            AddTimer(0.5f, () => EnsureBots(batch, count, attempt + 1));
            return;
        }
        // Stop the bots walking and shooting each other. Aim and weapon are forced in OnPostThink.
        Server.ExecuteCommand("bot_stop 1");
        Server.ExecuteCommand("bot_dont_shoot 1");
        var dead = bots.Take(count).Where(b => !b.PawnIsAlive).ToList();
        if (dead.Count > 0 && attempt < maxAttempts)
        {
            dead.ForEach(b => b.Respawn());
            AddTimer(0.5f, () => EnsureBots(batch, count, attempt + 1));
            return;
        }

        if (Server.CurrentTime - _lastRoundStart < RoundSettleSeconds
            || Server.CurrentTime - batch.BotsAddedAt < BotJoinSettleSeconds)
        {
            AddTimer(0.5f, () => EnsureBots(batch, count, attempt));
            return;
        }

        _workers.Clear();
        // Where each bot really stands counts as taken, so no other bot is teleported onto it.
        _workers.AddRange(bots.Take(count).Where(b => b.PawnIsAlive).Select(b => new BotWorker
        {
            Bot = b,
            Spot = b.PlayerPawn.Value?.AbsOrigin is { } at ? [at.X, at.Y, at.Z] : null,
        }));
        if (_workers.Count == 0)
        {
            FailPending(batch, "no_bot");
            return;
        }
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
        var next = batch.Pending.FindIndex(i => SpotFree(batch.Request.Throws[i].Feet, worker));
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
        worker.Smoke = FindWeapon(bot, "weapon_smokegrenade") ?? bot.GiveNamedItem<CBasePlayerWeapon>("weapon_smokegrenade");
        // With anything else in its inventory the bot's AI keeps switching to it; forcing the smoke
        // back re-draws it about once a second, and a smoke mid-draw is thrown up to 43 ticks late.
        foreach (var other in Weapons(bot).Where(w => w.DesignerName != "weapon_smokegrenade").ToList())
        {
            other.Remove();
        }
        worker.Aiming = true;
        AddTimer(batch.Request.DeploySeconds, () => PullPin(batch, worker, index));
    }

    bool SpotFree(float[] feet, BotWorker worker) =>
        _workers.All(w => w == worker || w.Spot == null
            || MathF.Sqrt(Square(w.Spot[0] - feet[0]) + Square(w.Spot[1] - feet[1])) > SpotClearance
            || MathF.Abs(w.Spot[2] - feet[2]) > SpotHeightClearance);

    static float Square(float x) => x * x;

    // Idle bots wait high above the map with collisions off (noclip), so they never block a spot, can't
    // fall, and can't deadlock: in the dense run two idle bots next to one spot each kept the other from
    // taking the throws there, until the watchdog gave up on the batch - again and again.
    const float ParkX = 0f, ParkY = -800f, ParkZ = 1500f, ParkSpacing = 64f;

    void Park(BotWorker worker)
    {
        if (worker.Parked || worker.Bot.PlayerPawn.Value is not { } pawn)
        {
            return;
        }
        SetMoveType(pawn, MoveType_t.MOVETYPE_NOCLIP);
        var slot = _workers.IndexOf(worker);
        pawn.Teleport(new Vector(ParkX + slot * ParkSpacing, ParkY, ParkZ), new QAngle(0, 0, 0), new Vector(0, 0, 0));
        worker.Spot = null;
        worker.Parked = true;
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
        if (worker.Bot.PlayerPawn.Value is { } pawn && !(StandingStill(pawn) && WeaponReady(pawn)) && check < MaxReadyChecks)
        {
            AddTimer(ReadyCheckSeconds, () => PullPin(batch, worker, index, check + 1));
            return;
        }
        var weapon = worker.Bot.PlayerPawn.Value?.WeaponServices?.ActiveWeapon.Value;
        if (weapon?.DesignerName != "weapon_smokegrenade")
        {
            FailThrow(batch, worker, "no_smoke_in_hand");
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
    void StartMovement(CCSPlayerPawn pawn, BotWorker worker, BotThrowSpec spec)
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
            jumping ? ConVar.Find("sv_jump_impulse")!.GetPrimitiveValue<float>() : 0);
        pawn.Teleport(null, null, velocity);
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
            _workers.ForEach(w => w.Aiming = false);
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
        if (_botBatch is not { } batch)
        {
            return HookResult.Continue;
        }
        var handle = hook.GetParam<CCSPlayerPawnBase>(0).Handle;
        foreach (var worker in _workers)
        {
            if (!worker.Aiming || worker.Bot.PlayerPawn.Value is not { } pawn || pawn.Handle != handle)
            {
                continue;
            }
            var spec = batch.Request.Throws[worker.Throw];
            pawn.EyeAngles.X = pawn.V_angle.X = spec.Pitch;
            pawn.EyeAngles.Y = pawn.V_angle.Y = spec.Yaw;
            pawn.EyeAngles.Z = pawn.V_angle.Z = 0;
            if (worker.Smoke is { IsValid: true } smoke && pawn.WeaponServices is { } weapons)
            {
                weapons.ActiveWeapon.Raw = smoke.EntityHandle.Raw;
            }
            if (worker.WaitingForProjectile && worker.ReleaseTick == 0
                && worker.Smoke?.As<CBaseCSGrenade>() is { ThrowTime: > 0 })
            {
                // The game has started the throw: this is where a player releases the button.
                var result = batch.Results[worker.Throw];
                worker.ReleaseTick = Server.TickCount;
                result.ReleaseDelayTicks = worker.ReleaseTick - worker.PinTick;
                if (pawn.AbsOrigin is { } start)
                {
                    result.StartFeet = [start.X, start.Y, start.Z];
                }
                StartMovement(pawn, worker, spec);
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
        if (entity.DesignerName != "smokegrenade_projectile" || _botBatch is not { } batch)
        {
            return;
        }
        var projectile = entity.As<CBaseCSGrenadeProjectile>();
        // Re-syncing the smoke's collision attribute before its first physics step makes it ignore
        // players. Measured: it flies through a solid bot in its path, and wall bounces are unchanged
        // (5 Window lineups, 0.00u). Why is not fully understood: InteractsWith (0x200003001) never has
        // the player layers (0x60000), so the game presumably adds player collision on the physics side
        // at throw time and the re-sync drops it.
        Utilities.SetStateChanged(projectile, "CCollisionProperty", "m_collisionAttribute");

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
                return;
            }
            var result = batch.Results[worker.Throw];
            worker.WaitingForProjectile = false;
            worker.Aiming = false;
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

            var flight = new ThrowResult();
            _flights.Add(new Flight
            {
                Projectile = projectile,
                Result = flight,
                MaxTicks = 20 * TicksPerSecond,
                OnDone = () =>
                {
                    result.Status = flight.Status;
                    result.Rest = flight.Rest;
                    result.Ticks = flight.Ticks;
                    result.Bounces = flight.Bounces;
                    ThrowFinished(batch);
                },
            });
            // The bot doesn't wait for its smoke to land.
            StartNext(batch, worker);
        });
    }
}
