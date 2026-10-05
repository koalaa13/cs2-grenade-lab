using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Memory;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

// One flame of a fire: where the game had it (m_firePositions; its surface normal and the flame it spread from), and from
// which tick to which, after the molotov appeared, the game had it burning.
public class Flame
{
    public float[] Pos { get; set; } = [];
    public float[]? Normal { get; set; }
    public float[]? Parent { get; set; }
    public int Start { get; set; }
    public int End { get; set; }
}

// Fire damage to a player (player_hurt from the fire): when (ticks after the molotov appeared), how much, the weapon the
// game named, and where the player stood. Victim: the index into the batch's blockers, -1 the thrower, -2 anyone else.
public record FireHurt(int Victim, int Tick, int Health, int Armor, string Weapon, float[]? Feet);

// A molotov's or incendiary's fire as the game burned it: when it appeared and went out (ticks after the molotov
// appeared), the inferno's own settings, every flame, and the damage it did.
public class FireRecord
{
    public int Start { get; set; }
    public int End { get; set; }
    public float[]? Origin { get; set; }
    public int InfernoType { get; set; }
    public float FlameLifetime { get; set; }
    public int MaxFlames { get; set; }
    public int SpreadCount { get; set; }
    // m_nSpreadSeed, when this build has it.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? Seed { get; set; }
    public float[]? StartPos { get; set; }
    public float[]? Splash { get; set; }
    public float[]? InitialSplash { get; set; }
    public bool InSmoke { get; set; }
    public List<Flame> Flames { get; set; } = [];
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<FireHurt>? Hurts { get; set; }
    // Where each of the batch's blockers stood when the fire appeared (null: not placed, dead, or not on the team asked
    // for), in the request's order.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<float[]?>? Standing { get; set; }
}

/// <summary>
/// Molotovs and incendiaries: followed until they burst (molotov_detonate: on a floor flat enough, or in the air when
/// their timer runs out), then their fire - the inferno the game makes - flame by flame until it goes out, with the fire
/// damage it does. A flight ends "burned" (the fire recorded to the end), "detonated" (burst, its fire put out at once:
/// Burn false, only the burst wanted), "nofire" (burst without a fire), or "collided" (it may have touched a player).
/// </summary>
// The fire depends on more than where the molotov burst: the game spreads it along the molotov's velocity
// (inferno_velocity_factor), so a fire is only ever a real molotov's own.
public partial class GrenadeLabPlugin
{
    // A burst whose fire hasn't appeared this many ticks later made none.
    const int InfernoWaitTicks = 8;
    // m_firePositions and the other flame arrays hold this many.
    const int MaxFires = 64;
    // An inferno belongs to the molotov that burst closest to it (horizontally), within this.
    const float InfernoMatchDistance = 32f;

    sealed class MolotovWatch
    {
        // Keep the fire and record it; else it's put out as soon as it appears.
        public bool Burn;
        public Vec3? Burst;
        public int BurstTick;
        // The molotov's velocity on its last tick in flight.
        public Vec3? Velocity;
        public CInferno? Inferno;
        public FireRecord? Fire;
        // By position: a flame never moves.
        public readonly Dictionary<(float, float, float), Flame> Flames = new();
    }

    bool? _hasSpreadSeed;

    static bool IsMolotov(string grenade) => grenade is "molotov" or "incgrenade";

    void RegisterMolotovEvents()
    {
        RegisterEventHandler<EventMolotovDetonate>((e, _) =>
        {
            OnMolotovDetonate(new Vec3(e.X, e.Y, e.Z));
            return HookResult.Continue;
        });
        RegisterEventHandler<EventPlayerHurt>((e, _) =>
        {
            OnFireHurt(e);
            return HookResult.Continue;
        });
    }

    IEnumerable<Flight> Molotovs() => _flights.Where(f => f.Molotov != null);

    // The event doesn't name the molotov: it's the one in flight right there.
    void OnMolotovDetonate(Vec3 at)
    {
        var flight = Molotovs()
            .Where(f => f.Molotov!.Burst == null && f.Projectile.IsValid && f.Projectile.AbsOrigin != null)
            .Select(f => (Flight: f, Distance: Vec3.Distance(ToVec3(f.Projectile.AbsOrigin!), at)))
            .Where(c => c.Distance < 64f)
            .OrderBy(c => c.Distance)
            .Select(c => c.Flight)
            .FirstOrDefault();
        if (flight != null)
        {
            Burst(flight, flight.Molotov!, at);
        }
    }

    void Burst(Flight flight, MolotovWatch molotov, Vec3 at)
    {
        molotov.Burst = at;
        molotov.BurstTick = Server.TickCount;
        flight.Result.Rest = [at.X, at.Y, at.Z];
        flight.Result.DetonateTicks = Server.TickCount - flight.SpawnTick;
        if (flight.Trace)
        {
            (flight.Result.Path ??= []).Add(flight.Result.Rest);
        }
    }

    void OnInfernoSpawned(CInferno inferno)
    {
        if (Molotovs().Any())
        {
            Server.NextFrame(() => MatchInferno(inferno));
        }
    }

    void MatchInferno(CInferno inferno)
    {
        if (!inferno.IsValid || inferno.AbsOrigin is not { } o)
        {
            return;
        }
        var origin = ToVec3(o);
        // Burst, or gone without an event we could match (then it burst where it last was).
        var flight = Molotovs()
            .Where(f => f.Molotov!.Inferno == null && (f.Molotov.Burst != null || !f.Projectile.IsValid) && (f.Molotov.Burst ?? f.Last) != null)
            .Select(f => (Flight: f, Distance: Horizontal((f.Molotov!.Burst ?? f.Last)!.Value, origin)))
            .Where(c => c.Distance < InfernoMatchDistance)
            .OrderBy(c => c.Distance)
            .Select(c => c.Flight)
            .FirstOrDefault();
        if (flight == null)
        {
            return;
        }
        var molotov = flight.Molotov!;
        if (molotov.Burst == null)
        {
            Burst(flight, molotov, flight.Last!.Value);
        }
        molotov.Inferno = inferno;
        molotov.Fire = new FireRecord
        {
            Start = Server.TickCount - flight.SpawnTick,
            Origin = [origin.X, origin.Y, origin.Z],
            InfernoType = inferno.InfernoType,
            FlameLifetime = inferno.FireLifetime,
            MaxFlames = inferno.MaxFlames,
            Seed = SpreadSeed(inferno),
            StartPos = Of(inferno.StartPos),
            Splash = Of(inferno.SplashVelocity),
            InitialSplash = Of(inferno.InitialSplashVelocity),
            InSmoke = inferno.WasCreatedInSmoke,
            Standing = _blockerSpecs.Count > 0 ? BlockerFeet() : null,
        };
        if (!molotov.Burn)
        {
            inferno.Remove();
        }
    }

    int? SpreadSeed(CInferno inferno)
    {
        if (_hasSpreadSeed == false)
        {
            return null;
        }
        try
        {
            var seed = Schema.GetRef<int>(inferno.Handle, "CInferno", "m_nSpreadSeed");
            _hasSpreadSeed = true;
            return seed;
        }
        catch (Exception)
        {
            _hasSpreadSeed = false;
            return null;
        }
    }

    // Called by AdvanceFlights for a molotov every tick; true once its flight is over (status and result filled in).
    bool AdvanceMolotov(Flight flight, MolotovWatch molotov, List<PlayerBox> boxes)
    {
        var result = flight.Result;
        if (flight.EndStatus is { } end)
        {
            result.Status = end;
            PutOut(flight, molotov);
            return true;
        }
        if (molotov.Burst == null)
        {
            if (!flight.Projectile.IsValid || flight.Projectile.AbsOrigin is not { } origin)
            {
                if (flight.Last is not { } last)
                {
                    result.Status = "lost";
                    return true;
                }
                Burst(flight, molotov, last);
            }
            else
            {
                var at = ToVec3(origin);
                result.Ticks++;
                TrackNearest(flight, at, boxes);
                if (flight.Trace)
                {
                    result.PathStart ??= Server.TickCount - flight.SpawnTick;
                    (result.Path ??= []).Add([at.X, at.Y, at.Z]);
                }
                result.Bounces = flight.Projectile.Bounces;
                if (flight.Projectile.HasEverHitEnemy)
                {
                    result.HitEnemy = true;
                }
                molotov.Velocity = ToVec3(flight.Projectile.AbsVelocity);
                flight.Last = at;
                if (result.Ticks < flight.MaxTicks)
                {
                    return false;
                }
                result.Status = "timeout";
                result.Rest = [at.X, at.Y, at.Z];
                flight.Projectile.Remove();
                return true;
            }
        }
        if (molotov.Inferno == null)
        {
            if (Server.TickCount - molotov.BurstTick < InfernoWaitTicks)
            {
                return false;
            }
            result.Status = Collided(flight) ? "collided" : "nofire";
            return true;
        }
        // The inferno outlives its flames: the fire is out once none burns any more.
        var burning = molotov.Burn && molotov.Inferno.IsValid && (RecordFlames(flight, molotov) > 0 || molotov.Flames.Count == 0);
        if (burning && Server.TickCount - flight.SpawnTick < flight.MaxTicks)
        {
            return false;
        }
        var fire = molotov.Fire!;
        fire.End = Server.TickCount - flight.SpawnTick;
        fire.Flames = molotov.Flames.Values.OrderBy(f => f.Start).ToList();
        result.Fire = fire;
        result.Status = Collided(flight) ? "collided" : burning ? "timeout" : molotov.Burn ? "burned" : "detonated";
        PutOut(flight, molotov);
        return true;
    }

    bool Collided(Flight flight) =>
        flight.HitsPlayers && (flight.Result.HitEnemy == true || flight.Result.Nearest < ContactDistance);

    static void PutOut(Flight flight, MolotovWatch molotov)
    {
        if (flight.Projectile.IsValid)
        {
            flight.Projectile.Remove();
        }
        if (molotov.Inferno is { IsValid: true } inferno)
        {
            inferno.Remove();
        }
    }

    // Every burning flame of the fire this tick: a new one starts, a known one's End moves on. Returns how many burn.
    static int RecordFlames(Flight flight, MolotovWatch molotov)
    {
        var inferno = molotov.Inferno!;
        var tick = Server.TickCount - flight.SpawnTick;
        var positions = Schema.GetFixedArray<Vec3>(inferno.Handle, "CInferno", "m_firePositions", MaxFires);
        var parents = Schema.GetFixedArray<Vec3>(inferno.Handle, "CInferno", "m_fireParentPositions", MaxFires);
        var normals = Schema.GetFixedArray<Vec3>(inferno.Handle, "CInferno", "m_BurnNormal", MaxFires);
        var burning = Schema.GetFixedArray<bool>(inferno.Handle, "CInferno", "m_bFireIsBurning", MaxFires);
        var count = Math.Min(inferno.FireCount, MaxFires);
        var lit = 0;
        for (var i = 0; i < count; i++)
        {
            if (!burning[i])
            {
                continue;
            }
            lit++;
            var p = positions[i];
            if (!molotov.Flames.TryGetValue((p.X, p.Y, p.Z), out var flame))
            {
                flame = new Flame
                {
                    Pos = [p.X, p.Y, p.Z],
                    Normal = [normals[i].X, normals[i].Y, normals[i].Z],
                    Parent = [parents[i].X, parents[i].Y, parents[i].Z],
                    Start = tick,
                };
                molotov.Flames[(p.X, p.Y, p.Z)] = flame;
            }
            flame.End = tick;
        }
        molotov.Fire!.SpreadCount = inferno.SpreadCount;
        return lit;
    }

    // Fire damage: recorded on the burning fire of the attacker (its latest, if it has several). A blocker stands in for
    // an enemy who stays in the fire, so it's healed after every hurt and never dies of it.
    void OnFireHurt(EventPlayerHurt e)
    {
        if (!(e.Weapon.Contains("inferno") || e.Weapon.Contains("molotov") || e.Weapon.Contains("incgrenade"))
            || e.Userid is not { IsValid: true } victim)
        {
            return;
        }
        var attacker = e.Attacker?.PlayerPawn.Value?.Handle;
        var flight = Molotovs()
            .Where(f => f.Molotov is { Burn: true, Fire: not null, Inferno.IsValid: true } && (attacker == null || f.Thrower == attacker))
            .OrderByDescending(f => f.Molotov!.BurstTick)
            .FirstOrDefault();
        if (flight == null)
        {
            return;
        }
        var pawn = victim.PlayerPawn.Value;
        var placed = _blockers.FindIndex(b => b.Bot.Slot == victim.Slot);
        var index = placed < 0 ? -1 : _blockerSpecs.FindIndex(s => ReferenceEquals(s, _blockers[placed].Spec));
        if (index < 0)
        {
            index = pawn != null && pawn.Handle == flight.Thrower ? -1 : -2;
        }
        var at = pawn?.AbsOrigin;
        (flight.Molotov!.Fire!.Hurts ??= []).Add(new FireHurt(index, Server.TickCount - flight.SpawnTick, e.DmgHealth,
            e.DmgArmor, e.Weapon, at is null ? null : [at.X, at.Y, at.Z]));
        if (index >= 0 && pawn != null)
        {
            Heal(pawn);
        }
    }

    // Where each blocker as asked for stands now: null if it wasn't placed, is dead or isn't on the team asked for.
    List<float[]?> BlockerFeet() => _blockerSpecs.Select(spec =>
    {
        var placed = _blockers.FirstOrDefault(b => ReferenceEquals(b.Spec, spec));
        return placed.Bot is { IsValid: true, PawnIsAlive: true } && OnTeam(placed.Bot, spec.Team)
               && placed.Bot.PlayerPawn.Value?.AbsOrigin is { } at
            ? new[] { at.X, at.Y, at.Z }
            : null;
    }).ToList();

    // A stand-in for a molotov (POST /throw with BurstSlope): a flashbang flies exactly as a thrown molotov until that
    // bursts, at its first touch of a surface at most BurstSlope degrees from flat. The stand-in's velocity says when it
    // touched something and what: the game reflects the velocity off the surface and scales it by the bounce, so the
    // surface's normal is along (velocity before) - (velocity after) / bounce, and the touch is where the flight before
    // and the flight after meet within the tick. A bounce that stops it dead was off a floor. True when it has burst;
    // Rest, Normal and Impact (the velocity it hit with) are filled in.
    static bool StandInBursts(Flight flight, Vec3 at, Vec3 velocity, int bounces)
    {
        var before = flight.LastVelocity;
        var from = flight.LastPosition;
        var bounced = bounces > flight.LastBounces;
        flight.LastVelocity = velocity;
        flight.LastPosition = at;
        flight.LastBounces = bounces;
        if (!bounced || before is not { } vIn || from is not { } p0)
        {
            return false;
        }
        var elasticity = flight.Projectile.Elasticity;
        var stopped = velocity.LengthSquared() < 1f;
        var normal = stopped ? Vec3.UnitZ : Vec3.Normalize(vIn - velocity / elasticity);
        // Facing against the flight it came in on.
        if (Vec3.Dot(normal, vIn) > 0)
        {
            normal = -normal;
        }
        if (normal.Z < flight.BurstCos)
        {
            return false;
        }
        const float dt = 1f / TicksPerSecond;
        var turn = vIn - velocity;
        var s = turn.LengthSquared() > 1e-3f ? Vec3.Dot(at - p0 - velocity * dt, turn) / (dt * turn.LengthSquared()) : 1f;
        var contact = p0 + vIn * dt * Math.Clamp(s, 0f, 1f);
        flight.Result.Rest = [contact.X, contact.Y, contact.Z];
        flight.Result.Normal = [normal.X, normal.Y, normal.Z];
        flight.Result.Impact = [vIn.X, vIn.Y, vIn.Z];
        return true;
    }

    static Vec3 ToVec3(CounterStrikeSharp.API.Modules.Utils.Vector v) => new(v.X, v.Y, v.Z);

    static float Horizontal(Vec3 a, Vec3 b) => MathF.Sqrt(Square(a.X - b.X) + Square(a.Y - b.Y));
}
