"""What a player can see: the map's visible geometry, and rays cast through it.

    scene = load_scene("de_mirage")
    hits = scene.cast(origins, directions)          # distance (inf: sky), surface kind and normal per ray
    scene.colour(hits)                              # the surface's base colour where each ray hit (textured)
    scene.visible(a, b) / scene.visible_many(origins, targets)

tools/MapDump exports the map (world meshes and every placed prop) to data/maps/<map>.glb with ValveResourceFormat's
glTF exporter, in meters with Y up; here it becomes game units (inches, Z up) and one triangle list, cached as
data/maps/<map>.scene.npz. With --textures it also exports each material's base colour image
(data/maps/<map>_textured/): then every triangle keeps its texture coordinates and material, and colour() looks up
the texel a ray hit (cached as <map>.textured.npz). Surfaces are sorted by material, which the exporter keeps in each
mesh's name:
  SOLID        walls, floors, props
  SEE_THROUGH  glass, fences, foliage: rays stop on them, but a player sees through them, and an edge of one is no
               aim point
and dropped: meshes the game never draws (light blockers), decals lying flat on walls, and entities of other game
modes (retake). Colours are the textures' own (albedo): no lighting, no shadows. Blend materials (plaster worn
through to brick, painted per vertex) show their first layer only: the per-vertex blend isn't applied. holes() tells
where a cut-out or translucent surface (railing, fence, leaves, glass) can be seen through (its texel's alpha).
"""

import json
import re
import struct
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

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
# Texture images are shrunk to at most this (tools/MapDump does too): finer than a wall's texel at aiming distance,
# and it keeps Mirage's 348 base colour images at ~90 MB in memory.
TEXTURE_SIZE = 256
# The colour of a surface without a texture.
PLAIN = (0.5, 0.5, 0.5, 1.0)

_COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


@dataclass
class Hits:
    distance: np.ndarray  # (N,) inf where the ray hit nothing (sky)
    kind: np.ndarray      # (N,) SOLID / SEE_THROUGH, -1 for sky
    normal: np.ndarray    # (N, 3) unit normal of the surface hit, facing back along the ray; 0 for sky
    triangle: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int32))  # (N,) index into Scene.triangles, -1
    # (N, 2) where on the triangle: the hit is (1 - u - v) a + u b + v c of its corners (Embree's convention).
    barycentric: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), np.float32))


@dataclass
class Textures:
    """Per-vertex texture coordinates, a material per triangle, and each material's base colour."""
    uv: np.ndarray                 # (V, 2) glTF convention: (0, 0) is the image's top left, and it repeats
    material: np.ndarray           # (T,) index into images/tints, -1 for none
    images: list[np.ndarray]       # per material: (h, w, 4) uint8 sRGB colour and alpha (translucency)
    tints: np.ndarray              # (M, 4) the material's colour factor, applied to the image (sRGB)
    # (M,) below which alpha is a hole a player sees through (cut-out railings and leaves, translucent glass); 0 for
    # opaque materials, whose alpha means something else.
    cutoffs: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))


class Scene:
    def __init__(self, vertices: np.ndarray, triangles: np.ndarray, kinds: np.ndarray, textures: Textures | None = None):
        self.vertices, self.triangles, self.kinds = vertices, triangles, kinds
        self.textures = textures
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
        # Embree leaves garbage in the normals of misses: only the hits' are read.
        normal = np.zeros((len(hit), 3), np.float32)
        ng = result["Ng"][hit].astype(np.float32)
        ng /= np.maximum(np.linalg.norm(ng, axis=1, keepdims=True), 1e-12)
        normal[hit] = ng * -np.sign(np.sum(ng * directions[hit], axis=1, keepdims=True))
        barycentric = np.stack([result["u"], result["v"]], axis=1).astype(np.float32)
        return Hits(distance, kind, normal, result["primID"].astype(np.int32), barycentric)

    def colour(self, hits: Hits) -> np.ndarray:
        """(N, 4) base colour (sRGB, 0..1) and alpha of the surface each ray hit, from its material's texture;
        PLAIN without textures, 0 for sky. Bilinear, as the game filters textures: with the nearest texel the shrunk
        images turn into blocks whose borders read as painted edges."""
        out = np.zeros((len(hits.distance), 4), np.float32)
        rows = np.nonzero(hits.triangle >= 0)[0]
        if self.textures is None:
            out[rows] = PLAIN
            return out
        t = self.textures
        corners = self.triangles[hits.triangle[rows]]
        u, v = hits.barycentric[rows, 0:1], hits.barycentric[rows, 1:2]
        st = (1 - u - v) * t.uv[corners[:, 0]] + u * t.uv[corners[:, 1]] + v * t.uv[corners[:, 2]]
        materials = t.material[hits.triangle[rows]]
        for m in np.unique(materials):
            chosen = materials == m
            if m < 0:
                out[rows[chosen]] = PLAIN
                continue
            out[rows[chosen]] = _bilinear(t.images[m], st[chosen]) * t.tints[m]
        return out

    def holes(self, hits: Hits, colour: np.ndarray) -> np.ndarray:
        """Which rays hit a hole of a cut-out or translucent surface (colour from colour(hits))."""
        if self.textures is None or not len(self.textures.cutoffs):
            return np.zeros(len(hits.distance), bool)
        hit = hits.triangle >= 0
        cutoff = np.where(hit, self.textures.cutoffs[np.maximum(self.textures.material[np.maximum(hits.triangle, 0)], 0)], 0)
        return hit & (self.textures.material[np.maximum(hits.triangle, 0)] >= 0) & (colour[:, 3] < cutoff)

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


def _bilinear(image: np.ndarray, st: np.ndarray) -> np.ndarray:
    """(N, 4) colour of a repeating RGBA image at texture coordinates st, 0..1, interpolated between texel centres."""
    h, w = image.shape[:2]
    x, y = st[:, 0] * w - 0.5, st[:, 1] * h - 0.5
    x0, y0 = np.floor(x), np.floor(y)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    x0, y0 = x0.astype(np.int64) % w, y0.astype(np.int64) % h
    x1, y1 = (x0 + 1) % w, (y0 + 1) % h
    texel = lambda yy, xx: image[yy, xx].astype(np.float32)
    top = texel(y0, x0) * (1 - fx) + texel(y0, x1) * fx
    bottom = texel(y1, x0) * (1 - fx) + texel(y1, x1) * fx
    return (top * (1 - fy) + bottom * fy) / np.float32(255)


def _embree(vertices: np.ndarray, triangles: np.ndarray):
    scene = rtcore_scene.EmbreeScene()
    TriangleMesh(scene, vertices[triangles].astype(np.float32))
    return scene


@cache
def load_scene(map_name: str) -> Scene:
    """The map's scene: textured if tools/MapDump --textures was run (data/maps/<map>_textured/), else geometry only."""
    textured = MAPS_DIR / f"{map_name}_textured" / f"{map_name}.glb"
    if textured.exists():
        return _cached(textured, MAPS_DIR / f"{map_name}.textured.npz")
    return _cached(MAPS_DIR / f"{map_name}.glb", MAPS_DIR / f"{map_name}.scene.npz")


# What a cache of a textured export must hold; an older cache without all of it is rebuilt.
_TEXTURED_KEYS = {"uv", "material", "tints", "image_shapes", "image_data", "cutoffs"}


def _cached(glb: Path, cached: Path) -> Scene:
    stale = not cached.exists() or cached.stat().st_mtime < glb.stat().st_mtime
    if not stale and "uv" in (keys := set(np.load(cached).files)) and not _TEXTURED_KEYS <= keys:
        stale = True
    if stale:
        m = read_glb(glb)
        arrays = dict(vertices=m.vertices, triangles=m.triangles, kinds=m.kinds)
        if m.textures:
            shapes = np.array([i.shape[:2] for i in m.textures.images], dtype=np.int32).reshape(-1, 2)
            arrays.update(uv=m.textures.uv, material=m.textures.material, tints=m.textures.tints, image_shapes=shapes,
                          cutoffs=m.textures.cutoffs,
                          image_data=np.concatenate([i.reshape(-1) for i in m.textures.images]) if m.textures.images
                          else np.zeros(0, np.uint8))
        np.savez_compressed(cached, **arrays)
        del m, arrays  # loaded back below: not twice in memory
    data = np.load(cached)
    textures = None
    if "uv" in data:
        images, offset = [], 0
        flat = data["image_data"]
        for h, w in data["image_shapes"]:
            images.append(flat[offset:offset + h * w * 4].reshape(h, w, 4))
            offset += h * w * 4
        textures = Textures(data["uv"], data["material"], images, data["tints"], data["cutoffs"])
    return Scene(data["vertices"], data["triangles"], data["kinds"], textures)


@dataclass
class MapMesh:
    vertices: np.ndarray   # (V, 3) game units
    triangles: np.ndarray  # (T, 3)
    kinds: np.ndarray      # (T,)
    textures: Textures | None


def surface_kind(mesh_name: str) -> int | None:
    """SOLID, SEE_THROUGH, or None for a mesh the game doesn't show in a match."""
    if DROPPED.search(mesh_name):
        return None
    return SEE_THROUGH if SEE_THROUGH_MATERIALS.search(mesh_name) else SOLID


def read_glb(path: Path) -> MapMesh:
    """Every triangle of the glTF binary in game coordinates, with texture coordinates, materials and base colour
    images if the export has materials.

    The exporter's primitives share their mesh's whole vertex buffer (each one's POSITION accessor covers all of it),
    so each primitive takes only the range of vertices its indices use: copying the whole buffer for every primitive
    made Mirage 26M vertices for 1.3M triangles, and Inferno 884M. The file is mapped, not read, and a first pass sizes
    the arrays, which the second fills."""
    data = np.memmap(path, dtype=np.uint8, mode="r")
    json_length, _ = struct.unpack_from("<II", data[12:20].tobytes())
    doc = json.loads(data[20:20 + json_length].tobytes())
    binary_length, _ = struct.unpack_from("<II", data[20 + json_length:28 + json_length].tobytes())
    binary = data[28 + json_length:28 + json_length + binary_length]

    def accessor(index: int) -> np.ndarray:
        a = doc["accessors"][index]
        view = doc["bufferViews"][a["bufferView"]]
        dtype = np.dtype(_COMPONENT[a["componentType"]])
        width = _WIDTH[a["type"]]
        stride = view.get("byteStride", dtype.itemsize * width)
        return np.ndarray((a["count"], width), dtype, binary, view.get("byteOffset", 0) + a.get("byteOffset", 0),
                          (stride, dtype.itemsize))

    materials = doc.get("materials", [])
    textured = any(m.get("pbrMetallicRoughness", {}).get("baseColorTexture") for m in materials)
    # (primitive, node's world matrix, surface kind, first and last vertex its indices use)
    parts: list[tuple[dict, np.ndarray, int, int, int]] = []

    def walk(index: int, parent: np.ndarray) -> None:
        node = doc["nodes"][index]
        world = parent @ _local_matrix(node)
        kind = surface_kind(node.get("name", ""))
        if "mesh" in node and kind is not None:
            for primitive in doc["meshes"][node["mesh"]]["primitives"]:
                if primitive.get("mode", 4) != 4:
                    continue  # only triangle lists
                indices = accessor(primitive["indices"])
                parts.append((primitive, world, kind, int(indices.min()), int(indices.max())))
        for child in node.get("children", []):
            walk(child, world)

    for root in doc["scenes"][doc.get("scene", 0)]["nodes"]:
        walk(root, np.eye(4))
    vertex_count = sum(last - first + 1 for _, _, _, first, last in parts)
    triangle_count = sum(doc["accessors"][p["indices"]]["count"] // 3 for p, *_ in parts)
    vertices = np.empty((vertex_count, 3), np.float32)
    triangles = np.empty((triangle_count, 3), np.int32)
    kinds = np.empty(triangle_count, np.uint8)
    uvs = np.zeros((vertex_count, 2), np.float32) if textured else None
    material = np.empty(triangle_count, np.int32) if textured else None
    v = t = 0
    for primitive, world, kind, first, last in parts:
        n = last - first + 1
        positions = accessor(primitive["attributes"]["POSITION"])[first:last + 1].astype(np.float64)
        points = positions @ world[:3, :3].T + world[:3, 3]
        # glTF (X, Y, Z) in meters is game (y, z, x) in inches.
        vertices[v:v + n] = (points[:, [2, 0, 1]] / INCH).astype(np.float32)
        indices = accessor(primitive["indices"]).reshape(-1, 3)
        triangles[t:t + len(indices)] = indices.astype(np.int64) - first + v
        kinds[t:t + len(indices)] = kind
        if textured:
            uv = primitive["attributes"].get("TEXCOORD_0")
            if uv is not None:
                uvs[v:v + n] = accessor(uv)[first:last + 1]
            material[t:t + len(indices)] = primitive.get("material", -1)
        v, t = v + n, t + len(indices)
    textures = None
    if textured:
        images, tints = _base_colours(doc, materials, Path(path).parent)
        # glTF: MASK cuts out below alphaCutoff (0.5 by default); BLEND is translucent - seen through where faint.
        cutoffs = np.array([m.get("alphaCutoff", 0.5) if m.get("alphaMode") == "MASK" else 0.5 if m.get("alphaMode") == "BLEND"
                            else 0.0 for m in materials], np.float32)
        textures = Textures(uvs, material, images, tints, cutoffs)
    return MapMesh(vertices, triangles, kinds, textures)


# The material parameter that holds a material's colour texture, by shader: most use g_tColor, csgo_environment
# g_tColor1. Its alpha is the cut-out mask (railings, leaves) or translucency.
COLOUR_TEXTURES = ("g_tColor", "g_tColor1", "g_tColorA")


def _base_colours(doc: dict, materials: list[dict], folder: Path) -> tuple[list[np.ndarray], np.ndarray]:
    """Each material's colour image (RGBA, at most TEXTURE_SIZE) and colour factor in sRGB. A material without an
    image gets a 1x1 white one, so its factor alone is its colour. The image is the one its own texture list names
    (tools/MapDump keeps the raw textures, alpha and all); glTF's baseColorTexture is the fallback."""
    from PIL import Image  # only needed to build the cache

    images, tints = [], []
    loaded: dict[str, np.ndarray] = {}
    for m in materials:
        pbr = m.get("pbrMetallicRoughness", {})
        # glTF colour factors are linear; the images are sRGB.
        factor = np.clip(np.array(pbr.get("baseColorFactor", [1, 1, 1, 1]), np.float32), 0, 1)
        tints.append(factor ** np.array([1 / 2.2, 1 / 2.2, 1 / 2.2, 1.0], np.float32))
        params = (m.get("extras") or {}).get("vmat", {}).get("TextureParams", {})
        key = next((k for k in COLOUR_TEXTURES if k in params), None)
        uri = Path(params[key]).stem + ".png" if key else None
        if uri is None or not (folder / uri).exists():
            texture = pbr.get("baseColorTexture")
            uri = doc["images"][doc["textures"][texture["index"]]["source"]].get("uri") if texture else None
        file = folder / uri if uri else None
        if file is None or not file.exists():
            images.append(np.full((1, 1, 4), 255, np.uint8))
            continue
        if uri not in loaded:
            with Image.open(file) as image:
                image = image.convert("RGBA")
                image.thumbnail((TEXTURE_SIZE, TEXTURE_SIZE))
                loaded[uri] = np.asarray(image, dtype=np.uint8).copy()
        images.append(loaded[uri])
    return images, np.array(tints, np.float32).reshape(-1, 4)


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
