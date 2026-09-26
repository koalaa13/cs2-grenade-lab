using System.Collections.Concurrent;
using System.Net;
using System.Text.Json;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Modules.Utils;
using Microsoft.Extensions.Logging;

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

public record ThrowBatchRequest(List<ThrowSpec> Throws, float MaxSeconds = 20f);

public class ThrowResult
{
    // "rest", "timeout" (still moving at MaxSeconds), "lost" (entity vanished) or "spawn_failed".
    public string Status { get; set; } = "flying";
    public float[]? Rest { get; set; }
    public int Ticks { get; set; }
    public int Bounces { get; set; }
}

/// <summary>
/// HTTP API for driving the test server from the Mac.
///   GET  /status  -> map, tick, player count
///   POST /exec    -> {"command": "..."} runs a server console command
///   POST /throw   -> {"throws": [{"pos": [x,y,z], "vel": [x,y,z]}, ...]} spawns grenades and
///                    answers once every one has come to rest: {"results": [{"status", "rest", "ticks"}]}
///   POST /botthrow -> {"throws": [{"feet": [x,y,z], "pitch", "yaw"}, ...], "bots": n} bots really throw
///                    smokes; answers once all have come to rest: {"results": [{"status", "feet", "release",
///                    "velocity", "rest", "ticks", "bounces"}]}
///   GET  /events   -> recent player deaths, team changes and disconnects (and clears them)
///   GET  /spawns   -> {"t": [...], "ct": [...]}: spawn points with pos, yaw, priority, enabled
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
        });
        RegisterBotEvents();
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
        _workers.Clear();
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
                done.SetResult(results);
            }
        }

        var maxTicks = (int)(request.MaxSeconds * TicksPerSecond);
        _mainThread.Enqueue(() =>
        {
            for (var i = 0; i < results.Length; i++)
            {
                var spec = request.Throws[i];
                var projectile = Utilities.CreateEntityByName<CFlashbangProjectile>("flashbang_projectile");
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
                projectile.Elasticity = SmokeElasticity;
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
                _flights.Add(new Flight { Projectile = projectile, Result = results[i], OnDone = Finish, MaxTicks = maxTicks });
            }
        });
        return done.Task;
    }

    void AdvanceFlights()
    {
        for (var i = _flights.Count - 1; i >= 0; i--)
        {
            var flight = _flights[i];
            var result = flight.Result;
            if (!flight.Projectile.IsValid || flight.Projectile.AbsOrigin is not { } origin)
            {
                result.Status = "lost";
            }
            else
            {
                result.Ticks++;
                var v = flight.Projectile.AbsVelocity;
                var speed = MathF.Sqrt(v.X * v.X + v.Y * v.Y + v.Z * v.Z);
                flight.StillTicks = speed < RestSpeed ? flight.StillTicks + 1 : 0;
                if (flight.StillTicks >= RestTicks)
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
                result.Bounces = flight.Projectile.Bounces;
                flight.Projectile.Remove();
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
