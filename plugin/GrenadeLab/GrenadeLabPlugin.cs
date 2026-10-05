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
// Flashes: FuseSeconds, the stand-in goes off this long after it appears, as a thrown flash does (null: never, a
// smoke's stand-in; KeepGameFuse: leave whatever fuse the game gave it, to measure it); Elasticity, its bounce; Victims,
// bots standing where the enemies are, blinded by the flashes (the request first waits for bots to join). Thrower: a
// bot parked above the map throws every stand-in, as far as the game knows; Arm: the input the game arms grenades a
// map spawns with (InitializeSpawnFromWorld). Which of them a stand-in flash needs to go off: measure_flashes.
// HEs: FuseTicks, report where each stand-in is this many ticks after it appeared (status "detonated") instead of
// waiting until it rests - where an HE goes off. Park: where bots wait above the map (see Park; default: Mirage's).
// Molotovs: Grenade "molotov" or "incgrenade" spawns a molotov projectile by name instead of a flashbang (its bounce
// Elasticity, GravityScale and fuse FuseSeconds as given), followed until it bursts and, with Burn, its fire burns out
// (GrenadeLabPlugin.Molotov.cs). Measured: one created so never bursts. BurstSlope: a flashbang stand-in for a molotov,
// done (status "detonated") at its first touch of a surface at most this many degrees from flat - where a molotov
// bursts - or at FuseTicks, a molotov's fuse in the air.
public record ThrowBatchRequest(List<ThrowSpec> Throws, float MaxSeconds = 20f, bool ParkBots = true,
    List<BlockerSpec>? Blockers = null, CollisionPatch? BlockerPatch = null, CollisionPatch? GrenadePatch = null,
    bool Trace = false, float? Elasticity = null, float? FuseSeconds = null, bool KeepGameFuse = false,
    List<FlashVictimSpec>? Victims = null, bool Thrower = false, bool Arm = false, int? FuseTicks = null,
    float[]? Park = null, string? Grenade = null, float? GravityScale = null, bool Burn = true, float? BurstSlope = null);

public class ThrowResult
{
    // "rest", "timeout" (still moving at MaxSeconds), "lost" (entity vanished) or "spawn_failed";
    // "collided" when it came to rest but may have touched a player (see Nearest), so it isn't what the
    // throw does on an empty map; "detonated" for a flash or HE that went off (Rest: where), or a stand-in at its
    // FuseTicks. "busy" or "no_bot": the request needed bots (victims) it couldn't have.
    public string Status { get; set; } = "flying";
    public float[]? Rest { get; set; }
    public int Ticks { get; set; }
    public int Bounces { get; set; }
    // Server ticks from the grenade appearing to its detonation, and to the first point of Path (one point a tick).
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? DetonateTicks { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? PathStart { get; set; }
    // Flashes: the fuse the stand-in was given (DetonateTime after it appeared).
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? Fuse { get; set; }
    // Flashes: how long it blinded each victim (player_blind; 0: not at all, null: that victim wasn't placed), and
    // its thrower; the details of every blind, for measuring.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float?[]? Blinds { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float? SelfBlind { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public List<BlindDetail>? BlindDetails { get; set; }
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
    // Molotovs: the fire, flame by flame, and the damage it did.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public FireRecord? Fire { get; set; }
    // A molotov's stand-in (BurstSlope): the normal of the surface it burst on, and the velocity it hit it with.
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float[]? Normal { get; set; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public float[]? Impact { get; set; }
}

/// <summary>
/// HTTP API for driving the test server from the Mac.
///   GET  /status  -> map, tick, player count, CS2 build, plugin (SHA-1 of this DLL)
///   POST /cvars   -> {"names": [...]} -> {"values": {name: value as text, or null if there's no such cvar}}
///   POST /exec    -> {"command": "..."} runs a server console command
///   POST /throw   -> {"throws": [{"pos": [x,y,z], "vel": [x,y,z]}, ...]} spawns grenades and
///                    answers once every one has come to rest (or, flashes, gone off): {"results": [{"status",
///                    "rest", "ticks", ...}], "victims": [where each victim stood]}
///   POST /botthrow -> {"throws": [{"feet": [x,y,z], "pitch", "yaw"}, ...], "bots": n,
///                    "grenade": "smoke"|"flash"|"he"|"molotov"|"incgrenade"}
///                    bots really throw smokes, flashes, HEs or molotovs; answers once all have come to rest, gone off or
///                    (molotovs) burned out:
///                    {"results": [{"status", "feet", "release", "velocity", "rest", "ticks", "bounces", ...}],
///                    "victims": [...]}. An HE throw with "blastAt" is a blast: set off there, the damage to each
///                    blocker in "victims" (GrenadeLabPlugin.HE.cs)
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
        // Server tick the grenade appeared on.
        public int SpawnTick;
        // A real flash or HE: done when the game sets it off (OnFlashDetonate or the HE's event fill in where and when),
        // not when it rests.
        public bool Detonates;
        public Vec3? Detonation;
        public int DetonateTick;
        // An HE stand-in, or a bot's HE kept from going off: done this many ticks after it appeared.
        public int? FuseTicks;
        // A blast (HE file): held still here every tick, to go off at BlastAt; the damage to each blocker.
        public Vec3? Pin;
        public Vec3? BlastAt;
        public VictimDamage[]? Victims;
        // A molotov: done when its fire has burned out (GrenadeLabPlugin.Molotov.cs).
        public MolotovWatch? Molotov;
        // A molotov's stand-in: done at its first touch of a surface whose normal is at least this close to straight up
        // (cosine), and what it needs to tell (StandInBursts).
        public float? BurstCos;
        public Vec3? LastVelocity;
        public Vec3? LastPosition;
        public int LastBounces;
        // Set to end the flight with this status on the next tick.
        public string? EndStatus;
        // Applied again on every tick when it says so.
        public CollisionPatch? Patch;
        public bool Trace;
        public Vec3? Last;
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
            HoldParked();
            AdvanceBlasts();
            HoldFloating();
        });
        RegisterBotEvents();
        RegisterFlashEvents();
        RegisterHeEvents();
        RegisterMolotovEvents();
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
        _detonating.Clear();
        _blastQueue.Clear();
        _armed = null;
        _botBatch = null;
        _workers.Clear();
        _blockers.Clear();
        _victims.Clear();
        _victimThrows = false;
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
            else if (route == ("POST", "/cvars"))
            {
                var body = await JsonSerializer.DeserializeAsync<JsonElement>(context.Request.InputStream);
                var names = body.GetProperty("names").EnumerateArray().Select(n => n.GetString() ?? "").ToList();
                var values = await OnMainThread(() => names.ToDictionary(n => n, ConVarValue));
                await Respond(context, 200, new { values });
            }
            else if (route == ("POST", "/throw"))
            {
                var request = await JsonSerializer.DeserializeAsync<ThrowBatchRequest>(context.Request.InputStream, Json)
                    ?? throw new ArgumentException("body is required");
                if (request.Throws.Any(t => t.Pos.Length != 3 || t.Vel.Length != 3))
                {
                    throw new ArgumentException("every throw needs pos and vel with 3 components");
                }
                var (results, victims) = await ThrowBatch(request);
                await Respond(context, 200, new { results, victims });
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
                        origin = p.PlayerPawn.Value!.AbsOrigin is { } o ? new[] { o.X, o.Y, o.Z } : null,
                        health = p.PlayerPawn.Value!.Health,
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
                if (request.Grenade is not ("smoke" or "flash" or "he" or "molotov" or "incgrenade"))
                {
                    throw new ArgumentException("grenade must be smoke, flash, he, molotov or incgrenade");
                }
                var (results, victims) = await BotThrowBatchAsync(request);
                await Respond(context, 200, new { results, victims });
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
    Task<(ThrowResult[] Results, List<float[]?>? Victims)> ThrowBatch(ThrowBatchRequest request)
    {
        var results = request.Throws.Select(_ => new ThrowResult()).ToArray();
        var done = new TaskCompletionSource<(ThrowResult[], List<float[]?>?)>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (results.Length == 0)
        {
            done.SetResult((results, null));
            return done.Task;
        }

        var victims = request.Victims is { Count: > 0 };
        // Victims and a thrower are bots: such a request first makes sure there are some.
        var needsBots = victims || request.Thrower;
        CCSPlayerPawn? thrower = null;
        List<float[]?>? victimFeet = null;
        var remaining = results.Length;
        void Finish()
        {
            if (--remaining == 0)
            {
                if (request.Blockers is { Count: > 0 } && _botBatch == null)
                {
                    ReleaseBlockers();
                }
                if (needsBots && _victimThrows)
                {
                    victimFeet = VictimFeet();
                    ReleaseVictims();
                    _victimThrows = false;
                    _lastBatchEnd = Server.CurrentTime;
                    _botsDismissed = false;
                }
                done.SetResult((results, victimFeet));
            }
        }

        var maxTicks = (int)(request.MaxSeconds * TicksPerSecond);
        var molotov = request.Grenade is { } grenade && IsMolotov(grenade);
        void Spawn()
        {
            if (_botBatch == null)
            {
                UsePark(request.Park);
            }
            if (request.Blockers is { Count: > 0 } && _botBatch == null)
            {
                PlaceBlockers(request.Blockers, request.BlockerPatch, []);
            }
            if (request.ParkBots)
            {
                ParkBystanders(_workers.Select(w => w.Bot).Concat(_blockers.Select(b => b.Bot)).Concat(VictimBots()).ToList());
            }
            for (var i = 0; i < results.Length; i++)
            {
                var spec = request.Throws[i];
                CBaseCSGrenadeProjectile? projectile = molotov
                    ? Utilities.CreateEntityByName<CMolotovProjectile>("molotov_projectile")
                    : Utilities.CreateEntityByName<CFlashbangProjectile>("flashbang_projectile");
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
                projectile.Elasticity = request.Elasticity ?? SmokeElasticity;
                if (request.GravityScale is { } gravity)
                {
                    projectile.GravityScale = gravity;
                }
                if (molotov)
                {
                    projectile.As<CMolotovProjectile>().IsIncGrenade = request.Grenade == "incgrenade";
                }
                projectile.InitialPosition.X = pos.X;
                projectile.InitialPosition.Y = pos.Y;
                projectile.InitialPosition.Z = pos.Z;
                projectile.InitialVelocity.X = vel.X;
                projectile.InitialVelocity.Y = vel.Y;
                projectile.InitialVelocity.Z = vel.Z;
                projectile.Teleport(pos, angles, vel);
                projectile.DispatchSpawn();
                if (request.Arm)
                {
                    projectile.AcceptInput("InitializeSpawnFromWorld");
                }
                projectile.Teleport(pos, angles, vel);
                if (thrower != null)
                {
                    projectile.Thrower.Raw = thrower.EntityHandle.Raw;
                    projectile.OriginalThrower.Raw = thrower.EntityHandle.Raw;
                }
                if (!request.KeepGameFuse)
                {
                    projectile.DetonateTime = Server.CurrentTime + (request.FuseSeconds ?? FuseSeconds);
                }
                if (request.GrenadePatch is { } patch)
                {
                    ApplyPatch(projectile, patch);
                }
                var flight = new Flight
                {
                    Projectile = projectile, Result = results[i], OnDone = Finish, MaxTicks = maxTicks,
                    Patch = request.GrenadePatch, Trace = request.Trace, SpawnTick = Server.TickCount,
                    // With a thrower it flies through the thrower's teammates (every bot), as a thrown one does.
                    Thrower = thrower?.Handle ?? 0, PassesTeam = thrower != null ? (int)CsTeam.Terrorist : 0,
                    HitsPlayers = thrower != null, FuseTicks = request.FuseTicks,
                    Molotov = molotov ? new MolotovWatch { Burn = request.Burn } : null,
                    BurstCos = request.BurstSlope is { } slope ? MathF.Cos(slope * MathF.PI / 180f) : null,
                };
                if (molotov)
                {
                    results[i].Fuse = projectile.DetonateTime - Server.CurrentTime;
                }
                else if (request.FuseSeconds != null || request.KeepGameFuse)
                {
                    results[i].Fuse = projectile.DetonateTime - Server.CurrentTime;
                    TrackDetonation(flight, projectile);
                }
                _flights.Add(flight);
            }
        }

        _mainThread.Enqueue(() =>
        {
            if (!needsBots)
            {
                Spawn();
                return;
            }
            // Victims are bots: they can't stand anywhere while a bot batch (or another such request) uses them.
            if (_botBatch != null || _victimThrows)
            {
                foreach (var result in results)
                {
                    result.Status = "busy";
                }
                done.SetResult((results, null));
                return;
            }
            _victimThrows = true;
            void NoBots()
            {
                _victimThrows = false;
                ReleaseVictims();
                foreach (var result in results)
                {
                    result.Status = "no_bot";
                }
                done.SetResult((results, null));
            }
            EnsureBots((request.Victims?.Count ?? 0) + (request.Thrower ? 1 : 0), () => _victimThrows, () =>
            {
                PlaceVictims(request.Victims, []);
                if (victims && _victims.Count == 0)
                {
                    NoBots();
                    return;
                }
                if (request.Thrower)
                {
                    // Any bot but the victims, parked above the map (Spawn parks every other bot).
                    thrower = Bots().FirstOrDefault(b => b.PawnIsAlive && VictimBots().All(v => v != b))?.PlayerPawn.Value;
                    if (thrower == null)
                    {
                        NoBots();
                        return;
                    }
                }
                Spawn();
            }, NoBots);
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
            if (flight.Molotov is { } molotov)
            {
                if (!AdvanceMolotov(flight, molotov, boxes))
                {
                    continue;
                }
            }
            else if (flight.EndStatus is { } end)
            {
                result.Status = end;
                if (flight.Projectile.IsValid)
                {
                    flight.Projectile.Remove();
                }
            }
            else if (flight.Detonation is { } blast)
            {
                // The game set it off (a flash or an HE); the entity may already be gone.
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
                if (flight.BurstCos != null && StandInBursts(flight, new Vec3(origin.X, origin.Y, origin.Z),
                        new Vec3(v.X, v.Y, v.Z), flight.Projectile.Bounces))
                {
                    // Where a molotov bursts (Rest is the touch, already set).
                    result.Status = "detonated";
                    result.DetonateTicks = Server.TickCount - flight.SpawnTick;
                    flight.Projectile.Remove();
                    _flights.RemoveAt(i);
                    flight.OnDone();
                    continue;
                }
                if (flight.FuseTicks is { } fuse && Server.TickCount - flight.SpawnTick >= fuse)
                {
                    // Where an HE goes off (a stand-in, or a bot's HE kept from going off).
                    result.Status = "detonated";
                    result.DetonateTicks = Server.TickCount - flight.SpawnTick;
                }
                // A flash or HE can lie still before it goes off: it's followed until it does.
                else if (flight.StillTicks >= RestTicks && !flight.Detonates && flight.FuseTicks == null)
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
            if (flight.Detonates)
            {
                ForgetDetonation(flight);
            }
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
