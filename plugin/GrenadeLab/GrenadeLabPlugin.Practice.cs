using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;

namespace GrenadeLab;

// How the game really threw a smoke: what CS2 stashes on the player the moment the attack button goes up (sub-tick:
// the aim, the throw position and the player's velocity then), what the smoke was launched with, and where it came to
// rest. For a player's own throws (GET /practice) and for bot throws alike, so the two can be compared.
public class ThrowRecord
{
    public string Player { get; set; } = "";
    public bool Bot { get; set; }
    public int Tick { get; set; }
    // When the smoke appeared (6 ticks after the release for a bot): where the player stood, how fast they moved,
    // where they looked.
    public float[]? Feet { get; set; }
    public float[]? PlayerVelocity { get; set; }
    public float[]? EyeAngles { get; set; }
    // The eye's height over the feet (64 standing, 46 crouched) and how far into a crouch (0-1).
    public float? EyeHeight { get; set; }
    public float? DuckAmount { get; set; }
    // At the release itself, as the game stashed it.
    public bool Stashed { get; set; }
    public float[]? StashedAngles { get; set; }
    public float[]? StashedPosition { get; set; }
    public float[]? StashedVelocity { get; set; }
    // The smoke's launch (InitialPosition, InitialVelocity) and landing.
    public float[]? Release { get; set; }
    public float[]? Velocity { get; set; }
    public string Status { get; set; } = "flying";
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float[]? Rest { get; set; }
}

public partial class GrenadeLabPlugin
{
    // Players' own smokes that have landed, for GET /practice (which takes them).
    readonly List<ThrowRecord> _practice = [];
    const int PracticeKept = 200;

    static float[] Of(CounterStrikeSharp.API.Modules.Utils.Vector v) => [v.X, v.Y, v.Z];
    static float[] Of(CounterStrikeSharp.API.Modules.Utils.QAngle a) => [a.X, a.Y, a.Z];

    static ThrowRecord Record(CCSPlayerPawn pawn, CBaseCSGrenadeProjectile projectile, string player, bool bot) => new()
    {
        Player = player,
        Bot = bot,
        Tick = Server.TickCount,
        Feet = pawn.AbsOrigin is { } feet ? Of(feet) : null,
        PlayerVelocity = Of(pawn.AbsVelocity),
        EyeAngles = Of(pawn.EyeAngles),
        EyeHeight = pawn.ViewOffset.Z,
        DuckAmount = pawn.MovementServices?.As<CCSPlayer_MovementServices>().DuckAmount,
        Stashed = pawn.GrenadeParametersStashed,
        StashedAngles = Of(pawn.StashedShootAngles),
        StashedPosition = Of(pawn.StashedGrenadeThrowPosition),
        StashedVelocity = Of(pawn.StashedVelocity),
        Release = Of(projectile.InitialPosition),
        Velocity = Of(projectile.InitialVelocity),
    };

    // A player's own smoke: record how it was thrown, follow it to where it rests (leaving it to bloom), keep it.
    void TrackPlayerSmoke(CBaseCSGrenadeProjectile projectile)
    {
        Server.NextFrame(() =>
        {
            if (!projectile.IsValid || projectile.Thrower.Value is not { } thrower)
            {
                return;
            }
            var player = Utilities.GetPlayers().FirstOrDefault(p => p.PlayerPawn.Value?.Handle == thrower.Handle);
            if (player is null || player.IsBot)
            {
                return;
            }
            var record = Record(thrower, projectile, player.PlayerName, bot: false);
            var flight = new ThrowResult();
            _flights.Add(new Flight
            {
                Projectile = projectile,
                Result = flight,
                MaxTicks = 20 * TicksPerSecond,
                Thrower = thrower.Handle,
                PassesTeam = projectile.TeamNum,
                KeepProjectile = true,
                OnDone = () =>
                {
                    record.Status = flight.Status;
                    record.Rest = flight.Rest;
                    _practice.Add(record);
                    if (_practice.Count > PracticeKept)
                    {
                        _practice.RemoveAt(0);
                    }
                },
            });
        });
    }

    List<ThrowRecord> TakePractice()
    {
        var taken = _practice.ToList();
        _practice.Clear();
        return taken;
    }
}
