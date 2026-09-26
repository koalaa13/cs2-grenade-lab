using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Entities.Constants;
using CounterStrikeSharp.API.Modules.Memory;
using CounterStrikeSharp.API.Modules.Memory.DynamicFunctions;
using CounterStrikeSharp.API.Modules.Utils;

namespace GrenadeLab;

// A second bot placed at Feet while the first one throws. Solid = false (debris group, no
// player layers) does NOT stop grenades hitting it - measured, kept for the experiment.
public record BlockerSpec(float[] Feet, bool Solid = true);

// GrenadeIgnoresPlayers: the smoke flies through every player, as on an empty server.
public record BotThrowRequest(
    float[] Feet, float Pitch, float Yaw, string Method = "pin", BlockerSpec? Blocker = null, bool GrenadeIgnoresPlayers = false);

public class BotThrowResult
{
    // "rest"/"timeout"/"lost" once the smoke was followed, or why no smoke was thrown.
    public string Status { get; set; } = "pending";
    // What the game itself launched: the smoke's InitialPosition and InitialVelocity.
    public float[]? Release { get; set; }
    public float[]? Velocity { get; set; }
    public float[]? Rest { get; set; }
    public int Ticks { get; set; }
    public int Bounces { get; set; }
    public List<string> Diagnostics { get; } = [];
}

/// <summary>
/// Experiment: a bot really throws a smoke, so the game computes the release point and
/// velocity itself instead of our throw model. One throw at a time, one bot.
/// </summary>
public partial class GrenadeLabPlugin
{
    const ulong InAttack = 1;
    const int AttackHoldTicks = 32;
    // How long a freshly selected grenade needs before its pin can be pulled.
    const float DeploySeconds = 1.5f;
    const float ThrowWaitSeconds = 4f;

    BotThrow? _botThrow;

    sealed class BotThrow
    {
        public required BotThrowRequest Request { get; init; }
        public required TaskCompletionSource<BotThrowResult> Done { get; init; }
        public BotThrowResult Result { get; } = new();
        public ThrowResult Flight { get; } = new();
        public CCSPlayerController? Bot;
        public CCSPlayerController? Blocker;
        public int HoldAttackTicks;
        // Keep re-applying the aim every tick from placement until the smoke is out.
        public bool Aiming;
        public CBasePlayerWeapon? Smoke;
        public bool WaitingForProjectile;
    }

    Task<BotThrowResult> BotThrowAsync(BotThrowRequest request)
    {
        var job = new BotThrow
        {
            Request = request,
            Done = new TaskCompletionSource<BotThrowResult>(TaskCreationOptions.RunContinuationsAsynchronously),
        };
        _mainThread.Enqueue(() =>
        {
            if (_botThrow != null)
            {
                job.Result.Status = "busy";
                job.Done.SetResult(job.Result);
                return;
            }
            _botThrow = job;
            EnsureBots(job, attempt: 0);
        });
        return job.Done.Task;
    }

    void FinishBotThrow(BotThrow job, string status)
    {
        job.Result.Status = status;
        job.Aiming = false;
        if (_botThrow == job)
        {
            _botThrow = null;
        }
        job.Done.TrySetResult(job.Result);
    }

    void EnsureBots(BotThrow job, int attempt)
    {
        var needed = job.Request.Blocker == null ? 1 : 2;
        var bots = Utilities.GetPlayers().Where(p => p is { IsValid: true, IsBot: true }).OrderBy(p => p.Slot).ToList();
        if (attempt > 10)
        {
            FinishBotThrow(job, bots.Count < needed ? "no_bot" : "bot_not_alive");
            return;
        }
        if (bots.Count < needed)
        {
            if (attempt == 0)
            {
                // "normal" keeps bot_quota from kicking the bots we add.
                Server.ExecuteCommand("bot_quota_mode normal");
                for (var i = bots.Count; i < needed; i++)
                {
                    Server.ExecuteCommand("bot_add_t");
                }
            }
            AddTimer(0.5f, () => EnsureBots(job, attempt + 1));
            return;
        }
        // Stop the bots walking. Their view and weapon choice are overridden in OnPostThink.
        Server.ExecuteCommand("bot_stop 1");
        var dead = bots.Take(needed).Where(b => !b.PawnIsAlive).ToList();
        if (dead.Count > 0)
        {
            dead.ForEach(b => b.Respawn());
            AddTimer(0.5f, () => EnsureBots(job, attempt + 1));
            return;
        }
        job.Bot = bots[0];
        job.Blocker = needed > 1 ? bots[1] : null;
        PrepareBot(job);
    }

    void PrepareBot(BotThrow job)
    {
        PlaceBot(job);
        if (job.Blocker?.PlayerPawn.Value is { } blocker && job.Request.Blocker is { } spec)
        {
            blocker.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, 0, 0), new Vector(0, 0, 0));
            SetSolid(blocker, spec.Solid);
        }
        var bot = job.Bot!;
        if (ActiveWeaponName(bot) != "weapon_smokegrenade")
        {
            var smoke = FindWeapon(bot, "weapon_smokegrenade") ?? bot.GiveNamedItem<CBasePlayerWeapon>("weapon_smokegrenade");
            // Bots ignore "use <weapon>" client commands, so switch by setting the active weapon directly.
            if (smoke != null && bot.PlayerPawn.Value?.WeaponServices is { } weapons)
            {
                weapons.ActiveWeapon.Raw = smoke.EntityHandle.Raw;
            }
        }
        job.Result.Diagnostics.Add($"weapons: {string.Join(", ", Weapons(bot).Select(w => w.DesignerName))}");
        job.Smoke = FindWeapon(bot, "weapon_smokegrenade");
        job.Aiming = true;
        AddTimer(DeploySeconds, () => TriggerThrow(job));
    }

    static IEnumerable<CBasePlayerWeapon> Weapons(CCSPlayerController bot) =>
        bot.PlayerPawn.Value?.WeaponServices?.MyWeapons
            .Select(h => h.Value)
            .Where(w => w is { IsValid: true })
            .Select(w => w!) ?? [];

    static CBasePlayerWeapon? FindWeapon(CCSPlayerController bot, string name) =>
        Weapons(bot).FirstOrDefault(w => w.DesignerName == name);

    void PlaceBot(BotThrow job)
    {
        var pawn = job.Bot!.PlayerPawn.Value!;
        var r = job.Request;
        pawn.Teleport(new Vector(r.Feet[0], r.Feet[1], r.Feet[2]), new QAngle(r.Pitch, r.Yaw, 0), new Vector(0, 0, 0));
        AimBot(pawn, r);
    }

    // Writing EyeAngles alone doesn't stick: every tick the bot steers its view towards its
    // own look target (LookPitch/LookYaw). So point the look target at our angles too.
    static void AimBot(CCSPlayerPawn pawn, BotThrowRequest r)
    {
        pawn.EyeAngles.X = r.Pitch;
        pawn.EyeAngles.Y = r.Yaw;
        pawn.EyeAngles.Z = 0;
        if (pawn.Bot is { } ai)
        {
            ai.LookPitch = r.Pitch;
            ai.LookYaw = r.Yaw;
            ai.LookPitchVel = 0;
            ai.LookYawVel = 0;
            ai.AimError.X = 0;
            ai.AimError.Y = 0;
            ai.AimError.Z = 0;
            ai.InhibitLookAroundTimestamp = Server.CurrentTime + 60;
        }
    }

    void HookBotThink() =>
        VirtualFunctions.CCSPlayerPawnBase_PostThinkFunc.Hook(OnPostThink, HookMode.Pre);

    void UnhookBotThink() =>
        VirtualFunctions.CCSPlayerPawnBase_PostThinkFunc.Unhook(OnPostThink, HookMode.Pre);

    // Angles written from OnTick get overwritten by the bot's own input before its weapon
    // runs. PostThink runs the held weapon's logic - including the grenade throw - after
    // that input has been applied, so aim and weapon set here are what the throw reads.
    HookResult OnPostThink(DynamicHook hook)
    {
        if (_botThrow is not { Aiming: true, Bot: { IsValid: true } bot } job)
        {
            return HookResult.Continue;
        }
        var pawn = bot.PlayerPawn.Value;
        if (pawn == null || hook.GetParam<CCSPlayerPawnBase>(0).Handle != pawn.Handle)
        {
            return HookResult.Continue;
        }
        AimBot(pawn, job.Request);
        pawn.V_angle.X = job.Request.Pitch;
        pawn.V_angle.Y = job.Request.Yaw;
        if (job.Smoke is { IsValid: true } smoke && pawn.WeaponServices is { } weapons)
        {
            weapons.ActiveWeapon.Raw = smoke.EntityHandle.Raw;
        }
        return HookResult.Continue;
    }

    // Each pawn's collision groups before we first touched them, to put back for "solid".
    readonly Dictionary<nint, (byte Group, byte AttributeGroup, ulong InteractsAs)> _originalCollision = [];

    // Debris group + no player layers. Grenades still hit the pawn (measured), so this is
    // only useful for the experiment; GrenadeIgnoresPlayers is what works.
    void SetSolid(CCSPlayerPawn pawn, bool solid)
    {
        if (!_originalCollision.TryGetValue(pawn.Handle, out var original))
        {
            original = (pawn.Collision.CollisionGroup, pawn.Collision.CollisionAttribute.CollisionGroup, pawn.Collision.CollisionAttribute.InteractsAs);
            _originalCollision[pawn.Handle] = original;
        }
        var debris = (byte)CollisionGroup.COLLISION_GROUP_DEBRIS;
        pawn.Collision.CollisionGroup = solid ? original.Group : debris;
        pawn.Collision.CollisionAttribute.CollisionGroup = solid ? original.AttributeGroup : debris;
        // The group alone made no difference to grenades; they test these layer bits.
        pawn.Collision.CollisionAttribute.InteractsAs = solid ? original.InteractsAs : 0;
        Utilities.SetStateChanged(pawn, "CCollisionProperty", "m_CollisionGroup");
        Utilities.SetStateChanged(pawn, "CCollisionProperty", "m_collisionAttribute");
    }

    static string ActiveWeaponName(CCSPlayerController bot) =>
        bot.PlayerPawn.Value?.WeaponServices?.ActiveWeapon.Value?.DesignerName ?? "none";

    void TriggerThrow(BotThrow job)
    {
        if (_botThrow != job)
        {
            return;
        }
        if (job.Bot is not { IsValid: true, PawnIsAlive: true } bot)
        {
            FinishBotThrow(job, "bot_lost");
            return;
        }
        PlaceBot(job);
        var weapon = bot.PlayerPawn.Value!.WeaponServices?.ActiveWeapon.Value;
        job.Result.Diagnostics.Add($"active weapon: {weapon?.DesignerName ?? "none"}");
        if (job.Blocker?.PlayerPawn.Value is { AbsOrigin: { } b } blocker)
        {
            job.Result.Diagnostics.Add(
                $"blocker: feet ({b.X:F1}, {b.Y:F1}, {b.Z:F1}), collision group {blocker.Collision.CollisionGroup}/" +
                $"{blocker.Collision.CollisionAttribute.CollisionGroup}, interacts as {blocker.Collision.CollisionAttribute.InteractsAs:X}");
        }
        if (weapon?.DesignerName != "weapon_smokegrenade")
        {
            FinishBotThrow(job, "no_smoke_in_hand");
            return;
        }

        job.WaitingForProjectile = true;
        if (job.Request.Method == "pin")
        {
            // With the pin pulled and attack not held, the grenade's own logic throws it.
            var grenade = weapon.As<CBaseCSGrenade>();
            grenade.ThrowStrength = 1f;
            grenade.PinPulled = true;
        }
        else
        {
            job.HoldAttackTicks = AttackHoldTicks;
        }

        AddTimer(ThrowWaitSeconds, () =>
        {
            if (_botThrow != job || !job.WaitingForProjectile)
            {
                return;
            }
            var grenade = bot.PlayerPawn.Value?.WeaponServices?.ActiveWeapon.Value?.As<CBaseCSGrenade>();
            job.Result.Diagnostics.Add(
                $"after {ThrowWaitSeconds}s: weapon {ActiveWeaponName(bot)}, pin pulled {grenade?.PinPulled}, " +
                $"throw time {grenade?.ThrowTime}, now {Server.CurrentTime}");
            ReleaseButtons(bot);
            FinishBotThrow(job, "no_throw");
        });
    }

    // Runs every tick: keeps the aim pinned and, for the "buttons" method, holds attack.
    void DriveBot()
    {
        if (_botThrow is not { Aiming: true, Bot: { IsValid: true } bot } job)
        {
            return;
        }
        var pawn = bot.PlayerPawn.Value;
        if (pawn?.MovementServices == null)
        {
            return;
        }
        AimBot(pawn, job.Request);
        if (job.WaitingForProjectile && job.Request.Method == "buttons")
        {
            pawn.MovementServices.Buttons.ButtonStates[0] = job.HoldAttackTicks > 0 ? InAttack : 0;
            if (job.HoldAttackTicks > 0)
            {
                job.HoldAttackTicks--;
            }
        }
    }

    static void ReleaseButtons(CCSPlayerController bot)
    {
        if (bot.PlayerPawn.Value?.MovementServices is { } movement)
        {
            movement.Buttons.ButtonStates[0] = 0;
        }
    }

    void OnEntitySpawned(CEntityInstance entity)
    {
        if (entity.DesignerName != "smokegrenade_projectile" || _botThrow is not { WaitingForProjectile: true } job)
        {
            return;
        }
        var projectile = entity.As<CBaseCSGrenadeProjectile>();
        if (job.Request.GrenadeIgnoresPlayers)
        {
            // Re-syncing the smoke's collision attribute (before its first physics step) makes
            // it ignore players. Measured: it flies through a solid bot in its path, and wall
            // bounces are unchanged (5 Window lineups, 0.00u). Why is not fully understood: the
            // attribute's InteractsWith (0x200003001) never has the player layers (0x60000), so
            // the game presumably adds player collision on the physics side at throw time and
            // the re-sync drops it.
            Utilities.SetStateChanged(projectile, "CCollisionProperty", "m_collisionAttribute");
        }
        // The launch fields are filled in after the spawn callback.
        Server.NextFrame(() =>
        {
            if (!projectile.IsValid || _botThrow != job || !job.WaitingForProjectile)
            {
                return;
            }
            job.WaitingForProjectile = false;
            job.Aiming = false;
            ReleaseButtons(job.Bot!);
            job.Result.Release = [projectile.InitialPosition.X, projectile.InitialPosition.Y, projectile.InitialPosition.Z];
            job.Result.Velocity = [projectile.InitialVelocity.X, projectile.InitialVelocity.Y, projectile.InitialVelocity.Z];
            var pawn = job.Bot!.PlayerPawn.Value;
            if (pawn?.AbsOrigin is { } feet)
            {
                job.Result.Diagnostics.Add(
                    $"bot at throw: feet ({feet.X:F2}, {feet.Y:F2}, {feet.Z:F2}), eye angles ({pawn.EyeAngles.X:F2}, {pawn.EyeAngles.Y:F2})");
            }
            _flights.Add(new Flight
            {
                Projectile = projectile,
                Result = job.Flight,
                MaxTicks = 20 * TicksPerSecond,
                OnDone = () =>
                {
                    job.Result.Rest = job.Flight.Rest;
                    job.Result.Ticks = job.Flight.Ticks;
                    job.Result.Bounces = job.Flight.Bounces;
                    FinishBotThrow(job, job.Flight.Status);
                },
            });
        });
    }
}
