// Dumps the walkable areas of a CS2 .nav file (standing player hull) as JSON, and optionally how they
// connect: which area a player can walk (or drop, or climb a ladder) to from which.
//
//   dotnet run --project tools/NavDump -- data/maps/de_mirage.nav data/maps/de_mirage.navareas.json
//   dotnet run --project tools/NavDump -- data/maps/de_mirage.nav data/maps/de_mirage.navareas.json data/maps/de_mirage.navgraph.json
using System.Text.Json;
using ValveResourceFormat.NavMesh;

if (args.Length is not (2 or 3))
{
    Console.Error.WriteLine("usage: NavDump <map.nav> <areas.json> [graph.json]");
    return 1;
}

var nav = new NavMeshFile();
using (var stream = File.OpenRead(args[0]))
{
    nav.Read(stream);
}

var hullAreas = nav.GetHullAreas(0) ?? [];
var areas = hullAreas
    .Select(area => new
    {
        id = area.AreaId,
        corners = area.Corners.Select(c => new[] { c.X, c.Y, c.Z }).ToArray(),
    })
    .ToList();

File.WriteAllText(args[1], JsonSerializer.Serialize(new { areas }));
Console.WriteLine($"{areas.Count} areas -> {args[1]}");

if (args.Length == 3)
{
    // Connections are stored per edge of the area's polygon: connections[i] lists the areas reachable across
    // corners[i] -> corners[i + 1]. They are one-way (a drop from a ledge has no way back up).
    var ids = hullAreas.Select(a => a.AreaId).ToHashSet();
    var graph = hullAreas
        .Select(area => new
        {
            id = area.AreaId,
            flags = (ulong)area.DynamicAttributeFlags,
            connections = area.Connections
                .Select(edge => edge.Where(c => ids.Contains(c.AreaId)).Select(c => c.AreaId).ToArray())
                .ToArray(),
            laddersAbove = area.LaddersAbove,
            laddersBelow = area.LaddersBelow,
        })
        .ToList();
    var ladders = (nav.Ladders ?? []).Select(l => new
    {
        id = l.Id,
        top = new[] { l.Top.X, l.Top.Y, l.Top.Z },
        bottom = new[] { l.Bottom.X, l.Bottom.Y, l.Bottom.Z },
        width = l.Width,
        length = l.Length,
        topAreas = new[] { l.TopForwardArea, l.TopLeftArea, l.TopRightArea, l.TopBehindArea }
            .Where(a => a != null).Select(a => a!.AreaId).Distinct().ToArray(),
        bottomAreas = new[] { l.BottomArea, l.BottomLeftArea, l.BottomRightArea }
            .Where(a => a != null).Select(a => a!.AreaId).Distinct().ToArray(),
    }).ToList();
    File.WriteAllText(args[2], JsonSerializer.Serialize(new { areas = graph, ladders }));
    Console.WriteLine($"{graph.Count} areas, {graph.Sum(a => a.connections.Sum(e => e.Length))} connections, "
                      + $"{ladders.Count} ladders -> {args[2]}");
}
return 0;
