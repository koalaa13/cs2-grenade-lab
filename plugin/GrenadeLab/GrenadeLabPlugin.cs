using System.Collections.Concurrent;
using System.Net;
using System.Text.Json;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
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

/// <summary>
/// HTTP API for driving the test server from the Mac.
///   GET  /status  -> map, tick, player count
///   POST /exec    -> {"command": "..."} runs a server console command
/// </summary>
public class GrenadeLabPlugin : BasePlugin, IPluginConfig<GrenadeLabConfig>
{
    public override string ModuleName => "GrenadeLab";
    public override string ModuleVersion => "0.1.0";

    public GrenadeLabConfig Config { get; set; } = new();

    // Game API calls are only safe on the server's main thread. HTTP requests
    // arrive on thread-pool threads, so they queue work here and OnTick runs it.
    readonly ConcurrentQueue<Action> _mainThread = new();
    HttpListener? _listener;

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
        });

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
        var bytes = JsonSerializer.SerializeToUtf8Bytes(body);
        context.Response.StatusCode = status;
        context.Response.ContentType = "application/json";
        context.Response.ContentLength64 = bytes.Length;
        await context.Response.OutputStream.WriteAsync(bytes);
        context.Response.Close();
    }
}
