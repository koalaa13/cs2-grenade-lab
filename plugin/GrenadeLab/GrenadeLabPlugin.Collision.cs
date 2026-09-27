using System.Runtime.InteropServices;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Memory;
using CounterStrikeSharp.API.Modules.Utils;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

// A change to an entity's collision settings; unset fields are left as they are.
//   Group                     m_CollisionGroup and m_collisionAttribute.m_nCollisionGroup
//   InteractsAs/With/Exclude  the layer masks of the physics collision attribute, replaced
//   RemoveAs, RemoveWith      layer bits cleared from InteractsAs / InteractsWith
//   AddExclude                layer bits added to InteractsExclude
//   FunctionMask              m_nCollisionFunctionMask: which physics callbacks the entity takes part in
//   Input                     an entity input to send it, e.g. "DisableCollision"
//   Resync                    SetStateChanged on the collision attribute (and the other changed fields)
//   RulesChanged              the engine's CBaseEntity::CollisionRulesChanged(), which refreshes the physics
//   EveryTick                 grenades: apply again on every tick of the flight
public record CollisionPatch(
    int? Group = null,
    ulong? InteractsAs = null,
    ulong? InteractsWith = null,
    ulong? InteractsExclude = null,
    ulong? RemoveAs = null,
    ulong? RemoveWith = null,
    ulong? AddExclude = null,
    int? HierarchyId = null,
    int? SolidType = null,
    int? SolidFlags = null,
    int? FunctionMask = null,
    string? Input = null,
    bool Resync = false,
    bool RulesChanged = false,
    bool EveryTick = false);

// An entity's collision settings as the game has them, for the experiments' reports.
public record CollisionState(int Group, int AttributeGroup, string InteractsAs, string InteractsWith,
    string InteractsExclude, uint EntityId, uint OwnerId, int HierarchyId, int SolidType, int SolidFlags, int FunctionMask)
{
    public static CollisionState? Of(CBaseEntity entity)
    {
        if (entity.Collision is not { } c)
        {
            return null;
        }
        var a = c.CollisionAttribute;
        return new CollisionState(c.CollisionGroup, a.CollisionGroup, $"0x{a.InteractsAs:X}", $"0x{a.InteractsWith:X}",
            $"0x{a.InteractsExclude:X}", a.EntityId, a.OwnerId, a.HierarchyId, (int)c.SolidType, c.SolidFlags,
            a.CollisionFunctionMask);
    }
}

public partial class GrenadeLabPlugin
{
    // CBaseEntity::CollisionRulesChanged(): what the game calls after changing an entity's collision settings,
    // so the physics picks them up. Windows vtable index for CS2 1.41.8.x, from ModSharp's gamedata
    // (2026-09-25; its Teleport index there, 165, is the one that works here, and its Use, StartTouch and
    // EndTouch signatures match our vtable at 147, 150, 152). A wrong index would call some other function,
    // so the function's first bytes are compared with ModSharp's signature for it first. The signature reads
    // m_CBodyComponent at this+0x38; in this build that field is at 0x30 (schema), so that byte is a wildcard.
    const int CollisionRulesChangedIndex = 188;
    const string CollisionRulesChangedStart = "40 53 48 83 EC ? 48 8B D9 48 8B 49 ? 48 85 C9 74 ? 48 8B 49 08";
    // Per vtable: whether its entry has the expected function.
    readonly Dictionary<nint, bool> _rulesChangedChecked = new();

    bool CollisionRulesChanged(CBaseEntity entity)
    {
        var vtable = Marshal.ReadIntPtr(entity.Handle);
        if (!_rulesChangedChecked.TryGetValue(vtable, out var ok))
        {
            var start = FunctionStart(vtable, CollisionRulesChangedIndex, 32);
            ok = Matches(start, CollisionRulesChangedStart);
            _rulesChangedChecked[vtable] = ok;
            LogEvent($"CollisionRulesChanged on {entity.DesignerName}: vtable[{CollisionRulesChangedIndex}] " +
                     (ok ? "matches" : $"does NOT match ({Convert.ToHexString(start)}), not called"));
        }
        if (ok)
        {
            VirtualFunction.CreateVoid<nint>(entity.Handle, CollisionRulesChangedIndex)(entity.Handle);
        }
        return ok;
    }

    static byte[] FunctionStart(nint vtable, int index, int count)
    {
        var function = Marshal.ReadIntPtr(vtable + index * IntPtr.Size);
        var bytes = new byte[count];
        Marshal.Copy(function, bytes, 0, count);
        return bytes;
    }

    // "40 53 ? 48": hex bytes, ? for any byte.
    static bool Matches(byte[] bytes, string pattern)
    {
        var parts = pattern.Split(' ');
        return parts.Length <= bytes.Length
            && parts.Select((part, i) => part == "?" || Convert.ToByte(part, 16) == bytes[i]).All(match => match);
    }

    // The first bytes of vtable entries [from, to] of a bot's pawn, a spawned stand-in or the world entity,
    // to find a virtual function after a game update. For POST /vtable.
    object VtableDump(string target, int from, int to)
    {
        CBaseEntity? entity = null;
        CFlashbangProjectile? standIn = null;
        switch (target)
        {
            case "pawn":
                entity = Bots().FirstOrDefault(b => b.PawnIsAlive)?.PlayerPawn.Value;
                break;
            case "standin":
                standIn = Utilities.CreateEntityByName<CFlashbangProjectile>("flashbang_projectile");
                standIn?.DispatchSpawn();
                entity = standIn;
                break;
            case "world":
                entity = Utilities.GetEntityFromIndex<CBaseEntity>(0);
                break;
        }
        if (entity == null)
        {
            return new { error = $"no {target}" };
        }
        var vtable = Marshal.ReadIntPtr(entity.Handle);
        var rows = Enumerable.Range(from, to - from + 1).Select(i =>
        {
            var start = FunctionStart(vtable, i, 24);
            return new { index = i, bytes = Convert.ToHexString(start), rulesChanged = Matches(start, CollisionRulesChangedStart) };
        }).ToList();
        var name = entity.DesignerName;
        standIn?.Remove();
        // CollisionRulesChanged starts by reading the entity's body component: the field's offset shows which
        // build a signature was taken from.
        var bodyComponent = Schema.GetSchemaOffset("CBaseEntity", "m_CBodyComponent");
        return new { entity = name, bodyComponent = $"0x{bodyComponent:X}", rows };
    }

    // Collision settings of bots before we first changed them, to put them back.
    readonly Dictionary<nint, (byte Group, byte AttributeGroup, ulong As, ulong With, ulong Exclude, ushort Hierarchy,
        SolidType_t Solid, byte Flags, byte FunctionMask)> _savedCollision = new();

    void ApplyPatch(CBaseEntity entity, CollisionPatch patch, bool save = false)
    {
        if (entity.Collision is not { } c)
        {
            return;
        }
        var a = c.CollisionAttribute;
        if (save && !_savedCollision.ContainsKey(entity.Handle))
        {
            _savedCollision[entity.Handle] = (c.CollisionGroup, a.CollisionGroup, a.InteractsAs, a.InteractsWith,
                a.InteractsExclude, a.HierarchyId, c.SolidType, c.SolidFlags, a.CollisionFunctionMask);
        }
        if (patch.Group is { } group)
        {
            c.CollisionGroup = (byte)group;
            a.CollisionGroup = (byte)group;
        }
        if (patch.InteractsAs is { } interactsAs) a.InteractsAs = interactsAs;
        if (patch.RemoveAs is { } removeAs) a.InteractsAs &= ~removeAs;
        if (patch.InteractsWith is { } interactsWith) a.InteractsWith = interactsWith;
        if (patch.RemoveWith is { } removeWith) a.InteractsWith &= ~removeWith;
        if (patch.InteractsExclude is { } exclude) a.InteractsExclude = exclude;
        if (patch.AddExclude is { } addExclude) a.InteractsExclude |= addExclude;
        if (patch.HierarchyId is { } hierarchy) a.HierarchyId = (ushort)hierarchy;
        if (patch.SolidType is { } solid) c.SolidType = (SolidType_t)solid;
        if (patch.SolidFlags is { } flags) c.SolidFlags = (byte)flags;
        if (patch.FunctionMask is { } mask) a.CollisionFunctionMask = (byte)mask;
        if (patch.Resync)
        {
            Utilities.SetStateChanged(entity, "CCollisionProperty", "m_collisionAttribute");
            if (patch.Group != null) Utilities.SetStateChanged(entity, "CCollisionProperty", "m_CollisionGroup");
            if (patch.SolidType != null) Utilities.SetStateChanged(entity, "CCollisionProperty", "m_nSolidType");
            if (patch.SolidFlags != null) Utilities.SetStateChanged(entity, "CCollisionProperty", "m_usSolidFlags");
        }
        if (patch.RulesChanged)
        {
            CollisionRulesChanged(entity);
        }
        if (patch.Input is { } input)
        {
            entity.AcceptInput(input);
        }
    }

    void RestoreCollision(CBaseEntity entity)
    {
        if (!_savedCollision.Remove(entity.Handle, out var saved) || entity.Collision is not { } c)
        {
            return;
        }
        var a = c.CollisionAttribute;
        c.CollisionGroup = saved.Group;
        a.CollisionGroup = saved.AttributeGroup;
        a.InteractsAs = saved.As;
        a.InteractsWith = saved.With;
        a.InteractsExclude = saved.Exclude;
        a.HierarchyId = saved.Hierarchy;
        c.SolidType = saved.Solid;
        c.SolidFlags = saved.Flags;
        a.CollisionFunctionMask = saved.FunctionMask;
        foreach (var field in new[] { "m_collisionAttribute", "m_CollisionGroup", "m_nSolidType", "m_usSolidFlags" })
        {
            Utilities.SetStateChanged(entity, "CCollisionProperty", field);
        }
        CollisionRulesChanged(entity);
    }

    // A player's box in the world, for telling how close a grenade came to someone.
    readonly record struct PlayerBox(nint Pawn, string Name, int Team, Vec3 Min, Vec3 Max);

    // Everyone a grenade could touch: alive players, except bots parked above the map in noclip.
    static List<PlayerBox> PlayerBoxes()
    {
        var boxes = new List<PlayerBox>();
        foreach (var player in Utilities.GetPlayers())
        {
            if (player is not { IsValid: true, PawnIsAlive: true } || player.PlayerPawn.Value is not { } pawn
                || pawn.MoveType == MoveType_t.MOVETYPE_NOCLIP || pawn.AbsOrigin is not { } o || pawn.Collision is not { } c)
            {
                continue;
            }
            boxes.Add(new PlayerBox(pawn.Handle, player.PlayerName, player.TeamNum,
                new Vec3(o.X + c.Mins.X, o.Y + c.Mins.Y, o.Z + c.Mins.Z),
                new Vec3(o.X + c.Maxs.X, o.Y + c.Maxs.Y, o.Z + c.Maxs.Z)));
        }
        return boxes;
    }

    static float Distance(Vec3 p, PlayerBox box)
    {
        var d = Vec3.Max(Vec3.Max(box.Min - p, p - box.Max), Vec3.Zero);
        return d.Length();
    }

    // Keep the closest the grenade has come to another player's box (0: it was inside). A grenade moves up to
    // ~11u a tick; the tick's path is sampled 4 times, closer together than a player is wide.
    static void TrackNearest(Flight flight, Vec3 at, List<PlayerBox> boxes)
    {
        var from = flight.Last ?? at;
        flight.Last = at;
        foreach (var box in boxes)
        {
            if (box.Pawn == flight.Thrower || box.Team == flight.PassesTeam)
            {
                continue;
            }
            for (var step = 1; step <= 4; step++)
            {
                var distance = Distance(Vec3.Lerp(from, at, step / 4f), box);
                if (flight.Result.Nearest is not { } nearest || distance < nearest)
                {
                    flight.Result.Nearest = distance;
                    flight.Result.NearestPlayer = box.Name;
                }
            }
        }
    }

    // Park every bot but the given ones above the map, out of the grenades' way (see Park).
    void ParkBystanders(ICollection<CCSPlayerController> keep)
    {
        foreach (var bot in Bots())
        {
            if (bot.PawnIsAlive && !keep.Contains(bot) && bot.PlayerPawn.Value is { } pawn
                && pawn.MoveType != MoveType_t.MOVETYPE_NOCLIP)
            {
                ParkPawn(pawn, bot.Slot);
            }
        }
    }

    static void Heal(CCSPlayerPawn pawn)
    {
        pawn.Health = 100;
        Utilities.SetStateChanged(pawn, "CBaseEntity", "m_iHealth");
    }
}
