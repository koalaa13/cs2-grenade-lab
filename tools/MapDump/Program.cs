// Exports a CS2 map's visible geometry - the world meshes and every prop placed in it - to one glTF binary
// (.glb), for ray casting what a player sees from a spot (grenadelab/geometry.py). Runs where the game files
// are: the map's own package, plus the game's shared one (pak01, ~50 GB), which holds most props.
//
//   MapDump <game/csgo dir> <map> <out.glb> [--textures]
//   MapDump <game/csgo dir> <map> <out.nav> --nav
//   e.g. MapDump D:\cs2-server\game\csgo de_mirage D:\cs2-server\grenadelab\de_mirage.glb
//
// --nav instead copies the map's nav mesh (maps/<map>.nav in its package) out as it is, for tools/NavDump.
//
// --textures also exports the materials: their colour textures as PNGs next to the .glb, shrunk to at most
// TextureSize pixels, so painted marks on walls and floors can be seen; each material's extras name its textures.
// The textures go out as they are (not adapted to glTF's channels): adapting needs the game's compiled shaders,
// which this ValveResourceFormat can't read (VCS 72), and it then drops the alpha that cuts railings and leaves out.
// The other textures (normals, roughness, ...) are deleted: nothing here uses them.
//
// Built on the Mac for Windows: dotnet publish tools/MapDump -c Release -r win-x64 --self-contained
using System.Diagnostics;
using System.Text.Json.Nodes;
using SkiaSharp;
using SteamDatabase.ValvePak;
using ValveResourceFormat.IO;

const int TextureSize = 256;

if (args.Length is not (3 or 4) || (args.Length == 4 && args[3] is not ("--textures" or "--nav")))
{
    Console.Error.WriteLine("usage: MapDump <game/csgo dir> <map> <out.glb> [--textures]\n"
        + "       MapDump <game/csgo dir> <map> <out.nav> --nav");
    return 1;
}
var (csgo, map, output) = (args[0], args[1], args[2]);
var textured = args.Length == 4 && args[3] == "--textures";
var mapPackage = Path.Combine(csgo, "maps", $"{map}.vpk");
if (args.Length == 4 && args[3] == "--nav")
{
    using var navPackage = new Package();
    navPackage.Read(mapPackage);
    var entry = navPackage.FindEntry($"maps/{map}.nav");
    if (entry == null)
    {
        Console.Error.WriteLine($"maps/{map}.nav is not in {mapPackage}: the map has no nav mesh");
        return 2;
    }
    navPackage.ReadEntry(entry, out var nav);
    File.WriteAllBytes(output, nav);
    Console.WriteLine($"maps/{map}.nav: {nav.Length / 1e3:F0} kB -> {output}");
    return 0;
}
// The CS2 server runs on the same PC, and decoding textures keeps every core busy for minutes.
Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.BelowNormal;

using var package = new Package();
package.Read(mapPackage);
using var loader = new GameFileLoader(package, mapPackage);
loader.AddPackageToSearch(Path.Combine(csgo, "pak01_dir.vpk"));

var world = loader.LoadFileCompiled($"maps/{map}/world.vwrld")
    ?? throw new FileNotFoundException($"maps/{map}/world.vwrld_c not in {mapPackage}");
var exporter = new GltfModelExporter(loader)
{
    // Only the summary: a textured export reports thousands of files.
    ProgressReporter = new Progress<string>(line =>
    {
        if (!line.StartsWith("Creating mesh", StringComparison.Ordinal) && !line.Contains("Exported texture", StringComparison.Ordinal))
        {
            Console.WriteLine(line);
        }
    }),
    ExportMaterials = textured,
    ExportAnimations = false,
    AdaptTextures = false,
    SatelliteImages = true,
    ExportExtras = true,
};
var started = DateTime.Now;
exporter.Export(world, output, CancellationToken.None);
Console.WriteLine($"{map}: {new FileInfo(output).Length / 1e6:F0} MB -> {output} in {(DateTime.Now - started).TotalSeconds:F0} s");
if (textured)
{
    ShrinkTextures(output);
}
return 0;

// Keep only the colour textures the materials use (g_tColor, g_tColor1, g_tLayer2Color, ...), at most TextureSize
// pixels on a side.
static void ShrinkTextures(string glb)
{
    var directory = Path.GetDirectoryName(Path.GetFullPath(glb))!;
    var doc = ReadJsonChunk(glb);
    var keep = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
    foreach (var material in doc["materials"]?.AsArray() ?? [])
    {
        foreach (var (key, value) in material?["extras"]?["vmat"]?["TextureParams"]?.AsObject() ?? [])
        {
            if (System.Text.RegularExpressions.Regex.IsMatch(key, "^g_t(Layer\\d)?Color\\d?$") && value?.GetValue<string>() is { } texture)
            {
                keep.Add(Path.ChangeExtension(Path.GetFileName(texture), "png"));
            }
        }
    }
    long before = 0, after = 0;
    var kept = 0;
    foreach (var file in Directory.GetFiles(directory, "*.png"))
    {
        before += new FileInfo(file).Length;
        if (!keep.Contains(Path.GetFileName(file)))
        {
            File.Delete(file);
            continue;
        }
        using (var bitmap = SKBitmap.Decode(file))
        {
            var scale = Math.Min(1.0, (double)TextureSize / Math.Max(bitmap.Width, bitmap.Height));
            if (scale < 1)
            {
                var info = new SKImageInfo(Math.Max(1, (int)(bitmap.Width * scale)), Math.Max(1, (int)(bitmap.Height * scale)));
                using var small = bitmap.Resize(info, new SKSamplingOptions(SKFilterMode.Linear, SKMipmapMode.Linear));
                using var image = SKImage.FromBitmap(small);
                using var png = image.Encode(SKEncodedImageFormat.Png, 100);
                File.WriteAllBytes(file, png.ToArray());
            }
        }
        after += new FileInfo(file).Length;
        kept++;
    }
    Console.WriteLine($"textures: kept {kept} base colour images ({after / 1e6:F0} MB, were {before / 1e6:F0} MB with the other maps)");
}

static JsonNode ReadJsonChunk(string glb)
{
    var bytes = File.ReadAllBytes(glb);
    var length = BitConverter.ToInt32(bytes, 12);
    return JsonNode.Parse(bytes.AsSpan(20, length)) ?? throw new InvalidDataException($"no JSON in {glb}");
}
