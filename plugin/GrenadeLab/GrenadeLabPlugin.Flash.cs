using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Utils;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

// Where an enemy holds an angle, for flashes to blind (Victims in POST /throw and POST /botthrow): a bot stands at Feet
// looking along Pitch and Yaw for the whole request, and every flash reports how long it blinded each one. On the
// throwers' team (T) unless Team says CT (to compare: a CT victim would deflect a thrown flash).
public record FlashVictimSpec(float[] Feet, float Pitch, float Yaw, string Team = "T");

// How a flash blinded one player: the game's player_blind for this flash (Duration), and the blindness the player's pawn
// holds right after it (FlashDuration, FlashMaxAlpha; BlindFor: m_blindUntilTime from now) - which may add up every
// flash that hit the player. Victim: the index into the request's victims, -1 for the thrower.
public record BlindDetail(int Victim, float Duration, float FlashDuration, float FlashMaxAlpha, float BlindFor);

// Flashes: they go off on a timer wherever they are, and the game blinds every player who sees the flash. A flight of a
// flash ends at its flashbang_detonate (status "detonated", Rest = where it went off: AdvanceFlights), and the
// player_blind events of the same flash, naming it by its entity index, say how long it blinded each victim and its
// thrower.
public partial class GrenadeLabPlugin
{
    readonly List<(CCSPlayerController Bot, FlashVictimSpec Spec, int Index)> _victims = [];
    // Flights of flashes, by the projectile's entity index (the events name the flash by it).
    readonly Dictionary<uint, Flight> _detonating = new();
    // A POST /throw with victims holds bots for its whole flight: no bot batch may start meanwhile, and the bots aren't
    // dismissed.
    bool _victimThrows;

    void RegisterFlashEvents()
    {
        RegisterEventHandler<EventPlayerBlind>((e, _) =>
        {
            OnPlayerBlind(e);
            return HookResult.Continue;
        });
        RegisterEventHandler<EventFlashbangDetonate>((e, _) =>
        {
            OnFlashDetonate(e);
            return HookResult.Continue;
        });
    }

    // A flight of a flash: followed until it goes off, not until it stops (a flash can lie still before its fuse runs
    // out). Blinds has a slot per victim, null for a victim that couldn't be placed.
    void TrackDetonation(Flight flight, CBaseCSGrenadeProjectile projectile)
    {
        flight.Detonates = true;
        flight.Result.Blinds = _victimSlots > 0 ? VictimSlots() : null;
        _detonating[projectile.Index] = flight;
    }

    // How many victims the current request asked for (some may not have been placed).
    int _victimSlots;

    float?[] VictimSlots()
    {
        var slots = new float?[_victimSlots];
        foreach (var (_, _, index) in _victims)
        {
            slots[index] = 0f;
        }
        return slots;
    }

    void ForgetDetonation(Flight flight)
    {
        // The entity index can already belong to a newer flash: only remove this flight's own entry.
        foreach (var (index, f) in _detonating.Where(kv => kv.Value == flight).ToList())
        {
            _detonating.Remove(index);
        }
    }

    void OnFlashDetonate(EventFlashbangDetonate e)
    {
        if (_detonating.TryGetValue((uint)e.Entityid, out var flight) && flight.Detonation == null)
        {
            flight.Detonation = new Vec3(e.X, e.Y, e.Z);
            flight.DetonateTick = Server.TickCount;
        }
    }

    void OnPlayerBlind(EventPlayerBlind e)
    {
        if (!_detonating.TryGetValue((uint)e.Entityid, out var flight) || e.Userid is not { IsValid: true } player)
        {
            return;
        }
        var result = flight.Result;
        var pawn = player.PlayerPawn.Value;
        var victim = _victims.FindIndex(v => v.Bot.IsValid && v.Bot.Slot == player.Slot);
        int index;
        if (victim >= 0 && result.Blinds != null)
        {
            index = _victims[victim].Index;
            result.Blinds[index] = e.BlindDuration;
        }
        else if (pawn != null && pawn.Handle == flight.Thrower)
        {
            index = -1;
            result.SelfBlind = e.BlindDuration;
        }
        else
        {
            return;
        }
        (result.BlindDetails ??= []).Add(new BlindDetail(index, e.BlindDuration, pawn?.FlashDuration ?? 0f,
            pawn?.FlashMaxAlpha ?? 0f, pawn is null ? 0f : pawn.BlindUntilTime - Server.CurrentTime));
        // The game reports the longer of this flash's blind and what is left of the player's blind (measured: a flash
        // going off in the same tick after a stronger one reported the stronger one's). A victim stands in for one
        // enemy facing one flash, so each flash must find it seeing: undo the blind once it's recorded. This runs
        // inside the game's flash code, before the next flash of the tick.
        if (victim >= 0 && pawn != null)
        {
            pawn.FlashDuration = 0f;
            pawn.FlashMaxAlpha = 0f;
            pawn.BlindUntilTime = 0f;
            pawn.BlindStartTime = 0f;
        }
    }

    // Stand bots where the enemies are, taking bots not in `busy`, on T: grenades fly through the thrower's teammates, so
    // a flash flies past them as on an empty map (stand-ins fly through everyone). OnPostThink holds their view.
    void PlaceVictims(List<FlashVictimSpec>? specs, ICollection<CCSPlayerController> busy)
    {
        _victims.Clear();
        _victimSlots = specs?.Count ?? 0;
        for (var i = 0; i < _victimSlots; i++)
        {
            var spec = specs![i];
            var bot = Bots().FirstOrDefault(b => b.PawnIsAlive && !busy.Contains(b)
                && _blockers.All(k => k.Bot != b) && _victims.All(v => v.Bot != b));
            if (bot?.PlayerPawn.Value is not { } pawn)
            {
                LogEvent($"no bot left to stand as a victim at {Position(spec.Feet)}");
                continue;
            }
            var team = spec.Team == "CT" ? CsTeam.CounterTerrorist : CsTeam.Terrorist;
            if (bot.TeamNum != (byte)team)
            {
                RaiseTeamCap();
                bot.SwitchTeam(team);
            }
            SetMoveType(pawn, MoveType_t.MOVETYPE_WALK);
            pawn.Teleport(new Vector(spec.Feet[0], spec.Feet[1], spec.Feet[2]), new QAngle(0, spec.Yaw, 0), new Vector(0, 0, 0));
            Heal(pawn);
            _victims.Add((bot, spec, i));
        }
    }

    // Where each victim really stands (null: not placed), for the response.
    List<float[]?> VictimFeet()
    {
        var feet = Enumerable.Repeat<float[]?>(null, _victimSlots).ToList();
        foreach (var (bot, _, index) in _victims)
        {
            if (bot.IsValid && bot.PawnIsAlive && bot.PlayerPawn.Value?.AbsOrigin is { } at)
            {
                feet[index] = [at.X, at.Y, at.Z];
            }
        }
        return feet;
    }

    void ReleaseVictims()
    {
        foreach (var (bot, _, _) in _victims)
        {
            if (bot.IsValid && bot.PawnIsAlive && bot.PlayerPawn.Value is { } pawn)
            {
                ParkPawn(pawn, bot.Slot);
            }
        }
        _victims.Clear();
        _victimSlots = 0;
    }

    // Victims look where the enemy looks, every tick (the bots' own AI turns them otherwise). True if the pawn is one.
    bool HoldVictimView(nint handle)
    {
        foreach (var (bot, spec, _) in _victims)
        {
            if (bot.IsValid && bot.PlayerPawn.Value is { } pawn && pawn.Handle == handle)
            {
                pawn.EyeAngles.X = pawn.V_angle.X = spec.Pitch;
                pawn.EyeAngles.Y = pawn.V_angle.Y = spec.Yaw;
                pawn.EyeAngles.Z = pawn.V_angle.Z = 0;
                return true;
            }
        }
        return false;
    }

    IEnumerable<CCSPlayerController> VictimBots() => _victims.Select(v => v.Bot);
}
