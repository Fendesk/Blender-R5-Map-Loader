import math

import bpy
from mathutils import Vector

ROOT = "R5_Map_Lights"
LEGACY_ROOT = "R5_City_Lights"
K = 0.004
CELL = 128.0


def lin(c):
    return (max(0.0, min(255.0, c)) / 255.0) ** 2.2


def _f(kv, k, d):
    try:
        return float(str(kv.get(k, d)).split()[0])
    except (ValueError, IndexError):
        return d


def light_value(text, default_bright=200.0, authored=False):
    v = str(text or "").split()
    try:
        rgb = [float(x) for x in v[:3]] if len(v) >= 3 else [255.0, 255.0, 255.0]
        bright = float(v[3]) if len(v) >= 4 else default_bright
    except ValueError:
        return (1.0, 1.0, 1.0), 0.0
    c = [lin(x) for x in rgb]
    m = max(c)
    if m <= 0:
        return (1.0, 1.0, 1.0), 0.0
    if authored:
        g = max(rgb)
        return tuple(max(0.0, x) / g for x in rgb), bright * m
    return tuple(x / m for x in c), bright * m


def record(kv, origin):
    col, bright = light_value(kv.get("_light"))
    mult = str(kv.get("color", "")).split()
    if len(mult) >= 3:
        try:
            mc = [max(0.0, float(x)) for x in mult[:3]]
            c = [a * b for a, b in zip(col, mc)]
            m = max(c)
            if m > 0:
                col, bright = tuple(x / m for x in c), bright * m
        except ValueError:
            pass
    ang = str(kv.get("angles", "0 0 0")).split() + ["0", "0"]
    try:
        pitch, yaw = float(ang[0]), float(ang[1])
    except ValueError:
        pitch, yaw = 0.0, 0.0
    spot = kv.get("classname") == "light_spot"
    d50 = max(_f(kv, "_fifty_percent_distance", 0.0), 0.0)
    d0 = max(_f(kv, "_zero_percent_distance", 0.0), 0.0)
    if d50 <= 0:
        d50 = d0 * 0.33 if d0 > 0 else 120.0
    return (1.0 if spot else 0.0, float(origin[0]), float(origin[1]), float(origin[2]), pitch, yaw,
            col[0], col[1], col[2], bright, d50, d0, _f(kv, "_cone", 45.0), _f(kv, "_inner_cone", 0.0),
            _f(kv, "_emitter_radius", 0.0), 0.0 if str(kv.get("shadow", "1")) == "0" else 1.0)


def _root(scene):
    c = bpy.data.collections.get(ROOT)
    if c is None:
        c = bpy.data.collections.new(ROOT)
    if c.name not in scene.collection.children:
        scene.collection.children.link(c)
    return c


def _remove_collection(c):
    datas = set()
    objs = list(c.all_objects)
    for o in objs:
        if o.type == "LIGHT":
            datas.add(o.data)
    cols = [c] + list(c.children_recursive)
    bpy.data.batch_remove(objs)
    bpy.data.batch_remove([d for d in datas if d.users == 0])
    bpy.data.batch_remove(cols)
    return len(objs)


def clear_legacy():
    n = 0
    for c in [c for c in bpy.data.collections if c.name.startswith(LEGACY_ROOT)]:
        n += _remove_collection(c)
    return n


def clear(scene):
    clear_legacy()
    c = bpy.data.collections.get(ROOT)
    if c is None:
        return 0
    return _remove_collection(c)


def _q(v, step):
    return round(v / step) * step


def build(scene, records, unit, offset, area=None):
    clear(scene)
    if not records:
        return 0
    s = scene.r5_settings
    col = _root(scene)
    datas = {}
    objs = []
    off = Vector(offset)
    keep = []
    for r in records:
        spot, x, y, z, pitch, yaw, cr, cg, cb, bright, d50, d0, cone, inner, emit, shadow = r
        if bright <= 0:
            continue
        if area is not None and math.hypot(x - area[0], y - area[1]) > area[2] + d0:
            continue
        d50m = d50 * unit
        power = 4.0 * math.pi * K * bright * d50m * d50m
        if power >= 0.05:
            keep.append((r, power))
    ranked = sorted((i for i, (r, _p) in enumerate(keep) if r[15] > 0), key=lambda i: -keep[i][1])
    shadowed = set(ranked[:max(0, s.map_lights_shadow_max)])
    for idx, (r, power) in enumerate(keep):
        spot, x, y, z, pitch, yaw, cr, cg, cb, bright, d50, d0, cone, inner, emit, shadow = r
        d50m = d50 * unit
        shadow = 1.0 if idx in shadowed else 0.0
        radius = emit * unit if emit > 0 else min(max(d50m * 0.1, 0.05), 1.0)
        cutoff = d0 * unit if d0 > 0 else d50m * 3.0
        size = math.radians(min(max(cone, 1.0), 89.0) * 2.0) if spot else 0.0
        blend = min(max(1.0 - inner / max(cone, 1e-3), 0.0), 1.0) if spot else 0.0
        key = (spot > 0, _q(cr, 0.02), _q(cg, 0.02), _q(cb, 0.02), float(f"{power:.3g}"), _q(size, 0.01),
               _q(blend, 0.05), _q(radius, 0.05), _q(cutoff, 0.5), shadow > 0, idx if shadow > 0 else -1)
        ld = datas.get(key)
        if ld is None:
            ld = bpy.data.lights.new(f"R5_MapLight_{len(datas)}", "SPOT" if spot > 0 else "POINT")
            ld.color = (key[1], key[2], key[3])
            ld["r5_e0"] = key[4]
            ld["r5_shadow"] = key[9]
            ld.energy = key[4] * s.map_lights_strength
            ld.shadow_soft_size = max(key[7], 0.01)
            ld.use_shadow = key[9] and s.map_lights_shadows
            ld.volume_factor = s.map_lights_volume
            if spot > 0:
                ld.spot_size = max(key[5], math.radians(1.0))
                ld.spot_blend = key[6]
            if hasattr(ld, "use_custom_distance"):
                ld.use_custom_distance = True
                ld.cutoff_distance = max(key[8], 0.5)
            datas[key] = ld
        o = bpy.data.objects.new("R5_MapLight", ld)
        o.location = Vector((x * unit, y * unit, z * unit)) - off
        if spot > 0:
            p, yw = math.radians(pitch), math.radians(yaw)
            d = Vector((math.cos(p) * math.cos(yw), math.cos(p) * math.sin(yw), -math.sin(p)))
            o.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
        objs.append(o)
    cells = {}
    for o in objs:
        k = (int(math.floor(o.location.x / CELL)), int(math.floor(o.location.y / CELL)))
        cc = cells.get(k)
        if cc is None:
            cc = cells[k] = bpy.data.collections.new(f"{ROOT}_{k[0]}_{k[1]}")
            cc["r5_cell"] = [(k[0] + 0.5) * CELL, (k[1] + 0.5) * CELL]
            col.children.link(cc)
        cc.objects.link(o)
    col.hide_viewport = not s.map_lights
    col.hide_render = not s.map_lights
    apply_region(scene)
    return len(objs)


def apply_region(scene):
    from ..instancing.regions import get_discs
    c = bpy.data.collections.get(ROOT)
    if c is None:
        return 0
    discs = get_discs(scene)
    reach = CELL * 0.7072
    shown = 0
    for cc in c.children:
        cell = cc.get("r5_cell")
        if cell is None:
            continue
        x, y = float(cell[0]), float(cell[1])
        hide = bool(len(discs)) and not any(math.hypot(x - dx, y - dy) <= r + reach for dx, dy, r in discs.tolist())
        if cc.hide_viewport != hide:
            cc.hide_viewport = hide
        if cc.hide_render != hide:
            cc.hide_render = hide
        if not hide:
            shown += len(cc.objects)
    return shown


def shown_count(scene):
    c = bpy.data.collections.get(ROOT)
    if c is None:
        return 0
    return sum(len(cc.all_objects) for cc in c.children if not cc.hide_render) + len(c.objects)


def apply(scene):
    s = scene.r5_settings
    c = bpy.data.collections.get(ROOT)
    if c is None:
        return
    c.hide_viewport = not s.map_lights
    c.hide_render = not s.map_lights
    for ld in {o.data for o in c.all_objects if o.type == "LIGHT"}:
        if "r5_e0" in ld:
            ld.energy = float(ld["r5_e0"]) * s.map_lights_strength
            ld.use_shadow = bool(ld.get("r5_shadow", True)) and s.map_lights_shadows
            ld.volume_factor = s.map_lights_volume


def shadow_count(scene):
    c = bpy.data.collections.get(ROOT)
    if c is None:
        return 0
    return sum(1 for o in c.all_objects if o.type == "LIGHT" and o.data.get("r5_shadow"))


def count(scene):
    c = bpy.data.collections.get(ROOT)
    return len(c.all_objects) if c is not None else 0


def environment(sun_kv):
    if not sun_kv:
        return None
    scol, sb = light_value(sun_kv.get("_light"), 200.0, authored=True)
    acol, ab = light_value(sun_kv.get("_ambient"), 0.0, authored=True)
    return {"sun_color": scol, "sun_strength": K * sb, "ambient_color": acol, "ambient_strength": K * ab / math.pi}


class R5_PT_map_lights(bpy.types.Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "R5 Map Loader"
    bl_label = "In-game lighting"
    bl_idname = "R5_PT_map_lights"
    bl_parent_id = "R5_PT_sky"
    bl_order = 0
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        from ..interface.ui import SIDEBAR
        from ..importer import progress
        return SIDEBAR[0] and not progress.active()

    def draw_header(self, context):
        self.layout.label(icon="LIGHT")

    def draw(self, context):
        s = context.scene.r5_settings
        scene = context.scene
        col = self.layout.column()
        n = count(scene)
        if not n and not s.map_sun_json:
            col.label(text="Import a map with In-game lighting", icon="INFO")
            return
        box = col.box()
        box.prop(s, "map_lights", text=f"Map lamps ({n:,})" if n else "Map lamps (none)")
        sub = box.column()
        sub.enabled = s.map_lights and n > 0
        sub.prop(s, "map_lights_strength")
        sub.prop(s, "map_lights_volume")
        row = sub.row(align=True)
        row.prop(s, "map_lights_shadows")
        row.label(text=f"{shadow_count(scene)} lamps")
        from ..instancing.regions import get_discs
        if n and len(get_discs(scene)):
            sub.label(text=f"{shown_count(scene):,} lamps in the POIs shown", icon="SELECT_SUBTRACT")
        box = col.box()
        box.prop(s, "map_sky_light")
        col.label(text="Fog: Environment > Fog", icon="INFO")
        row = col.row()
        row.scale_y = 1.2
        row.operator("r5.map_lighting", icon="WORLD_DATA")


class R5_OT_map_lighting(bpy.types.Operator):
    """Sky, sun or moon, ambient light and fog as the map's light_environment and env_fog_controller set them"""
    bl_idname = "r5.map_lighting"
    bl_label = "In-game sky and fog"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from . import sky
        ok = sky.use_map_lighting(context.scene)
        self.report({"INFO"} if ok else {"WARNING"},
                    "In-game sky, sun and fog applied" if ok else "No light_environment in this map's entities")
        return {"FINISHED"} if ok else {"CANCELLED"}


CLASSES = (R5_OT_map_lighting, R5_PT_map_lights)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        if getattr(c, "is_registered", False):
            bpy.utils.unregister_class(c)
