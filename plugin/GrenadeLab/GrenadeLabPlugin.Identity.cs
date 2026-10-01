using System.Security.Cryptography;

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
