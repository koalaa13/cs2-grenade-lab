using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Utils;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

// What the game set on a thrown grenade: its bounce factor and gravity, its fuse (DetonateTime after it appeared) and
// an HE's damage and damage radius. Stand-ins and blasts are compared with these.
public record ProjectileInfo(float Elasticity, float GravityScale, float Fuse, float Damage, float DamageRadius)
{
    public static ProjectileInfo Of(CBaseCSGrenadeProjectile p, float spawnTime) =>
        new(p.Elasticity, p.GravityScale, p.DetonateTime - spawnTime, p.Damage, p.DmgRadius);
}

// An enemy standing at Feet, facing Yaw, with Armor (0-100) and a helmet or not, while an HE goes off.
public record VictimSpec(float[] Feet, float Yaw = 0f, int Armor = 100, bool Helmet = true);

public record BlastSpec(float[] Pos, List<VictimSpec> Victims);

// Damage, DamageRadius: an HE's, as the game sets them on a thrown one (BotThrowResult.Projectile); a spawned HE
// doesn't get them. SettleTicks: after victims are moved, wait this long (bots dropped onto the floor 0.5-4u).
public record BlastBatchRequest(List<BlastSpec> Blasts, float Damage, float DamageRadius, int SettleTicks = 4);

public class VictimDamage
{
    // Health and armor the HE took (player_hurt's dmg_health and dmg_armor), over the blast's hurt events.
    public int Health { get; set; }
    public int Armor { get; set; }
    public int Hits { get; set; }
    public bool Killed { get; set; }
    // Where the victim really stood when the HE went off.
    public float[]? Feet { get; set; }
}

public class BlastResult
{
    // "done", or why not: "no_detonation", "no_victim", "no_bot", "busy", "stalled", "interrupted".
    public string Status { get; set; } = "pending";
    public float[]? Detonation { get; set; }
    public List<VictimDamage>? Victims { get; set; }
}

/// <summary>
/// Blasts: an HE goes off at a given point with enemy bots standing at given spots, and the game itself says how much
/// damage each took. A real HE's flight is thrown on an empty map (bot throws, GET /botthrow with "grenade": "he");
/// where it went off is then blasted with the enemies in place, one blast after another.
/// </summary>
// The HE is spawned at the point with its fuse already over, so it goes off at its first think. A spawned HE has no
// damage set (the game sets it when a player throws one): it gets the request's Damage and DamageRadius, read from a
// real thrown HE. Its thrower is a T bot parked above the map, so the game's team rules are those of a real throw.
public partial class GrenadeLabPlugin
{
    // An HE not gone off this long after its fuse ran out: give up on that blast.
    const int DetonateWaitTicks = 64;
    // After the detonation, wait this long for late hurt events.
    const int CollectTicks = 2;
    // A victim moved this far from where it settled (pushed by a blast?) is put back and settles again.
    const float VictimDrift = 1f;
    // A victim still dead after this many ticks of respawning: give up on that blast.
    const int RespawnTicks = 64;

    enum BlastPhase { Bots, Placing, Settling, Exploding, Collecting }

    sealed class BlastBatch
    {
        public required BlastBatchRequest Request { get; init; }
        public required BlastResult[] Results { get; init; }
        public required TaskCompletionSource<BlastResult[]> Done { get; init; }
        public BlastPhase Phase = BlastPhase.Bots;
        public int PhaseTick;
        public int Index;
        public List<CCSPlayerController> Victims = [];
        public CCSPlayerController? Thrower;
        // Where each victim settled (null: not standing anywhere for us).
        public Vec3?[] Settled = [];
        public float[]?[] PlacedAt = [];
        public CBaseCSGrenadeProjectile? Grenade;
        public Vec3? Detonation;
        public VictimDamage[] Damage = [];
        public float LastProgress;
    }

    BlastBatch? _blastBatch;

    void RegisterHeEvents()
    {
        RegisterEventHandler<EventHegrenadeDetonate>((e, _) =>
        {
            var at = new Vec3(e.X, e.Y, e.Z);
            foreach (var flight in _flights.Where(f => f.Detonates && f.Projectile.IsValid && f.Projectile.Index == e.Entityid))
            {
                flight.Detonation = at;
                flight.DetonateTick = Server.TickCount;
            }
            if (_blastBatch is { Grenade: { IsValid: true } grenade } batch && grenade.Index == e.Entityid)
            {
                batch.Detonation = at;
            }
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerHurt>((e, _) =>
        {
            // "hegrenade"; matched loosely, so a differently named weapon can't silently count as no damage.
            if (_blastBatch is { Phase: BlastPhase.Exploding or BlastPhase.Collecting } batch
                && e.Weapon.Contains("hegrenade") && e.Userid is { } victim)
            {
                var j = batch.Victims.FindIndex(v => v.Slot == victim.Slot);
                if (j >= 0 && j < batch.Damage.Length)
                {
                    batch.Damage[j].Health += e.DmgHealth;
                    batch.Damage[j].Armor += e.DmgArmor;
                    batch.Damage[j].Hits++;
                    batch.Damage[j].Killed |= e.Health <= 0;
                }
            }
            return HookResult.Continue;
        });
        RegisterEventHandler<EventRoundPrestart>((_, _) =>
        {
            if (_blastBatch is { } batch)
            {
                LogEvent($"round restart interrupted a blast batch at {batch.Index}/{batch.Results.Length}");
                FinishBlasts(batch, "interrupted");
            }
            return HookResult.Continue;
        });
    }

    Task<BlastResult[]> BlastBatchAsync(BlastBatchRequest request)
    {
        var batch = new BlastBatch
        {
            Request = request,
            Results = request.Blasts.Select(_ => new BlastResult()).ToArray(),
            Done = new TaskCompletionSource<BlastResult[]>(TaskCreationOptions.RunContinuationsAsynchronously),
        };
        _mainThread.Enqueue(() =>
        {
            if (_botBatch != null || _blastBatch != null)
            {
                FinishBlasts(batch, "busy");
                return;
            }
            if (batch.Results.Length == 0)
            {
                batch.Done.SetResult(batch.Results);
                return;
            }
            _blastBatch = batch;
            batch.LastProgress = Server.CurrentTime;
            var victims = request.Blasts.Max(b => b.Victims.Count);
            // One more bot to be the thrower.
            EnsureBots(Math.Clamp(victims + 1, 1, MaxBots), () => _blastBatch == batch, () => StartBlasts(batch),
                () => FinishBlasts(batch, "no_bot"));
        });
        return batch.Done.Task;
    }

    void StartBlasts(BlastBatch batch)
    {
        var alive = Bots().Where(b => b.PawnIsAlive).ToList();
        var victims = batch.Request.Blasts.Max(b => b.Victims.Count);
        if (alive.Count < victims + 1)
        {
            FinishBlasts(batch, "no_bot");
            return;
        }
        batch.Thrower = alive[0];
        batch.Victims = alive.Skip(1).Take(victims).ToList();
        batch.Settled = new Vec3?[victims];
        batch.PlacedAt = new float[]?[victims];
        foreach (var victim in batch.Victims)
        {
            victim.SwitchTeam(CsTeam.CounterTerrorist);
        }
        ParkBystanders(batch.Victims);
        StartPhase(batch, BlastPhase.Placing);
    }

    void StartPhase(BlastBatch batch, BlastPhase phase)
    {
        batch.Phase = phase;
        batch.PhaseTick = Server.TickCount;
    }

    // Called every tick: moves the blast in progress on by one step.
    void AdvanceBlasts()
    {
        if (_blastBatch is not { } batch || batch.Phase == BlastPhase.Bots)
        {
            return;
        }
        if (Server.CurrentTime - batch.LastProgress > StallSeconds)
        {
            LogEvent($"blast batch stalled at {batch.Index}/{batch.Results.Length} in {batch.Phase}");
            FinishBlasts(batch, "stalled");
            return;
        }
        var blast = batch.Request.Blasts[batch.Index];
        var waited = Server.TickCount - batch.PhaseTick;
        switch (batch.Phase)
        {
            case BlastPhase.Placing:
                if (PlaceVictims(batch, blast, waited) is not { } moved)
                {
                    if (waited > RespawnTicks)
                    {
                        NextBlast(batch, "no_victim");
                    }
                    return;
                }
                StartPhase(batch, moved ? BlastPhase.Settling : BlastPhase.Exploding);
                if (!moved)
                {
                    Detonate(batch, blast);
                }
                return;
            case BlastPhase.Settling:
                if (waited < batch.Request.SettleTicks)
                {
                    return;
                }
                for (var j = 0; j < blast.Victims.Count; j++)
                {
                    batch.Settled[j] = batch.Victims[j].PlayerPawn.Value?.AbsOrigin is { } at ? new Vec3(at.X, at.Y, at.Z) : null;
                }
                StartPhase(batch, BlastPhase.Exploding);
                Detonate(batch, blast);
                return;
            case BlastPhase.Exploding:
                if (batch.Detonation != null)
                {
                    StartPhase(batch, BlastPhase.Collecting);
                }
                else if (waited > DetonateWaitTicks)
                {
                    if (batch.Grenade is { IsValid: true } grenade)
                    {
                        grenade.Remove();
                    }
                    NextBlast(batch, "no_detonation");
                }
                return;
            case BlastPhase.Collecting:
                if (waited < CollectTicks)
                {
                    return;
                }
                var result = batch.Results[batch.Index];
                result.Detonation = batch.Detonation is { } d ? [d.X, d.Y, d.Z] : null;
                result.Victims = batch.Damage.ToList();
                NextBlast(batch, "done");
                return;
        }
    }

    // Stand every victim of the blast on its spot, healed and armored; the others go above the map. Returns whether
    // anyone had to be moved (then they settle first), or null while someone is still being respawned.
    bool? PlaceVictims(BlastBatch batch, BlastSpec blast, int waited)
    {
        var moved = false;
        for (var j = 0; j < batch.Victims.Count; j++)
        {
            var bot = batch.Victims[j];
            if (!bot.IsValid)
            {
                return null;
            }
            if (!bot.PawnIsAlive || bot.PlayerPawn.Value is not { } pawn)
            {
                // Every quarter second, as for bot batches' dead bots.
                if (waited % 16 == 0)
                {
                    bot.Respawn();
                }
                batch.Settled[j] = null;
                batch.PlacedAt[j] = null;
                return null;
            }
            if (j >= blast.Victims.Count)
            {
                if (pawn.MoveType != MoveType_t.MOVETYPE_NOCLIP)
                {
                    ParkPawn(pawn, bot.Slot);
                }
                batch.Settled[j] = null;
                batch.PlacedAt[j] = null;
                continue;
            }
            var spec = blast.Victims[j];
            if (bot.TeamNum != (byte)CsTeam.CounterTerrorist)
            {
                bot.SwitchTeam(CsTeam.CounterTerrorist);
            }
            var drifted = batch.Settled[j] is not { } settled || pawn.AbsOrigin is not { } now
                || Vec3.Distance(settled, new Vec3(now.X, now.Y, now.Z)) > VictimDrift;
            if (drifted || batch.PlacedAt[j] is not { } placed || !placed.SequenceEqual(spec.Feet))
            {
                SetMoveType(pawn, MoveType_t.MOVETYPE_WALK);
                pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, spec.Yaw, 0), new Vector(0, 0, 0));
                batch.PlacedAt[j] = spec.Feet;
                moved = true;
            }
            Heal(pawn);
            pawn.ArmorValue = spec.Armor;
            Utilities.SetStateChanged(pawn, "CCSPlayerPawn", "m_ArmorValue");
            if (pawn.ItemServices?.As<CCSPlayer_ItemServices>() is { } items)
            {
                items.HasHelmet = spec.Helmet;
            }
        }
        return moved;
    }

    void Detonate(BlastBatch batch, BlastSpec blast)
    {
        batch.Detonation = null;
        batch.Damage = blast.Victims.Select((_, j) =>
        {
            var at = batch.Victims[j].PlayerPawn.Value?.AbsOrigin;
            return new VictimDamage { Feet = at is null ? null : [at.X, at.Y, at.Z] };
        }).ToArray();
        var grenade = SetOffHe(new Vector(blast.Pos[0], blast.Pos[1], blast.Pos[2]), batch.Request.Damage,
            batch.Request.DamageRadius, batch.Thrower?.PlayerPawn.Value);
        if (grenade == null)
        {
            NextBlast(batch, "no_detonation");
            return;
        }
        batch.Grenade = grenade;
    }

    // An HE at pos, still, its fuse over: it goes off at its first think.
    static CHEGrenadeProjectile? SetOffHe(Vector pos, float damage, float radius, CCSPlayerPawn? thrower)
    {
        var grenade = Utilities.CreateEntityByName<CHEGrenadeProjectile>("hegrenade_projectile");
        if (grenade == null)
        {
            return null;
        }
        var still = new Vector(0, 0, 0);
        grenade.TeamNum = (byte)CsTeam.Terrorist;
        grenade.Teleport(pos, new QAngle(0, 0, 0), still);
        grenade.DispatchSpawn();
        grenade.Teleport(pos, new QAngle(0, 0, 0), still);
        grenade.Damage = damage;
        grenade.DmgRadius = radius;
        if (thrower != null)
        {
            grenade.Thrower.Raw = thrower.EntityHandle.Raw;
            grenade.OriginalThrower.Raw = thrower.EntityHandle.Raw;
        }
        grenade.DetonateTime = Server.CurrentTime;
        return grenade;
    }

    void NextBlast(BlastBatch batch, string status)
    {
        batch.Results[batch.Index].Status = status;
        batch.Grenade = null;
        batch.LastProgress = Server.CurrentTime;
        if (++batch.Index >= batch.Results.Length)
        {
            FinishBlasts(batch, "done");
            return;
        }
        StartPhase(batch, BlastPhase.Placing);
    }

    // End the batch: every blast not done yet gets status; the victims go back above the map.
    void FinishBlasts(BlastBatch batch, string status)
    {
        foreach (var result in batch.Results.Where(r => r.Status == "pending"))
        {
            result.Status = status;
        }
        if (_blastBatch == batch)
        {
            _blastBatch = null;
            foreach (var bot in batch.Victims.Where(b => b.IsValid && b.PawnIsAlive))
            {
                if (bot.PlayerPawn.Value is { } pawn)
                {
                    ParkPawn(pawn, bot.Slot);
                }
            }
            _lastBatchEnd = Server.CurrentTime;
            _botsDismissed = false;
        }
        batch.Done.TrySetResult(batch.Results);
    }
}
