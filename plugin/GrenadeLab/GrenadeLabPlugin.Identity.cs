using System.Globalization;
using System.Security.Cryptography;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Modules.Cvars;

namespace GrenadeLab;

public partial class GrenadeLabPlugin
{
    // Which plugin and which CS2 build answer, for GET /status: a search holds its run to both (a deploy or a game
    // update halfway would make the rest of the run measure something else), and every server should run the same
    // build. The plugin is the SHA-1 of the loaded DLL, the same as `shasum` of the build on the Mac.
    string? _pluginHash;
    string? _build;

    string PluginHash => _pluginHash ??= Try(() => Convert.ToHexStringLower(SHA1.HashData(File.ReadAllBytes(ModulePath))));

    // PatchVersion in game/csgo/steam.inf; the plugin lives in game/csgo/addons/counterstrikesharp/plugins/GrenadeLab.
    string Build => _build ??= Try(() => File.ReadLines(Path.Combine(ModuleDirectory, "..", "..", "..", "..", "steam.inf"))
        .Select(line => line.Split('=', 2))
        .Where(pair => pair.Length == 2 && pair[0].Trim() == "PatchVersion")
        .Select(pair => pair[1].Trim())
        .First());

    // A console variable's value as text, for POST /cvars: the client checks that a map plays by the same rules
    // (gravity, jump, movement) the throw models were measured with. Null if there's no such variable.
    static string? ConVarValue(string name)
    {
        var cvar = ConVar.Find(name);
        if (cvar == null)
        {
            return null;
        }
        var invariant = CultureInfo.InvariantCulture;
        return cvar.Type switch
        {
            ConVarType.Bool => cvar.GetPrimitiveValue<bool>() ? "1" : "0",
            ConVarType.Int16 => cvar.GetPrimitiveValue<short>().ToString(invariant),
            ConVarType.UInt16 => cvar.GetPrimitiveValue<ushort>().ToString(invariant),
            ConVarType.Int32 => cvar.GetPrimitiveValue<int>().ToString(invariant),
            ConVarType.UInt32 => cvar.GetPrimitiveValue<uint>().ToString(invariant),
            ConVarType.Int64 => cvar.GetPrimitiveValue<long>().ToString(invariant),
            ConVarType.UInt64 => cvar.GetPrimitiveValue<ulong>().ToString(invariant),
            ConVarType.Float32 => cvar.GetPrimitiveValue<float>().ToString(invariant),
            ConVarType.Float64 => cvar.GetPrimitiveValue<double>().ToString(invariant),
            _ => cvar.StringValue,
        };
    }

    // /status must answer whatever happens here.
    static string Try(Func<string> read)
    {
        try
        {
            return read();
        }
        catch (Exception)
        {
            return "unknown";
        }
    }
}
