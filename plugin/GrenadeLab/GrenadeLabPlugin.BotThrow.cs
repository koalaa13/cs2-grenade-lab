using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Memory;
using CounterStrikeSharp.API.Modules.Memory.DynamicFunctions;
using CounterStrikeSharp.API.Modules.Utils;

namespace GrenadeLab;

public record BotThrowSpec(float[] Feet, float Pitch, float Yaw);

// DeploySeconds: minimum time with the smoke in hand; the throw also waits until the bot stands still.
public record BotThrowBatchRequest(List<BotThrowSpec> Throws, int Bots = 8, float DeploySeconds = 0.3f);

public class BotThrowResult
{
    // "rest"/"timeout"/"lost" once the smoke was followed, or why no smoke was thrown.
    public string Status { get; set; } = "pending";
    // Which bot threw it: "name (T|CT)".
    public string? Bot { get; set; }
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
        // Where the bot stands now; other bots keep off it.
        public float[]? Spot;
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
                // "normal" keeps bot_quota from kicking the bots we add.
                Server.ExecuteCommand("bot_quota_mode normal");
                for (var i = bots.Count; i < count; i++)
                {
                    Server.ExecuteCommand(i % 2 == 0 ? "bot_add_t" : "bot_add_ct");
                }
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

        _workers.Clear();
        _workers.AddRange(bots.Take(count).Where(b => b.PawnIsAlive).Select(b => new BotWorker { Bot = b }));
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
        if (worker.Bot is not { IsValid: true, PawnIsAlive: true } bot || bot.PlayerPawn.Value is not { } pawn)
        {
            _workers.Remove(worker);
            if (_workers.Count == 0)
            {
                FailPending(batch, "bot_lost");
            }
            return;
        }
        var next = batch.Pending.FindIndex(i => SpotFree(batch.Request.Throws[i].Feet, worker));
        if (next < 0)
        {
            // Everything left is on a spot another bot is standing on; try again shortly.
            if (batch.Pending.Count > 0)
            {
                AddTimer(0.1f, () => StartNext(batch, worker));
            }
            return;
        }

        var index = batch.Pending[next];
        batch.Pending.RemoveAt(next);
        var spec = batch.Request.Throws[index];
        worker.Throw = index;
        worker.Spot = spec.Feet;
        pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(spec.Pitch, spec.Yaw, 0), new Vector(0, 0, 0));
        worker.Smoke = FindWeapon(bot, "weapon_smokegrenade") ?? bot.GiveNamedItem<CBasePlayerWeapon>("weapon_smokegrenade");
        worker.Aiming = true;
        AddTimer(batch.Request.DeploySeconds, () => PullPin(batch, worker, index));
    }

    bool SpotFree(float[] feet, BotWorker worker) =>
        _workers.All(w => w == worker || w.Spot == null
            || MathF.Sqrt(Square(w.Spot[0] - feet[0]) + Square(w.Spot[1] - feet[1])) > SpotClearance
            || MathF.Abs(w.Spot[2] - feet[2]) > SpotHeightClearance);

    static float Square(float x) => x * x;

    const uint OnGround = 1; // FL_ONGROUND
    const float ReadyCheckSeconds = 0.05f;
    const int MaxReadyChecks = 60;

    // A bot teleported onto a nav-area centre can still be dropping onto the floor, and throwing
    // while moving adds the player's velocity to the grenade (measured: after a 0.3-1.0 s wait,
    // a third of 64 throws landed elsewhere). So only throw standing still on the ground.
    void PullPin(BotBatch batch, BotWorker worker, int index, int check = 0)
    {
        if (_botBatch != batch || worker.Throw != index)
        {
            return;
        }
        if (worker.Bot.PlayerPawn.Value is { } pawn && !StandingStill(pawn) && check < MaxReadyChecks)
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
        // With the pin pulled and attack not held, the smoke's own logic throws it.
        var grenade = weapon.As<CBaseCSGrenade>();
        grenade.ThrowStrength = 1f;
        grenade.PinPulled = true;
        worker.WaitingForProjectile = true;
        AddTimer(ThrowWaitSeconds, () =>
        {
            if (_botBatch == batch && worker.Throw == index && worker.WaitingForProjectile)
            {
                FailThrow(batch, worker, "no_throw");
            }
        });
    }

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
