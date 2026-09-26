// Dumps the walkable areas of a CS2 .nav file (standing player hull) as JSON.
//
//   dotnet run --project tools/NavDump -- data/maps/de_mirage.nav data/maps/de_mirage.navareas.json
using System.Text.Json;
using ValveResourceFormat.NavMesh;

if (args.Length != 2)
{
    Console.Error.WriteLine("usage: NavDump <map.nav> <out.json>");
    return 1;
}

var nav = new NavMeshFile();
using (var stream = File.OpenRead(args[0]))
{
    nav.Read(stream);
}

var areas = (nav.GetHullAreas(0) ?? [])
    .Select(area => new
    {
        id = area.AreaId,
        corners = area.Corners.Select(c => new[] { c.X, c.Y, c.Z }).ToArray(),
    })
    .ToList();

File.WriteAllText(args[1], JsonSerializer.Serialize(new { areas }));
Console.WriteLine($"{areas.Count} areas -> {args[1]}");
return 0;
