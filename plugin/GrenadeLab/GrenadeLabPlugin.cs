using System.Collections.Concurrent;
using System.Net;
using System.Text.Json;
using System.Text.Json.Serialization;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Utils;
using Microsoft.Extensions.Logging;
using Vec3 = System.Numerics.Vector3;

namespace GrenadeLab;

/// <summary>
/// Written by CounterStrikeSharp to
/// game/csgo/addons/counterstrikesharp/configs/plugins/GrenadeLab/GrenadeLab.json
/// on first load.
/// </summary>
public class GrenadeLabConfig : BasePluginConfig
{
    public int Port { get; set; } = 8080;

    // Every request must send "Authorization: Bearer <Token>".
    public string Token { get; set; } = "";
}

public record ThrowSpec(float[] Pos, float[] Vel);

// ParkBots: move every bot above the map first, so no stand-in can hit one. For experiments: Blockers, bots
// made to stand at these spots during the batch (with BlockerPatch); GrenadePatch, collision changes for the
// stand-ins; Trace, return every stand-in's path.
// Entity: what the stand-in is (flashbang_projectile, or hegrenade_projectile to compare); Elasticity: its bounce
// factor (default: a smoke's for a flashbang, the entity's own otherwise). FuseTicks: report where each stand-in is
// this many ticks after it appeared (status "detonated") instead of waiting until it rests - where an HE goes off.
// Blasts (an experiment): HEs set off at these points this many ticks after the stand-ins appear, with BlastDamage and
// BlastRadius - do explosions move grenades in flight?
public record ThrowBatchRequest(List<ThrowSpec> Throws, float MaxSeconds = 20f, bool ParkBots = true,
    List<BlockerSpec>? Blockers = null, CollisionPatch? BlockerPatch = null, CollisionPatch? GrenadePatch = null,
    bool Trace = false, string Entity = "flashbang_projectile", float? Elasticity = null, int? FuseTicks = null,
    List<TimedBlast>? Blasts = null, float BlastDamage = 0f, float BlastRadius = 0f);

public record TimedBlast(float[] Pos, int Ticks);

public class ThrowResult
{
    // "rest", "timeout" (still moving at MaxSeconds), "lost" (entity vanished) or "spawn_failed";
    // "detonated" for an HE that went off (Rest is where) or a stand-in at its FuseTicks;
    // "collided" when it came to rest but may have touched a player (see Nearest), so it isn't what the
    // throw does on an empty map.
    public string Status { get; set; } = "flying";
    public float[]? Rest { get; set; }
    public int Ticks { get; set; }
    public int Bounces { get; set; }
    // Server ticks from the grenade appearing to its detonation, and to the first point of Path (one point a tick).
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? DetonateTicks { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? PathStart { get; set; }
    // The closest the grenade came to the box of a player who could deflect it (0: inside it) and who that
    // was; missing when there was none. Teammates of the thrower don't count: grenades fly through them.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? Nearest { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? NearestPlayer { get; set; }
    // The game's own record that the grenade hit an enemy player; missing when it didn't.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public bool? HitEnemy { get; set; }
    // Where the grenade was on every tick, when asked for.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<float[]>? Path { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public CollisionState? CollisionAtEnd { get; set; }
}

/// <summary>
/// HTTP API for driving the test server from the Mac.
///   GET  /status  -> map, tick, player count, CS2 build, plugin (SHA-1 of this DLL)
///   POST /exec    -> {"command": "..."} runs a server console command
///   POST /throw   -> {"throws": [{"pos": [x,y,z], "vel": [x,y,z]}, ...]} spawns grenades and
///                    answers once every one has come to rest: {"results": [{"status", "rest", "ticks"}]}
///   POST /botthrow -> {"throws": [{"feet": [x,y,z], "pitch", "yaw"}, ...], "bots": n} bots really throw
///                    smokes (or HEs: "grenade": "he"); answers once all have come to rest (or gone off):
///                    {"results": [{"status", "feet", "release", "velocity", "rest", "ticks", "bounces"}]}
///   POST /blast    -> {"blasts": [{"pos": [x,y,z], "victims": [{"feet", "yaw", "armor", "helmet"}]}]} an HE goes
///                    off at each pos with enemy bots standing at the victims' feet: {"results": [{"status",
///                    "detonation", "victims": [{"health", "armor", ...}]}]}, the damage the game did to each
///   GET  /events   -> recent player deaths, team changes and disconnects (and clears them)
///   GET  /spawns   -> {"t": [...], "ct": [...]}: spawn points with pos, yaw, priority, enabled
///   POST /vtable   -> {"target": "pawn"|"standin"|"world", "from": i, "to": j}: first bytes of vtable entries
///   GET  /collision -> every player's collision settings
///   GET  /practice -> players' own smokes that landed since the last call: how the game threw them, where they rest
/// </summary>
public partial class GrenadeLabPlugin : BasePlugin, IPluginConfig<GrenadeLabConfig>
{
    public override string ModuleName => "GrenadeLab";
    public override string ModuleVersion => "0.6.0";

    public GrenadeLabConfig Config { get; set; } = new();

    static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    // A grenade that has stopped reads exactly zero: CS2 kills a bounce slower than
    // ~19.7 u/s outright instead of letting it roll.
    const float RestSpeed = 1f;
    const int RestTicks = 8;
    const int TicksPerSecond = 64;
    const float SmokeElasticity = 0.45f;
    // Grenades that bounced off a bot came within 2.4u of its box; closer than this counts as a touch.
    const float ContactDistance = 8f;
    // Far beyond any flight; the stand-in flash must never go off.
    const float FuseSeconds = 3600f;

    // Game API calls are only safe on the server's main thread. HTTP requests
    // arrive on thread-pool threads, so they queue work here and OnTick runs it.
    readonly ConcurrentQueue<Action> _mainThread = new();
    // Smokes in the air; only touched on the main thread.
    readonly List<Flight> _flights = [];
    HttpListener? _listener;

    sealed class Flight
    {
        public required CBaseCSGrenadeProjectile Projectile { get; init; }
        public required ThrowResult Result { get; init; }
        public required Action OnDone { get; init; }
        public required int MaxTicks { get; init; }
        public int StillTicks;
        // The pawn that threw it (0 for stand-ins) and the team it flies through (0: none); neither is
        // counted as a player near the grenade.
        public nint Thrower;
        public int PassesTeam;
        // Only thrown grenades can bounce off players: stand-ins, which have no thrower, fly through every
        // player, teammate or enemy (measured, grenadelab/collisions.py --standins).
        public bool HitsPlayers;
        // A player's own smoke is left to bloom when it stops; ours are removed.
        public bool KeepProjectile;
        // Applied again on every tick when it says so.
        public CollisionPatch? Patch;
        public bool Trace;
        public Vec3? Last;
        // Server tick the grenade appeared on.
        public int SpawnTick;
        // A stand-in standing in for an HE: done this many ticks after it appeared.
        public int? FuseTicks;
        // A real HE: done when the game blows it up (OnHeDetonate fills in where and when), not when it rests.
        public bool Detonates;
        public Vec3? Detonation;
        public int DetonateTick;
    }

    public void OnConfigParsed(GrenadeLabConfig config)
    {
        if (string.IsNullOrWhiteSpace(config.Token))
        {
            throw new InvalidOperationException(
                "GrenadeLab: set Token in addons/counterstrikesharp/configs/plugins/GrenadeLab/GrenadeLab.json, then css_plugins reload GrenadeLab");
        }
        Config = config;
    }

    public override void Load(bool hotReload)
    {
        RegisterListener<Listeners.OnTick>(() =>
        {
            while (_mainThread.TryDequeue(out var work))
            {
                work();
            }
            AdvanceFlights();
            WatchBatch();
            AdvanceBlasts();
        });
        RegisterBotEvents();
        RegisterHeEvents();
        RegisterListener<Listeners.OnEntitySpawned>(OnEntitySpawned);
        HookBotThink();

        _listener = new HttpListener();
        // "+" listens on every interface. On Windows this needs a one-time URL
        // reservation: netsh http add urlacl url=http://+:8080/ 'sddl=D:(A;;GX;;;WD)'
        _listener.Prefixes.Add($"http://+:{Config.Port}/");
        _listener.Start();
        _ = Task.Run(() => AcceptLoop(_listener));
        Logger.LogInformation("GrenadeLab API listening on port {Port}", Config.Port);
    }

    public override void Unload(bool hotReload)
    {
        _listener?.Close();
        UnhookBotThink();
        foreach (var flight in _flights.Where(f => f.Projectile.IsValid))
        {
            flight.Projectile.Remove();
        }
        _flights.Clear();
        _botBatch = null;
        _blastBatch = null;
        _workers.Clear();
        _blockers.Clear();
    }

    async Task AcceptLoop(HttpListener listener)
    {
        while (listener.IsListening)
        {
            HttpListenerContext context;
            try
            {
                context = await listener.GetContextAsync();
            }
            catch (Exception) when (!listener.IsListening)
            {
                return; // Unload closed the listener
            }
            _ = Task.Run(() => Handle(context));
        }
    }

    async Task Handle(HttpListenerContext context)
    {
        try
        {
            if (context.Request.Headers["Authorization"] != $"Bearer {Config.Token}")
            {
                await Respond(context, 401, new { error = "unauthorized" });
                return;
            }

            var route = (context.Request.HttpMethod, context.Request.Url?.AbsolutePath);
            if (route == ("GET", "/status"))
            {
                var status = await OnMainThread(() => new
                {
                    map = Server.MapName,
                    tick = Server.TickCount,
                    players = Utilities.GetPlayers().Count,
                    build = Build,
                    plugin = PluginHash,
                });
                await Respond(context, 200, status);
            }
            else if (route == ("POST", "/exec"))
            {
                var body = await JsonSerializer.DeserializeAsync<JsonElement>(context.Request.InputStream);
                var command = body.GetProperty("command").GetString()
                    ?? throw new ArgumentException("command is required");
                await OnMainThread(() =>
                {
                    Server.ExecuteCommand(command);
                    return true;
                });
                await Respond(context, 200, new { ok = true });
            }
            else if (route == ("POST", "/throw"))
            {
                var request = await JsonSerializer.DeserializeAsync<ThrowBatchRequest>(context.Request.InputStream, Json)
                    ?? throw new ArgumentException("body is required");
                if (request.Throws.Any(t => t.Pos.Length != 3 || t.Vel.Length != 3))
                {
                    throw new ArgumentException("every throw needs pos and vel with 3 components");
                }
                var results = await ThrowBatch(request);
                await Respond(context, 200, new { results });
            }
            else if (route == ("GET", "/spawns"))
            {
                var spawns = await OnMainThread(() => new
                {
                    t = Spawns("info_player_terrorist"),
                    ct = Spawns("info_player_counterterrorist"),
                });
                await Respond(context, 200, spawns);
            }
            else if (route == ("POST", "/vtable"))
            {
                var body = await JsonSerializer.DeserializeAsync<JsonElement>(context.Request.InputStream);
                var target = body.GetProperty("target").GetString() ?? "pawn";
                var from = body.GetProperty("from").GetInt32();
                var to = body.GetProperty("to").GetInt32();
                await Respond(context, 200, await OnMainThread(() => VtableDump(target, from, to)));
            }
            else if (route == ("GET", "/collision"))
            {
                var players = await OnMainThread(() => Utilities.GetPlayers()
                    .Where(p => p is { IsValid: true, PawnIsAlive: true } && p.PlayerPawn.Value != null)
                    .Select(p => (object)new
                    {
                        name = p.PlayerName,
                        team = p.TeamNum,
                        moveType = p.PlayerPawn.Value!.MoveType.ToString(),
                        collision = CollisionState.Of(p.PlayerPawn.Value!),
                        mins = new[] { p.PlayerPawn.Value!.Collision.Mins.X, p.PlayerPawn.Value!.Collision.Mins.Y, p.PlayerPawn.Value!.Collision.Mins.Z },
                        maxs = new[] { p.PlayerPawn.Value!.Collision.Maxs.X, p.PlayerPawn.Value!.Collision.Maxs.Y, p.PlayerPawn.Value!.Collision.Maxs.Z },
                    }).ToList());
                await Respond(context, 200, new { players });
            }
            else if (route == ("GET", "/practice"))
            {
                await Respond(context, 200, new { throws = await OnMainThread(TakePractice) });
            }
            else if (route == ("GET", "/events"))
            {
                await Respond(context, 200, new { events = await OnMainThread(TakeEvents) });
            }
            else if (route == ("POST", "/botthrow"))
            {
                var request = await JsonSerializer.DeserializeAsync<BotThrowBatchRequest>(context.Request.InputStream, Json)
                    ?? throw new ArgumentException("body is required");
                if (request.Throws.Any(t => t.Feet.Length != 3))
                {
                    throw new ArgumentException("every throw needs feet with 3 components");
                }
                await Respond(context, 200, new { results = await BotThrowBatchAsync(request) });
            }
            else if (route == ("POST", "/blast"))
            {
                var request = await JsonSerializer.DeserializeAsync<BlastBatchRequest>(context.Request.InputStream, Json)
                    ?? throw new ArgumentException("body is required");
                if (request.Blasts.Any(b => b.Pos.Length != 3 || b.Victims.Any(v => v.Feet.Length != 3)))
                {
                    throw new ArgumentException("every blast needs pos, and every victim feet, with 3 components");
                }
                await Respond(context, 200, new { results = await BlastBatchAsync(request) });
            }
            else
            {
                await Respond(context, 404, new { error = "not found" });
            }
        }
        catch (Exception e)
        {
            Logger.LogError(e, "GrenadeLab request failed");
            await Respond(context, 500, new { error = e.Message });
        }
    }

    /// <summary>
    /// Spawns one grenade per throw and completes when all of them have come to rest.
    /// </summary>
    // The stand-in is a flashbang projectile with its fuse pushed out of reach.
    // A smoke created with CreateEntityByName isn't fully constructed and crashes
    // the Windows server on its first think (cs2-smoke-solver saw it merely never
    // pop on Linux); the native smoke Create() needs a build-specific signature.
    // Flashbangs are created this way in ed0ard's CS2-Bot-NadeSystem. Smokes and
    // flashes share CBaseCSGrenadeProjectile's flight code, so only the bounce
    // factor needs setting to the smoke's measured 0.45.
    Task<ThrowResult[]> ThrowBatch(ThrowBatchRequest request)
    {
        var results = request.Throws.Select(_ => new ThrowResult()).ToArray();
        var done = new TaskCompletionSource<ThrowResult[]>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (results.Length == 0)
        {
            done.SetResult(results);
            return done.Task;
        }

        var remaining = results.Length;
        void Finish()
        {
            if (--remaining == 0)
            {
                if (request.Blockers is { Count: > 0 } && _botBatch == null)
                {
                    ReleaseBlockers();
                }
                done.SetResult(results);
            }
        }

        var maxTicks = (int)(request.MaxSeconds * TicksPerSecond);
        if (request.Entity is not ("flashbang_projectile" or "hegrenade_projectile"))
        {
            throw new ArgumentException($"stand-ins can't be {request.Entity}");
        }
        var elasticity = request.Elasticity ?? (request.Entity == "flashbang_projectile" ? SmokeElasticity : null);
        _mainThread.Enqueue(() =>
        {
            if (request.Blockers is { Count: > 0 } && _botBatch == null)
            {
                PlaceBlockers(request.Blockers, request.BlockerPatch, []);
            }
            if (request.ParkBots)
            {
                ParkBystanders(_workers.Select(w => w.Bot).Concat(_blockers.Select(b => b.Bot)).ToList());
            }
            for (var i = 0; i < results.Length; i++)
            {
                var spec = request.Throws[i];
                var projectile = Utilities.CreateEntityByName<CBaseCSGrenadeProjectile>(request.Entity);
                if (projectile == null)
                {
                    results[i].Status = "spawn_failed";
                    Finish();
                    continue;
                }
                var pos = new Vector(spec.Pos[0], spec.Pos[1], spec.Pos[2]);
                var vel = new Vector(spec.Vel[0], spec.Vel[1], spec.Vel[2]);
                var angles = new QAngle(0, 0, 0);
                // Same order as CS2-Bot-NadeSystem: place it before spawning, then
                // again after, because DispatchSpawn resets the velocity.
                projectile.TeamNum = (byte)CsTeam.Terrorist;
                if (elasticity is { } e)
                {
                    projectile.Elasticity = e;
                }
                projectile.InitialPosition.X = pos.X;
                projectile.InitialPosition.Y = pos.Y;
                projectile.InitialPosition.Z = pos.Z;
                projectile.InitialVelocity.X = vel.X;
                projectile.InitialVelocity.Y = vel.Y;
                projectile.InitialVelocity.Z = vel.Z;
                projectile.Teleport(pos, angles, vel);
                projectile.DispatchSpawn();
                projectile.Teleport(pos, angles, vel);
                projectile.DetonateTime = Server.CurrentTime + FuseSeconds;
                if (request.GrenadePatch is { } patch)
                {
                    ApplyPatch(projectile, patch);
                }
                _flights.Add(new Flight
                {
                    Projectile = projectile, Result = results[i], OnDone = Finish, MaxTicks = maxTicks,
                    Patch = request.GrenadePatch, Trace = request.Trace, SpawnTick = Server.TickCount,
                    FuseTicks = request.FuseTicks,
                });
            }
            foreach (var blast in request.Blasts ?? [])
            {
                var pos = new Vector(blast.Pos[0], blast.Pos[1], blast.Pos[2]);
                AddTimer(blast.Ticks / (float)TicksPerSecond, () => SetOffHe(pos, request.BlastDamage, request.BlastRadius, null));
            }
        });
        return done.Task;
    }

    void AdvanceFlights()
    {
        var boxes = _flights.Count > 0 ? PlayerBoxes() : [];
        for (var i = _flights.Count - 1; i >= 0; i--)
        {
            var flight = _flights[i];
            var result = flight.Result;
            if (flight.Detonation is { } blast)
            {
                // The game blew it up (a real HE); the entity may already be gone.
                result.Status = "detonated";
                result.Rest = [blast.X, blast.Y, blast.Z];
                result.DetonateTicks = flight.DetonateTick - flight.SpawnTick;
                if (flight.Trace)
                {
                    (result.Path ??= []).Add(result.Rest);
                }
                if (flight.HitsPlayers && (result.HitEnemy == true || result.Nearest < ContactDistance))
                {
                    result.Status = "collided";
                }
            }
            else if (!flight.Projectile.IsValid || flight.Projectile.AbsOrigin is not { } origin)
            {
                result.Status = "lost";
            }
            else
            {
                result.Ticks++;
                if (flight.Patch is { EveryTick: true } patch)
                {
                    ApplyPatch(flight.Projectile, patch);
                }
                TrackNearest(flight, new Vec3(origin.X, origin.Y, origin.Z), boxes);
                if (flight.Trace)
                {
                    result.PathStart ??= Server.TickCount - flight.SpawnTick;
                    (result.Path ??= []).Add([origin.X, origin.Y, origin.Z]);
                }
                result.Bounces = flight.Projectile.Bounces;
                if (flight.Projectile.HasEverHitEnemy)
                {
                    result.HitEnemy = true;
                }
                var v = flight.Projectile.AbsVelocity;
                var speed = MathF.Sqrt(v.X * v.X + v.Y * v.Y + v.Z * v.Z);
                flight.StillTicks = speed < RestSpeed ? flight.StillTicks + 1 : 0;
                if (flight.FuseTicks is { } fuse && Server.TickCount - flight.SpawnTick >= fuse)
                {
                    result.Status = "detonated";
                    result.DetonateTicks = Server.TickCount - flight.SpawnTick;
                }
                else if (!flight.Detonates && flight.FuseTicks == null && flight.StillTicks >= RestTicks)
                {
                    result.Status = "rest";
                }
                else if (result.Ticks >= flight.MaxTicks)
                {
                    result.Status = "timeout";
                }
                else
                {
                    continue;
                }
                result.Rest = [origin.X, origin.Y, origin.Z];
                if (result.Status == "rest" && flight.HitsPlayers && (result.HitEnemy == true || result.Nearest < ContactDistance))
                {
                    result.Status = "collided";
                }
                if (flight.Trace)
                {
                    result.CollisionAtEnd = CollisionState.Of(flight.Projectile);
                }
                if (!flight.KeepProjectile)
                {
                    flight.Projectile.Remove();
                }
            }
            _flights.RemoveAt(i);
            flight.OnDone();
        }
    }

    static List<object> Spawns(string designerName) =>
        Utilities.FindAllEntitiesByDesignerName<SpawnPoint>(designerName)
            .Where(s => s.IsValid && s.AbsOrigin != null)
            .Select(s => (object)new
            {
                pos = new[] { s.AbsOrigin!.X, s.AbsOrigin.Y, s.AbsOrigin.Z },
                yaw = s.AbsRotation?.Y ?? 0f,
                priority = s.Priority,
                enabled = s.Enabled,
            })
            .ToList();

    Task<T> OnMainThread<T>(Func<T> work)
    {
        var result = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
        _mainThread.Enqueue(() =>
        {
            try
            {
                result.SetResult(work());
            }
            catch (Exception e)
            {
                result.SetException(e);
            }
        });
        return result.Task;
    }

    static async Task Respond(HttpListenerContext context, int status, object body)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(body, Json);
        context.Response.StatusCode = status;
        context.Response.ContentType = "application/json";
        context.Response.ContentLength64 = bytes.Length;
        await context.Response.OutputStream.WriteAsync(bytes);
        context.Response.Close();
    }
}
