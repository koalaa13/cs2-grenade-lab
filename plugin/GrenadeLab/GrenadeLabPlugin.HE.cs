using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Utils;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

// The damage a blast did to one of the batch's blockers (the enemies standing at the target's spots).
public class VictimDamage
{
    // Health and armor taken (player_hurt's dmg_health and dmg_armor), over the blast's hurt events.
    public int Health { get; set; }
    public int Armor { get; set; }
    public int Hits { get; set; }
    public bool Killed { get; set; }
    // Where the victim stood when the HE went off.
    public float[]? Feet { get; set; }
}

/// <summary>
/// HEs: followed until they go off (or, with FuseTicks, kept from going off and read where they would have), and
/// blasts - an HE set off at a given point with enemies (the batch's blockers) standing around, and the damage the game
/// did to each.
/// </summary>
// A blast is a real thrown HE (BotThrowSpec.BlastAt): an HE created by name never goes off (it never thinks: 16/16
// blasts, with or without the InitializeSpawnFromWorld input, 2026-10-01), while a thrown one has everything the game
// sets when a player throws it. When it appears it is frozen where it is (its fuse pushed out, held still); then, one
// blast at a time, it is moved to its point, the blockers are healed and armored, and its fuse is set to now: it goes
// off at its next think, and every HE hurt event until then is its damage. One at a time, so no blast hurts a victim
// another blast already hurt.
public partial class GrenadeLabPlugin
{
    // A frozen HE: this long before its fuse would run out.
    const float FrozenFuseSeconds = 3600f;
    // An armed blast not gone off by then is given up (thinks come every 0.2 s).
    const int ArmedWaitTicks = 64;
    // Blockers moved back onto their spot settle this long before the next blast.
    const int BlockerSettleTicks = 4;
    // A blocker this far from its spot (horizontally) is put back.
    const float BlockerDrift = 1f;

    // Blasts frozen and waiting their turn, and the one going off now.
    readonly List<Flight> _blastQueue = [];
    Flight? _armed;
    int _armedTick;
    // Server tick from which every blocker stands settled on its spot.
    int _blockersReadyTick;

    void RegisterHeEvents()
    {
        RegisterEventHandler<EventHegrenadeDetonate>((e, _) =>
        {
            if (_detonating.TryGetValue((uint)e.Entityid, out var flight) && flight.Detonation == null)
            {
                flight.Detonation = new Vec3(e.X, e.Y, e.Z);
                flight.DetonateTick = Server.TickCount;
            }
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerHurt>((e, _) =>
        {
            // "hegrenade"; matched loosely, so a differently named weapon can't silently count as no damage.
            if (_armed is { Victims: { } victims } && e.Weapon.Contains("hegrenade") && e.Userid is { } victim)
            {
                var j = _blockers.FindIndex(b => b.Bot.Slot == victim.Slot);
                if (j >= 0 && j < victims.Length)
                {
                    victims[j].Health += e.DmgHealth;
                    victims[j].Armor += e.DmgArmor;
                    victims[j].Hits++;
                    victims[j].Killed |= e.Health <= 0;
                }
            }
            return HookResult.Continue;
        });
    }

    // A thrown HE that is a blast: freeze it where it appeared until its turn.
    void QueueBlast(Flight flight, CBaseCSGrenadeProjectile projectile, float[] at)
    {
        projectile.DetonateTime = Server.CurrentTime + FrozenFuseSeconds;
        flight.Pin = projectile.AbsOrigin is { } o ? new Vec3(o.X, o.Y, o.Z) : null;
        flight.BlastAt = new Vec3(at[0], at[1], at[2]);
        TrackDetonation(flight, projectile);
        _blastQueue.Add(flight);
    }

    // Called every tick: hold frozen and armed HEs still, end an armed blast that won't go off, and set off the next
    // one once the blockers stand ready.
    void AdvanceBlasts()
    {
        _blastQueue.RemoveAll(f => !f.Projectile.IsValid || !_flights.Contains(f));
        foreach (var flight in _blastQueue.Append(_armed).OfType<Flight>().Where(f => f.Pin != null && f.Projectile.IsValid))
        {
            var p = flight.Pin!.Value;
            flight.Projectile.Teleport(new Vector(p.X, p.Y, p.Z), null, new Vector(0, 0, 0));
        }
        if (_armed is { } armed)
        {
            if (!_flights.Contains(armed))
            {
                _armed = null;  // gone off and finished (AdvanceFlights), or ended with its batch
            }
            else if (armed.Detonation == null && Server.TickCount - _armedTick > ArmedWaitTicks)
            {
                LogEvent($"a blast at {Position(Of(armed.BlastAt))} didn't go off");
                armed.EndStatus = "no_detonation";
            }
            return;
        }
        if (_blastQueue.Count == 0 || !BlockersReady())
        {
            return;
        }
        var next = _blastQueue[0];
        _blastQueue.RemoveAt(0);
        foreach (var (bot, spec) in _blockers)
        {
            if (bot.PlayerPawn.Value is { } pawn)
            {
                Arm(pawn, spec);
            }
        }
        next.Victims = _blockers.Select(b => new VictimDamage
        {
            Feet = b.Bot.PlayerPawn.Value?.AbsOrigin is { } at ? [at.X, at.Y, at.Z] : null,
        }).ToArray();
        next.Pin = next.BlastAt;
        var to = next.BlastAt!.Value;
        next.Projectile.Teleport(new Vector(to.X, to.Y, to.Z), null, new Vector(0, 0, 0));
        next.Projectile.DetonateTime = Server.CurrentTime;
        _armed = next;
        _armedTick = Server.TickCount;
    }

    // Every blocker alive and settled on its spot; one that died is respawned, one that was moved (or respawned
    // elsewhere) is put back, and both settle again first.
    bool BlockersReady()
    {
        var ready = true;
        foreach (var (bot, spec) in _blockers)
        {
            if (!bot.IsValid)
            {
                continue;
            }
            if (!bot.PawnIsAlive || bot.PlayerPawn.Value is not { } pawn)
            {
                if (Server.TickCount % 16 == 0)
                {
                    bot.Respawn();
                }
                ready = false;
                continue;
            }
            if (pawn.AbsOrigin is { } at && !spec.Float
                && MathF.Sqrt(Square(at.X - spec.Feet[0]) + Square(at.Y - spec.Feet[1])) > BlockerDrift)
            {
                SetMoveType(pawn, MoveType_t.MOVETYPE_WALK);
                pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, spec.Yaw, 0), new Vector(0, 0, 0));
                _blockersReadyTick = Server.TickCount + BlockerSettleTicks;
                ready = false;
            }
        }
        return ready && Server.TickCount >= _blockersReadyTick;
    }

    // Called every tick: floating blockers (BlockerSpec.Float) hang where they were asked to, still.
    void HoldFloating()
    {
        foreach (var (bot, spec) in _blockers)
        {
            if (spec.Float && bot is { IsValid: true, PawnIsAlive: true } && bot.PlayerPawn.Value is { } pawn)
            {
                pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), null, new Vector(0, 0, 0));
            }
        }
    }

    // A blocker gets what the batch asked for before every blast: full health, its armor and helmet.
    static void Arm(CCSPlayerPawn pawn, BlockerSpec spec)
    {
        Heal(pawn);
        if (spec.Armor is { } armor)
        {
            pawn.ArmorValue = armor;
            Utilities.SetStateChanged(pawn, "CCSPlayerPawn", "m_ArmorValue");
            if (pawn.ItemServices?.As<CCSPlayer_ItemServices>() is { } items)
            {
                items.HasHelmet = spec.Helmet;
            }
        }
    }

    static float[] Of(Vec3? v) => v is { } p ? [p.X, p.Y, p.Z] : [];
}
