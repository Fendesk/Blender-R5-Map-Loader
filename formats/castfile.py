import math
import os
import re
import struct
import time

import bpy
import numpy as np

from ..importer import progress
from .placement import long_path, walk_root

_PROP = {
    0x62: ("<u1", 1),
    0x68: ("<u2", 1),
    0x69: ("<u4", 1),
    0x6C: ("<u8", 1),
    0x66: ("<f4", 1),
    0x64: ("<f8", 1),
    0x7632: ("<f4", 2),
    0x7633: ("<f4", 3),
    0x7634: ("<f4", 4),
}
_STR = 0x73
_HDR = struct.Struct("<IIQII")
_PH = struct.Struct("<HHI")


def _tag(s):
    return struct.unpack("<I", s.encode())[0]


T_ROOT, T_MODL, T_MESH, T_MATL, T_FILE, T_BONE = (_tag(t) for t in ("root", "modl", "mesh", "matl", "file", "bone"))

Y_UP_TO_Z_UP = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
_STATIC_BONES = {"static_prop", ""}

GROUP_KEY = "apx_group"

GROUPS = (
    ("trigger", "Triggers"),
    ("tool", "Tool brushes (clip, blocklight, skybox...)"),
    ("fx", "Light shafts & volumes"),
    ("particle", "Particle / mist cards (vent mist, steam...)"),
    ("gamemode", "Game mode barriers"),
    ("dev", "Dev textures / placeholders"),
)
_GROUP_RE = (
    ("trigger", re.compile(r"(^|_)tools?_?trigger|trigger|fogvolume|^tools_?fog")),
    ("tool", re.compile(r"^tools|^tool_|(^|_)(nodraw|playerclip|npcclip|clip|invisible|skybox|blocklight|"
                        r"occluder|areaportal|hint|skip|caulk|origin_brush)($|_)")),
    ("fx", re.compile(r"godray|god_ray|lightshaft|light_shaft|volumetric|light_beam|lightbeam|sunbeam|sun_beam|"
                      r"light_cone|lightcone|(^|_)atmosphere(_|$)|(^|_)haze(_|$)|dust_motes")),
    ("particle", re.compile(r"_mesh_idle|(^|_)fog_all($|_)|(^|_)(mist|steam|smoke|vapou?r|exhaust)(_|$)")),
    ("gamemode", re.compile(r"^ar_.*(barrier|border|objective)|(^|_)(oob|out_of_bounds)($|_)")),
    ("dev", re.compile(r"^dev_(?!.*light)|^test_|maya_test|^_default$|^default$")),
)
FX_MODEL_RE = re.compile(r"godray|god_ray|(^|_)atmosphere(_|$)|lightshaft|light_shaft|volumetric|light_beam|"
                         r"sunbeam|sun_beam|light_cone|fog_volume|fogvolume|dust_motes")
_OVERLAY_RE = re.compile(r"_b2t($|_)|_bt($|_)|transparent|decal|(^|_)dcl|overlay|stencil|grime|graffiti|puddle|"
                         r"stain|drip|splatter|(^|_)cracks?($|_)|(^|_)burn_|sticker|_ovl($|_)")
_VCTINT_RE = re.compile(r"_vc($|_)|vert_?colou?r|_vcolor|_vt($|_)")
_FOLIAGE_RE = re.compile(r"leaf|leaves|foliage|grass|fern|bush|shrub|plant|tree|branch|ivy|vine|moss_clump|flower|"
                         r"weed|bark|needle|pine|palm|lily|lotus|petal|algae|kelp|seaweed|reed|clover")
_CUTOUT_RE = re.compile(r"(?:^|[_\-\s\d])(?:leaf|leaves|foliage|grass|fern|bush|shrub|plant|tree|branch|ivy|vine|"
                        r"moss_clump|flower|weed|fence|chainlink|chain_link|grate|grating|net|alpha|cutout|hair|"
                        r"fx|glass|lily|lilypad|lotus|petal|algae|kelp|seaweed|reed|cattail|clover)")

_WATER_RE = re.compile(r"water|whirlpool|ocean")
_WATER_SURFACE_RE = re.compile(r"depth|shallow|murky|pool|whirlpool|river|ocean|hellscape|canal|wild|volatile|lake|pond")
_NOT_WATER_RE = re.compile(r"underwater|under_water|puddle|stain|tiles|floor|fall|splash|drip|caustic|decal|sign|"
                           r"ingot|treatment|bottle|tank|tower|_b2t|_bt$|fountain_modern|windswept|landscape")
_GROUND_RE = re.compile(r"mud|dirt|sand|ground|concrete|rock|grass|soil|gravel|metal|wall|moss")
WATER_TINT = (0.050, 0.100, 0.110)
WATER_LUMA = 0.10


_NAME_COLORS = (
    (r"pink", (0.30, 0.16, 0.19)), (r"blue_green|bluegreen|stasis", (0.06, 0.13, 0.11)),
    (r"moss|algae", (0.07, 0.11, 0.04)), (r"grass|meadow|clover|lawn|turf", (0.10, 0.14, 0.05)),
    (r"leaves|leaf|foliage", (0.12, 0.09, 0.04)), (r"flower", (0.16, 0.13, 0.08)),
    (r"black_?sand|blacksand", (0.05, 0.05, 0.05)), (r"sand", (0.32, 0.28, 0.20)),
    (r"mud|wet", (0.10, 0.08, 0.05)), (r"dirt|soil|gravel|road|path|track|erosion|quarry", (0.17, 0.14, 0.10)),
    (r"rock|stone|cliff|crater|moon", (0.24, 0.24, 0.23)), (r"water", WATER_TINT),
    (r"metal|trim|steel|iron", (0.35, 0.35, 0.36)), (r"concrete|cement", (0.40, 0.39, 0.37)),
)


def is_glass_like(name):
    return bool(re.search(r"glass|window|glow|holo|screen|light|emissive|neon|_ilm|vfx|fx_", name.lower()))


_WINDOW_RE = re.compile(r"glass|window")
_NOT_WINDOW_RE = re.compile(r"opaque|frame|hanger|curtain|tiling|board|decal|emissive|_ilm|screen|wall|trim|metal")
GLASS_OPACITY = 0.3


WATER_OPACITY = 0.35
WATER_SEE_TINT = (0.45, 0.72, 0.72)


def _make_water_surface(mat, nt, bsdf):
    N, L = nt.nodes, nt.links
    outs = [n for n in N if n.type == "OUTPUT_MATERIAL"]
    out = next((n for n in outs if n.is_active_output), outs[0] if outs else None)
    if out is None:
        return False
    x, y = bsdf.location
    lw = N.new("ShaderNodeLayerWeight"); lw.location = (x, y - 700)
    lw.inputs["Blend"].default_value = 0.12
    if bsdf.inputs["Normal"].links:
        L.new(bsdf.inputs["Normal"].links[0].from_socket, lw.inputs["Normal"])
    f = N.new("ShaderNodeMath"); f.operation = "MULTIPLY_ADD"; f.name = "R5_Water_Opacity"; f.location = (x + 200, y - 700)
    f.use_clamp = True
    L.new(lw.outputs["Fresnel"], f.inputs[0])
    f.inputs[1].default_value = 1.0 - WATER_OPACITY
    f.inputs[2].default_value = WATER_OPACITY
    tp = N.new("ShaderNodeBsdfTransparent"); tp.name = "R5_Water_See"; tp.location = (x + 200, y - 500)
    tp.inputs["Color"].default_value = (*WATER_SEE_TINT, 1.0)
    mx = N.new("ShaderNodeMixShader"); mx.name = "R5_Water_Mix"; mx.location = (x + 400, y - 300)
    L.new(f.outputs[0], mx.inputs[0])
    L.new(tp.outputs[0], mx.inputs[1])
    L.new(bsdf.outputs[0], mx.inputs[2])
    L.new(mx.outputs[0], out.inputs["Surface"])
    _set_render_method(mat, "DITHERED")
    mat.use_backface_culling = False
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    return True


_LEAVES_RE = re.compile(r"leaves|leaf|foliage|tree_brush")
FOLIAGE_SAT = 1.35
FOLIAGE_TRANSLUCENCY = 0.4


def _make_foliage(mat, nt, bsdf):
    N, L = nt.nodes, nt.links
    outs = [n for n in N if n.type == "OUTPUT_MATERIAL"]
    out = next((n for n in outs if n.is_active_output), outs[0] if outs else None)
    base = bsdf.inputs["Base Color"]
    if out is None or not base.links:
        return False
    x, y = bsdf.location
    src = base.links[0].from_socket
    hs = N.new("ShaderNodeHueSaturation"); hs.name = "R5_Foliage_Sat"; hs.location = (x - 250, y + 250)
    hs.inputs["Saturation"].default_value = FOLIAGE_SAT
    L.new(src, hs.inputs["Color"])
    L.new(hs.outputs["Color"], base)
    sc = N.new("ShaderNodeVectorMath"); sc.operation = "SCALE"; sc.location = (x, y + 400)
    sc.inputs["Scale"].default_value = FOLIAGE_TRANSLUCENCY
    L.new(hs.outputs["Color"], sc.inputs[0])
    tr = N.new("ShaderNodeBsdfTranslucent"); tr.name = "R5_Foliage_Translucent"; tr.location = (x + 200, y + 400)
    L.new(sc.outputs[0], tr.inputs["Color"])
    add = N.new("ShaderNodeAddShader"); add.location = (x + 400, y + 200)
    L.new(bsdf.outputs[0], add.inputs[0])
    L.new(tr.outputs[0], add.inputs[1])
    shader = add.outputs[0]
    al = bsdf.inputs["Alpha"]
    if al.links:
        tp = N.new("ShaderNodeBsdfTransparent"); tp.location = (x + 400, y + 400)
        mx = N.new("ShaderNodeMixShader"); mx.location = (x + 600, y + 200)
        L.new(al.links[0].from_socket, mx.inputs[0])
        L.new(tp.outputs[0], mx.inputs[1])
        L.new(shader, mx.inputs[2])
        shader = mx.outputs[0]
    L.new(shader, out.inputs["Surface"])
    mat["r5_foliage"] = True
    return True


def is_window_glass(name):
    low = name.lower()
    return bool(_WINDOW_RE.search(low) and not _NOT_WINDOW_RE.search(low))


def _make_glass(mat, nt, bsdf, alpha):
    N, L = nt.nodes, nt.links
    x, y = bsdf.location
    lw = N.new("ShaderNodeLayerWeight"); lw.location = (x - 600, y - 700)
    lw.inputs["Blend"].default_value = 0.2
    a = N.new("ShaderNodeMath"); a.operation = "MULTIPLY"; a.location = (x - 600, y - 900)
    L.new(alpha, a.inputs[0])
    a.inputs[1].default_value = GLASS_OPACITY
    inv = N.new("ShaderNodeMath"); inv.operation = "SUBTRACT"; inv.location = (x - 420, y - 900)
    inv.inputs[0].default_value = 1.0
    L.new(a.outputs[0], inv.inputs[1])
    f = N.new("ShaderNodeMath"); f.operation = "MULTIPLY_ADD"; f.location = (x - 250, y - 800); f.name = "R5_Glass"
    f.use_clamp = True
    L.new(lw.outputs["Fresnel"], f.inputs[0])
    L.new(inv.outputs[0], f.inputs[1])
    L.new(a.outputs[0], f.inputs[2])
    for lk in list(bsdf.inputs["Alpha"].links):
        L.remove(lk)
    L.new(f.outputs[0], bsdf.inputs["Alpha"])
    if not bsdf.inputs["Roughness"].is_linked:
        bsdf.inputs["Roughness"].default_value = 0.05
    _set_render_method(mat, "DITHERED")
    mat.use_backface_culling = False
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    mat["r5_glass"] = True


def name_color(name):
    low = name.lower()
    for pat, col in _NAME_COLORS:
        if re.search(pat, low):
            return col
    return (0.30, 0.30, 0.30)


def is_water_material(name):
    low = name.lower()
    if "foam" in low and "depth" not in low:
        return False
    return bool(_WATER_RE.search(low) and _WATER_SURFACE_RE.search(low) and not _NOT_WATER_RE.search(low))


_FLOW_RE = re.compile(r"waterfall|water_?fall|foam|rapid|cascade|(^|_)waves?(_|$|\d)|fountain|splash|river_water|"
                      r"(^|_)fast($|_)")
_NOT_FLOW_RE = re.compile(r"glow|decal|puddle|stain|caustic|drip|dispenser|pipe|tiles|floor|lily|styro|_ilm|"
                          r"underwater|under_water|wall|marble|concrete|metal|seat")
_WATERISH_RE = re.compile(r"water|ocean|river|rapid|foam|caustic|wave|fountain|pool")
_REAL_GLOW_RE = re.compile(r"glow|lava|magma|neon|light|lamp|screen|holo")


def is_flow_water(name):
    low = name.lower()
    return bool(_FLOW_RE.search(low) and not _NOT_FLOW_RE.search(low))


def _water_glow_off(name):
    low = name.lower()
    return bool(_WATERISH_RE.search(low) and not _REAL_GLOW_RE.search(low))


def _water_layers(name):
    low = name.lower()
    if "_to_" in low:
        a, b = low.split("_to_", 1)
    elif _GROUND_RE.match(low):
        return False, True
    else:
        return True, not _GROUND_RE.search(low)
    return (bool(_WATER_RE.search(a)) and not _GROUND_RE.search(a), bool(_WATER_RE.search(b)) and not _GROUND_RE.search(b))


def _image_luma(img):
    try:
        w, h = img.size
        if not w or not h:
            return None
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
    except (RuntimeError, ValueError):
        return None
    rgb = px.reshape(-1, 4)[:: max(1, (w * h) // 20000), :3]
    return float((rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)).mean())

_BM_RE = re.compile(r"_bm($|_)")
_BM_OVERLAY_RE = re.compile(r"transparent|decal|_b2t($|_)|_bt($|_)")

MAT_VERSION = 32


def material_group(name):
    low = name.lower()
    for g, rx in _GROUP_RE:
        if rx.search(low):
            return g
    return None


def is_fx_model(key):
    return FX_MODEL_RE.search(key.lower()) is not None


def is_blend_material(name):
    return _BM_RE.search(name.lower()) is not None


def is_overlay(name):
    low = name.lower()
    if _OVERLAY_RE.search(low) is None:
        return False
    if _BM_RE.search(low) and not _BM_OVERLAY_RE.search(low):
        return False
    return True


def is_vctint(name):
    return _VCTINT_RE.search(name.lower()) is not None


POOL_DIR = "_shared_textures"
_pools = {}


def _pool_lookup(start_dir, name):
    idx = _pools.get(start_dir, False)
    if idx is False:
        idx = None
        d = start_dir
        for _ in range(4):
            cand = os.path.join(d, POOL_DIR)
            if os.path.isdir(long_path(cand)):
                idx = {f.lower(): long_path(os.path.join(cand, f)) for f in os.listdir(walk_root(cand))}
                break
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
        _pools[start_dir] = idx
    if not idx:
        return None
    low = name.lower()
    hit = idx.get(low)
    if hit is None:
        stem = os.path.splitext(low)[0]
        for ext in (".png", ".dds", ".tga"):
            hit = idx.get(stem + ext)
            if hit:
                break
    return hit


def _read_file(path, tries=4):
    last = None
    for i in range(tries):
        try:
            with open(long_path(path), "rb") as f:
                return f.read()
        except OSError as exc:
            last = exc
            time.sleep(0.5 * (i + 1))
    raise last


class CastMesh:
    __slots__ = ("name", "pos", "nrm", "uv", "uv2", "vc", "faces", "mat", "modl")

    def __init__(self):
        self.name = ""
        self.pos = self.nrm = self.uv = self.uv2 = self.vc = self.faces = None
        self.mat = 0
        self.modl = 0


class CastMaterial:
    __slots__ = ("name", "type", "slots")

    def __init__(self):
        self.name = ""
        self.type = ""
        self.slots = {}


class CastFile:
    def __init__(self, path):
        self.path = path
        self.dir = os.path.dirname(path)
        self.meshes = []
        self.models = []
        self.materials = {}
        self.files = {}
        self.bones = []
        self.up = ""
        self._cur_modl = 0
        self._buf = _read_file(path)
        magic, _ver, roots, _flags = struct.unpack_from("<4sIII", self._buf, 0)
        if magic != b"cast":
            raise ValueError(f"{path} is not a Cast file")
        off = 16
        for _ in range(roots):
            off = self._node(off)

    def _props(self, off, count):
        buf = self._buf
        out = {}
        for _ in range(count):
            pid, nlen, alen = _PH.unpack_from(buf, off)
            off += 8
            name = buf[off:off + nlen].decode("utf-8", "replace")
            off += nlen
            if pid == _STR:
                end = buf.index(b"\0", off)
                out[name] = buf[off:end].decode("utf-8", "replace")
                off = end + 1
                continue
            dt, comp = _PROP[pid]
            n = alen * comp
            arr = np.frombuffer(buf, dtype=dt, count=n, offset=off)
            if comp > 1:
                arr = arr.reshape(-1, comp)
            out[name] = arr
            off += n * np.dtype(dt).itemsize
        return out, off

    def _node(self, off):
        ident, size, h, pcount, ccount = _HDR.unpack_from(self._buf, off)
        props, coff = self._props(off + 24, pcount)
        if ident == T_MODL:
            self._cur_modl = len(self.models)
            self.models.append(props.get("n", ""))
            up = props.get("up")
            if isinstance(up, str) and up.lower() in ("y", "z"):
                self.up = up.lower()
        elif ident == T_BONE:
            n = props.get("n")
            self.bones.append(n if isinstance(n, str) else "")
        elif ident == T_MESH:
            m = CastMesh()
            m.name = props.get("n", "")
            m.pos = props.get("vp")
            m.nrm = props.get("vn")
            m.uv = props.get("u0")
            m.uv2 = props.get("u1")
            vc = props.get("vc")
            if vc is not None and vc.dtype == np.uint32 and m.pos is not None and len(vc) == len(m.pos):
                m.vc = vc
            f = props.get("f")
            m.faces = f.astype(np.int64) if f is not None else None
            mh = props.get("m")
            m.mat = int(mh[0]) if mh is not None and len(mh) else 0
            m.modl = self._cur_modl
            if m.pos is not None and m.faces is not None and len(m.faces) >= 3:
                self.meshes.append(m)
        elif ident == T_MATL:
            if h not in self.materials:
                mat = CastMaterial()
                mat.name = props.get("n", f"mat_{h:x}")
                mat.type = props.get("t", "")
                for k, v in props.items():
                    if k not in ("n", "t") and isinstance(v, np.ndarray) and v.dtype == np.uint64 and len(v):
                        mat.slots[k] = int(v[0])
                self.materials[h] = mat
        elif ident == T_FILE:
            p = props.get("p")
            if p:
                self.files[h] = p
        for _ in range(ccount):
            coff = self._node(coff)
        return off + size

    def mat_name(self, h):
        cm = self.materials.get(h)
        return cm.name if cm else "r5_default"

    @property
    def y_up(self):
        if self.up:
            return self.up == "y"
        return any(b.lower() not in _STATIC_BONES for b in self.bones)

    def texture_path(self, h):
        p = self.files.get(h)
        if not p:
            return None
        p = p.replace("\\", os.sep).replace("/", os.sep)
        p = p if os.path.isabs(p) else os.path.join(self.dir, p)
        if os.path.isfile(long_path(p)):
            return long_path(p)
        base = os.path.splitext(p)[0]
        for ext in (".png", ".dds", ".tga", ".PNG", ".DDS"):
            if os.path.isfile(long_path(base + ext)):
                return long_path(base + ext)
            if os.path.isfile(long_path(p + ext)):
                return long_path(p + ext)
        pooled = _pool_lookup(self.dir, os.path.basename(p))
        return pooled or p

    def free(self):
        self.meshes = []
        self._buf = None


_ROLE_KEYS = (
    ("albedo2texture", "albedo2"), ("gloss2texture", "gloss2"), ("spec2texture", "specular2"),
    ("specular2texture", "specular2"), ("detailtexture", "detail"),
    ("albedotexture", "albedo"), ("diffusetexture", "albedo"), ("basecolor", "albedo"),
    ("normal2texture", "normal2"), ("detailnormaltexture", "detailnormal"),
    ("normaltexture", "normal"), ("glosstexture", "gloss"), ("speculartexture", "specular"),
    ("spectexture", "specular"), ("aotexture", "ao"), ("cavitytexture", "cavity"),
    ("emissivemultiplytexture", "emissivemul"), ("emissivetexture", "emissive"), ("emittexture", "emissive"),
    ("illumtexture", "emissive"), ("opacitymultiplytexture", "opacity"), ("opacitytexture", "opacity"),
    ("layerblendtexture", "layerblend"),
)
_SHORT = {"col": "albedo", "nml": "normal", "spc": "specular", "gls": "gloss", "ao": "ao", "cav": "cavity",
          "ehl": "emissive", "ehm": "emissivemul", "ilm": "emissive", "opa": "opacity", "msk": "mask",
          "det": "detail", "tnt": "tint", "sctr": "scatter", "thk": "thickness"}
_SLOT = {"albedo": "albedo", "diffuse": "albedo", "color": "albedo", "normal": "normal", "gloss": "gloss",
         "specular": "specular", "spec": "specular", "ao": "ao", "cavity": "cavity", "emissive": "emissive",
         "emission": "emissive", "opacity": "opacity", "roughness": "roughness", "metallic": "metallic",
         "metal": "metallic"}
_EMISSIVE_WORDS = {"light", "lights", "lamp", "lamps", "screen", "screens", "emissive", "emis", "glow", "neon",
                   "holo", "led", "leds", "monitor", "illum", "lit", "lightstrip"}
_EMISSIVE_RE = re.compile(r"lava_(river|flow|fall|pool|stream)|magma|molten")
_BM_SLOT_ROLES = {"albedo": "albedo", "normal": "albedo2", "gloss": "normal", "specular": "normal2",
                  "emissive": "gloss", "ao": "gloss2", "cavity": "specular"}


def texture_roles(cast, cm, name):
    named, unnamed = {}, []
    for slot, h2 in cm.slots.items():
        if isinstance(h2, str) and h2.startswith("lib:"):
            role = role_from_filename(f"lib_{slot}.png")
        else:
            role = role_from_filename(cast.texture_path(h2))
        if role is None:
            unnamed.append((slot, h2))
        else:
            named.setdefault(role, h2)
    blend = is_blend_material(name) or any(r in named for r in ("albedo2", "normal2", "gloss2"))
    roles = dict(named)
    for slot, h2 in unnamed:
        key = slot.lower().replace("texture", "")
        if blend:
            role = _BM_SLOT_ROLES.get(key, key)
        else:
            role = _SLOT.get(key, key)
            if role == "emissive" and not _looks_emissive(name):
                role = "emissive?"
        roles.setdefault(role, h2)
    return roles, (unnamed if not blend else [])


def _mask_like(img):
    try:
        w, h = img.size
        if not w or not h:
            return False
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
    except (RuntimeError, ValueError):
        return False
    rgb = px.reshape(-1, 4)[:: max(1, (w * h) // 20000), :3]
    grey = np.abs(rgb[:, 0] - rgb[:, 1]).mean() < 0.02 and np.abs(rgb[:, 1] - rgb[:, 2]).mean() < 0.02
    return bool(grey and rgb[:, 0].std() > 0.05)


def role_from_filename(path):
    if not path:
        return None
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    stem = re.sub(r"_(\d{3}|level\d+)$", "", stem)
    for key, role in _ROLE_KEYS:
        if stem.endswith(key) or ("_" + key) in stem:
            return role
    tail = stem.rsplit("_", 1)[-1]
    if "_" in stem and tail in _SHORT:
        return _SHORT[tail]
    return None


def _looks_emissive(name):
    low = name.lower()
    if _EMISSIVE_RE.search(low):
        return True
    return any(t in _EMISSIVE_WORDS for t in re.split(r"[_\d\-\s]+", low))


def _png_has_alpha(path):
    try:
        with open(long_path(path), "rb") as f:
            head = f.read(33)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return True
        return head[25] in (4, 6)
    except OSError:
        return False


_img_cache = {}
_img_missing = set()


def clear_image_cache():
    _img_cache.clear()
    _img_missing.clear()
    _light_cache.clear()


_tex_libs = []
_tex_index = {"idx": None}
_TEX_EXT = (".png", ".dds", ".tga")


def set_texture_libraries(dirs):
    seen, libs = set(), []
    for d in dirs:
        if d and os.path.isdir(d) and os.path.normcase(d) not in seen:
            seen.add(os.path.normcase(d))
            libs.append(d)
    if libs != _tex_libs:
        _tex_libs[:] = libs
        _tex_index["idx"] = None


def material_textures(name):
    if not _tex_libs or not name:
        return {}
    idx = _tex_index["idx"]
    if idx is None:
        idx = {}
        for d in _tex_libs:
            for root, _dirs, files in os.walk(walk_root(d)):
                for f in files:
                    low = f.lower()
                    if not low.endswith(_TEX_EXT):
                        continue
                    stem = os.path.splitext(f)[0]
                    cut = stem.rfind("_")
                    if cut <= 0 or not stem[cut + 1:].lower().endswith("texture"):
                        continue
                    idx.setdefault(stem[:cut].lower(), {}).setdefault(stem[cut + 1:], long_path(os.path.join(root, f)))
        derived = {}
        for mat, slots in idx.items():
            m = _BM_PAIR_RE.match(mat)
            if not m:
                continue
            for slot, path in slots.items():
                base = slot[:-len("texture")]
                if base.endswith("2"):
                    derived.setdefault(m.group(2), {}).setdefault(base[:-1] + slot[-7:], path)
                else:
                    derived.setdefault(m.group(1), {}).setdefault(slot, path)
        for mat, slots in derived.items():
            if mat not in idx:
                idx[mat] = slots
        _tex_index["idx"] = idx
    return idx.get(name.lower().rsplit("/", 1)[-1], {})


_BM_PAIR_RE = re.compile(r"^(.+?)_to_(.+)_bm$")


def _fill_from_library(cast, cm, name):
    if cm is None or not _tex_libs:
        return
    for h2 in cm.slots.values():
        p = cast.texture_path(h2)
        if p and os.path.isfile(long_path(p)):
            return
    lib = material_textures(name)
    if not lib:
        return
    cm.slots = {}
    for slot, path in lib.items():
        key = "lib:" + path
        cast.files[key] = path
        cm.slots[slot] = key


def _exists(path, tries=3):
    if path in _img_missing:
        return False
    for i in range(tries):
        if os.path.isfile(long_path(path)):
            return True
        time.sleep(0.2 * (i + 1))
    _img_missing.add(path)
    print(f"[R5] texture not found: {path}")
    return False


def _load_image(path, tries=3):
    for i in range(tries):
        try:
            return bpy.data.images.load(long_path(path), check_existing=True)
        except RuntimeError:
            time.sleep(0.3 * (i + 1))
    print(f"[R5] could not read texture: {path}")
    return None


def _image(path, non_color):
    if not path or not _exists(path):
        return None
    try:
        key = f"{os.path.basename(path).lower()}|{os.path.getsize(long_path(path))}"
    except OSError:
        return None
    img = _img_cache.get(key)
    if img is not None:
        try:
            img.name  # noqa: B018
            return img
        except ReferenceError:
            pass
    img = next((i for i in bpy.data.images if i.get("apx_key") == key), None)
    if img is None:
        img = _load_image(path)
        if img is None:
            return None
        img["apx_key"] = key
    if non_color:
        try:
            img.colorspace_settings.name = "Non-Color"
        except TypeError:
            pass
    _img_cache[key] = img
    return img


_light_cache = {}


def _light_albedo(img):
    if img is None:
        return False
    key = img.get("apx_key") or img.name
    v = _light_cache.get(key)
    if v is not None:
        return v
    v = False
    small = None
    try:
        w, h = img.size
        if w and h:
            small = img.copy()
            small.scale(16, 16)
            px = np.empty(16 * 16 * 4, np.float32)
            small.pixels.foreach_get(px)
            rgb = px.reshape(-1, 4)[:, :3]
            v = bool(rgb.mean() > 0.78 and (rgb.max(1) - rgb.min(1)).mean() < 0.06 and rgb.std() < 0.08)
    except (RuntimeError, ValueError, AttributeError):
        v = False
    finally:
        if small is not None:
            try:
                bpy.data.images.remove(small)
            except (RuntimeError, ReferenceError):
                pass
    _light_cache[key] = v
    return v


def _sock(sockets, identifier):
    for sk in sockets:
        if sk.identifier == identifier:
            return sk
    base = identifier.split("_")[0]
    return next(sk for sk in sockets if sk.name == base and sk.enabled)


def _mix_rgba(nt, loc, blend):
    n = nt.nodes.new("ShaderNodeMix")
    n.data_type = "RGBA"
    n.blend_type = blend
    n.location = loc
    return n


def _set_render_method(mat, method):
    if hasattr(mat, "surface_render_method"):
        try:
            mat.surface_render_method = method
        except TypeError:
            pass
    if hasattr(mat, "blend_method"):
        try:
            mat.blend_method = "BLEND" if method == "BLENDED" else "HASHED"
        except TypeError:
            pass


def _reset_tree(mat):
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial"); out.location = (300, 0)
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    return b


def make_additive(mat, strength=1.0):
    if mat is None or mat.get("r5_additive"):
        return
    mat.use_nodes = True
    nt = mat.node_tree
    img_node = next((n for n in nt.nodes if n.type == "TEX_IMAGE" and n.label == "albedo"), None)
    img = img_node.image if img_node else None
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial"); out.location = (600, 0)
    add = nt.nodes.new("ShaderNodeAddShader"); add.location = (400, 0)
    tr = nt.nodes.new("ShaderNodeBsdfTransparent"); tr.location = (200, 100)
    em = nt.nodes.new("ShaderNodeEmission"); em.location = (200, -100)
    em.inputs["Strength"].default_value = strength
    if img is not None:
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = img; t.label = "albedo"; t.location = (-300, -100)
        mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.location = (0, -250)
        nt.links.new(t.outputs["Color"], em.inputs["Color"])
        nt.links.new(t.outputs["Alpha"], mul.inputs[0])
        mul.inputs[1].default_value = strength
        nt.links.new(mul.outputs[0], em.inputs["Strength"])
        nt.nodes.active = t
    nt.links.new(tr.outputs[0], add.inputs[0])
    nt.links.new(em.outputs[0], add.inputs[1])
    nt.links.new(add.outputs[0], out.inputs["Surface"])
    _set_render_method(mat, "BLENDED")
    mat.use_backface_culling = False
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    mat["r5_additive"] = True


def image_alpha_used(img):
    if img is None or img.channels < 4 or not img.size[0] or not img.size[1]:
        return False
    if "r5_alpha_used" in img:
        return bool(img["r5_alpha_used"])
    try:
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        a = px[3::4][::max(1, (w * h) // 65536)]
        used = bool(np.mean(a < 0.5) > 0.02)
    except (RuntimeError, ValueError):
        used = False
    img["r5_alpha_used"] = used
    return used


_STAR_RE = re.compile(r"(^|_)stars?\d*($|_)")
SKY_ADDITIVE_LUM = 0.04


def is_additive_sky(name, alb):
    if _STAR_RE.search(name.lower()):
        return True
    st = _img_stats(alb.image) if alb is not None else None
    return st is not None and float(st[0] @ np.array([0.3, 0.59, 0.11], np.float32)) < SKY_ADDITIVE_LUM


def make_unlit(mat, drop_tint=False, vc_alpha=False):
    if mat is None or not mat.use_nodes or mat.get("r5_unlit"):
        return False
    nt = mat.node_tree
    N, L = nt.nodes, nt.links
    outs = [n for n in N if n.type == "OUTPUT_MATERIAL"]
    out = next((n for n in outs if n.is_active_output), outs[0] if outs else None)
    bsdf = next((n for n in N if n.type == "BSDF_PRINCIPLED"), None)
    if out is None or bsdf is None:
        return False
    em = N.new("ShaderNodeEmission"); em.name = "R5_Unlit"; em.location = (bsdf.location.x, bsdf.location.y + 250)
    base = bsdf.inputs["Base Color"]
    src = base.links[0].from_socket if base.links else None
    alb = None
    if src is not None:
        node = src.node
        if node.type == "TEX_IMAGE":
            alb = node
        elif node.type == "MIX":
            a_in, b_in = _sock(node.inputs, "A_Color"), _sock(node.inputs, "B_Color")
            if a_in is not None and a_in.links and a_in.links[0].from_node.type == "TEX_IMAGE":
                alb = a_in.links[0].from_node
            if (drop_tint and a_in is not None and a_in.links and b_in is not None and b_in.links
                    and b_in.links[0].from_node.type == "VERTEX_COLOR"):
                src = a_in.links[0].from_socket
    if alb is None and src is not None:
        node = src.node
        for _ in range(6):
            if node.type == "TEX_IMAGE":
                alb = node
                break
            a_in = _sock(node.inputs, "A_Color") if node.type == "MIX" else None
            if a_in is None or not a_in.links:
                break
            node = a_in.links[0].from_node
    if src is not None:
        L.new(src, em.inputs["Color"])
    else:
        em.inputs["Color"].default_value = base.default_value
    terms = []
    alpha = bsdf.inputs["Alpha"]
    if alpha.links:
        a_src = alpha.links[0].from_socket
        if a_src.node.type == "MATH" and a_src.node.operation == "GREATER_THAN" and a_src.node.inputs[0].links:
            a_src = a_src.node.inputs[0].links[0].from_socket
        terms.append(a_src)
    if alb is not None and image_alpha_used(alb.image) and alb.outputs["Alpha"] not in terms:
        terms.append(alb.outputs["Alpha"])
    if vc_alpha:
        vc = next((n for n in N if n.type == "VERTEX_COLOR"), None)
        if vc is None:
            vc = N.new("ShaderNodeVertexColor"); vc.layer_name = "Col"
            vc.location = (em.location.x - 400, em.location.y + 300)
        terms.append(vc.outputs["Alpha"])
    shader = em.outputs[0]
    if terms:
        a_out = terms[0]
        for i, t in enumerate(terms[1:]):
            m = N.new("ShaderNodeMath"); m.operation = "MULTIPLY"
            m.location = (em.location.x - 200, em.location.y + 300 + 150 * i)
            L.new(a_out, m.inputs[0]); L.new(t, m.inputs[1])
            a_out = m.outputs[0]
        tr = N.new("ShaderNodeBsdfTransparent"); tr.location = (em.location.x, em.location.y + 150)
        if is_additive_sky(mat.name, alb):
            sc = N.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
            sc.location = (em.location.x - 200, em.location.y - 150)
            if em.inputs["Color"].links:
                L.new(em.inputs["Color"].links[0].from_socket, sc.inputs[0])
            else:
                sc.inputs[0].default_value = em.inputs["Color"].default_value[:3]
            L.new(a_out, sc.inputs["Scale"])
            L.new(sc.outputs[0], em.inputs["Color"])
            add = N.new("ShaderNodeAddShader"); add.name = "R5_Unlit_Alpha"; add.location = (em.location.x + 200, em.location.y)
            L.new(tr.outputs[0], add.inputs[0])
            L.new(em.outputs[0], add.inputs[1])
            shader = add.outputs[0]
            mat["r5_sky_additive"] = True
        else:
            mix = N.new("ShaderNodeMixShader"); mix.name = "R5_Unlit_Alpha"; mix.location = (em.location.x + 200, em.location.y)
            L.new(a_out, mix.inputs[0])
            L.new(tr.outputs[0], mix.inputs[1])
            L.new(em.outputs[0], mix.inputs[2])
            shader = mix.outputs[0]
        _set_render_method(mat, "BLENDED")
        if hasattr(mat, "use_transparency_overlap"):
            mat.use_transparency_overlap = True
    L.new(shader, out.inputs["Surface"])
    mat.use_backface_culling = False
    if vc_alpha:
        clear = bpy.data.images.get("R5_Clear")
        if clear is None:
            clear = bpy.data.images.new("R5_Clear", 1, 1, alpha=True)
            clear.generated_color = (0.0, 0.0, 0.0, 0.0)
        t = N.new("ShaderNodeTexImage"); t.name = "R5_Solid"; t.label = "Solid view: transparent card"
        t.image = clear; t.location = (em.location.x - 400, em.location.y - 300)
        N.active = t
    mat["r5_unlit"] = True
    return True


SKY_FOG_ATTR = "r5_sky_fog"


def add_sky_fog(mat, color, start, half):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return False
    nt = mat.node_tree
    N, L = nt.nodes, nt.links
    if N.get("R5_SkyFog_Mix") is None:
        outs = [n for n in N if n.type == "OUTPUT_MATERIAL"]
        out = next((n for n in outs if n.is_active_output), outs[0] if outs else None)
        if out is None or not out.inputs["Surface"].links:
            return False
        src = out.inputs["Surface"].links[0].from_socket
        x, y = out.location.x, out.location.y - 500
        a_sock, a_val = None, 1.0
        um = N.get("R5_Unlit_Alpha")
        if um is not None and um.inputs[0].links:
            a_sock = um.inputs[0].links[0].from_socket
        else:
            bsdf = next((n for n in N if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is not None:
                al = bsdf.inputs["Alpha"]
                if al.links:
                    a_sock = al.links[0].from_socket
                else:
                    a_val = float(al.default_value)

        def op(o, a, b, loc):
            m = N.new("ShaderNodeMath"); m.operation = o; m.location = loc
            for i, v in enumerate((a, b)):
                if isinstance(v, (int, float)):
                    m.inputs[i].default_value = v
                else:
                    L.new(v, m.inputs[i])
            return m.outputs[0]

        def val(name, loc):
            v = N.new("ShaderNodeValue"); v.name = v.label = name; v.location = loc
            return v.outputs[0]
        attr = N.new("ShaderNodeAttribute"); attr.name = "R5_SkyFog_Amount"; attr.location = (x - 1000, y)
        attr.attribute_type = "INSTANCER"; attr.attribute_name = SKY_FOG_ATTR
        cam = N.new("ShaderNodeCameraData"); cam.location = (x - 1400, y - 200)
        d = op("SUBTRACT", cam.outputs["View Distance"], val("R5_SkyFog_Start", (x - 1400, y - 450)),
               (x - 1200, y - 250))
        t = op("DIVIDE", op("MAXIMUM", d, 0.0, (x - 1000, y - 250)), val("R5_SkyFog_Half", (x - 1200, y - 450)),
               (x - 800, y - 250))
        k = op("SUBTRACT", 1.0, op("POWER", 0.5, t, (x - 600, y - 250)), (x - 400, y - 250))
        f = op("MULTIPLY", attr.outputs["Fac"], k, (x - 200, y - 100))
        em = N.new("ShaderNodeEmission"); em.name = "R5_SkyFog_Color"; em.location = (x - 400, y + 150)
        fog = em.outputs[0]
        if a_sock is not None or a_val < 1.0:
            tr = N.new("ShaderNodeBsdfTransparent"); tr.location = (x - 400, y + 300)
            ma = N.new("ShaderNodeMixShader"); ma.location = (x - 200, y + 200)
            if a_sock is not None:
                L.new(a_sock, ma.inputs[0])
            else:
                ma.inputs[0].default_value = a_val
            L.new(tr.outputs[0], ma.inputs[1]); L.new(fog, ma.inputs[2])
            fog = ma.outputs[0]
        mix = N.new("ShaderNodeMixShader"); mix.name = "R5_SkyFog_Mix"; mix.location = (x, y)
        L.new(f, mix.inputs[0]); L.new(src, mix.inputs[1]); L.new(fog, mix.inputs[2])
        L.new(mix.outputs[0], out.inputs["Surface"])
    N["R5_SkyFog_Color"].inputs["Color"].default_value = tuple(color[:3]) + (1.0,)
    N["R5_SkyFog_Start"].outputs[0].default_value = max(0.0, float(start))
    N["R5_SkyFog_Half"].outputs[0].default_value = max(1.0, float(half))
    mat["r5_sky_fog"] = True
    return True


def is_vfx_model(key):
    low = key.lower()
    return low.startswith("vfx_") or "energy_dome" in low


_ENERGY_RE = re.compile(r"storm|(^|_)energy(_|$)(?!tower)|electric_mat|plasma|force_?field")


def is_energy_material(name):
    return _ENERGY_RE.search(name.lower()) is not None


_GLOW_RE = re.compile(r"hologram|(^|_)holo(_|$)|holo_(cast|fill|glow|scan)|projection|neon_?glow|(^|_)glow(_|$)|"
                      r"magnet_(beam|energy|glow)|(hover|siphon|magnet)_energy|gravity_cannon|electric_mat")
_NOT_GLOW_RE = re.compile(r"projector|_frame|_stand|monitor_arm|_base_metal")


_GLOW_SURFACE_RE = re.compile(r"leaves|leaf|foliage|bark|(^|_)tree_")


def is_glow_material(name):
    low = name.lower()
    return _GLOW_RE.search(low) is not None and _NOT_GLOW_RE.search(low) is None


def _build_glow(mat, nt, cast, roles):
    em_role = "emissive" if "emissive" in roles else "albedo"
    img = _image(cast.texture_path(roles[em_role]), False)
    if img is None:
        return False
    op = _image(cast.texture_path(roles["opacity"]), True) if "opacity" in roles else None
    nt.nodes.clear()
    N, L = nt.nodes, nt.links
    out = N.new("ShaderNodeOutputMaterial"); out.location = (900, 0)
    add = N.new("ShaderNodeAddShader"); add.location = (700, 0)
    tr = N.new("ShaderNodeBsdfTransparent"); tr.location = (450, 150)
    em = N.new("ShaderNodeEmission"); em.location = (450, -100)
    t = N.new("ShaderNodeTexImage"); t.image = img; t.label = "emissive"; t.location = (-600, 0)
    vc = N.new("ShaderNodeVertexColor"); vc.layer_name = "Col"; vc.location = (-600, -300)
    tint = _mix_rgba(nt, (0, -50), "MULTIPLY")
    _sock(tint.inputs, "Factor_Float").default_value = 1.0
    L.new(t.outputs["Color"], _sock(tint.inputs, "A_Color"))
    L.new(vc.outputs["Color"], _sock(tint.inputs, "B_Color"))
    L.new(_sock(tint.outputs, "Result_Color"), em.inputs["Color"])
    if op is not None:
        o = N.new("ShaderNodeTexImage"); o.image = op; o.label = "opacity"; o.location = (-600, 300)
        src = o.outputs["Color"]
    else:
        bw = N.new("ShaderNodeRGBToBW"); bw.location = (-250, 250)
        L.new(t.outputs["Color"], bw.inputs[0])
        src = bw.outputs[0]
    a = N.new("ShaderNodeMath"); a.operation = "MULTIPLY"; a.location = (0, 250)
    L.new(src, a.inputs[0]); L.new(vc.outputs["Alpha"], a.inputs[1])
    s = N.new("ShaderNodeMath"); s.operation = "MULTIPLY"; s.location = (200, 250)
    s.inputs[1].default_value = 3.0
    L.new(a.outputs[0], s.inputs[0])
    strength = s.outputs[0]
    mul_img = _image(cast.texture_path(roles["emissivemul"]), True) if "emissivemul" in roles else None
    dist_img = _image(cast.texture_path(roles["uvdistortion"]), True) if "uvdistortion" in roles else None
    if mul_img is not None:
        mt = N.new("ShaderNodeTexImage"); mt.image = mul_img; mt.label = "emissive multiply"; mt.location = (-600, 600)
        mb = N.new("ShaderNodeMath"); mb.operation = "MULTIPLY_ADD"; mb.location = (200, 450)
        L.new(mt.outputs["Color"], mb.inputs[0]); mb.inputs[1].default_value = 0.75; mb.inputs[2].default_value = 0.25
        s2 = N.new("ShaderNodeMath"); s2.operation = "MULTIPLY"; s2.location = (350, 350)
        L.new(strength, s2.inputs[0]); L.new(mb.outputs[0], s2.inputs[1])
        strength = s2.outputs[0]
        if dist_img is not None:
            dt = N.new("ShaderNodeTexImage"); dt.image = dist_img; dt.label = "uv distortion"; dt.location = (-1100, 600)
            uv = N.new("ShaderNodeUVMap"); uv.uv_map = "UVMap"; uv.location = (-1300, 400)
            off = N.new("ShaderNodeVectorMath"); off.operation = "MULTIPLY_ADD"; off.location = (-850, 600)
            L.new(dt.outputs["Color"], off.inputs[0])
            off.inputs[1].default_value = (0.04, 0.04, 0.0); off.inputs[2].default_value = (-0.02, -0.02, 0.0)
            uvadd = N.new("ShaderNodeVectorMath"); uvadd.operation = "ADD"; uvadd.location = (-800, 450)
            L.new(uv.outputs[0], uvadd.inputs[0]); L.new(off.outputs[0], uvadd.inputs[1])
            L.new(uvadd.outputs[0], mt.inputs["Vector"])
    L.new(strength, em.inputs["Strength"])
    L.new(tr.outputs[0], add.inputs[0])
    L.new(em.outputs[0], add.inputs[1])
    L.new(add.outputs[0], out.inputs["Surface"])
    nt.nodes.active = t
    _set_render_method(mat, "BLENDED")
    mat.use_backface_culling = False
    if hasattr(mat, "use_transparency_overlap"):
        mat.use_transparency_overlap = False
    if hasattr(mat, "shadow_method"):
        try:
            mat.shadow_method = "NONE"
        except TypeError:
            pass
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    mat.diffuse_color = (0.5, 0.8, 1.0, 0.3)
    mat["r5_glow"] = True
    mat["r5_vctint"] = True
    return True


def make_vfx(mat):
    if mat is None or not mat.use_nodes or mat.get("r5_vfx"):
        return
    nt = mat.node_tree
    imgs = {n.label: n.image for n in nt.nodes if n.type == "TEX_IMAGE" and n.image is not None}
    nt.nodes.clear()
    N, L = nt.nodes, nt.links
    out = N.new("ShaderNodeOutputMaterial"); out.location = (700, 0)
    mix = N.new("ShaderNodeMixShader"); mix.location = (500, 0)
    tr = N.new("ShaderNodeBsdfTransparent"); tr.location = (250, 120)
    em = N.new("ShaderNodeEmission"); em.location = (250, -80)
    em.inputs["Strength"].default_value = 2.0
    tint = _mix_rgba(nt, (50, -80), "MULTIPLY")
    _sock(tint.inputs, "Factor_Float").default_value = 1.0
    _sock(tint.inputs, "B_Color").default_value = (0.55, 0.8, 1.0, 1.0)
    _sock(tint.inputs, "A_Color").default_value = (1.0, 1.0, 1.0, 1.0)
    pat = imgs.get("pattern")
    if pat is not None:
        t = N.new("ShaderNodeTexImage"); t.image = pat; t.label = "pattern"; t.location = (-300, -80)
        boost = N.new("ShaderNodeMath"); boost.operation = "MULTIPLY_ADD"; boost.location = (-50, 80)
        boost.inputs[1].default_value = 0.85
        boost.inputs[2].default_value = 0.04
        L.new(t.outputs["Color"], boost.inputs[0])
        L.new(t.outputs["Color"], _sock(tint.inputs, "A_Color"))
        L.new(boost.outputs[0], mix.inputs["Fac"])
        em.inputs["Strength"].default_value = 4.0
        L.new(_sock(tint.outputs, "Result_Color"), em.inputs["Color"])
        mat["r5_energy"] = True
    col = None if pat is not None else (imgs.get("emissive") or imgs.get("albedo"))
    if col is not None:
        t = N.new("ShaderNodeTexImage"); t.image = col; t.label = "albedo"; t.location = (-300, -80)
        L.new(t.outputs["Color"], _sock(tint.inputs, "A_Color"))
    L.new(_sock(tint.outputs, "Result_Color"), em.inputs["Color"])
    op = imgs.get("opacity")
    if pat is not None:
        pass
    elif op is not None:
        o = N.new("ShaderNodeTexImage"); o.image = op; o.label = "opacity"; o.location = (-300, 220)
        k = N.new("ShaderNodeMath"); k.operation = "MULTIPLY"; k.location = (250, 300)
        k.inputs[1].default_value = 0.6
        L.new(o.outputs["Color"], k.inputs[0])
        L.new(k.outputs[0], mix.inputs["Fac"])
    else:
        mix.inputs["Fac"].default_value = 0.12
    L.new(tr.outputs[0], mix.inputs[1])
    L.new(em.outputs[0], mix.inputs[2])
    L.new(mix.outputs[0], out.inputs["Surface"])
    _set_render_method(mat, "BLENDED")
    mat.use_backface_culling = False
    if hasattr(mat, "use_transparency_overlap"):
        mat.use_transparency_overlap = False
    if hasattr(mat, "shadow_method"):
        try:
            mat.shadow_method = "NONE"
        except TypeError:
            pass
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    mat.diffuse_color = (0.55, 0.8, 1.0, 0.15)
    nt.nodes.active = mix
    mat["r5_vfx"] = True


UP_ATTR = "r5_up"


def _upward(nt, loc, lo=0.7, hi=0.95):
    N, L = nt.nodes, nt.links
    x, y = loc
    geo = N.new("ShaderNodeNewGeometry"); geo.location = (x - 360, y)
    sep = N.new("ShaderNodeSeparateXYZ"); sep.location = (x - 180, y)
    L.new(geo.outputs["Normal"], sep.inputs[0])
    up = N.new("ShaderNodeMapRange"); up.location = (x, y)
    up.interpolation_type = "SMOOTHSTEP"
    up.inputs["From Min"].default_value = lo
    up.inputs["From Max"].default_value = hi
    L.new(sep.outputs["Z"], up.inputs["Value"])
    return up.outputs["Result"]


def _layer_weight(nt, alpha, loc):
    N, L = nt.nodes, nt.links
    x, y = loc
    flag = N.new("ShaderNodeAttribute"); flag.attribute_name = UP_ATTR; flag.location = (x - 200, y + 200)
    mix = N.new("ShaderNodeMix"); mix.data_type = "FLOAT"; mix.location = (x + 200, y + 100)
    L.new(flag.outputs["Fac"], _sock(mix.inputs, "Factor_Float"))
    L.new(alpha, _sock(mix.inputs, "A_Float"))
    L.new(_upward(nt, (x, y + 400)), _sock(mix.inputs, "B_Float"))
    return _sock(mix.outputs, "Result_Float")


MATERIAL_PARAMS = {}


def set_material_params(params):
    MATERIAL_PARAMS.clear()
    for k, v in (params or {}).items():
        if isinstance(v, dict):
            MATERIAL_PARAMS[str(k).lower()] = v


def _vec3(v):
    try:
        if isinstance(v, (int, float)):
            return (float(v),) * 3
        v = [float(x) for x in v][:3]
        return tuple(v) if len(v) == 3 else None
    except (TypeError, ValueError):
        return None


def _tint_socket(nt, sock, rgb, loc):
    if sock.is_linked:
        m = _mix_rgba(nt, loc, "MULTIPLY")
        _sock(m.inputs, "Factor_Float").default_value = 1.0
        nt.links.new(sock.links[0].from_socket, _sock(m.inputs, "A_Color"))
        _sock(m.inputs, "B_Color").default_value = (*rgb, 1.0)
        nt.links.new(_sock(m.outputs, "Result_Color"), sock)
    else:
        c = sock.default_value
        sock.default_value = (c[0] * rgb[0], c[1] * rgb[1], c[2] * rgb[2], c[3])


def _scale_socket(nt, sock, f, loc):
    if sock.is_linked:
        m = nt.nodes.new("ShaderNodeMath"); m.operation = "MULTIPLY"; m.location = loc
        nt.links.new(sock.links[0].from_socket, m.inputs[0])
        m.inputs[1].default_value = f
        nt.links.new(m.outputs[0], sock)
    else:
        sock.default_value *= f


GLOSS_DEFAULT = 0.999


def _const(c, key, sl):
    v = c.get(key)
    if not isinstance(v, (list, tuple)) or len(v) < sl.stop:
        return None
    try:
        out = [float(x) for x in v[sl]]
    except (TypeError, ValueError):
        return None
    return out if all(math.isfinite(x) for x in out) else None


def _layer_factor(nt):
    for n in nt.nodes:
        if n.type != "MIX" or getattr(n, "data_type", "RGBA") != "RGBA":
            continue
        a, b = _sock(n.inputs, "A_Color"), _sock(n.inputs, "B_Color")
        if a is None or b is None or not a.links or not b.links:
            continue
        na, nb = a.links[0].from_node, b.links[0].from_node
        if na.type == "TEX_IMAGE" and nb.type == "TEX_IMAGE" and na.image and nb.image                 and "albedo2" in nb.image.name.lower() and "albedo2" not in na.image.name.lower():
            f = _sock(n.inputs, "Factor_Float")
            return f.links[0].from_socket if f is not None and f.links else None
    return None


def _tint_layers(nt, sock, rgb0, rgb1, fac, loc):
    if not sock.is_linked:
        return
    blend = _mix_rgba(nt, (loc[0] - 200, loc[1]), "MIX")
    nt.links.new(fac, _sock(blend.inputs, "Factor_Float"))
    _sock(blend.inputs, "A_Color").default_value = (*rgb0, 1.0)
    _sock(blend.inputs, "B_Color").default_value = (*rgb1, 1.0)
    m = _mix_rgba(nt, loc, "MULTIPLY")
    _sock(m.inputs, "Factor_Float").default_value = 1.0
    nt.links.new(sock.links[0].from_socket, _sock(m.inputs, "A_Color"))
    nt.links.new(_sock(blend.outputs, "Result_Color"), _sock(m.inputs, "B_Color"))
    nt.links.new(_sock(m.outputs, "Result_Color"), sock)


def apply_material_params(mat):
    if mat is None or mat.get("r5_params") or not MATERIAL_PARAMS:
        return
    p = MATERIAL_PARAMS.get(mat.name.lower())
    if not p:
        return
    mat["r5_params"] = True
    scroll = p.get("uv_scroll")
    if isinstance(scroll, (list, tuple)) and len(scroll) >= 2:
        try:
            mat["r5_scroll"] = [float(scroll[0]), float(scroll[1])]
        except (TypeError, ValueError):
            pass
    if not mat.use_nodes or mat.node_tree is None:
        return
    nt = mat.node_tree
    et, at = _vec3(p.get("emissive_tint")), _vec3(p.get("albedo_tint"))
    es = p.get("emissive_strength")
    c = p.get("constants") or {}
    a0 = _const(c, "c_zUpBlendingVertexAlphaAndL0_albedoTint", slice(1, 4))
    a1 = _const(c, "c_L0_perfGlossAndL1_albedoTint", slice(1, 4))
    e0 = _const(c, "c_depthBlendScalarAndL0_emissiveTint", slice(1, 4))
    e1 = _const(c, "c_L1_perfGlossAndL1_emissiveTint", slice(1, 4))
    g0 = _const(c, "c_L0_perfGlossAndL1_albedoTint", slice(0, 1))
    g1 = _const(c, "c_L1_perfGlossAndL1_emissiveTint", slice(0, 1))
    if g0 and g0[0] >= GLOSS_DEFAULT:
        g0 = None
    if et and mat.get("r5_emissive_full") and max(et) > DISPLAY_GLOW:
        et = [c * DISPLAY_GLOW / max(et) for c in et]
    fac = _layer_factor(nt)
    layered_a = fac is not None and a0 and a1 and any(abs(x - y) > 1e-4 for x, y in zip(a0, a1))
    layered_e = fac is not None and e0 and e1 and any(abs(x - y) > 1e-4 for x, y in zip(e0, e1))
    for n in list(nt.nodes):
        x, y = n.location
        if n.type == "EMISSION":
            if et:
                _tint_socket(nt, n.inputs["Color"], et, (x - 200, y - 150))
            if isinstance(es, (int, float)):
                _scale_socket(nt, n.inputs["Strength"], float(es), (x - 200, y - 300))
        elif n.type == "BSDF_PRINCIPLED":
            if layered_a and not mat.get("r5_water"):
                _tint_layers(nt, n.inputs["Base Color"], a0, a1, fac, (x - 200, y + 150))
            elif at and not mat.get("r5_water"):
                _tint_socket(nt, n.inputs["Base Color"], at, (x - 200, y + 150))
            key = "Emission Color" if "Emission Color" in n.inputs else "Emission"
            if layered_e and n.inputs[key].is_linked:
                _tint_layers(nt, n.inputs[key], e0, e1, fac, (x - 200, y - 150))
                mat["r5_layer_emissive"] = True
            elif et and n.inputs[key].is_linked:
                _tint_socket(nt, n.inputs[key], et, (x - 200, y - 150))
            rough = n.inputs["Roughness"]
            if g0 and not rough.is_linked and not mat.get("r5_water") and not mat.get("r5_glass"):
                if fac is not None and g1 and g1[0] < GLOSS_DEFAULT:
                    blend = nt.nodes.new("ShaderNodeMapRange"); blend.location = (x - 200, y - 450)
                    nt.links.new(fac, blend.inputs["Value"])
                    blend.inputs["To Min"].default_value = 1.0 - g0[0]
                    blend.inputs["To Max"].default_value = 1.0 - g1[0]
                    nt.links.new(blend.outputs["Result"], rough)
                else:
                    rough.default_value = min(max(1.0 - g0[0], 0.0), 1.0)
            if isinstance(es, (int, float)) and "Emission Strength" in n.inputs:
                _scale_socket(nt, n.inputs["Emission Strength"], float(es), (x - 200, y - 300))
    if et:
        mat.diffuse_color = (*[min(1.0, c) for c in et], mat.diffuse_color[3])


def get_material(cast, h, settings):
    mat = _get_material(cast, h, settings)
    if MATERIAL_PARAMS:
        apply_material_params(mat)
    return mat


def _get_material(cast, h, settings):
    cm = cast.materials.get(h)
    name = cm.name if cm else "r5_default"
    mat = bpy.data.materials.get(name)
    if mat is not None and mat.get("apx_cast") == MAT_VERSION:
        return mat
    if mat is None:
        mat = bpy.data.materials.new(name)
    elif mat.use_nodes and mat.node_tree:
        _reset_tree(mat)
        for k in ("r5_additive", "r5_vfx", "r5_energy", "r5_anim", "r5_lodfade", "r5_glow", "r5_vctint", "r5_water", "r5_name_color",
                  "r5_water_edge", "r5_glass", "r5_foliage", "r5_unlit", "r5_sky_additive", "r5_params", "r5_layer_emissive", "r5_emissive_full", "r5_macro_tint",
                  "r5_flow", "r5_screen", "r5_sign_atlas", "r5_sign_aspect", "r5_scroll"):
            if k in mat:
                del mat[k]
    mat["apx_cast"] = MAT_VERSION
    mat["r5_blend"] = False
    group = material_group(name)
    if group:
        mat[GROUP_KEY] = group
        mat.diffuse_color = (1.0, 0.5, 0.0, 0.35)
    if cm is None or not settings.cast_load_textures:
        return mat
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return mat
    links = nt.links
    x = -1100
    y = 400

    _fill_from_library(cast, cm, name)
    if is_ice_material(name) and _build_ice(mat, nt, bsdf, cast, cm, settings):
        return mat
    roles, unnamed = texture_roles(cast, cm, name)
    if is_energy_material(name) and group is None:
        for _slot, h2 in unnamed:
            img = _image(cast.texture_path(h2), False)
            if img is not None and _mask_like(img):
                roles["pattern"] = h2
                break
        if "pattern" in roles:
            tex_n = nt.nodes.new("ShaderNodeTexImage")
            tex_n.image = _image(cast.texture_path(roles["pattern"]), False)
            tex_n.label = "pattern"
            make_vfx(mat)
            return mat
    atlas = screen_atlas(name, roles) if group is None else None
    if atlas is not None and _build_screen(mat, nt, bsdf, cast, roles, atlas, name):
        return mat
    if is_glow_material(name) and group is None and ("emissive" in roles or "albedo" in roles)             and not (_GLOW_SURFACE_RE.search(name.lower()) and "albedo" in roles):
        if _build_glow(mat, nt, cast, roles):
            return mat
    overlay = is_overlay(name)
    if overlay and "opacity" not in roles:
        for slot, h2 in unnamed:
            if slot.lower() in ("emissive", "ao", "cavity") or re.fullmatch(r"slot\d+", slot.lower()):
                img = _image(cast.texture_path(h2), True)
                if img is not None and _mask_like(img):
                    roles["opacity"] = h2
                    break

    def tex(role, non_color):
        nonlocal y
        h2 = roles.get(role)
        img = _image(cast.texture_path(h2), non_color) if h2 else None
        if img is None:
            return None, None
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = img
        n.location = (x, y)
        n.label = role
        y -= 300
        return n, cast.texture_path(h2)

    alb, alb_path = tex("albedo", False)
    if alb is not None:
        nt.nodes.active = alb
    elif "albedo" in roles:
        mat["apx_cast"] = 0
    elif not overlay and group is None and not is_glass_like(name):
        col = name_color(name)
        bsdf.inputs["Base Color"].default_value = (*col, 1.0)
        mat.diffuse_color = (*col, 1.0)
        mat["r5_name_color"] = True
    blend = "albedo2" in roles or is_blend_material(name)
    vctint = is_vctint(name) or (alb is not None and not blend and group not in ("fx", "particle", "tool", "trigger")
                                 and not _FOLIAGE_RE.search(name.lower()))
    mat["r5_vctint"] = bool(vctint)
    alb2 = tex("albedo2", False)[0] if blend and alb is not None and not overlay else None
    water = is_water_material(name) and group is None and alb is not None
    w1 = w2 = False
    if water:
        w1, w2 = _water_layers(name) if alb2 is not None else (True, False)
        if alb2 is not None and w1 and w2:
            if max(alb.image.size) <= 16 < max(alb2.image.size):
                alb = alb2
                nt.nodes.active = alb
            alb2 = None
        vctint = False
        mat["r5_vctint"] = False
        mat["r5_water"] = True
    flow = (not water and not overlay and group is None and alb is not None and is_flow_water(name))
    if flow:
        vctint = False
        mat["r5_vctint"] = False
        mat["r5_flow"] = True
    mat["r5_blend"] = alb2 is not None
    col_attr = None
    if overlay or vctint or alb2 is not None or flow:
        col_attr = nt.nodes.new("ShaderNodeVertexColor")
        col_attr.layer_name = "Col"
        col_attr.location = (x, y + 300)
    layer_w = _layer_weight(nt, col_attr.outputs["Alpha"], (x - 300, y + 300)) if alb2 is not None else None

    def layered(a_out, b_out, loc):
        m = _mix_rgba(nt, loc, "MIX")
        links.new(layer_w, _sock(m.inputs, "Factor_Float"))
        links.new(a_out, _sock(m.inputs, "A_Color"))
        links.new(b_out, _sock(m.inputs, "B_Color"))
        return _sock(m.outputs, "Result_Color")

    spec = None if blend or water else tex("specular", False)[0]

    def water_col(node, loc):
        img = node.image
        if max(img.size) <= 16:
            rgb = nt.nodes.new("ShaderNodeRGB"); rgb.location = loc
            rgb.outputs[0].default_value = (*WATER_TINT, 1.0)
            return rgb.outputs[0]
        st = _img_stats(img) if "foam" in name.lower() else None
        if st is not None:
            lin = [(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in st[0].tolist()]
            fac = [min(1.0, t / max(c, 1e-3)) for t, c in zip(WATER_TINT, lin)]
        else:
            f = min(1.0, WATER_LUMA / max(_image_luma(img) or WATER_LUMA, 1e-3))
            fac = [f, f, f]
        m = _mix_rgba(nt, loc, "MULTIPLY")
        _sock(m.inputs, "Factor_Float").default_value = 1.0
        links.new(node.outputs["Color"], _sock(m.inputs, "A_Color"))
        _sock(m.inputs, "B_Color").default_value = (*fac, 1.0)
        return _sock(m.outputs, "Result_Color")

    base_out = alb.outputs["Color"] if alb else None
    if base_out is not None and water and w1:
        base_out = water_col(alb, (x + 150, y + 750))
    if alb2 is not None:
        b2 = water_col(alb2, (x + 150, y + 900)) if water and w2 else alb2.outputs["Color"]
        base_out = layered(base_out, b2, (x + 300, y + 600))
    if base_out is not None and vctint and col_attr is not None:
        mul = _mix_rgba(nt, (x + 300, y + 450), "MULTIPLY")
        _sock(mul.inputs, "Factor_Float").default_value = 1.0
        links.new(base_out, _sock(mul.inputs, "A_Color"))
        links.new(col_attr.outputs["Color"], _sock(mul.inputs, "B_Color"))
        base_out = _sock(mul.outputs, "Result_Color")
    if base_out is not None and spec and settings.cast_spec_to_metal:
        bw = nt.nodes.new("ShaderNodeRGBToBW"); bw.location = (x + 300, y + 150)
        links.new(spec.outputs["Color"], bw.inputs[0])
        mr = nt.nodes.new("ShaderNodeMapRange"); mr.location = (x + 460, y + 150)
        mr.inputs["From Min"].default_value = 0.45
        mr.inputs["From Max"].default_value = 0.75
        links.new(bw.outputs[0], mr.inputs["Value"])
        if "Specular IOR Level" in bsdf.inputs:
            lv = nt.nodes.new("ShaderNodeMapRange"); lv.location = (x + 460, y - 50)
            lv.inputs["From Min"].default_value = 0.0
            lv.inputs["From Max"].default_value = 0.08
            links.new(bw.outputs[0], lv.inputs["Value"])
            links.new(lv.outputs["Result"], bsdf.inputs["Specular IOR Level"])
        mix = _mix_rgba(nt, (x + 640, y + 300), "MIX")
        links.new(mr.outputs["Result"], _sock(mix.inputs, "Factor_Float"))
        links.new(base_out, _sock(mix.inputs, "A_Color"))
        links.new(spec.outputs["Color"], _sock(mix.inputs, "B_Color"))
        links.new(_sock(mix.outputs, "Result_Color"), bsdf.inputs["Base Color"])
        links.new(mr.outputs["Result"], bsdf.inputs["Metallic"])
    elif base_out is not None:
        links.new(base_out, bsdf.inputs["Base Color"])

    mode = settings.cast_alpha_mode
    op, _ = tex("opacity", True)
    if alb and mode != "NEVER":
        if overlay:
            def mul(a, b, dy):
                m = nt.nodes.new("ShaderNodeMath"); m.operation = "MULTIPLY"; m.location = (x + 300, y + dy)
                links.new(a, m.inputs[0]); links.new(b, m.inputs[1])
                return m.outputs[0]
            a = alb.outputs["Alpha"]
            if op is not None:
                a = mul(a, op.outputs["Color"], 750)
            if col_attr is not None:
                a = mul(a, col_attr.outputs["Alpha"], 600)
            links.new(a, bsdf.inputs["Alpha"])
            _set_render_method(mat, "BLENDED")
            mat.use_backface_culling = True
            if hasattr(mat, "use_transparency_overlap"):
                mat.use_transparency_overlap = False
            if op is not None:
                nt.nodes.active = bsdf
                mat.diffuse_color = (0.5, 0.5, 0.5, 0.0)
        elif (mode == "ALWAYS" or _CUTOUT_RE.search(name.lower())) and _png_has_alpha(alb_path):
            clip = nt.nodes.new("ShaderNodeMath"); clip.operation = "GREATER_THAN"; clip.location = (x + 300, y + 600)
            clip.inputs[1].default_value = 0.5
            links.new(alb.outputs["Alpha"], clip.inputs[0])
            links.new(clip.outputs[0], bsdf.inputs["Alpha"])
            _set_render_method(mat, "DITHERED")

    nrm, _ = tex("normal", True)
    if nrm:
        n_out = nrm.outputs["Color"]
        nrm2 = tex("normal2", True)[0] if alb2 is not None else None
        if nrm2 is not None:
            n_out = layered(n_out, nrm2.outputs["Color"], (x + 150, y + 450))
        _normal_chain(nt, n_out, bsdf, settings.cast_flip_normal_green, (x + 300, y + 300))

    gl, _ = tex("gloss", True)
    if gl:
        g_out = gl.outputs["Color"]
        gl2 = tex("gloss2", True)[0] if alb2 is not None else None
        if gl2 is not None:
            g_out = layered(g_out, gl2.outputs["Color"], (x + 150, y + 450))
        inv = nt.nodes.new("ShaderNodeInvert")
        inv.location = (x + 300, y + 300)
        links.new(g_out, inv.inputs["Color"])
        links.new(inv.outputs["Color"], bsdf.inputs["Roughness"])
    else:
        rough, _ = tex("roughness", True)
        if rough:
            links.new(rough.outputs["Color"], bsdf.inputs["Roughness"])
    if water and w1 and (alb2 is None or w2):
        for lk in list(bsdf.inputs["Roughness"].links):
            links.remove(lk)
        bsdf.inputs["Roughness"].default_value = 0.1
        if mode != "NEVER":
            _make_water_surface(mat, nt, bsdf)

    em, _ = tex("emissive", False) if not _water_glow_off(name) else (None, None)
    if em:
        key = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
        e_out = em.outputs["Color"]
        kind = emissive_kind(em.image)
        if kind == "flat" and _plain_image(alb.image if alb is not None else None):
            kind = None
        if kind == "flat" and alb is not None:
            e_out = alb.outputs["Color"]
            em.label = "emissive (flat placeholder, albedo used)"
        if kind:
            mat["r5_emissive_full"] = True
        if vctint and col_attr is not None:
            et = _mix_rgba(nt, (x + 300, y - 150), "MULTIPLY")
            _sock(et.inputs, "Factor_Float").default_value = 1.0
            links.new(e_out, _sock(et.inputs, "A_Color"))
            links.new(col_attr.outputs["Color"], _sock(et.inputs, "B_Color"))
            e_out = _sock(et.outputs, "Result_Color")
        links.new(e_out, bsdf.inputs[key])
        if "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = 1.0

    if op and mode != "NEVER" and not overlay:
        links.new(op.outputs["Color"], bsdf.inputs["Alpha"])
        _set_render_method(mat, "DITHERED")
    elif (alb is not None and op is None and mode != "NEVER" and not overlay and group is None and not water
          and not flow and is_window_glass(name) and not bsdf.inputs["Alpha"].is_linked):
        _make_glass(mat, nt, bsdf, alb.outputs["Alpha"])
    if flow and mode != "NEVER" and col_attr is not None:
        va = col_attr.outputs["Alpha"]
        old = bsdf.inputs["Alpha"].links
        if old:
            src = old[0].from_socket
            if src.node.type == "MATH" and src.node.operation == "GREATER_THAN" and src.node.inputs[0].links:
                src = src.node.inputs[0].links[0].from_socket
            m = nt.nodes.new("ShaderNodeMath"); m.operation = "MULTIPLY"; m.location = (x + 450, y + 700)
            links.new(src, m.inputs[0]); links.new(va, m.inputs[1])
            va = m.outputs[0]
        links.new(va, bsdf.inputs["Alpha"])
        _set_render_method(mat, "DITHERED")

    if (alb is not None and group is None and not water and not flow and not overlay
            and _LEAVES_RE.search(name.lower())):
        _make_foliage(mat, nt, bsdf)

    if alb is not None and not blend and group is None and not water and not flow:
        _macro_tint(mat, nt, bsdf, cast, roles, alb, name)
    elif alb is not None and alb2 is not None and group is None and not water and not flow:
        _macro_tint_layered(mat, nt, cast, roles, name)

    if settings.cast_extra_textures:
        for role in roles:
            if role not in ("albedo", "normal", "gloss", "emissive", "opacity", "specular", "roughness"):
                tex(role, True)
    if group == "fx":
        make_additive(mat)
    elif group == "particle":
        make_additive(mat, 0.6)
    return mat


_ICE_RE = re.compile(r"^(?:[a-z]+_)?ice_\d+")
_ICE_COLOR = (0.66, 0.80, 0.90)


def is_ice_material(name):
    low = name.lower()
    return _ICE_RE.search(low) is not None and not is_overlay(low)


def _set_input(node, names, value):
    for n in names:
        if n in node.inputs:
            node.inputs[n].default_value = value
            return True
    return False


def _img_stats(img, size=32):
    if img is None:
        return None
    small = None
    try:
        if not img.size[0]:
            return None
        small = img.copy()
        small.scale(size, size)
        px = np.empty(size * size * 4, np.float32)
        small.pixels.foreach_get(px)
        rgb = px.reshape(-1, 4)[:, :3]
        return rgb.mean(0), float((rgb @ np.array([0.3, 0.59, 0.11], np.float32)).std())
    except (RuntimeError, ValueError, AttributeError):
        return None
    finally:
        if small is not None:
            try:
                bpy.data.images.remove(small)
            except (RuntimeError, ReferenceError):
                pass


DISPLAY_GLOW = 1.5
MACRO_TINT_GAIN = 2.0
WORLD_UV_MAX = 0.05
MACRO_UV_MAX = 0.01


def _uv_scale(c, key):
    v = c.get(key)
    try:
        return math.hypot(float(v[0]), float(v[1]))
    except (TypeError, ValueError, IndexError):
        return 0.0


def _grey(img):
    st = _img_stats(img)
    return st is not None and float(st[0].max() - st[0].min()) <= 0.03 and 0.35 <= float(st[0].mean()) <= 0.65


def _tint_image(cast, roles):
    for role, h2 in roles.items():
        if not re.fullmatch(r"slot\d+", role):
            continue
        img = _image(cast.texture_path(h2), False)
        ts = _img_stats(img)
        if ts is None:
            continue
        mean, std = ts
        normal_like = mean[2] < 0.05 and abs(mean[0] - 0.5) < 0.08 and abs(mean[1] - 0.5) < 0.08
        if not normal_like and float(mean.max() - mean.min()) > 0.08 and std < 0.15:
            return img
    return None


def _tinted(nt, src, img, ratio, loc):
    x, y = loc
    t = nt.nodes.new("ShaderNodeTexImage"); t.image = img; t.label = "macro tint"; t.location = (x, y)
    if abs(ratio - 1.0) > 1e-3:
        uv = nt.nodes.new("ShaderNodeUVMap"); uv.location = (x - 400, y)
        mp = nt.nodes.new("ShaderNodeMapping"); mp.location = (x - 200, y)
        mp.inputs["Scale"].default_value = (ratio, ratio, 1.0)
        nt.links.new(uv.outputs["UV"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], t.inputs["Vector"])
    gain = nt.nodes.new("ShaderNodeVectorMath"); gain.operation = "SCALE"; gain.location = (x + 250, y)
    gain.inputs["Scale"].default_value = MACRO_TINT_GAIN
    nt.links.new(t.outputs["Color"], gain.inputs[0])
    m = _mix_rgba(nt, (x + 450, y), "MULTIPLY")
    _sock(m.inputs, "Factor_Float").default_value = 1.0
    nt.links.new(src, _sock(m.inputs, "A_Color"))
    nt.links.new(gain.outputs[0], _sock(m.inputs, "B_Color"))
    return _sock(m.outputs, "Result_Color")


def _macro_tint(mat, nt, bsdf, cast, roles, alb, name):
    c = (MATERIAL_PARAMS.get(name.lower()) or {}).get("constants") or {}
    u1, u2 = _uv_scale(c, "c_uv1RotScaleX"), _uv_scale(c, "c_uv2RotScaleX")
    if not (0.0 < u2 < MACRO_UV_MAX and 0.0 < u1 < WORLD_UV_MAX and u2 / u1 < 0.5):
        return False
    base = bsdf.inputs["Base Color"]
    if not _grey(alb.image) or not base.links:
        return False
    pick = _tint_image(cast, roles)
    if pick is None:
        return False
    x, y = alb.location
    nt.links.new(_tinted(nt, base.links[0].from_socket, pick, u2 / u1, (x, y - 600)), base)
    mat["r5_macro_tint"] = True
    return True


def _macro_tint_layered(mat, nt, cast, roles, name):
    c = (MATERIAL_PARAMS.get(name.lower()) or {}).get("constants") or {}
    u1, u2 = _uv_scale(c, "c_uv1RotScaleX"), _uv_scale(c, "c_uv2RotScaleX")
    macro = [v for v in (_uv_scale(c, f"c_uv{i}RotScaleX") for i in (3, 4, 5)) if 0.0 < v < MACRO_UV_MAX]
    if not macro or not (0.0 < u1 < WORLD_UV_MAX and 0.0 < u2 < WORLD_UV_MAX):
        return False
    macro = min(macro)
    for n in list(nt.nodes):
        if n.type != "MIX" or getattr(n, "data_type", "RGBA") != "RGBA":
            continue
        a, b = _sock(n.inputs, "A_Color"), _sock(n.inputs, "B_Color")
        if a is None or b is None or not a.links or not b.links:
            continue
        na, nb = a.links[0].from_node, b.links[0].from_node
        if not (na.type == "TEX_IMAGE" and nb.type == "TEX_IMAGE" and na.image and nb.image
                and "albedo2" in nb.image.name.lower() and "albedo2" not in na.image.name.lower()):
            continue
        done = False
        for sock, node, uv in ((a, na, u1), (b, nb, u2)):
            if not _grey(node.image) or macro / uv >= 0.5:
                continue
            pick = _tint_image(cast, roles)
            if pick is None:
                return False
            x, y = node.location
            nt.links.new(_tinted(nt, sock.links[0].from_socket, pick, macro / uv, (x, y - 600)), sock)
            done = True
        if done:
            mat["r5_macro_tint"] = True
        return done
    return False


def _plain_image(img):
    st = _img_stats(img)
    if st is None:
        return True
    mean, std = st
    return std < 0.02 and float(mean.max() - mean.min()) < 0.1


def emissive_kind(img, size=32):
    if img is None or not img.size[0]:
        return None
    small = None
    try:
        small = img.copy()
        small.scale(size, size)
        px = np.empty(size * size * 4, np.float32)
        small.pixels.foreach_get(px)
    except (RuntimeError, ValueError, AttributeError):
        return None
    finally:
        if small is not None:
            try:
                bpy.data.images.remove(small)
            except (RuntimeError, ReferenceError):
                pass
    rgb = px.reshape(-1, 4)[:, :3]
    lum = rgb @ np.array([0.3, 0.59, 0.11], np.float32)
    if lum.std() < 0.02 and float(rgb.min()) > 0.9:
        return "flat"
    if float((lum > 0.08).mean()) > 0.6 and lum.std() > 0.12 and float(rgb.std(1).mean()) > 0.08:
        return "full"
    return None


def _ice_detail(cast, cm, roles):
    cands = [roles["specular"]] if roles.get("specular") else []
    cands += [h for s, h in cm.slots.items() if re.fullmatch(r"slot\d+", s.lower())]
    best, score = None, -1.0
    for h in cands:
        st = _img_stats(_image(cast.texture_path(h), False))
        if st is None:
            continue
        mean, std = st
        if mean[2] - mean[0] < 0.04 or mean.mean() > 0.75:
            continue
        if std > score:
            best, score = h, std
    return best


def _build_ice(mat, nt, bsdf, cast, cm, settings):
    slots = list(cm.slots.items())
    alb2_h = normal2_h = None
    if any(role_from_filename(cast.texture_path(h2)) for _s, h2 in slots):
        roles = texture_roles(cast, cm, mat.name)[0]
        tint_h = _ice_detail(cast, cm, roles) or roles.get("specular")
        normal_h, gloss_h = roles.get("normal"), roles.get("gloss")
        alb2_h, normal2_h = roles.get("albedo2"), roles.get("normal2")
    elif len(slots) >= 7:
        tint_h, normal_h, gloss_h = slots[6][1], slots[2][1], slots[4][1]
    else:
        return False
    tint_img = _image(cast.texture_path(tint_h), False) if tint_h else None
    if tint_img is None:
        return False
    N, L = nt.nodes, nt.links
    x, y = -1100, 300
    tint = N.new("ShaderNodeTexImage"); tint.image = tint_img; tint.label = "albedo"; tint.location = (x, y)
    hsv = N.new("ShaderNodeHueSaturation"); hsv.location = (x + 300, y)
    hsv.inputs["Value"].default_value = 1.5
    L.new(tint.outputs["Color"], hsv.inputs["Color"])
    mix = N.new("ShaderNodeMix"); mix.data_type = "RGBA"; mix.location = (x + 500, y)
    _sock(mix.inputs, "Factor_Float").default_value = 0.2
    L.new(hsv.outputs["Color"], _sock(mix.inputs, "A_Color"))
    _sock(mix.inputs, "B_Color").default_value = (*_ICE_COLOR, 1.0)
    color_out = _sock(mix.outputs, "Result_Color")
    nt.nodes.active = tint

    snow_img = _image(cast.texture_path(alb2_h), False) if alb2_h else None
    w = None
    if snow_img is not None:
        col = N.new("ShaderNodeVertexColor"); col.layer_name = "Col"; col.location = (x, y + 300)
        w = _layer_weight(nt, col.outputs["Alpha"], (x - 300, y + 300))
        if "zup" in mat.name.lower():
            wm = N.new("ShaderNodeMath"); wm.operation = "MULTIPLY"; wm.location = (x + 240, y + 450)
            L.new(w, wm.inputs[0]); L.new(_upward(nt, (x + 60, y + 900), 0.5, 0.85), wm.inputs[1])
            w = wm.outputs[0]
        s = N.new("ShaderNodeTexImage"); s.image = snow_img; s.label = "albedo2"; s.location = (x, y + 600)
        m2 = _mix_rgba(nt, (x + 700, y), "MIX")
        L.new(w, _sock(m2.inputs, "Factor_Float"))
        L.new(color_out, _sock(m2.inputs, "A_Color"))
        L.new(s.outputs["Color"], _sock(m2.inputs, "B_Color"))
        color_out = _sock(m2.outputs, "Result_Color")
        mat["r5_blend"] = True
    L.new(color_out, bsdf.inputs["Base Color"])

    rough_out = None
    gloss_img = _image(cast.texture_path(gloss_h), True) if gloss_h else None
    if gloss_img is not None:
        g = N.new("ShaderNodeTexImage"); g.image = gloss_img; g.label = "gloss"; g.location = (x, y - 300)
        mr = N.new("ShaderNodeMapRange"); mr.location = (x + 300, y - 300)
        mr.inputs["To Min"].default_value = 0.35
        mr.inputs["To Max"].default_value = 0.04
        L.new(g.outputs["Color"], mr.inputs["Value"])
        rough_out = mr.outputs["Result"]
    if w is not None:
        rm = N.new("ShaderNodeMix"); rm.data_type = "FLOAT"; rm.location = (x + 500, y - 300)
        L.new(w, _sock(rm.inputs, "Factor_Float"))
        if rough_out is not None:
            L.new(rough_out, _sock(rm.inputs, "A_Float"))
        else:
            _sock(rm.inputs, "A_Float").default_value = 0.08
        _sock(rm.inputs, "B_Float").default_value = 0.7
        rough_out = _sock(rm.outputs, "Result_Float")
    if rough_out is not None:
        L.new(rough_out, bsdf.inputs["Roughness"])
    else:
        bsdf.inputs["Roughness"].default_value = 0.08

    normal_img = _image(cast.texture_path(normal_h), True) if normal_h else None
    if normal_img is not None:
        n = N.new("ShaderNodeTexImage"); n.image = normal_img; n.label = "normal"; n.location = (x, y - 600)
        n_out = n.outputs["Color"]
        normal2_img = _image(cast.texture_path(normal2_h), True) if (normal2_h and w is not None) else None
        if normal2_img is not None:
            n2 = N.new("ShaderNodeTexImage"); n2.image = normal2_img; n2.label = "normal2"; n2.location = (x, y - 900)
            nm = _mix_rgba(nt, (x + 150, y - 750), "MIX")
            L.new(w, _sock(nm.inputs, "Factor_Float"))
            L.new(n_out, _sock(nm.inputs, "A_Color"))
            L.new(n2.outputs["Color"], _sock(nm.inputs, "B_Color"))
            n_out = _sock(nm.outputs, "Result_Color")
        _normal_chain(nt, n_out, bsdf, settings.cast_flip_normal_green, (x + 300, y - 600))

    bsdf.inputs["Metallic"].default_value = 0.0
    _set_input(bsdf, ("IOR",), 1.31)
    _set_input(bsdf, ("Specular IOR Level",), 0.6)
    _set_input(bsdf, ("Subsurface Weight", "Subsurface"), 0.3)
    _set_input(bsdf, ("Subsurface Radius",), (0.35, 0.65, 1.0))
    _set_input(bsdf, ("Subsurface Scale",), 0.08)
    _set_input(bsdf, ("Coat Weight",), 0.6)
    _set_input(bsdf, ("Coat Roughness",), 0.03)
    mat.diffuse_color = (*_ICE_COLOR, 1.0)
    mat["r5_ice"] = True
    return True


def _normal_chain(nt, img_node, bsdf, flip_green, loc):
    N, L = nt.nodes, nt.links
    x, y = loc
    sep = N.new("ShaderNodeSeparateColor"); sep.location = (x, y)
    L.new(img_node.outputs["Color"] if hasattr(img_node, "outputs") else img_node, sep.inputs[0])
    g = sep.outputs[1]
    if flip_green:
        inv = N.new("ShaderNodeMath"); inv.operation = "SUBTRACT"; inv.location = (x + 160, y - 60)
        inv.inputs[0].default_value = 1.0
        L.new(g, inv.inputs[1])
        g = inv.outputs[0]

    def ma(a, b, c, loc2):
        n = N.new("ShaderNodeMath"); n.operation = "MULTIPLY_ADD"; n.location = loc2
        for i, v in enumerate((a, b, c)):
            if isinstance(v, float):
                n.inputs[i].default_value = v
            else:
                L.new(v, n.inputs[i])
        return n.outputs[0]
    nx = ma(sep.outputs[0], 2.0, -1.0, (x + 320, y + 60))
    ny = ma(g, 2.0, -1.0, (x + 320, y - 80))
    cmb = N.new("ShaderNodeCombineXYZ"); cmb.location = (x + 400, y - 220)
    L.new(nx, cmb.inputs[0]); L.new(ny, cmb.inputs[1])
    dot = N.new("ShaderNodeVectorMath"); dot.operation = "DOT_PRODUCT"; dot.location = (x + 480, y)
    L.new(cmb.outputs[0], dot.inputs[0]); L.new(cmb.outputs[0], dot.inputs[1])
    one_minus = N.new("ShaderNodeMath"); one_minus.operation = "SUBTRACT"; one_minus.location = (x + 640, y)
    one_minus.inputs[0].default_value = 1.0
    one_minus.use_clamp = True
    L.new(dot.outputs["Value"], one_minus.inputs[1])
    sq = N.new("ShaderNodeMath"); sq.operation = "SQRT"; sq.location = (x + 800, y)
    L.new(one_minus.outputs[0], sq.inputs[0])
    b = ma(sq.outputs[0], 0.5, 0.5, (x + 960, y))
    comb = N.new("ShaderNodeCombineColor"); comb.location = (x + 1120, y)
    L.new(sep.outputs[0], comb.inputs[0]); L.new(g, comb.inputs[1]); L.new(b, comb.inputs[2])
    nmap = N.new("ShaderNodeNormalMap"); nmap.location = (x + 1280, y)
    L.new(comb.outputs[0], nmap.inputs["Color"])
    L.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])


def detect_flip(cast, sample=4000):
    score, n = 0.0, 0
    for m in cast.meshes:
        if m.nrm is None:
            continue
        f = m.faces[: (len(m.faces) // 3) * 3].reshape(-1, 3)[:sample]
        p = m.pos.astype(np.float64)
        gn = np.cross(p[f[:, 1]] - p[f[:, 0]], p[f[:, 2]] - p[f[:, 0]])
        vn = m.nrm[f[:, 0]] + m.nrm[f[:, 1]] + m.nrm[f[:, 2]]
        score += float(np.sign((gn * vn).sum(1)).sum())
        n += len(f)
        if n >= sample:
            break
    return score < 0


def _alpha_inverted(pos, f, alpha):
    if len(alpha) < 16 or len(f) < 4:
        return False
    key = np.round(pos.astype(np.float64) * 8).astype(np.int64)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.ravel()
    ff = inv[f]
    e = np.sort(np.concatenate([ff[:, [0, 1]], ff[:, [1, 2]], ff[:, [2, 0]]]), axis=1)
    eu, cnt = np.unique(e, axis=0, return_counts=True)
    border = np.zeros(len(uniq), bool)
    border[eu[cnt == 1].ravel()] = True
    vb = border[inv]
    if vb.sum() < 8 or (~vb).sum() < 8:
        return False
    b, i = float(np.median(alpha[vb])), float(np.median(alpha[~vb]))
    return b >= 200 and b >= i + 25


SIGN_CELL_ATTR = "r5_sign_cell"
_SCREEN_RE = re.compile(r"screen|(^|_)signs?(_|$)|poster|billboard|display")
_ATLAS_RE = re.compile(r"_(\d)x(\d)(?:_|$)")


def screen_atlas(name, roles):
    low = name.lower()
    if "emissivemul" not in roles or not _SCREEN_RE.search(low) or is_glow_material(name):
        return None
    m = _ATLAS_RE.search(low)
    return (int(m.group(1)), int(m.group(2))) if m else (1, 1)


def _tex_class(img):
    if img is None:
        return None
    try:
        c = img.get("r5_cls")
        if c is not None:
            return dict(c)
    except (TypeError, AttributeError):
        pass
    small = None
    try:
        if not img.size[0]:
            return None
        small = img.copy()
        small.scale(32, 32)
        px = np.empty(32 * 32 * 4, np.float32)
        small.pixels.foreach_get(px)
    except (RuntimeError, ValueError, AttributeError):
        return None
    finally:
        if small is not None:
            try:
                bpy.data.images.remove(small)
            except (RuntimeError, ReferenceError):
                pass
    rgb = px.reshape(-1, 4)[:, :3]
    lum = rgb.mean(1)
    srt = np.sort(rgb, 1)
    lit = srt[:, 2] > 0.25
    pure = lit & (srt[:, 1] < 0.15)
    dom = np.argmax(rgb, 1)
    chans = sum(float(np.mean(pure & (dom == k))) > 0.08 for k in range(3))
    c = {"mask": bool(lit.mean() > 0.3 and pure.sum() >= 0.9 * lit.sum() and chans >= 2),
         "flat": bool(lum.mean() > 0.8 and lum.std() < 0.08),
         "sat": float((srt[:, 2] - srt[:, 0]).mean()), "std": float(lum.std()),
         "dark": float((srt[:, 2] < 0.05).mean())}
    try:
        img["r5_cls"] = c
    except (TypeError, AttributeError):
        pass
    return c


def _channel_mask(img):
    c = _tex_class(img)
    return bool(c and c["mask"])


def screen_picture(cast, roles):
    cls = {}
    for role in ("emissivemul", "emissive", "albedo"):
        if role in roles:
            c = _tex_class(_image(cast.texture_path(roles[role]), False))
            if c is not None and not c["mask"] and not c["flat"]:
                cls[role] = c
    m, e, a = cls.get("emissivemul"), cls.get("emissive"), cls.get("albedo")
    if m is not None and m["sat"] >= 0.1 and (e is None or e["sat"] <= m["sat"]):
        return "emissivemul"
    if e is not None and (e["sat"] >= 0.04 or e["std"] >= 0.12):
        return "emissive"
    if a is not None and a["sat"] >= 0.1:
        return "albedo"
    if m is not None:
        return "emissivemul"
    return None


def _build_screen(mat, nt, bsdf, cast, roles, atlas, name=""):
    pic_role = screen_picture(cast, roles)
    if pic_role is None:
        return False
    img = _image(cast.texture_path(roles[pic_role]), False)
    if img is None:
        return False
    alb_path = cast.texture_path(roles["albedo"]) if "albedo" in roles else None
    ref = ((MATERIAL_PARAMS.get(name.lower()) or {}).get("constants") or {}).get("c_alphaTestReference")
    alpha_test = isinstance(ref, (int, float)) and ref > 0
    cutout = bool((re.search(r"cutout|(^|_)alpha(_|$)", name.lower()) or alpha_test) and alb_path
                  and _png_has_alpha(alb_path))
    N, L = nt.nodes, nt.links
    for n in list(N):
        if n not in (bsdf,) and n.type != "OUTPUT_MATERIAL":
            N.remove(n)
    nx, ny = atlas
    x, y = -1300, 300

    def op(kind, a, b=None, loc=(0, 0)):
        n = N.new("ShaderNodeMath"); n.operation = kind; n.location = loc
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                L.new(v, n.inputs[i])
        return n.outputs[0]

    uv = N.new("ShaderNodeUVMap"); uv.uv_map = "UVMap"; uv.location = (x, y)
    vec = uv.outputs[0]
    if nx > 1 or ny > 1:
        cell = N.new("ShaderNodeAttribute"); cell.attribute_name = SIGN_CELL_ATTR; cell.location = (x, y - 200)
        info = N.new("ShaderNodeObjectInfo"); info.location = (x, y - 400)
        wn = N.new("ShaderNodeTexWhiteNoise"); wn.noise_dimensions = "3D"; wn.location = (x + 200, y - 400)
        L.new(info.outputs["Location"], wn.inputs["Vector"])
        sep = N.new("ShaderNodeSeparateColor"); sep.location = (x + 400, y - 450)
        L.new(wn.outputs["Color"], sep.inputs[0])
        du = op("MULTIPLY", op("FLOOR", op("MULTIPLY", wn.outputs["Value"], float(nx), (x + 400, y - 300)),
                               loc=(x + 550, y - 300)), 1.0 / nx, (x + 700, y - 300))
        dv = op("MULTIPLY", op("FLOOR", op("MULTIPLY", sep.outputs[1], float(ny), (x + 550, y - 450)),
                               loc=(x + 700, y - 450)), -1.0 / ny, (x + 850, y - 450))
        off = N.new("ShaderNodeCombineXYZ"); off.location = (x + 900, y - 300)
        L.new(du, off.inputs["X"]); L.new(dv, off.inputs["Y"])
        sc = N.new("ShaderNodeVectorMath"); sc.operation = "SCALE"; sc.location = (x + 1050, y - 250)
        L.new(off.outputs[0], sc.inputs[0]); L.new(cell.outputs["Fac"], sc.inputs["Scale"])
        add = N.new("ShaderNodeVectorMath"); add.operation = "ADD"; add.location = (x + 1200, y)
        L.new(vec, add.inputs[0]); L.new(sc.outputs[0], add.inputs[1])
        vec = add.outputs[0]
    pic = N.new("ShaderNodeTexImage"); pic.image = img; pic.location = (x + 1400, y)
    pic.label = {"emissivemul": "emissive multiply"}.get(pic_role, pic_role)
    L.new(vec, pic.inputs["Vector"])
    col = pic.outputs["Color"]
    if cutout:
        at = N.new("ShaderNodeTexImage"); at.image = _image(alb_path, False); at.label = "albedo alpha"
        at.location = (x + 1400, y + 300)
        L.new(uv.outputs[0], at.inputs["Vector"])
        L.new(op("GREATER_THAN", at.outputs["Alpha"], 0.5, (x + 1700, y + 300)), bsdf.inputs["Alpha"])
        _set_render_method(mat, "DITHERED")
    mask_img = _image(cast.texture_path(roles["emissive"]), False) if "emissive" in roles else None
    if pic_role == "emissivemul" and mask_img is not None and _channel_mask(mask_img) and (nx > 1 or ny > 1):
        mt = N.new("ShaderNodeTexImage"); mt.image = mask_img; mt.label = "emissive"; mt.location = (x + 1400, y - 300)
        L.new(uv.outputs[0], mt.inputs["Vector"])
        sep = N.new("ShaderNodeSeparateColor"); sep.location = (x + 1650, y - 300)
        L.new(mt.outputs["Color"], sep.inputs[0])
        mx = op("MAXIMUM", op("MAXIMUM", sep.outputs[0], sep.outputs[1], (x + 1800, y - 300)), sep.outputs[2],
                (x + 1950, y - 300))
        st = _img_stats(img)
        tint = N.new("ShaderNodeRGB"); tint.location = (x + 1800, y - 500)
        mean = st[0] if st is not None else np.array((0.5, 0.5, 0.5))
        mean = mean / max(float(mean.max()), 1e-3)
        tint.outputs[0].default_value = (*[float(v) for v in mean], 1.0)
        frame = N.new("ShaderNodeVectorMath"); frame.operation = "SCALE"; frame.location = (x + 2100, y - 400)
        L.new(tint.outputs[0], frame.inputs[0])
        L.new(op("MULTIPLY", mx, 0.3, (x + 2000, y - 200)), frame.inputs["Scale"])
        frame_on = N.new("ShaderNodeValue"); frame_on.name = frame_on.label = "R5_Screen_Frame"
        frame_on.location = (x + 1800, y - 650)
        cell = next(n for n in N if n.type == "ATTRIBUTE" and n.attribute_name == SIGN_CELL_ATTR)
        fac = op("MAXIMUM", cell.outputs["Fac"], op("SUBTRACT", 1.0, frame_on.outputs[0], (x + 1950, y - 650)),
                 (x + 2100, y - 600))
        mix = _mix_rgba(nt, (x + 2300, y), "MIX")
        L.new(fac, _sock(mix.inputs, "Factor_Float"))
        L.new(frame.outputs[0], _sock(mix.inputs, "A_Color"))
        L.new(col, _sock(mix.inputs, "B_Color"))
        col = _sock(mix.outputs, "Result_Color")
    key = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
    L.new(col, bsdf.inputs[key])
    bsdf.inputs["Emission Strength"].default_value = 1.5
    bsdf.inputs["Base Color"].default_value = (0.02, 0.02, 0.02, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.25
    mat["r5_screen"] = True
    if nx == 1 and ny == 1 and img.size[1] and img.size[0] >= 4 * img.size[1]:
        mat["r5_scroll"] = [0.02, 0.0]
    if nx > 1 or ny > 1:
        mat["r5_sign_atlas"] = [nx, ny]
        mat["r5_sign_aspect"] = (img.size[0] / nx) / max(img.size[1] / ny, 1e-6) if img.size[1] else 1.0
    return True


def _sign_cells(pos, tris, luv, fmat, atlas_slots):
    uvt = luv.reshape(-1, 3, 2)
    ptp = uvt.max(1) - uvt.min(1)
    p = pos[tris]
    cr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    area = 0.5 * np.linalg.norm(cr, axis=1)
    hit = (ptp.max(1) < 3e-3) & np.isin(fmat, list(atlas_slots)) & (area > 1e-8)
    if not hit.any():
        return None
    flag = np.zeros(len(luv), np.float32)
    groups = {}
    for t in np.nonzero(hit)[0]:
        n = cr[t] / max(np.linalg.norm(cr[t]), 1e-12)
        k = (int(fmat[t]), tuple(np.round(uvt[t, 0], 3)), tuple(np.round(n, 1)))
        groups.setdefault(k, []).append(t)
    for (si, anchor, nk), ts in groups.items():
        mat = atlas_slots[si]
        nx, ny = mat["r5_sign_atlas"]
        aspect = float(mat.get("r5_sign_aspect", 1.0))
        n = np.array(nk, np.float64)
        n /= max(np.linalg.norm(n), 1e-9)
        up = np.array((0.0, 0.0, 1.0))
        v_ax = up - n * float(up @ n)
        if np.linalg.norm(v_ax) < 0.1:
            v_ax = np.array((0.0, 1.0, 0.0)) - n * n[1]
        v_ax /= np.linalg.norm(v_ax)
        u_ax = np.cross(v_ax, n)
        ts = np.array(ts)
        pts = p[ts].reshape(-1, 3)
        s, t = pts @ u_ax, pts @ v_ax
        w, h = max(float(np.ptp(s)), 1e-6), max(float(np.ptp(t)), 1e-6)
        uu, vv = (s - s.min()) / w, (t - t.min()) / h
        cw, ch = 1.0 / nx, 1.0 / ny
        cx = min(max(int(anchor[0] * nx), 0), nx - 1)
        cy = min(max(int(anchor[1] * ny), 0), ny - 1)
        pad = min(max(min(anchor[0] - cx * cw, (cy + 1) * ch - anchor[1]), 0.0), 0.2 * min(cw, ch))
        su, sv = cw - 2 * pad, ch - 2 * pad
        sa = w / h
        ca = aspect * su / cw * ch / sv
        if sa < ca:
            uu = 0.5 + (uu - 0.5) * (sa / ca)
        else:
            vv = 0.5 + (vv - 0.5) * (ca / sa)
        loops = (ts[:, None] * 3 + np.arange(3)[None, :]).ravel()
        luv[loops, 0] = cx * cw + pad + uu * su
        luv[loops, 1] = cy * ch + pad + vv * sv
        flag[loops] = 1.0
        fr = mat.node_tree.nodes.get("R5_Screen_Frame") if mat.node_tree else None
        if fr is not None:
            fr.outputs[0].default_value = 1.0
    return flag


def _picture_on_uv2(u0, u1, nv):
    if u0 is None or u1 is None or len(u0) != nv or len(u1) != nv or not nv:
        return False
    a = np.asarray(u0, np.float64).reshape(-1, 2)
    b = np.asarray(u1, np.float64).reshape(-1, 2)
    ext = b.max(0) - b.min(0)
    if ext.min() < 0.01 or ext.max() > 1.02:
        return False
    return bool(a.min() < -0.05 or a.max() > 1.05)


def build_mesh(name, cast, meshes, xf, settings, flip, mat_cache, origin=None):
    pos_l, nrm_l, uv_l, col_l, tri_l, mat_l, up_l = [], [], [], [], [], [], []
    slots, slot_of = [], {}
    need_col = need_up = False
    base = 0
    off = settings.decal_offset
    for m in meshes:
        f = m.faces[: (len(m.faces) // 3) * 3].reshape(-1, 3)
        if flip:
            f = f[:, [0, 2, 1]]
        nv = len(m.pos)
        if len(f) == 0 or f.max() >= nv:
            continue
        mname = cast.mat_name(m.mat)
        si = slot_of.get(m.mat)
        if si is None:
            si = slot_of[m.mat] = len(slots)
            slots.append(m.mat)
            mat = mat_cache.get(m.mat)
            if mat is None:
                mat = mat_cache[m.mat] = get_material(cast, m.mat, settings)
            if is_overlay(mname) or is_vctint(mname) or (mat is not None and (mat.get("r5_vctint")
                                                                               or mat.get("r5_blend"))):
                need_col = True
        has_n = m.nrm is not None and len(m.nrm) == nv
        pos = m.pos
        if off > 0 and has_n and is_overlay(mname):
            k = 1.0 + (m.mat % 4) * 0.25
            pos = pos.astype(np.float64) + m.nrm.astype(np.float64) * (off * k)
        pos_l.append(pos)
        nrm_l.append(m.nrm[f.ravel()] if has_n else np.zeros((f.size, 3), np.float32))
        uv = m.uv
        mat = mat_cache.get(m.mat)
        if mat is not None and mat.get("r5_screen") and _picture_on_uv2(m.uv, m.uv2, nv):
            uv = m.uv2
        uv_l.append(uv[f.ravel()] if uv is not None and len(uv) == nv else
                    np.zeros((f.size, 2), np.float32))
        blend_m = bool(mat_cache.get(m.mat) is not None and mat_cache[m.mat].get("r5_blend"))
        if m.vc is not None:
            vc = m.vc.view(np.uint8).reshape(-1, 4)
            fix_a = not blend_m and vc[:, 3].max() == 0
            if fix_a or vc[:, :3].max() < 10:
                vc = vc.copy()
                if fix_a:
                    vc[:, 3] = 255
                if vc[:, :3].max() < 10:
                    vc[:, :3] = 255
            if is_overlay(mname) and _alpha_inverted(m.pos, f, vc[:, 3]):
                vc = vc.copy()
                vc[:, 3] = 255 - vc[:, 3]
            if blend_m and vc[:, 3].min() == 255:
                up_l.append(np.ones(f.size, np.float32))
                need_up = True
            else:
                up_l.append(np.zeros(f.size, np.float32))
            col_l.append(vc[f.ravel()])
        else:
            col_l.append(np.full((f.size, 4), (255, 255, 255, 0) if blend_m else 255, np.uint8))
            up_l.append(np.zeros(f.size, np.float32))
        tri_l.append(f + base)
        mat_l.append(np.full(len(f), si, np.int32))
        base += nv
    if not pos_l:
        return None

    pos = np.concatenate(pos_l).astype(np.float64) @ xf.T
    if origin is not None:
        pos -= origin
    tris = np.concatenate(tri_l)
    lnrm = np.concatenate(nrm_l).astype(np.float64) @ xf.T
    ln = np.linalg.norm(lnrm, axis=1, keepdims=True)
    lnrm = np.divide(lnrm, ln, out=np.zeros_like(lnrm), where=ln > 0)
    luv = np.concatenate(uv_l).astype(np.float32)
    luv[:, 1] = 1.0 - luv[:, 1]
    atlas_slots = {si: mat_cache[h] for si, h in enumerate(slots)
                   if mat_cache.get(h) is not None and mat_cache[h].get("r5_sign_atlas")}
    lcell = None
    if atlas_slots:
        tris0 = np.concatenate(tri_l)
        pos0 = np.concatenate(pos_l).astype(np.float64) @ xf.T
        lcell = _sign_cells(pos0, tris0, luv, np.concatenate(mat_l), atlas_slots)
    lcol = np.concatenate(col_l) if need_col else None
    lup = np.concatenate(up_l) if need_up else None
    fmat = np.concatenate(mat_l)

    if settings.cast_weld > 0:
        unit = max(abs(float(np.linalg.det(xf))) ** (1.0 / 3.0), 1e-9)
        key = np.round(pos / (settings.cast_weld * unit)).astype(np.int64)
        _u, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
        pos = pos[first]
        tris = inv.reshape(-1)[tris]
    good = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
    if not good.all():
        keep_loops = np.repeat(good, 3)
        tris, fmat = tris[good], fmat[good]
        lnrm, luv = lnrm[keep_loops], luv[keep_loops]
        if lcell is not None:
            lcell = lcell[keep_loops]
        if lcol is not None:
            lcol = lcol[keep_loops]
        if lup is not None:
            lup = lup[keep_loops]
    if len(tris) == 0:
        return None
    used = np.unique(tris)
    if len(used) != len(pos):
        remap = np.full(len(pos), -1, np.int64)
        remap[used] = np.arange(len(used))
        pos = pos[used]
        tris = remap[tris]

    nt, nl = len(tris), tris.size
    me = bpy.data.meshes.new(name)
    me.vertices.add(len(pos))
    me.vertices.foreach_set("co", pos.astype(np.float32).ravel())
    me.loops.add(nl)
    me.loops.foreach_set("vertex_index", tris.astype(np.int32).ravel())
    me.polygons.add(nt)
    me.polygons.foreach_set("loop_start", np.arange(0, nl, 3, dtype=np.int32))
    me.polygons.foreach_set("material_index", fmat.astype(np.int32))
    uvl = me.uv_layers.new(name="UVMap")
    uvl.data.foreach_set("uv", luv.ravel())
    if lcol is not None:
        ca = me.color_attributes.new("Col", "BYTE_COLOR", "CORNER")
        cf = lcol.astype(np.float32) / 255.0
        try:
            ca.data.foreach_set("color_srgb", cf.ravel())
        except (AttributeError, TypeError):
            ca.data.foreach_set("color", cf.ravel())
    if lup is not None:
        ua = me.attributes.new(UP_ATTR, "FLOAT", "CORNER")
        ua.data.foreach_set("value", lup)
    if lcell is not None:
        ca = me.attributes.new(SIGN_CELL_ATTR, "FLOAT", "CORNER")
        ca.data.foreach_set("value", lcell)
    me.update(calc_edges=True)

    if settings.cast_custom_normals and len(me.loops) == nl:
        me.polygons.foreach_set("use_smooth", np.ones(nt, dtype=bool))
        me.normals_split_custom_set(lnrm.astype(np.float32))
    elif settings.cast_smooth_by_angle:
        me.polygons.foreach_set("use_smooth", np.ones(nt, dtype=bool))

    for h in slots:
        me.materials.append(mat_cache[h])
    return me


def _split_by_group(cast, meshes):
    out = {}
    for m in meshes:
        out.setdefault(material_group(cast.mat_name(m.mat)), []).append(m)
    return out


_LOD_NAME_RE = re.compile(r"lod[_\-]?(\d+)", re.IGNORECASE)


def import_model_cast(path, settings, name=None):
    cast = CastFile(path)
    flip = detect_flip(cast)
    stem = name or os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"[_\-\. ]?lod[_\-]?\d+$", "", stem, flags=re.IGNORECASE)
    file_lod = _LOD_NAME_RE.search(os.path.splitext(os.path.basename(path))[0][-8:])

    by_lod = {}
    for m in cast.meshes:
        lod = None
        if len(cast.models) > 1 and m.modl < len(cast.models):
            mm = _LOD_NAME_RE.search(cast.models[m.modl])
            lod = int(mm.group(1)) if mm else m.modl
        if lod is None:
            lod = int(file_lod.group(1)) if file_lod else 0
        by_lod.setdefault(lod, []).append(m)

    objs = []
    mat_cache = {}
    xf = Y_UP_TO_Z_UP if cast.y_up else np.eye(3)
    for lod, ms in sorted(by_lod.items()):
        for group, gms in _split_by_group(cast, ms).items():
            oname = f"{stem}_LOD{lod}" + (f"_{group}" if group else "")
            me = build_mesh(oname, cast, gms, xf, settings, flip, mat_cache)
            if me is None:
                continue
            obj = bpy.data.objects.new(oname, me)
            if group:
                obj[GROUP_KEY] = group
            bpy.context.scene.collection.objects.link(obj)
            objs.append(obj)
    cast.free()
    return objs


_BRUSH_MESH_RE = re.compile(r"^model(\d+)_")


def place_brush_models(cast, brush_origins):
    moved, orphan = 0, 0
    for m in cast.meshes:
        g = _BRUSH_MESH_RE.match(m.name)
        if not g:
            continue
        o = (brush_origins or {}).get(int(g.group(1)))
        if o is None:
            orphan += 1
            continue
        m.pos = m.pos + np.asarray(o, dtype=np.float32)
        moved += 1
    return moved, orphan


def world_z_samples(cast, xf, brush_origins=None):
    out = []
    for m in cast.meshes:
        if material_group(cast.mat_name(m.mat)):
            continue
        g = _BRUSH_MESH_RE.match(m.name)
        if g and int(g.group(1)) not in (brush_origins or {}):
            continue
        out.append((m.pos.astype(np.float64) @ xf[2])[:].astype(np.float32))
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def crop_meshes(cast, area):
    cx, cy, r = area
    r2 = float(r) * float(r)
    keep = []
    for m in cast.meshes:
        nv = len(m.pos)
        f = m.faces[: (len(m.faces) // 3) * 3].reshape(-1, 3)
        if len(f) == 0 or f.max() >= nv:
            continue
        p = m.pos.astype(np.float64)
        inside = (p[:, 0] - cx) ** 2 + (p[:, 1] - cy) ** 2 <= r2
        if inside.all():
            keep.append(m)
            continue
        tri = inside[f].any(axis=1)
        if not tri.any():
            continue
        f = f[tri]
        used = np.unique(f)
        remap = np.full(nv, -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        m.faces = remap[f].ravel()
        m.pos = m.pos[used]
        for attr in ("nrm", "uv", "vc"):
            a = getattr(m, attr)
            if a is not None and len(a) == nv:
                setattr(m, attr, a[used])
        keep.append(m)
    cast.meshes = keep
    return len(keep)


def import_world_cast(path, settings, collection, xf, offset, report=print, cast=None, brush_origins=None,
                      separate=None, area=None):
    if cast is None:
        cast = CastFile(path)
        place_brush_models(cast, brush_origins)
    flip = detect_flip(cast)
    if area is not None:
        crop_meshes(cast, area)
    split = settings.world_split
    tile = settings.world_tile_size if split == "TILES" else 0.0
    groups = {}
    separate = set(separate or ())
    for m in cast.meshes:
        progress.keep_alive()
        g = material_group(cast.mat_name(m.mat))
        bm = _BRUSH_MESH_RE.match(m.name)
        if bm and int(bm.group(1)) in separate and not g:
            groups.setdefault(("", ("brush", int(bm.group(1)))), []).append(m)
            continue
        if split == "MATERIAL":
            key = (0, m.mat)
        else:
            c = (m.pos.mean(axis=0).astype(np.float64) @ xf.T) - offset
            key = (int(np.floor(c[0] / tile)), int(np.floor(c[1] / tile))) if tile > 0 else (0, 0)
        groups.setdefault((g or "", key), []).append(m)

    base = os.path.splitext(os.path.basename(path))[0]
    mat_cache = {}
    objs = []
    sub = {}
    wm = bpy.context.window_manager
    wm.progress_begin(0, len(groups))
    for i, ((g, key), ms) in enumerate(sorted(groups.items(), key=lambda kv: (kv[0][0], str(kv[0][1])))):
        wm.progress_update(i)
        progress.update(i / max(len(groups), 1))
        rotor = key[0] == "brush"
        center = np.array([(key[0] + 0.5) * tile, (key[1] + 0.5) * tile, 0.0]) if tile > 0 and not rotor \
            else np.zeros(3)
        if rotor:
            oname = f"{base}_mover_{key[1]}"
        elif split == "MATERIAL":
            oname = f"{base}_{cast.mat_name(key[1])}"
        else:
            oname = f"{base}_{g + '_' if g else ''}tile_{key[0]}_{key[1]}"
        me = build_mesh(oname, cast, ms, xf, settings, flip, mat_cache, origin=offset + center)
        if me is None:
            continue
        o = bpy.data.objects.new(me.name, me)
        o.location = center
        o["apx_world_tile"] = True
        if rotor:
            o["apx_rotor_brush"] = key[1]
        if g:
            o[GROUP_KEY] = g
            col = sub.get(g)
            if col is None:
                col = sub[g] = bpy.data.collections.new(f"{base}_{g}")
                collection.children.link(col)
            col.objects.link(o)
        else:
            collection.objects.link(o)
        objs.append(o)
    wm.progress_end()
    nmesh = len(cast.meshes)
    cast.free()
    report(f"Geometry: {nmesh} meshes -> {len(objs)} objects, {len(mat_cache)} materials")
    return objs


_SKIN_TEX_RE = r"_([A-Za-z0-9]+)\.(?:png|dds|tga)"


def _skin_files(img_dir, name):
    rx = re.compile(re.escape(name) + _SKIN_TEX_RE, re.IGNORECASE)
    out = {}
    try:
        names = os.listdir(long_path(img_dir))
    except OSError:
        return out
    for f in names:
        m = rx.fullmatch(f)
        if m:
            out.setdefault(m.group(1), f)
    return out


def skin_material(variant, base, model_dir, settings):
    mat = bpy.data.materials.get(variant)
    if mat is not None and mat.get("apx_cast") == MAT_VERSION:
        return mat
    img_dir = os.path.join(model_dir, "_images")
    slots = _skin_files(img_dir, base)
    slots.update(_skin_files(img_dir, variant))
    shim = CastFile.__new__(CastFile)
    shim.path = os.path.join(model_dir, variant + ".cast")
    shim.dir = model_dir
    shim.meshes, shim.models, shim.bones = [], [], []
    shim.up = ""
    shim.files = {}
    cm = CastMaterial()
    cm.name = variant
    cm.type = "pbr"
    for slot, f in slots.items():
        key = "skin:" + f
        shim.files[key] = os.path.join("_images", f)
        cm.slots[slot] = key
    shim.materials = {1: cm}
    return get_material(shim, 1, settings)
