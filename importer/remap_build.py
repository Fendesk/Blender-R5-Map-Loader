import math

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector

from ..formats import placement
from ..formats.castfile import GROUP_KEY
from ..instancing import gn_instancer

TAG = "r5_remap"
TITLE_SIZE = 22.0
TEXT_SIZE = 11.0
OUTLINE_STRENGTH = 1.0
EYE = "R5_Outline_Eye"
OUTLINE_PIXEL = 0.0012
TEXT_STRENGTH = 2.0
SHELL_GROUP = "R5_highlight_shell_v2"
_TEXT_AXES = Matrix(((0.0, 0.0, -1.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0))).to_4x4()


def _xf(origin, angles, unit, offset):
    pitch, yaw, roll = (math.radians(a) for a in angles)
    loc = Vector((origin[0] * unit - offset.x, origin[1] * unit - offset.y, origin[2] * unit - offset.z))
    return loc, Euler((roll, pitch, yaw), "XYZ")


FILLS = {
    3: {"color": (1.0, 0.05, 0.05), "base": 0.15, "amp": 0.85, "fx": "lines"},
    12: {"base": 0.6, "amp": 0.4, "fx": "scan"},
    13: {"base": 0.4, "amp": 0.3, "fx": "scan"},
    75: {"color": (0.0, 0.0, 0.0), "base": 1.0},
    103: {"base": 0.5, "amp": 0.5, "fx": "angled"},
    112: {"color": (1.0, 0.2, 0.12), "base": 0.5, "amp": 0.5, "fx": "flash"},
    114: {"base": 0.6, "amp": 0.4, "fx": "waves"},
    115: {"color": (0.8, 0.5, 0.25), "base": 0.1, "amp": 0.9, "fx": "streak"},
    117: {"base": 0.2, "amp": 0.8, "fx": "blink"},
    118: {"base": 1.0, "lighten": 0.45},
    130: {"base": 0.85},
    132: {"base": 0.0, "amp": 1.0, "fx": "band"},
    133: {"base": 1.0, "dark": 0.5},
    134: {"base": 1.0, "dark": 0.5},
    136: {"base": 1.0},
}
DEFAULT_FILL = {"base": 1.0}
NO_FILL = (0, 135)
OUTLINES = {
    4: {"rainbow": 3},
    5: {"color": (1.0, 0.85, 0.1), "fx": "flash"},
    6: {"dark": 0.4},
    7: {"color": (1.0, 0.65, 0.08)},
    9: {"color": (1.0, 0.65, 0.08)},
    107: {"color": (1.0, 0.45, 0.45)},
    108: {"color": (0.4, 0.0, 0.0)},
    110: {"strength": 0.5},
    111: {"color": (0.5, 0.5, 0.5), "alpha": 0.5},
    113: {"color": (0.85, 0.1, 0.1)},
    114: {"strength": 0.25, "alpha": 0.6},
    116: {"color": (0.8, 0.5, 0.25), "fx": "streak"},
    136: {},
    138: {"color": (1.0, 1.0, 1.0), "fx": "pulse"},
}
FX = {
    "lines": ("z", 3.0, 1.5, 6.0),
    "scan": ("z", 0.25, 0.35, 12.0),
    "angled": ("xz", 1.5, 0.8, 4.0),
    "waves": ("z", 1.0, 0.6, 2.0),
    "streak": ("z", 0.3, 0.5, 30.0),
    "band": ("z", 0.5, 0.4, 25.0),
    "flash": ("t", 0.0, 2.0, 1.0),
    "pulse": ("t", 0.0, 1.0, 1.0),
    "blink": ("t", 0.0, 1.0, 4.0),
}


def _glow(raw, no_glow):
    c = [max(float(v), 0.0) for v in raw]
    m = max(c)
    if m <= 1.0:
        return tuple(c), 1.0
    c = tuple(v / m for v in c)
    return c, 1.0 if no_glow else 1.0 + math.log2(m) * 0.12


def _hex(c):
    return "".join(f"{int(round(min(v, 1.0) * 255)):02x}" for v in c)


def _output(nt):
    outs = [n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"]
    return next((n for n in outs if n.is_active_output), outs[0] if outs else None)


def _flat_material(name, color, strength):
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1.0)
    em.inputs["Strength"].default_value = strength
    em.location = (-200, 0)
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    m.diffuse_color = (*color, 1.0)
    m[TAG] = True
    return m


def _math(nt, op, a, b=None, c=None, loc=(0, 0)):
    n = nt.nodes.new("ShaderNodeMath")
    n.operation = op
    n.location = loc
    for i, v in enumerate((a, b, c)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = float(v)
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def _time(nt, scene, loc):
    v = nt.nodes.new("ShaderNodeValue")
    v.label = "R5 time"
    v.location = loc
    fc = v.outputs[0].driver_add("default_value")
    drv = fc.driver
    drv.type = "SCRIPTED"
    var = drv.variables.new()
    var.name = "fps"
    var.type = "SINGLE_PROP"
    var.targets[0].id_type = "SCENE"
    var.targets[0].id = scene
    var.targets[0].data_path = "render.fps"
    drv.expression = "frame / fps"
    return v.outputs[0]


def _fx(nt, scene, kind, x0, y0):
    axis, scale, speed, sharp = FX[kind]
    t = _time(nt, scene, (x0 - 900, y0 - 200))
    if axis == "t":
        phase = _math(nt, "MULTIPLY", t, speed * 2.0 * math.pi, loc=(x0 - 720, y0 - 200))
    else:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        tc.location = (x0 - 1100, y0)
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (x0 - 920, y0)
        nt.links.new(tc.outputs["Object"], sep.inputs[0])
        pos = sep.outputs["Z"]
        if axis == "xz":
            pos = _math(nt, "ADD", sep.outputs["Z"], sep.outputs["X"], loc=(x0 - 760, y0))
        x = _math(nt, "MULTIPLY_ADD", pos, scale, _math(nt, "MULTIPLY", t, -speed, loc=(x0 - 760, y0 - 200)),
                  loc=(x0 - 600, y0))
        phase = _math(nt, "MULTIPLY", x, 2.0 * math.pi, loc=(x0 - 460, y0))
    wave = _math(nt, "MULTIPLY_ADD", _math(nt, "SINE", phase, loc=(x0 - 320, y0)), 0.5, 0.5, loc=(x0 - 180, y0))
    return _math(nt, "POWER", wave, sharp, loc=(x0 - 40, y0)) if sharp != 1.0 else wave


def fill_look(hl):
    spec = FILLS.get(hl["fill"], DEFAULT_FILL)
    color, glow = _glow(hl.get("color", (1.0, 1.0, 1.0)), hl.get("no_glow"))
    if "color" in spec:
        color = spec["color"]
    if "lighten" in spec:
        color = tuple(c + (1.0 - c) * spec["lighten"] for c in color)
    emit = spec.get("emit", 1.0) * glow
    if "dark" in spec:
        color = tuple(c * spec["dark"] for c in color)
        emit *= spec["dark"]
    return spec, color, emit


def fill_material(src, hl, scene):
    spec, color, emit = fill_look(hl)
    base = src.name if src is not None else "R5"
    name = f"{base}__hl{hl['fill']}{'f' if hl.get('fade') else ''}_{_hex(color)}_{emit:.2f}"
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    if src is None or not src.use_nodes or _output(src.node_tree) is None:
        m = bpy.data.materials.new(name)
        m.use_nodes = True
    else:
        m = src.copy()
        m.name = name
    nt = m.node_tree
    out = _output(nt)
    links = out.inputs["Surface"].links
    if not links:
        return m
    shader = links[0].from_socket
    x0, y0 = out.location.x - 200, out.location.y - 400
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1.0)
    em.inputs["Strength"].default_value = emit
    em.location = (x0, y0 - 200)
    if spec.get("fx"):
        fac = _math(nt, "MULTIPLY_ADD", _fx(nt, scene, spec["fx"], x0 - 200, y0), spec.get("amp", 0.0),
                    spec["base"], loc=(x0 - 100, y0))
        fac = _math(nt, "MINIMUM", fac, 1.0, loc=(x0, y0))
    else:
        v = nt.nodes.new("ShaderNodeValue")
        v.outputs[0].default_value = spec["base"]
        v.location = (x0, y0)
        fac = v.outputs[0]
    if hl.get("fade"):
        lw = nt.nodes.new("ShaderNodeLayerWeight")
        lw.inputs["Blend"].default_value = 0.5
        lw.location = (x0 - 200, y0 + 200)
        fac = _math(nt, "MULTIPLY", fac, lw.outputs["Facing"], loc=(x0 + 100, y0 + 100))
    mix = nt.nodes.new("ShaderNodeMixShader")
    mix.location = (out.location.x - 100, out.location.y - 120)
    nt.links.new(fac, mix.inputs[0])
    nt.links.new(shader, mix.inputs[1])
    nt.links.new(em.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    m[TAG] = True
    return m


def outline_look(hl):
    spec = OUTLINES.get(hl["outline"], {})
    color, glow = _glow(hl.get("color", (1.0, 1.0, 1.0)), hl.get("no_glow"))
    strength = OUTLINE_STRENGTH * spec.get("strength", 1.0)
    if "color" in spec:
        color = spec["color"]
    else:
        strength *= glow
    if "dark" in spec:
        color = tuple(c * spec["dark"] for c in color)
    return spec, color, strength


def _rainbow(nt, scene, layer, layers):
    tc = nt.nodes.new("ShaderNodeTexCoord")
    tc.location = (-1100, -300)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-950, -300)
    nt.links.new(tc.outputs["Object"], sep.inputs[0])
    xyz = _math(nt, "ADD", _math(nt, "ADD", sep.outputs["X"], sep.outputs["Y"], loc=(-800, -260)), sep.outputs["Z"],
                loc=(-680, -260))
    t = _time(nt, scene, (-950, -500))
    hue = _math(nt, "MULTIPLY_ADD", xyz, 0.35, _math(nt, "MULTIPLY_ADD", t, 0.25, layer / layers, loc=(-800, -480)),
                loc=(-560, -300))
    hue = _math(nt, "FRACT", hue, loc=(-440, -300))
    cc = nt.nodes.new("ShaderNodeCombineColor")
    cc.mode = "HSV"
    cc.location = (-300, -300)
    cc.inputs[1].default_value = 1.0
    cc.inputs[2].default_value = 1.0
    nt.links.new(hue, cc.inputs[0])
    return cc.outputs[0]


def outline_material(hl, scene, layer=0, layers=1):
    spec, color, strength = outline_look(hl)
    rainbow = bool(spec.get("rainbow"))
    tag = f"rgb{layer}" if rainbow else _hex(color)
    name = f"R5_highlight_outline_{hl['outline']}_{tag}_{strength:.2f}"
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (300, 0)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1.0)
    em.inputs["Strength"].default_value = strength
    em.location = (-100, -200)
    if rainbow:
        nt.links.new(_rainbow(nt, scene, layer, layers), em.inputs["Color"])
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    tr.location = (-100, -80)
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    geo.location = (-700, 300)
    lp = nt.nodes.new("ShaderNodeLightPath")
    lp.location = (-700, 0)
    hide = _math(nt, "MAXIMUM", geo.outputs["Backfacing"],
                 _math(nt, "SUBTRACT", 1.0, lp.outputs["Is Camera Ray"], loc=(-500, 60)), loc=(-300, 200))
    alpha = spec.get("alpha", 1.0)
    if spec.get("fx"):
        keep = _math(nt, "MULTIPLY_ADD", _fx(nt, scene, spec["fx"], -500, -500), 0.75 * alpha, 0.25 * alpha,
                     loc=(-300, -400))
        hide = _math(nt, "MAXIMUM", hide, _math(nt, "SUBTRACT", 1.0, keep, loc=(-150, -300)), loc=(-100, 150))
    elif alpha < 1.0:
        hide = _math(nt, "MAXIMUM", hide, 1.0 - alpha, loc=(-100, 150))
    mix = nt.nodes.new("ShaderNodeMixShader")
    mix.location = (100, 0)
    nt.links.new(hide, mix.inputs[0])
    nt.links.new(em.outputs[0], mix.inputs[1])
    nt.links.new(tr.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    m.use_backface_culling = True
    if hasattr(m, "surface_render_method"):
        m.surface_render_method = "DITHERED"
    m.diffuse_color = (*color, 1.0)
    m[TAG] = True
    return m


def get_eye(scene):
    e = bpy.data.objects.get(EYE)
    if e is None:
        e = bpy.data.objects.new(EYE, None)
        e.empty_display_size = 0.0
        e.hide_render = True
        e.hide_select = True
    if e.name not in scene.collection.objects:
        scene.collection.objects.link(e)
    return e


def update_eye(scene):
    e = bpy.data.objects.get(EYE)
    if e is None or not e.users:
        return
    from ..instancing import lod_system
    v = lod_system.viewport_view()
    if v is not None and (e.location - v.eye).length > 0.05:
        e.location = v.eye


def shell_group(scene):
    ng = bpy.data.node_groups.get(SHELL_GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(SHELL_GROUP, "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    r = ng.interface.new_socket("Radius", in_out="INPUT", socket_type="NodeSocketFloat")
    r.default_value = 3.0
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n, link = ng.nodes, ng.links.new
    gi, go = n.new("NodeGroupInput"), n.new("NodeGroupOutput")
    merge = n.new("GeometryNodeMergeByDistance")
    merge.inputs["Distance"].default_value = 0.0005
    probe = n.new("GeometryNodeObjectInfo")
    probe.transform_space = "RELATIVE"
    probe.inputs["Object"].default_value = get_eye(scene)
    cam = n.new("GeometryNodeInputActiveCamera")
    oc = n.new("GeometryNodeObjectInfo")
    oc.transform_space = "RELATIVE"
    link(cam.outputs[0], oc.inputs["Object"])
    isv = n.new("GeometryNodeIsViewport")
    eye = n.new("GeometryNodeSwitch")
    eye.input_type = "VECTOR"
    link(isv.outputs[0], eye.inputs[0])
    link(oc.outputs["Location"], eye.inputs[1])
    link(probe.outputs["Location"], eye.inputs[2])
    pos = n.new("GeometryNodeInputPosition")
    sub = n.new("ShaderNodeVectorMath")
    sub.operation = "DISTANCE"
    link(pos.outputs[0], sub.inputs[0])
    link(eye.outputs[0], sub.inputs[1])
    thick = n.new("ShaderNodeMath")
    thick.operation = "MULTIPLY"
    link(sub.outputs["Value"], thick.inputs[0])
    link(gi.outputs["Radius"], thick.inputs[1])
    px = n.new("ShaderNodeMath")
    px.operation = "MULTIPLY"
    px.inputs[1].default_value = OUTLINE_PIXEL
    link(thick.outputs[0], px.inputs[0])
    normal = n.new("GeometryNodeInputNormal")
    scale = n.new("ShaderNodeVectorMath")
    scale.operation = "SCALE"
    link(normal.outputs["Normal"], scale.inputs[0])
    link(px.outputs[0], scale.inputs["Scale"])
    setpos = n.new("GeometryNodeSetPosition")
    flip = n.new("GeometryNodeFlipFaces")
    for i, node in enumerate((gi, merge, probe, cam, oc, isv, eye, pos, sub, thick, px, normal, scale, setpos,
                              flip, go)):
        node.location = ((i % 8) * 200 - 800, -(i // 8) * 300)
    link(gi.outputs["Geometry"], merge.inputs["Geometry"])
    link(merge.outputs["Geometry"], setpos.inputs["Geometry"])
    link(scale.outputs["Vector"], setpos.inputs["Offset"])
    link(setpos.outputs["Geometry"], flip.inputs["Mesh"])
    link(flip.outputs["Mesh"], go.inputs["Geometry"])
    ng[TAG] = True
    return ng


def _meshes(lods):
    return [o for o in lods[0].all_objects if o.type == "MESH"]


def _copy(src, root, col):
    o = bpy.data.objects.new(src.name, src.data)
    o.parent = root
    col.objects.link(o)
    return o


def _override(o, fn):
    for slot in o.material_slots:
        cur = slot.material
        slot.link = "OBJECT"
        slot.material = fn(cur)


def _animate(obj, a, b, spec, fps):
    t, pause = float(spec["time"]), float(spec.get("pause", 0.0))
    keys = [(0.0, a), (t, b)]
    if pause > 0:
        keys.append((t + pause, b))
    keys.append((keys[-1][0] + t, a))
    if pause > 0:
        keys.append((keys[-1][0] + pause, a))
    for sec, v in keys:
        obj.location = v
        obj.keyframe_insert("location", frame=1.0 + sec * fps)
    obj.location = a
    ad = obj.animation_data
    act = ad.action if ad else None
    if act is None:
        return
    act[TAG] = True
    eased = any(e > 0 for e in spec.get("ease", (0.0, 0.0)))
    fcurves = ()
    try:
        from bpy_extras import anim_utils
        bag = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
        fcurves = bag.fcurves if bag else ()
    except Exception:  # noqa: BLE001
        fcurves = getattr(act, "fcurves", ())
    for fc in fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "BEZIER" if eased else "LINEAR"
            kp.handle_left_type = kp.handle_right_type = "AUTO_CLAMPED"
        fc.modifiers.new("CYCLES")
        fc.update()


def _special(scene, p, lods, cols, unit, offset, fps):
    key = placement.model_key(p.model)
    loc, rot = _xf(p.origin, p.angles, unit, offset)
    extra = p.extra or {}
    hl = extra.get("highlight")
    invisible = extra.get("invisible", False)
    mover = extra.get("mover")
    col = cols["invisible"] if invisible else cols["movers"] if mover else cols["highlights"]
    root = bpy.data.objects.new(key, None)
    root.location, root.rotation_euler = loc, rot
    root.scale = (p.scale,) * 3
    root.empty_display_size = 0.25
    root["r5_remap_model"] = key
    root["apx_path"] = p.model
    root[TAG] = "invisible" if invisible else "mover" if mover else "highlight"
    if invisible:
        root[GROUP_KEY] = "tool"
    col.objects.link(root)
    if not hl and not invisible:
        root.instance_type = "COLLECTION"
        root.instance_collection = lods[0]
    else:
        for src in _meshes(lods):
            o = _copy(src, root, col)
            if invisible:
                o.display_type = "WIRE"
                o.hide_render = True
                o[GROUP_KEY] = "tool"
                continue
            has_fill = hl["fill"] not in NO_FILL
            if has_fill:
                _override(o, lambda m: fill_material(m, hl, scene))
            if hl["outline"] and hl["radius"] > 0:
                layers = OUTLINES.get(hl["outline"], {}).get("rainbow", 1)
                for i in range(layers):
                    ol = _copy(src, root, col)
                    ol.name = f"{src.name}_outline"
                    mod = ol.modifiers.new("R5 outline", "NODES")
                    mod.node_group = shell_group(scene)
                    gn_instancer.mod_set(mod, mod.node_group.interface.items_tree["Radius"].identifier,
                                         hl["radius"] * (i + 1) / layers)
                    mat = outline_material(hl, scene, i, layers)
                    _override(ol, lambda _m, m=mat: m)
                    for attr in ("visible_shadow", "visible_diffuse", "visible_glossy", "visible_transmission",
                                 "visible_volume_scatter"):
                        setattr(ol, attr, False)
                    ol.display_type = "SOLID"
                    ol[TAG] = "outline"
            o[TAG] = "fill" if has_fill else "base"
    if mover:
        b, _r = _xf(mover["end"], p.angles, unit, offset)
        _animate(root, loc, b, mover, fps)
    return root


def _text_material():
    return _flat_material("R5_remap_text", (1.0, 1.0, 1.0), TEXT_STRENGTH)


def _text(t, col, unit, offset):
    loc, rot = _xf(t.origin, t.angles, unit, offset)
    mw = Matrix.Translation(loc) @ rot.to_matrix().to_4x4() @ _TEXT_AXES
    mat = _text_material()
    made = []
    y = 0.0
    for body, size in ((t.title, TITLE_SIZE), (t.text, TEXT_SIZE)):
        if not body.strip():
            continue
        cu = bpy.data.curves.new(f"R5_text_{body[:24]}", "FONT")
        cu.body = body
        cu.size = size * t.scale * unit
        cu.align_x = "CENTER"
        cu.align_y = "TOP"
        cu.materials.append(mat)
        o = bpy.data.objects.new(cu.name, cu)
        o.matrix_world = mw @ Matrix.Translation((0.0, -y, 0.0))
        o[TAG] = "text"
        col.objects.link(o)
        made.append(o)
        y += cu.size * (body.count("\n") + 1) * 1.25
    return made


def _trigger_mesh(r, h):
    name = f"R5_trigger_{r:.3f}_{h:.3f}"
    me = bpy.data.meshes.get(name)
    if me is not None:
        return me
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=24, radius1=r, radius2=r, depth=2 * h)
    bm.to_mesh(me)
    bm.free()
    return me


def _trigger(t, col, unit, offset):
    loc, rot = _xf(t.origin, t.angles, unit, offset)
    me = _trigger_mesh(max(t.radius, 1.0) * unit, max(t.height, 1.0) * unit)
    o = bpy.data.objects.new("R5_trigger", me)
    o.location, o.rotation_euler = loc, rot
    o.display_type = "WIRE"
    o.hide_render = True
    o.color = (0.0, 0.65, 1.0, 1.0)
    o[TAG] = "trigger"
    o[GROUP_KEY] = "trigger"
    col.objects.link(o)
    return o


def _child(parent, name, render=True):
    c = bpy.data.collections.get(name)
    if c is None:
        c = bpy.data.collections.new(name)
    if c.name not in parent.children:
        parent.children.link(c)
    c.hide_render = not render
    return c


def build(scene, specials, texts, triggers, available, map_col, map_name, unit, offset):
    root = _child(map_col, f"{map_name}_remap")
    cols = {"highlights": _child(root, f"{map_name}_highlights"),
            "movers": _child(root, f"{map_name}_movers"),
            "invisible": _child(root, f"{map_name}_invisible", render=False)}
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    counts = {"props": 0, "highlight": 0, "invisible": 0, "mover": 0, "text": 0, "trigger": 0}
    for p in specials:
        lods = available.get(placement.model_key(p.model))
        if not lods:
            continue
        _special(scene, p, lods, cols, unit, offset, fps)
        counts["props"] += 1
        extra = p.extra or {}
        for k in ("highlight", "invisible", "mover"):
            if k in extra:
                counts[k] += 1
    if texts:
        tcol = _child(root, f"{map_name}_texts")
        for t in texts:
            if _text(t, tcol, unit, offset):
                counts["text"] += 1
    if triggers:
        gcol = _child(root, f"{map_name}_triggers", render=False)
        for t in triggers:
            _trigger(t, gcol, unit, offset)
            counts["trigger"] += 1
    for c in list(root.children):
        if not c.all_objects:
            bpy.data.collections.remove(c)
    if not root.all_objects:
        bpy.data.collections.remove(root)
    if counts["mover"]:
        longest = max((p.extra["mover"]["time"] * 2 + p.extra["mover"].get("pause", 0.0) * 2)
                      for p in specials if p.extra and "mover" in p.extra)
        scene.frame_end = max(scene.frame_end, int(math.ceil(longest * fps)) + 1)
    return counts


def clear_actions():
    bpy.data.batch_remove([a for a in bpy.data.actions if a.get(TAG) and a.users == 0])
