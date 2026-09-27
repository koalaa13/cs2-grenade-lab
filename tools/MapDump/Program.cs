// Exports a CS2 map's visible geometry - the world meshes and every prop placed in it - to one glTF binary
// (.glb), for ray casting what a player sees from a spot (grenadelab/geometry.py). Runs where the game files
// are: the map's own package, plus the game's shared one (pak01, ~50 GB), which holds most props.
//
//   MapDump <game/csgo dir> <map> <out.glb>
//   e.g. MapDump D:\cs2-server\game\csgo de_mirage D:\cs2-server\grenadelab\de_mirage.glb
//
// Built on the Mac for Windows: dotnet publish tools/MapDump -c Release -r win-x64 --self-contained
using SteamDatabase.ValvePak;
using ValveResourceFormat.IO;

if (args.Length != 3)
{
    Console.Error.WriteLine("usage: MapDump <game/csgo dir> <map> <out.glb>");
    return 1;
}
var (csgo, map, output) = (args[0], args[1], args[2]);
var mapPackage = Path.Combine(csgo, "maps", $"{map}.vpk");

using var package = new Package();
package.Read(mapPackage);
using var loader = new GameFileLoader(package, mapPackage);
loader.AddPackageToSearch(Path.Combine(csgo, "pak01_dir.vpk"));

var world = loader.LoadFileCompiled($"maps/{map}/world.vwrld")
    ?? throw new FileNotFoundException($"maps/{map}/world.vwrld_c not in {mapPackage}");
// Geometry and material names only: textures would add gigabytes and ray casting doesn't use them.
var exporter = new GltfModelExporter(loader)
{
    ProgressReporter = new Progress<string>(Console.WriteLine),
    ExportMaterials = false,
    ExportAnimations = false,
    AdaptTextures = false,
    ExportExtras = true,
};
var started = DateTime.Now;
exporter.Export(world, output, CancellationToken.None);
Console.WriteLine($"{map}: {new FileInfo(output).Length / 1e6:F0} MB -> {output} in {(DateTime.Now - started).TotalSeconds:F0} s");
return 0;
