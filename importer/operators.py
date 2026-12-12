import json
import math
import os
import re
import time

import bpy
import numpy as np
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, StringProperty
from bpy_extras.io_utils import ImportHelper
from mathutils import Euler, Vector

from ..formats import castfile, placement, vpk
from ..instancing import gn_instancer, lod_system, optimize, regions, visibility
from . import library, progress
from ..formats.placement import long_path, walk_root

PLACEMENT_EXT = (".ent", ".json", ".csv", ".mprt", ".nut")


def exclude_regex(text):
    words = [w.strip().strip("_/").lower() for w in text.split(",") if w.strip().strip("_/")]
    if not words:
        return None
    parts = [re.escape(w).replace(r"\*", r"[^/]*") for w in words]
    return re.compile(r"(?:^|[/_\-\.\d])(?:" + "|".join(parts) + r")(?=$|[/_\-\.\d])")


def _get_child_collection(parent, name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    if col.name not in parent.children:
        parent.children.link(col)
    return col


def _resolve_models_dir(s, paths):
    if any(p.lower().endswith(".nut") for p in paths):
        d = bpy.path.abspath(s.models_dir) if s.models_dir else ""
        dirs = [x.strip() for x in d.split(";") if x.strip() and os.path.isdir(x.strip())]
        if dirs:
            return ";".join(dirs)
        raise RuntimeError("No models for this .nut map: set the Models folder to the '_models' folder of a map "
                           "export (several folders can be separated by ';')")
    d = bpy.path.abspath(s.models_dir) if s.models_dir else ""
    if d and ";" in d:
        dirs = [p.strip() for p in d.split(";") if p.strip() and os.path.isdir(p.strip())]
        if dirs:
            return ";".join(dirs)
    if d and os.path.isdir(d):
        return d
    for p in paths:
        cand = os.path.join(os.path.dirname(p), "_models")
        if os.path.isdir(long_path(cand)):
            s.models_dir = cand
            return cand
    raise RuntimeError("Models folder not found: set it in the R5 Map Loader > Import panel "
                       "(for a Legion+ export, it is the '_models' folder next to the .mprt)")


def _other_exports(export_dirs, limit=40):
    out, seen = [], {os.path.normcase(os.path.abspath(e)) for e in export_dirs}
    for e in export_dirs:
        parent = os.path.dirname(os.path.abspath(e))
        grand = os.path.dirname(parent)
        cands = []
        for base, depth in ((parent, 1), (grand, 2)):
            try:
                subs = sorted(os.listdir(base))
            except OSError:
                continue
            for sub in subs:
                p = os.path.join(base, sub)
                if not os.path.isdir(p) or os.path.normcase(p) in seen:
                    continue
                cands.append(p)
                if depth == 2:
                    try:
                        cands += [os.path.join(p, x) for x in sorted(os.listdir(p))]
                    except OSError:
                        pass
        for c in cands:
            img = os.path.join(c, "_images")
            if os.path.normcase(c) not in seen and os.path.isdir(img):
                seen.add(os.path.normcase(c))
                out.append(img)
    return out[:limit]


def _texture_libraries(s, paths=()):
    out = []
    d = bpy.path.abspath(s.models_dir) if s.models_dir else ""
    for m in [x.strip() for x in d.split(";") if x.strip()]:
        parent = os.path.dirname(m.rstrip("\\/"))
        out += [m, os.path.join(parent, "_shared_textures"), os.path.join(parent, "_images")]
    exports = list(dict.fromkeys(os.path.dirname(os.path.abspath(p)) for p in paths))
    for e in exports:
        out += [os.path.join(e, "_images"), os.path.join(e, "_shared_textures")]
    if getattr(s, "texture_other_exports", True):
        out += _other_exports(exports)
    return out


def _offset(scene, s, centroid_fn, ground_fn=None):
    if "apx_offset" in scene:
        return Vector(scene["apx_offset"])
    if not s.recenter and not s.lift_above_zero:
        return Vector((0, 0, 0))
    off = centroid_fn() if s.recenter else Vector((0, 0, 0))
    off.z = 0.0
    if s.lift_above_zero and ground_fn is not None:
        older = any(c.name.startswith(("APX_World_", "APX_Map_")) and len(c.all_objects)
                    for c in scene.collection.children)
        if not older:
            z = ground_fn()
            if z is not None:
                off.z = z
            elif not s.recenter:
                return off
    scene["apx_offset"] = tuple(off)
    return off


_ENT_BLOCK_RE = re.compile(r"\{([^{}]*)\}")
_BRUSH_REF_RE = re.compile(r'"model"\s+"\*(\d+)"')
_ORIGIN_RE = re.compile(r'"origin"\s+"([^"]*)"')


_KV_RE = re.compile(r'"([^"]*)"\s+"([^"]*)"')
_ROT_AXES = {"roll": 0, "pitch": 1, "yaw": 2}


class EntInfo:
    def __init__(self):
        self.brush = {}
        self.rotators = []
        self.light_records = []
        self.effects = []
        self.fog_controllers = []
        self.fog_volumes = []
        self.sun = {}


def _ent_files(paths):
    files = [p for p in paths if p.lower().endswith(".ent")]
    for d in {os.path.join(os.path.dirname(p), "entities") for p in paths}:
        if os.path.isdir(long_path(d)):
            files += [long_path(os.path.join(d, f)) for f in sorted(os.listdir(walk_root(d))) if f.lower().endswith(".ent")]
    return list(dict.fromkeys(files))


def _scan_entities(paths):
    info = EntInfo()
    by_guid = {}
    rot_raw = []
    for fp in _ent_files(paths):
        try:
            with open(long_path(fp), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for blk in _ENT_BLOCK_RE.finditer(text):
            b = blk.group(1)
            if ('"*' not in b and "link_guid" not in b and '"light' not in b and "effect_name" not in b
                    and "env_fog_controller" not in b):
                continue
            kv = dict(_KV_RE.findall(b))
            model = kv.get("model", "")
            origin = placement._vec(kv.get("origin", "0 0 0"))
            if model.startswith("*") and model[1:].isdigit():
                info.brush.setdefault(int(model[1:]), origin)
            if "link_guid" in kv:
                by_guid[kv["link_guid"]] = kv
            cls = kv.get("classname", "")
            if cls == "light_environment" and not info.sun:
                info.sun = dict(kv)
            if cls == "env_fog_controller":
                info.fog_controllers.append(kv)
            elif cls == "fog_volume":
                info.fog_volumes.append(kv)
            if cls == "info_particle_system":
                from ..world import effects
                rec = effects.entity_record(kv, origin)
                if rec:
                    info.effects.append(rec)
            if cls in ("light", "light_spot") and "_light" in kv:
                from ..world import maplights
                info.light_records.append(maplights.record(kv, origin))
            axis = kv.get("rotation_axis", "").lower()
            if cls == "script_mover_lightweight" and axis in _ROT_AXES:
                try:
                    speed = float(kv.get("rotate_forever_speed", "0"))
                except ValueError:
                    speed = 0.0
                if speed:
                    rot_raw.append((kv, origin, axis, speed))
    for kv, origin, axis, speed in rot_raw:
        r = {"origin": origin, "angles": placement._vec(kv.get("angles", "0 0 0")), "axis_index": _ROT_AXES[axis],
             "speed": speed, "brushes": [], "members": [], "member_models": []}
        stack = [v for k, v in kv.items() if k.startswith("link_to_guid")]
        seen = set()
        while stack:
            g = stack.pop()
            if g in seen or g not in by_guid:
                continue
            seen.add(g)
            m = by_guid[g]
            mo = m.get("model", "")
            mpos = placement._vec(m.get("origin", "0 0 0"))
            if mo.startswith("*") and mo[1:].isdigit():
                r["brushes"].append(int(mo[1:]))
            r["members"].append(mpos)
            r["member_models"].append(placement.model_key(mo) if mo and not mo.startswith("*") else None)
            stack += [v for k, v in m.items() if k.startswith("link_to_guid")]
        info.rotators.append(r)
    return info


def _brush_origins(paths):
    return _scan_entities(paths).brush


def _store_entities(scene, info, unit, offset, area=None):
    from mathutils import Euler
    from ..world import effects, sky
    effects.store(scene, info.effects, unit, offset, area)
    fog = sky.pick_map_fog(info.fog_controllers, info.fog_volumes)
    if fog is not None:
        scene["r5_map_fog"] = json.dumps(sky.map_fog_record(fog, unit, -float(offset[2])))
    elif "r5_map_fog" in scene:
        del scene["r5_map_fog"]
    off = np.array(offset[:], dtype=np.float64)
    rots = []
    for r in info.rotators:
        pitch, yaw, roll = (math.radians(a) for a in r["angles"])
        mat = Euler((roll, pitch, yaw), "XYZ").to_matrix()
        axis = [float(v) for v in mat.col[r["axis_index"]]]
        pts = [r["origin"]] + list(r["members"])
        models = [None] + list(r.get("member_models") or [None] * len(r["members"]))
        rots.append({"pivot": list(np.array(r["origin"]) * unit - off), "axis": axis,
                     "rate": r["speed"] / 360.0, "brushes": r["brushes"],
                     "members": [list(np.array(m) * unit - off) for m in pts], "member_models": models})
    merged = {}
    for r in rots:
        k = (tuple(round(v, 2) for v in r["pivot"]), tuple(round(v, 3) for v in r["axis"]), round(r["rate"], 5))
        m = merged.get(k)
        if m is None:
            merged[k] = r
            continue
        for mp, mm in zip(r["members"][1:], r["member_models"][1:]):
            m["members"].append(mp)
            m["member_models"].append(mm)
        m["brushes"] = sorted(set(m["brushes"]) | set(r["brushes"]))
    rots = list(merged.values())
    if rots:
        scene["apx_rotators"] = json.dumps(rots)


_FAR_MODEL_RE = re.compile(r"(^|/)(vistas?|skybox)/|_se$|(^|_)skybox(_|$)")


def _props_min_z(placements, available, unit):
    from . import library
    by_key = {}
    for p in placements:
        key = placement.model_key(p.model)
        if key in available and not (_FAR_MODEL_RE.search(p.model.replace("\\", "/").lower())
                                     or _FAR_MODEL_RE.search(key)):
            by_key.setdefault(key, []).append(p)
    out = []
    for key, ps in by_key.items():
        b = library.model_bounds(key)
        if b is None:
            continue
        lo, hi = b
        a = np.radians(np.array([p.angles for p in ps], dtype=np.float64))
        pitch, roll = a[:, 0], a[:, 2]
        r2 = np.stack([-np.sin(pitch), np.sin(roll) * np.cos(pitch), np.cos(roll) * np.cos(pitch)], axis=1)
        low = np.minimum(r2 * lo, r2 * hi).sum(1)
        z = np.array([p.origin[2] for p in ps]) * unit + np.array([p.scale for p in ps]) * low
        out.append(z.astype(np.float32))
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def ground_level(z, gap=60.0, max_share=0.02):
    z = np.sort(np.asarray(z, dtype=np.float64))
    if len(z) == 0:
        return None
    d = np.diff(z)
    below = np.arange(1, len(z))
    cut = np.nonzero((d > gap) & (below <= max_share * len(z)))[0]
    return float(z[cut[-1] + 1]) if len(cut) else float(z[0])


def _map_name(path):
    n = os.path.splitext(os.path.basename(path))[0]
    if n.lower().endswith("_skybox"):
        n = n[:-7]
    return n[:-5] if n.lower().endswith("_lod0") else n


def _material_params(paths):
    out = {}
    for p in paths:
        d = os.path.dirname(p)
        for cand in (f"{_map_name(p)}_materials.json", "_materials.json"):
            fp = os.path.join(d, cand)
            if not os.path.isfile(long_path(fp)):
                continue
            try:
                with open(long_path(fp), "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError) as exc:
                print(f"[R5] {fp}: {exc}")
                continue
            if isinstance(data, dict):
                data = data.get("materials", data)
            if isinstance(data, dict):
                out.update(data)
            elif isinstance(data, list):
                out.update({m["name"]: m for m in data if isinstance(m, dict) and m.get("name")})
    return out


def is_skybox_file(path):
    return os.path.basename(path).lower().endswith("_skybox.mprt")


def _world_z(paths, unit, brush):
    zs = []
    for wp in paths:
        cast = castfile.CastFile(wp)
        castfile.place_brush_models(cast, brush)
        zs.append(castfile.world_z_samples(cast, np.eye(3) * unit, brush))
        cast.free()
    return np.concatenate(zs) if zs else np.zeros(0, np.float32)


def import_world(context, cast_path, report=print, brush=None, separate=None, area=None):
    scene = context.scene
    s = scene.r5_settings
    name = _map_name(cast_path)
    col = _get_child_collection(scene.collection, f"APX_World_{name}")
    if brush is None:
        brush = _brush_origins([cast_path])
    off = _offset(scene, s, lambda: Vector((0, 0, 0)),
                  lambda: ground_level(_world_z([cast_path], s.unit_scale, brush)))
    xf = np.eye(3) * s.unit_scale
    return castfile.import_world_cast(cast_path, s, col, xf, np.array(off[:], dtype=np.float64), report,
                                      brush_origins=brush, separate=separate, area=area)


MAP_ROOTS = ("APX_Map_", "APX_World_", "APX_Sky_")


def map_loaded(scene):
    return any(c.name.startswith(MAP_ROOTS) or c.name == library.LIB_COLLECTION for c in scene.collection.children)


def _clear_effects(scene):
    from ..world import effects
    effects.clear(scene)


def clear_map(context):
    from ..world import maplights, motion
    scene = context.scene
    s = scene.r5_settings
    if context.object and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for step in (lambda: motion.disable_movers(scene), lambda: maplights.clear(scene),
                 lambda: regions.clear_region(scene), lambda: _clear_effects(scene)):
        try:
            step()
        except Exception as exc:  # noqa: BLE001
            print(f"[R5] clear map: {exc}")
    roots = [c for c in scene.collection.children if c.name.startswith(MAP_ROOTS) or c.name == library.LIB_COLLECTION]
    cols, objs = set(), set()

    def walk(c):
        if c in cols:
            return
        cols.add(c)
        objs.update(c.objects)
        for ch in c.children:
            walk(ch)
    for c in roots:
        walk(c)
    from . import remap_build
    for name in (gn_instancer.PROBE, regions.REGION, remap_build.EYE):
        o = bpy.data.objects.get(name)
        if o is not None:
            objs.add(o)
    datas = {o.data for o in objs if o.data is not None}
    n = len(objs)
    bpy.data.batch_remove(list(objs))
    bpy.data.batch_remove(list(cols))
    bpy.data.batch_remove([d for d in datas if d.users == 0])
    bpy.data.batch_remove([m for m in bpy.data.materials if m.users == 0])
    bpy.data.batch_remove([i for i in bpy.data.images if i.users == 0])
    remap_build.clear_actions()
    if "r5_auto_exposure" in scene:
        if abs(scene.view_settings.exposure - float(scene["r5_auto_exposure"])) < 1e-4:
            scene.view_settings.exposure = 0.0
        del scene["r5_auto_exposure"]
    for k in ("apx_offset", "apx_rotators", "apx_map_lights", "apx_fx", "r5_sky_fog", "r5_map_fog", "r5_fog_init", "r5_sky_dome"):
        if k in scene:
            del scene[k]
    s.pois.clear()
    s.poi_index = 0
    s.map_sun_json = ""
    txt = bpy.data.texts.get("APX_missing_models")
    if txt is not None:
        bpy.data.texts.remove(txt)
    castfile.clear_image_cache()
    library.FAILED.clear()
    library.reset_caches()
    lod_system.invalidate()
    try:
        from . import outliner
        outliner.sync(scene)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] clear map: {exc}")
    return n


def map_pois(paths, default_radius):
    zones = []
    for fp in _ent_files(paths):
        try:
            with open(long_path(fp), "r", encoding="utf-8", errors="replace") as f:
                zones += placement.scan_zones(f.read())
        except OSError:
            continue
    return regions.zone_list(zones, default_radius)


def import_map(context, paths, report=print, poi="", poi_scale=1.0):
    name = os.path.splitext(os.path.basename(paths[0]))[0] if paths else "map"
    progress.begin(f"R5 import: {name}{f' ({poi})' if poi else ''}")
    try:
        result = _import_map(context, paths, report, poi, poi_scale)
    finally:
        progress.end()
    from . import outliner
    outliner.collapse_soon()
    return result


def _import_map(context, paths, report, poi, poi_scale):
    scene = context.scene
    s = scene.r5_settings
    t0 = time.time()
    if context.object and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    castfile.clear_image_cache()
    castfile.set_texture_libraries(_texture_libraries(s, paths))
    castfile.set_material_params(_material_params(paths))

    world_paths = [p for p in paths if p.lower().endswith(".cast")]
    place_paths = [p for p in paths if os.path.splitext(p)[1].lower() in PLACEMENT_EXT]
    sky_paths = [p for p in place_paths if is_skybox_file(p)]
    place_paths = [p for p in place_paths if p not in sky_paths]
    if s.import_skybox:
        for p in place_paths:
            cand = os.path.join(os.path.dirname(p), f"{_map_name(p)}_skybox.mprt")
            if p.lower().endswith(".mprt") and os.path.isfile(long_path(cand)) and cand not in sky_paths:
                sky_paths.append(cand)
    sky_only = bool(sky_paths) and not place_paths and not world_paths
    if s.import_world and not world_paths:
        for p in place_paths:
            if p.lower().endswith(".mprt"):
                cand = os.path.splitext(p)[0] + ".cast"
                if os.path.isfile(long_path(cand)) and cand not in world_paths:
                    world_paths.append(cand)

    vpk_paths = [p for p in paths if p.lower().endswith(".vpk")]
    extra = bpy.path.abspath(s.ent_path) if s.ent_path else ""
    if extra and os.path.isfile(extra) and any(p.lower().endswith(".mprt") for p in place_paths):
        if extra.lower().endswith(".vpk"):
            if extra not in vpk_paths:
                vpk_paths.append(extra)
        elif extra not in place_paths:
            place_paths.append(extra)
    elif not extra and s.auto_entities:
        for p in list(place_paths):
            if p.lower().endswith(".mprt"):
                ent = os.path.join(os.path.dirname(p), "entities", f"{_map_name(p)}_script.ent")
                if os.path.isfile(long_path(ent)) and ent not in place_paths:
                    place_paths.append(ent)

    progress.stage("Reading placements and entities", 0.0, 0.05)
    placements, ziplines, zones, sun, texts, triggers = [], [], [], {}, [], []

    def take(data, label):
        placements.extend(data.placements)
        ziplines.extend(data.ziplines)
        zones.extend(data.zones)
        texts.extend(data.texts)
        triggers.extend(data.triggers)
        if data.sun:
            sun.update(data.sun)
        extra = f", {len(data.texts)} texts, {len(data.triggers)} triggers" if data.texts or data.triggers else ""
        report(f"{label}: {len(data.placements)} props, {len(data.ziplines)} ziplines, {len(data.zones)} zones{extra}")

    for p in place_paths:
        if p.lower().endswith(".ent"):
            with open(long_path(p), "r", encoding="utf-8", errors="replace") as f:
                take(placement.parse_ent_full(f.read()), os.path.basename(p))
        elif p.lower().endswith(".nut"):
            take(placement.parse_nut(p), os.path.basename(p))
        else:
            placements.extend(placement.load_placements(p))
    kinds = tuple(k.strip().lower() for k in s.ent_files.split(",") if k.strip())
    ent_names = []
    for vp in vpk_paths:
        ents, skipped = vpk.read_ents(vp, kinds)
        for name, text in ents:
            take(placement.parse_ent_full(text), os.path.basename(name))
            ent_names.append(os.path.basename(name))
        for sk in skipped:
            report(f"{os.path.basename(sk)} skipped (compressed in the VPK)")
    if not place_paths and ent_names:
        place_paths = [os.path.join(os.path.dirname(vpk_paths[0]), ent_names[0])]
    placements = [p for p in placements
                  if p.classname == "prop_static" or not p.model.replace("\\", "/").lower().startswith("mdl/dev/")]
    total_raw = len(placements)
    excl_re = exclude_regex(s.exclude_patterns)
    if excl_re is not None:
        placements = [p for p in placements if not excl_re.search(p.model.lower())]
    if s.use_region:
        c = Vector(s.region_center)
        r2 = s.region_radius ** 2
        placements = [p for p in placements if (Vector(p.origin) - c).length_squared <= r2]
    area = None
    if poi:
        default_r = s.poi_default_radius / s.unit_scale
        found = {n: (o, r) for n, _k, o, r in regions.zone_list(zones, default_r)}
        if poi not in found:
            found.update({n: (o, r) for n, _k, o, r in map_pois(place_paths + world_paths, default_r)})
        if poi not in found:
            raise RuntimeError(f"POI '{poi}' not found in the entities of this map")
        o, r = found[poi]
        area = (o[0], o[1], r * poi_scale)
        reach = (area[2] + 4000.0) ** 2
        placements = [p for p in placements if (p.origin[0] - o[0]) ** 2 + (p.origin[1] - o[1]) ** 2 <= reach]
        ziplines = [z for z in ziplines
                    if any((q[0] - o[0]) ** 2 + (q[1] - o[1]) ** 2 <= area[2] ** 2 for q in z)]
    if place_paths and not placements and not world_paths:
        raise RuntimeError(f"No prop to import ({total_raw} read before filtering)")

    unit = s.unit_scale

    def centroid():
        if placements:
            a = np.array([p.origin for p in placements], dtype=np.float64)
            return Vector(a.mean(axis=0) * unit)
        return Vector((0, 0, 0))

    ents = _scan_entities(world_paths + place_paths) if (world_paths or place_paths) else EntInfo()
    if ents.sun and not sun:
        sun.update(ents.sun)
    brush = ents.brush

    sky_pl = [p for sp in sky_paths for p in placement.parse_mprt(sp)]
    created, available, missing, failed, empty = 0, {}, [], [], []
    library.FAILED.clear()
    library.reset_caches()
    wm = context.window_manager
    if placements or sky_pl:
        progress.stage("Indexing the models folder", 0.05, 0.07)
        models_dir = _resolve_models_dir(s, place_paths or sky_paths)
        index = library.build_index(models_dir)
        progress.stage("Loading models", 0.07, 0.70)
        keys = sorted({placement.model_key(p.model) for p in placements + sky_pl})
        wm.progress_begin(0, len(keys) + 1)
        for i, key in enumerate(keys):
            wm.progress_update(i)
            progress.update(i / max(len(keys), 1), f"Loading models {i + 1}/{len(keys)}: {key}")
            files = index.get(key)
            lods = library.ensure_model(key, files, s, scene) if files else []
            if lods:
                available[key] = lods
            elif not files:
                missing.append(key)
            elif key in library.FAILED:
                failed.append(key)
            else:
                empty.append(key)
            if i % 50 == 0:
                print(f"[R5] models {i}/{len(keys)}")
        wm.progress_end()
        n_skin, n_var = _apply_skins(placements + sky_pl, available, index, s, scene)
        if n_skin:
            report(f"Skins: {n_skin:,} props use one of {n_var} model variants (other leaves, colours...)")
        if s.dedupe_on_import:
            optimize.dedupe_materials()
            optimize.dedupe_images()

    if area is not None:
        cx, cy, ar = area

        def reaches(p):
            key = placement.model_key(p.model)
            size = library.model_radius(key) / unit * p.scale if key in available else 0.0
            return math.hypot(p.origin[0] - cx, p.origin[1] - cy) <= ar + size
        placements = [p for p in placements if reaches(p)]
        report(f"POI '{poi}': {len(placements)} props within {ar * unit:.0f} m")

    def ground():
        return ground_level(np.concatenate([_world_z(world_paths, unit, brush),
                                            _props_min_z(placements, available, unit)]))
    had_offset = "apx_offset" in scene
    offset = _offset(scene, s, centroid, ground)
    if not had_offset and abs(offset.z) > 1e-3:
        report(f"Map moved {-offset.z:+.1f} m in Z: its lowest point sits on the ground grid (Z = 0)")
    if not sky_only:
        _store_entities(scene, ents, unit, offset, area)
        if s.import_map_lighting and ents.light_records:
            from ..world import maplights
            n_ml = maplights.build(scene, ents.light_records, unit, offset, area)
            if n_ml:
                report(f"In-game lighting: {n_ml:,} lamps from the map's light entities "
                       f"(off: Environment > In-game lighting)")

    progress.stage("Map geometry", 0.70, 0.85)
    rotor_brushes = {n for r in ents.rotators for n in r["brushes"]}
    for wp in world_paths:
        progress.update(world_paths.index(wp) / len(world_paths), f"Map geometry: {os.path.basename(wp)}")
        import_world(context, wp, report, brush, rotor_brushes, area)

    progress.stage("Placing props", 0.85, 0.94)
    if placements:
        map_name = _map_name(place_paths[0])
        map_col = _get_child_collection(scene.collection, f"APX_Map_{map_name}")
        specials = [p for p in placements if p.extra]
        plain = [p for p in placements if not p.extra]
        if s.instancing_mode == "GN":
            created = _instances_gn(scene, plain, available, map_col, map_name, unit, offset)
        else:
            created = _instances_empty(plain, available, map_col, map_name, unit, offset, s, wm)
        if specials or texts or triggers:
            from . import remap_build
            rc = remap_build.build(scene, specials, texts, triggers, available, map_col, map_name, unit, offset)
            created += rc["props"]
            done = [f"{rc[k]} {label}" for k, label in (("highlight", "highlighted props"), ("mover", "movers"),
                                                       ("invisible", "invisible props"), ("text", "texts"),
                                                       ("trigger", "triggers")) if rc[k]]
            if done:
                report("ReMap: " + ", ".join(done))

        if missing or failed or empty:
            txt = bpy.data.texts.get("APX_missing_models") or bpy.data.texts.new("APX_missing_models")
            txt.clear()
            paths_by_key = {}
            for p in placements:
                paths_by_key.setdefault(placement.model_key(p.model), p.model)
            if missing:
                txt.write(f"Missing: {len(missing)} models not found in the models folder (export them with "
                          f"r5mex):\n")
                txt.write("\n".join(paths_by_key.get(k, k) for k in missing) + "\n\n")
            if failed:
                txt.write(f"Import failed: {len(failed)} models whose file could not be read:\n")
                txt.write("\n".join(f"{library.FAILED[k][0]}  ({library.FAILED[k][1]})" for k in failed) + "\n\n")
            if empty:
                txt.write(f"Empty: {len(empty)} model files without any mesh:\n")
                txt.write("\n".join(paths_by_key.get(k, k) for k in empty) + "\n")

    progress.stage("Skybox, ziplines, POIs", 0.94, 0.96)
    n_sky = 0
    if sky_pl:
        sky_name = _map_name(sky_paths[0])
        sky_col = _get_child_collection(scene.collection, f"APX_Sky_{sky_name}")
        groups = {}
        for p in sky_pl:
            key = placement.model_key(p.model)
            if key in available:
                groups.setdefault(key, []).append(_xf(p, unit, offset))
        for key, items in groups.items():
            o = gn_instancer.create_instancer(key, available[key], items, sky_col, scene, sky=True)
            n_sky += len(items)
            far = max(float(np.linalg.norm(np.array(it[0][:]))) + library.model_radius(key) * it[2] for it in items)
            o["apx_sky_far"] = far
        n_dome = _skybox_backdrop(groups, available, {placement.model_key(p.model) for p in placements}, offset)
        if n_dome:
            scene["r5_sky_dome"] = True
            apply_sky_brightness(scene)
        report(f"Skybox: {n_sky} vista props ({os.path.basename(sky_paths[0])})"
               f"{f', {n_dome} sky dome(s) drawn unlit' if n_dome else ''}")
        fog = sky_camera_fog(sky_paths + place_paths + world_paths, unit)
        if fog:
            mats = {sl.material for key in groups for c in available[key][:1] for o in c.all_objects
                    for sl in getattr(o, "material_slots", ()) if sl.material}
            for m in mats:
                castfile.add_sky_fog(m, fog["color"], fog["start"], fog["half"])
            for o in sky_col.all_objects:
                if o.get("apx_sky"):
                    o["r5_sky_fog_max"] = fog["max"]
            scene["r5_sky_fog"] = True
            apply_sky_fog(scene)
            report(f"Skybox fog of the map: {fog['max'] * 100:.0f}% (Environment > Skybox fog)")

    if ziplines and s.import_ziplines:
        map_name = _map_name(place_paths[0]) if place_paths else "map"
        map_col = _get_child_collection(scene.collection, f"APX_Map_{map_name}")
        _create_ziplines(ziplines, map_col, map_name, unit, offset)

    n_poi = regions.add_zones(scene, zones, unit, offset) if zones else 0
    if poi:
        idx = next((i for i, p in enumerate(s.pois) if p.name == poi), -1)
        if idx >= 0:
            s.poi_index = idx
    if sun:
        s.map_sun_json = json.dumps(sun)
        from ..world import sky
        from ..interface import properties as _props
        s.sky_sun_color = sky.default_sun_color(s)
        if s.sky_use_map_sun:
            _props.sync_sun_sliders(s)
        if s.import_map_lighting and not sky_only:
            try:
                env = sky.map_environment(s)
                if s.map_sky_light and sky.use_map_lighting(scene):
                    pass
                elif sky.map_sun_only(scene):
                    if scene.get("r5_map_fog") and sky.fog_from_map(scene):
                        scene["r5_fog_init"] = True
                    sky.setup_procedural(scene)
                ev = sky.auto_exposure(scene)
                if env:
                    report(f"In-game sky: sun {env['sun_strength']:.2f}, ambient {env['ambient_strength']:.2f}"
                           f"{f', exposure {ev:+.1f}' if ev else ''} (Environment > In-game lighting > Sky light)")
            except Exception as exc:  # noqa: BLE001
                report(f"In-game sky: {exc}")
    progress.stage("Finishing (viewport, movers, LODs)", 0.96, 1.0)
    regions.get_region(scene)
    regions.ensure_clip_modifiers(scene)

    if s.setup_viewport_on_import:
        optimize.setup_viewport_for_large_map()
        if s.cast_load_textures:
            lim = optimize.apply_texture_limit(s.texture_limit)
            report(f"Viewport texture limit: {lim.replace('CLAMP_', '').replace('OFF', 'none')}")
    if n_sky:
        far = fit_clip_to_sky(context, scene)
        if far:
            report(f"View / camera clip end raised to {far / 1000:.0f} km for the skybox")

    if placements and created:
        _frame_views(context, placements, unit, offset)
    visibility.apply(scene)
    try:
        from ..world import motion
        motion.after_import(scene)
    except Exception as exc:  # noqa: BLE001
        report(f"Movers / shaders: {exc}")
    try:
        from ..world import effects
        effects.after_import(scene, report)
    except Exception as exc:  # noqa: BLE001
        report(f"Effects: {exc}")
    try:
        from ..world import banners, sky
        if s.sky_fog:
            sky._fog_object(scene, s)
        banners.after_import(scene, report)
    except Exception as exc:  # noqa: BLE001
        report(f"Fog / banners: {exc}")
    context.view_layer.update()
    lod_system.apply_all(scene)
    try:
        from . import outliner
        if outliner.sync(scene):
            report(f"Light Outliner: its objects are hidden ({outliner.empties_count(scene):,} props, Blender "
                   f"rebuilds the Outliner on every redraw). Import > Light Outliner switches it off")
    except Exception as exc:  # noqa: BLE001
        report(f"Outliner: {exc}")
    if lod_system.ensure_render_lock(scene):
        report("Render > Lock Interface switched on: animation renders change the props before every frame")

    msg = (f"{f'POI {poi}: ' if poi else ''}"
           f"{created} props{f' + {n_sky} skybox' if n_sky else ''}, {len(available)} unique models, "
           f"{len(missing)} missing"
           f"{f', {len(failed)} import failed' if failed else ''}{f', {len(empty)} empty' if empty else ''}"
           f"{', geometry imported' if world_paths else ''}{f', {n_poi} POIs' if n_poi else ''}"
           f" ({time.time() - t0:.1f}s)")
    report(msg)
    if s.instancing_mode != "GN" and created > 200000:
        report(f"Note: {created:,} separate objects. Each LOD update and each selection makes Blender process "
               f"them (~1 s on World's Edge): Geometry Nodes instancing stays smoother for a full map")
    return created, len(available), missing


_RAY_FLAGS = ("visible_shadow", "visible_diffuse", "visible_glossy", "visible_transmission",
              "visible_volume_scatter")


def _skybox_backdrop(groups, available, map_keys, offset):
    origin = Vector((-offset.x, -offset.y, -offset.z))
    domes, others = [], []
    for key, items in groups.items():
        b = library.model_bounds(key)
        enclosing = False
        if b is not None:
            corners = [Vector((x, y, z)) for x in (b[0][0], b[1][0]) for y in (b[0][1], b[1][1])
                       for z in (b[0][2], b[1][2])]
            for loc, rot, scale in items:
                pts = [Vector(loc) + (Euler(rot, "XYZ").to_matrix() @ (c * scale)) for c in corners]
                lo = [min(p[i] for p in pts) for i in range(3)]
                hi = [max(p[i] for p in pts) for i in range(3)]
                if all(lo[i] < origin[i] < hi[i] for i in range(3)):
                    enclosing = True
                    break
        (domes if enclosing else others).append(key)
        if key not in map_keys:
            for c in available[key][:1]:
                for o in c.all_objects:
                    for f in _RAY_FLAGS:
                        setattr(o, f, False)
    for o in bpy.data.objects:
        if o.get("apx_sky") and o.get("apx_gn") in groups:
            for f in _RAY_FLAGS:
                setattr(o, f, False)

    def materials(keys):
        out = set()
        for k in keys:
            for c in available[k][:1]:
                for o in c.all_objects:
                    out.update(s.material for s in getattr(o, "material_slots", ()) if s.material)
        return out
    lit = materials(others) | materials(map_keys & set(available))
    vc = _vc_stats([o for k in domes for c in available[k][:1] for o in c.all_objects])
    for mat in materials(domes) - lit:
        rgb, varies = vc.get(mat.name, (1.0, False))
        castfile.make_unlit(mat, drop_tint=rgb < 0.35, vc_alpha=varies)
    return len(domes)


def sky_camera_fog(paths, unit):
    for fp in _ent_files(paths):
        if not os.path.basename(fp).lower().endswith("_env.ent"):
            continue
        try:
            with open(long_path(fp), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for blk in _ENT_BLOCK_RE.finditer(text):
            b = blk.group(1)
            if "sky_camera" not in b:
                continue
            kv = dict(_KV_RE.findall(b))
            if kv.get("classname") != "sky_camera" or kv.get("fogenable", "0") != "1":
                continue

            def num(k, d=0.0):
                try:
                    return float(kv.get(k, d))
                except ValueError:
                    return d
            dens = max(0.0, min(1.0, num("fogdensity", 0.0)))
            if dens <= 0:
                return None
            rgb = placement._vec(kv.get("fogcolor", "128 128 128"), 3, 128.0)
            strength = max(0.0, num("fogcolorstrength", 1.0))
            color = [(max(0.0, min(255.0, c)) / 255.0) ** 2.2 * strength for c in rgb]
            zb, zt = num("fogzbottom"), num("fogztop")
            hb, ht = max(num("foghalfdistbottom", 2000.0), 1.0), max(num("foghalfdisttop", 2000.0), 1.0)
            z = placement._vec(kv.get("origin", "0 0 0"))[2]
            k = max(0.0, min(1.0, (z - zb) / (zt - zb))) if abs(zt - zb) > 1e-3 else 0.0
            return {"max": dens, "start": max(num("fogdistoffset"), 0.0) * unit,
                    "half": (hb + (ht - hb) * k) * unit, "color": color}
    return None


def apply_sky_brightness(scene):
    v = scene.r5_settings.skybox_brightness
    for m in bpy.data.materials:
        if m.get("r5_unlit") and m.node_tree:
            n = m.node_tree.nodes.get("R5_Unlit")
            if n is not None and abs(n.inputs["Strength"].default_value - v) > 1e-6:
                n.inputs["Strength"].default_value = v


def apply_sky_fog(scene):
    amount = scene.r5_settings.skybox_fog
    for o in scene.objects:
        if o.get("apx_sky") and "r5_sky_fog_max" in o:
            o[castfile.SKY_FOG_ATTR] = float(o["r5_sky_fog_max"]) * amount
            o.update_tag()


def _vc_stats(objects):
    acc = {}
    for o in objects:
        if o.type != "MESH" or not o.data.polygons:
            continue
        me = o.data
        col = me.color_attributes.get("Col") if hasattr(me, "color_attributes") else None
        if col is None:
            continue
        n = len(col.data)
        c = np.empty(n * 4, np.float32)
        col.data.foreach_get("color", c)
        c = c.reshape(-1, 4)
        npoly = len(me.polygons)
        mi = np.empty(npoly, np.int32); me.polygons.foreach_get("material_index", mi)
        if col.domain == "CORNER":
            lt = np.empty(npoly, np.int32); me.polygons.foreach_get("loop_total", lt)
            per = np.repeat(mi, lt)
        else:
            cv = np.empty(len(me.loops), np.int32); me.loops.foreach_get("vertex_index", cv)
            lt = np.empty(npoly, np.int32); me.polygons.foreach_get("loop_total", lt)
            per = np.full(n, -1, np.int32)
            per[cv] = np.repeat(mi, lt)
        if len(per) != len(c):
            continue
        for i, slot in enumerate(o.material_slots):
            if slot.material is None:
                continue
            sel = c[per == i]
            if not len(sel):
                continue
            s = acc.setdefault(slot.material.name, [0.0, 0, 0])
            s[0] += float(sel[:, :3].max(1).sum())
            s[1] += len(sel)
            s[2] += int((sel[:, 3] < 0.98).sum())
    return {k: (v[0] / v[1], v[2] > 0.02 * v[1]) for k, v in acc.items() if v[1]}


def fit_clip_to_sky(context, scene):
    far = max((float(o.get("apx_sky_far", 0.0)) for o in scene.objects if o.get("apx_sky")), default=0.0)
    if far <= 0:
        return 0.0
    end = far * 1.25
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                sp = area.spaces.active
                if sp.clip_end < end:
                    sp.clip_end = end
                    if sp.clip_start < 1.0:
                        sp.clip_start = 1.0
    if scene.camera is not None and scene.camera.type == "CAMERA" and scene.camera.data.clip_end < end:
        scene.camera.data.clip_end = end
    return end


def _frame_views(context, placements, unit, offset):
    wm = context.window_manager
    if bpy.app.background or not wm.windows:
        return
    a = np.array([p.origin for p in placements], dtype=np.float64) * unit - np.array(offset[:])
    lo, hi = np.percentile(a, 2, axis=0), np.percentile(a, 98, axis=0)
    center = (lo + hi) / 2
    size = float(np.linalg.norm(hi - lo))
    margin = max(size * 0.1, 20.0)
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type != "VIEW_3D":
                continue
            sp = area.spaces.active
            r3d = sp.region_3d
            v = np.array(r3d.view_location[:])
            if np.all(v >= lo - margin) and np.all(v <= hi + margin):
                continue
            r3d.view_location = Vector(center)
            r3d.view_distance = min(max(size * 0.6, 30.0), 4000.0)
            if sp.clip_end < r3d.view_distance * 4:
                sp.clip_end = r3d.view_distance * 4
            area.tag_redraw()


ZIPLINE_YELLOW =(1.0, 0.62, 0.02, 1.0)


def zipline_material():
    mat = bpy.data.materials.get("R5_zipline_cable") or bpy.data.materials.new("R5_zipline_cable")
    mat.diffuse_color = ZIPLINE_YELLOW
    if not mat.get("r5_zip_v2"):
        mat.use_nodes = True
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = ZIPLINE_YELLOW
            bsdf.inputs["Roughness"].default_value = 0.45
            if "Metallic" in bsdf.inputs:
                bsdf.inputs["Metallic"].default_value = 0.0
        mat["r5_zip_v2"] = True
    return mat


def _create_ziplines(ziplines, map_col, map_name, unit, offset):
    col = _get_child_collection(map_col, f"{map_name}_ziplines")
    cu = bpy.data.curves.new(f"{map_name}_ziplines", "CURVE")
    cu.dimensions = "3D"
    cu.bevel_depth = 0.025
    cu.bevel_resolution = 1
    off = (offset.x, offset.y, offset.z)
    for pts in ziplines:
        sp = cu.splines.new("POLY")
        sp.points.add(len(pts) - 1)
        for i, p in enumerate(pts):
            sp.points[i].co = (p[0] * unit - off[0], p[1] * unit - off[1], p[2] * unit - off[2], 1.0)
    cu.materials.append(zipline_material())
    obj = bpy.data.objects.new(f"{map_name}_ziplines", cu)
    col.objects.link(obj)
    return obj


def _apply_skins(pls, available, index, s, scene):
    groups = {}
    for p in pls:
        if p.skin:
            key = placement.model_key(p.model)
            if key in available:
                groups.setdefault((key, p.skin), []).append(p)
    n, made = 0, 0
    for (key, skin), ps in groups.items():
        progress.update(0.0, f"Model skins: {key} #{skin}")
        try:
            vkey = library.ensure_skin(key, skin, index.get(key), s, scene)
        except Exception as exc:  # noqa: BLE001
            print(f"[R5] skin {key} #{skin}: {exc}")
            vkey = None
        if not vkey:
            continue
        available[vkey] = library.get_model_lods(vkey)
        made += 1
        for p in ps:
            path = p.model.replace("\\", "/")
            head = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
            p.model = f"{head}{vkey}.rmdl"
            n += 1
    return n, made


def _xf(p, unit, offset):
    pitch, yaw, roll = (math.radians(a) for a in p.angles)
    loc = (p.origin[0] * unit - offset.x, p.origin[1] * unit - offset.y, p.origin[2] * unit - offset.z)
    return loc, (roll, pitch, yaw), p.scale


def _instances_gn(scene, placements, available, map_col, map_name, unit, offset):
    groups = {}
    for p in placements:
        key = placement.model_key(p.model)
        if key in available:
            groups.setdefault(key, []).append(_xf(p, unit, offset))
    col = _get_child_collection(map_col, f"{map_name}_props")
    n = 0
    for i, (key, items) in enumerate(groups.items()):
        progress.update(i / max(len(groups), 1), f"Placing props: {key}")
        gn_instancer.create_instancer(key, available[key], items, col, scene)
        n += len(items)
    return n


def _grid_size(xy):
    ext = float(np.max(np.ptp(xy, axis=0))) if len(xy) else 1.0
    return float(2.0 ** round(math.log2(min(max(ext / 16.0, 64.0), 1024.0))))


def _instances_empty(placements, available, map_col, map_name, unit, offset, s, wm=None):
    keyed = sorted(((placement.model_key(p.model), p) for p in placements), key=lambda kp: kp[0])
    keyed = [(k, p) for k, p in keyed if available.get(k)]
    total = len(keyed)
    if not total:
        return 0
    xfs = [_xf(p, unit, offset) for _k, p in keyed]
    xy = np.array([xf[0][:2] for xf in xfs], dtype=np.float64)
    rad = np.array([library.model_radius(k) * xf[2] for (k, _p), xf in zip(keyed, xfs)], dtype=np.float64)
    cell = _grid_size(xy)
    lo = xy.min(axis=0)
    ij = np.floor((xy - lo) / cell).astype(np.int64)
    cls = np.searchsorted(np.array(lod_system.SIZE_EDGES), rad, side="right")
    props_col = bpy.data.collections.new(f"{map_name}_props")
    props_col[lod_system.PROPS_TAG] = cell
    cells, buckets = {}, {}

    def bucket(i, j, c):
        b = buckets.get((i, j, c))
        if b is None:
            cc = cells.get((i, j))
            if cc is None:
                cc = cells[(i, j)] = bpy.data.collections.new(f"{map_name}_cell_{i:02d}_{j:02d}")
                props_col.children.link(cc)
            b = buckets[(i, j, c)] = bpy.data.collections.new(
                f"{map_name}_cell_{i:02d}_{j:02d}_{lod_system.SIZE_NAMES[c]}")
            b[lod_system.BUCKET_TAG] = int(c)
            b.hide_viewport = True
            cc.children.link(b)
        return b

    if wm is not None:
        wm.progress_begin(0, total)
    t0 = time.time()
    for n, ((key, p), (loc, rot, scl)) in enumerate(zip(keyed, xfs)):
        if n % 2000 == 0 and n:
            if wm is not None:
                wm.progress_update(n)
            progress.update(n / total, f"Placing props {n:,}/{total:,}")
            if n % 50000 == 0:
                print(f"[R5] empties {n}/{total} ({time.time() - t0:.0f}s)")
        o = bpy.data.objects.new(key, None)
        o.instance_type = "COLLECTION"
        o.instance_collection = available[key][0]
        o.empty_display_size = 0.25
        o.location = loc
        o.rotation_euler = rot
        o.scale = (scl, scl, scl)
        o["apx_model"] = key
        o["apx_path"] = p.model
        if p.name:
            o["apx_targetname"] = p.name
        bucket(int(ij[n, 0]), int(ij[n, 1]), int(cls[n])).objects.link(o)
    if wm is not None:
        wm.progress_end()
    map_col.children.link(props_col)
    print(f"[R5] empties: {total} in {len(cells)} cells of {cell:.0f} m, {len(buckets)} size classes "
          f"({time.time() - t0:.0f}s)")
    return total


_WHOLE_MAP = ("NONE", "Whole map", "Import the whole map")
_POI_CACHE = {"key": None, "items": [_WHOLE_MAP]}


def _selected_map(op, context):
    path = ""
    sp = getattr(context, "space_data", None)
    params = getattr(sp, "params", None) if sp is not None and sp.type == "FILE_BROWSER" else None
    if params is not None:
        d = params.directory
        d = d.decode("utf-8", "replace") if isinstance(d, bytes) else d
        if params.filename:
            path = os.path.join(d, params.filename)
    if not path:
        path = op.filepath
    if not path or not os.path.isfile(path) or not path.lower().endswith((".mprt", ".cast", ".ent")):
        return ""
    return os.path.normcase(os.path.abspath(path))


def _poi_items(self, context):
    path = _selected_map(self, context)
    if not path:
        return _POI_CACHE["items"]
    files = _ent_files([path])
    key = (path, tuple((f, os.path.getmtime(f)) for f in files if os.path.isfile(f)))
    if key != _POI_CACHE["key"]:
        items = [_WHOLE_MAP]
        try:
            s = context.scene.r5_settings
            pois = map_pois([path], s.poi_default_radius / s.unit_scale)
            for name, kind, _o, r in sorted(pois, key=lambda t: (t[1] != "zone", t[0].lower())):
                items.append((name, name, f"{'Loot area' if kind == 'loot' else 'Named zone'}, "
                                          f"radius {r * s.unit_scale:.0f} m"))
        except Exception as exc:  # noqa: BLE001
            print(f"[R5] POI list: {exc}")
        _POI_CACHE["key"], _POI_CACHE["items"] = key, items
    return _POI_CACHE["items"]


def _poi_changed(self, context):
    self.poi_name = "" if self.poi == "NONE" else self.poi


class R5_OT_import_map(bpy.types.Operator, ImportHelper):
    """Load an R5 / Apex map: placements (.mprt/.ent/.vpk/.json/.csv) and/or geometry (.cast)"""
    bl_idname = "r5.import_map"
    bl_label = "Load R5 map"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".mprt"
    filter_glob: StringProperty(default="*.mprt;*.cast;*.ent;*.vpk;*.json;*.csv;*.nut", options={"HIDDEN"})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN"})
    poi: EnumProperty(
        name="POI", items=_poi_items, update=_poi_changed, options={"SKIP_SAVE"},
        description="Import only this point of interest of the map (props and map geometry inside its radius). "
                    "The list comes from the entities folder next to the selected .mprt")
    poi_name: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    poi_scale: FloatProperty(
        name="Radius x", default=1.0, min=0.1, max=10.0,
        description="Enlarge / shrink the imported area around the POI")
    replace: BoolProperty(
        name="Replace the loaded map", default=False, options={"SKIP_SAVE"},
        description="Remove the map already in the file (props, geometry, skybox, models, map lights, POIs) "
                    "before importing this one. Sky and render settings are kept. Ctrl+Z restores it")

    def draw(self, context):
        s = context.scene.r5_settings
        col = self.layout.column()
        if map_loaded(context.scene):
            box = col.box()
            box.prop(self, "replace", icon="FILE_REFRESH")
            if not self.replace:
                box.label(text="Without it, the maps are added together", icon="INFO")
        box = col.box()
        box.label(text="Import only one POI", icon="SELECT_SUBTRACT")
        box.prop(self, "poi", text="")
        if len(_poi_items(self, context)) <= 1:
            box.label(text="Select a .mprt with its entities folder", icon="INFO")
        elif self.poi != "NONE":
            box.prop(self, "poi_scale")
        col.prop(s, "models_dir")
        col.label(text="(empty = '_models' folder next to the file)")
        col.prop(s, "instancing_mode")
        col.prop(s, "auto_entities")
        col.prop(s, "ent_path")
        col.prop(s, "ent_files")
        col.prop(s, "import_world")
        col.prop(s, "import_skybox")
        col.prop(s, "import_map_lighting")
        if s.import_map_lighting:
            col.prop(s, "map_lights_shadow_max")
        col.prop(s, "world_split")
        col.prop(s, "unit_scale")
        col.prop(s, "axis_correction")
        col.prop(s, "use_lod")
        col.prop(s, "max_lods")
        col.prop(s, "auto_generate_lods")
        col.prop(s, "join_meshes")
        col.prop(s, "cast_load_textures")
        col.prop(s, "lift_above_zero")
        col.prop(s, "recenter")

    def execute(self, context):
        if self.files and self.files[0].name:
            paths = [os.path.join(self.directory, f.name) for f in self.files]
        else:
            paths = [self.filepath]
        try:
            poi = self.poi if self.poi else self.poi_name
            poi = "" if poi == "NONE" else poi
            replacing = self.replace and map_loaded(context.scene)
            if replacing:
                progress.begin("R5: replacing the map")
                progress.stage("Removing the previous map", 0.0, 0.0)
            try:
                if replacing:
                    n = clear_map(context)
                    self.report({"INFO"}, f"Previous map removed ({n} objects)")
                _c, _m, missing = import_map(context, paths, report=lambda m: self.report({"INFO"}, m),
                                             poi=poi, poi_scale=self.poi_scale)
            finally:
                if replacing:
                    progress.end()
        except (RuntimeError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        failed = sum(1 for k in library.FAILED if not library.get_model_lods(k))
        if missing or failed:
            self.report({"WARNING"}, f"{len(missing)} models not found, {failed} import failed: see the "
                                     f"'APX_missing_models' text")
        return {"FINISHED"}


class R5_OT_update_lods(bpy.types.Operator):
    """Recompute the LODs now"""
    bl_idname = "r5.update_lods"
    bl_label = "Update LODs"

    def execute(self, context):
        n = lod_system.apply_all(context.scene)
        self.report({"INFO"}, f"{n} items updated")
        return {"FINISHED"}


class R5_OT_show_all(bpy.types.Operator):
    """Show every prop in LOD0 (cancels culling and auto update)"""
    bl_idname = "r5.show_all"
    bl_label = "Show everything in LOD0"

    def execute(self, context):
        s = context.scene.r5_settings
        s.lod_auto_update = False
        lod_system.rebuild(context.scene)
        n = lod_system.apply_forced(context.scene, 0)
        n += gn_instancer.apply_settings(context.scene, force_level=0)
        self.report({"INFO"}, f"{n} items in LOD0 (auto update disabled)")
        return {"FINISHED"}


class R5_OT_make_real(bpy.types.Operator):
    """Turn the selected instances (Empties mode) into real objects"""
    bl_idname = "r5.make_real"
    bl_label = "Make real (selection)"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return any("apx_model" in o for o in context.selected_objects)

    def execute(self, context):
        sel = [o for o in context.selected_objects if "apx_model" in o]
        for o in sel:
            o.hide_viewport = False
            o.instance_type = "COLLECTION"
        bpy.ops.object.duplicates_make_real(use_base_parent=False, use_hierarchy=False)
        for o in sel:
            bpy.data.objects.remove(o, do_unlink=True)
        lod_system.invalidate()
        return {"FINISHED"}


def menu_import(self, context):
    self.layout.operator(R5_OT_import_map.bl_idname, text="R5 Map Loader (.mprt/.cast/.ent/.vpk/.nut)")


class R5_OT_link_materials(bpy.types.Operator):
    """Show the materials of the props in the Material tab: each instancer (one object for every copy of a model)
    gets its model's materials. Editing them changes every copy of the model"""
    bl_idname = "r5.link_materials"
    bl_label = "Show prop materials"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        objs = [o for o in context.scene.objects if "apx_gn" in o and o.type == "MESH"]
        n = sum(1 for o in objs if gn_instancer.link_model_materials(o) >= 0)
        self.report({"INFO"}, f"{n} prop models: select one, then open the Material tab")
        return {"FINISHED"}


class R5_OT_count_hidden(bpy.types.Operator):
    """Count the props hidden right now by the LODs and the culling (field of view, size on screen, distance,
    regions)"""
    bl_idname = "r5.count_hidden"
    bl_label = "Count hidden props"

    def execute(self, context):
        hidden = lod_system.count_hidden(context.scene)
        h = lod_system.HIDDEN
        self.report({"INFO"}, f"{hidden} props hidden of {h['total']} ({h['drawn']} drawn)")
        return {"FINISHED"}


CLASSES = (R5_OT_import_map, R5_OT_update_lods, R5_OT_show_all, R5_OT_count_hidden, R5_OT_make_real,
           R5_OT_link_materials)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)


def unregister():
    try:
        bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    except Exception:  # noqa: BLE001
        pass
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
