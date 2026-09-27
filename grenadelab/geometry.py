"""What a player can see: the map's visible geometry, and rays cast through it.

    scene = load_scene("de_mirage")
    hits = scene.cast(origins, directions)          # distance (inf: sky), surface kind and normal per ray
    scene.visible(a, b) / scene.visible_many(origins, targets)

tools/MapDump exports the map (world meshes and every placed prop) to data/maps/<map>.glb with ValveResourceFormat's
glTF exporter, in meters with Y up; here it becomes game units (inches, Z up) and one triangle list, cached as
data/maps/<map>.scene.npz. Surfaces are sorted by material, which the exporter keeps in each mesh's name:
  SOLID        walls, floors, props
  SEE_THROUGH  glass, fences, foliage: rays stop on them, but a player sees through them, and an edge of one is no
               aim point
and dropped: meshes the game never draws (light blockers), decals lying flat on walls, and entities of other game
modes (retake). Textures aren't exported, so painted marks on a wall are invisible here.
"""

import json
import re
import struct
from dataclasses import dataclass
from functools import cache

import numpy as np
from embreex import rtcore_scene
from embreex.mesh_construction import TriangleMesh

from grenadelab.nav import MAPS_DIR
from grenadelab.throws import Vec3

SOLID, SEE_THROUGH = 0, 1
# The glTF export is in meters.
INCH = 0.0254
DROPPED = re.compile(r"blocklight|mesh_overlay|^retake_", re.I)
SEE_THROUGH_MATERIALS = re.compile(r"glass|fence|branch|leaves|leaf|foliage|bush|grass|ivy|vine", re.I)
# A segment counts as unobstructed if nothing solid is closer than this to its far end (it ends on a surface,
# e.g. a player's feet on the floor).
END_SLACK = 1.0

_COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


@dataclass
class Hits:
    distance: np.ndarray  # (N,) inf where the ray hit nothing (sky)
    kind: np.ndarray      # (N,) SOLID / SEE_THROUGH, -1 for sky
    normal: np.ndarray    # (N, 3) unit normal of the surface hit, facing back along the ray; 0 for sky


class Scene:
    def __init__(self, vertices: np.ndarray, triangles: np.ndarray, kinds: np.ndarray):
        self.vertices, self.triangles, self.kinds = vertices, triangles, kinds
        self._all = _embree(vertices, triangles)
        # Line of sight ignores what a player sees through.
        self._solid = _embree(vertices, triangles[kinds == SOLID])

    def cast(self, origins: np.ndarray, directions: np.ndarray) -> Hits:
        """The first surface each ray hits (directions need not be unit length; distances are along unit ones)."""
        origins = np.asarray(origins, dtype=np.float32).reshape(-1, 3)
        directions = np.asarray(directions, dtype=np.float32).reshape(-1, 3)
        directions = directions / np.linalg.norm(directions, axis=1, keepdims=True)
        result = self._all.run(origins, directions, output=1)
        hit = result["primID"] >= 0
        distance = np.where(hit, result["tfar"], np.inf)
        kind = np.where(hit, self.kinds[np.maximum(result["primID"], 0)].astype(np.int8), np.int8(-1))
        normal = result["Ng"].astype(np.float32)
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
        normal *= -np.sign(np.sum(normal * directions, axis=1, keepdims=True))
        normal[~hit] = 0
        return Hits(distance, kind, normal)

    def visible_many(self, origins: np.ndarray, targets: np.ndarray) -> np.ndarray:
        """For each pair, whether nothing solid blocks the straight line from origin to target."""
        origins = np.asarray(origins, dtype=np.float32).reshape(-1, 3)
        targets = np.asarray(targets, dtype=np.float32).reshape(-1, 3)
        offsets = targets - origins
        lengths = np.linalg.norm(offsets, axis=1)
        directions = offsets / np.maximum(lengths, 1e-6)[:, None]
        blocked = self._solid.run(origins, directions, dists=np.maximum(lengths - END_SLACK, 0).astype(np.float32),
                                  query="OCCLUDED")
        return np.asarray(blocked) < 0

    def visible(self, a: Vec3, b: Vec3) -> bool:
        return bool(self.visible_many(np.array([a]), np.array([b]))[0])


def _embree(vertices: np.ndarray, triangles: np.ndarray):
    scene = rtcore_scene.EmbreeScene()
    TriangleMesh(scene, vertices[triangles].astype(np.float32))
    return scene


@cache
def load_scene(map_name: str) -> Scene:
    cached = MAPS_DIR / f"{map_name}.scene.npz"
    glb = MAPS_DIR / f"{map_name}.glb"
    if not cached.exists() or cached.stat().st_mtime < glb.stat().st_mtime:
        vertices, triangles, kinds = read_glb(glb)
        np.savez_compressed(cached, vertices=vertices, triangles=triangles, kinds=kinds)
    data = np.load(cached)
    return Scene(data["vertices"], data["triangles"], data["kinds"])


def surface_kind(mesh_name: str) -> int | None:
    """SOLID, SEE_THROUGH, or None for a mesh the game doesn't show in a match."""
    if DROPPED.search(mesh_name):
        return None
    return SEE_THROUGH if SEE_THROUGH_MATERIALS.search(mesh_name) else SOLID


def read_glb(path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every triangle of the glTF binary in game coordinates: vertices (V, 3), triangles (T, 3), kinds (T,)."""
    data = path.read_bytes()
    json_length, _ = struct.unpack_from("<II", data, 12)
    doc = json.loads(data[20:20 + json_length])
    binary_length, _ = struct.unpack_from("<II", data, 20 + json_length)
    binary = memoryview(data)[28 + json_length:28 + json_length + binary_length]

    def accessor(index: int) -> np.ndarray:
        a = doc["accessors"][index]
        view = doc["bufferViews"][a["bufferView"]]
        dtype = np.dtype(_COMPONENT[a["componentType"]])
        width = _WIDTH[a["type"]]
        stride = view.get("byteStride", dtype.itemsize * width)
        return np.ndarray((a["count"], width), dtype, binary, view.get("byteOffset", 0) + a.get("byteOffset", 0),
                          (stride, dtype.itemsize))

    vertices, triangles, kinds = [], [], []
    count = 0
    def walk(index: int, parent: np.ndarray) -> None:
        nonlocal count
        node = doc["nodes"][index]
        world = parent @ _local_matrix(node)
        kind = surface_kind(node.get("name", ""))
        if "mesh" in node and kind is not None:
            for primitive in doc["meshes"][node["mesh"]]["primitives"]:
                if primitive.get("mode", 4) != 4:
                    continue  # only triangle lists
                positions = accessor(primitive["attributes"]["POSITION"]).astype(np.float64)
                points = positions @ world[:3, :3].T + world[:3, 3]
                # glTF (X, Y, Z) in meters is game (y, z, x) in inches.
                vertices.append((points[:, [2, 0, 1]] / INCH).astype(np.float32))
                indices = accessor(primitive["indices"]).reshape(-1, 3).astype(np.int64) + count
                triangles.append(indices)
                kinds.append(np.full(len(indices), kind, dtype=np.uint8))
                count += len(positions)
        for child in node.get("children", []):
            walk(child, world)

    for root in doc["scenes"][doc.get("scene", 0)]["nodes"]:
        walk(root, np.eye(4))
    return np.concatenate(vertices), np.concatenate(triangles).astype(np.int32), np.concatenate(kinds)


def _local_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T  # column-major
    m = np.eye(4)
    if "scale" in node:
        m = np.diag([*node["scale"], 1.0]) @ m
    if "rotation" in node:
        x, y, z, w = node["rotation"]
        r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        rotation = np.eye(4)
        rotation[:3, :3] = r
        m = rotation @ m
    if "translation" in node:
        translation = np.eye(4)
        translation[:3, 3] = node["translation"]
        m = translation @ m
    return m
