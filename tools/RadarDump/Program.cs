// Extracts a map's radar picture (the in-game overview, as PNG) and its overview file (where the picture sits in
// world coordinates) from the game's shared package, for drawing lineups on the radar (grenadelab/radar.py).
//
//   RadarDump <game/csgo dir> <map> <out dir>
//   e.g. RadarDump D:\cs2-server\game\csgo de_mirage D:\cs2-server\grenadelab\radar
//
// Built on the Mac for Windows: dotnet publish tools/RadarDump -c Release -r win-x64 --self-contained
using SkiaSharp;
using SteamDatabase.ValvePak;
using ValveResourceFormat;
using ValveResourceFormat.ResourceTypes;

if (args.Length != 3)
{
    Console.Error.WriteLine("usage: RadarDump <game/csgo dir> <map> <out dir>");
    return 1;
}
var (csgo, map, output) = (args[0], args[1], args[2]);
Directory.CreateDirectory(output);
using var package = new Package();
package.Read(Path.Combine(csgo, "pak01_dir.vpk"));

var found = 0;
foreach (var entry in package.Entries!.Values.SelectMany(e => e))
{
    var path = entry.GetFullPath();
    var radar = path.Contains($"overheadmaps/{map}") && path.EndsWith(".vtex_c");
    var overview = path.Contains($"overviews/{map}") && path.EndsWith(".txt");
    if (!radar && !overview)
    {
        continue;
    }
    package.ReadEntry(entry, out var data);
    var name = Path.GetFileNameWithoutExtension(path.Replace(".vtex_c", ""));
    if (overview)
    {
        File.WriteAllBytes(Path.Combine(output, name + ".txt"), data);
    }
    else
    {
        using var resource = new Resource();
        resource.Read(new MemoryStream(data));
        using var bitmap = ((Texture)resource.DataBlock!).GenerateBitmap();
        using var png = bitmap.Encode(SKEncodedImageFormat.Png, 100);
        File.WriteAllBytes(Path.Combine(output, name + ".png"), png.ToArray());
    }
    Console.WriteLine($"{path} -> {output}");
    found++;
}
Console.WriteLine($"{found} files");
return found > 0 ? 0 : 2;
