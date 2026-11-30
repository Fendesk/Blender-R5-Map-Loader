import json

import bpy

LEVELS = 12
BIG = 50000
STATE = "r5_outliner_light"


def collapse_soon(delay=0.5):
    if bpy.app.background:
        return
    if bpy.app.timers.is_registered(_collapse):
        bpy.app.timers.unregister(_collapse)
    bpy.app.timers.register(_collapse, first_interval=delay)


def collapse_all():
    n = 0
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type != "OUTLINER":
                continue
            reg = next((r for r in area.regions if r.type == "WINDOW"), None)
            if reg is None or area.spaces.active.display_mode not in ("VIEW_LAYER", "SCENES"):
                continue
            with bpy.context.temp_override(window=win, area=area, region=reg):
                for _ in range(LEVELS):
                    bpy.ops.outliner.show_one_level(open=False)
                bpy.ops.outliner.show_one_level(open=True)
            area.tag_redraw()
            n += 1
    return n


def _collapse():
    try:
        collapse_all()
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] outliner: {exc}")
    return None


def empties_count(scene):
    from ..instancing.lod_system import bucket_collections
    return sum(len(b.objects) for b in bucket_collections(scene))


def _outliners():
    for scr in bpy.data.screens:
        for i, area in enumerate(scr.areas):
            if area.type == "OUTLINER":
                yield scr.name, i, area.spaces.active


def is_light(scene):
    return bool(scene.get(STATE))


def sync(scene):
    s = scene.r5_settings
    want = bool(getattr(s, "light_outliner", True)) and empties_count(scene) >= BIG
    done = json.loads(scene.get(STATE, "[]") or "[]")
    if want:
        for scr, i, sp in _outliners():
            if sp.use_filter_object:
                sp.use_filter_object = False
                done.append([scr, i])
        if done:
            scene[STATE] = json.dumps(done)
        return True
    if done:
        for scr, i in done:
            screen = bpy.data.screens.get(scr)
            if screen is not None and i < len(screen.areas) and screen.areas[i].type == "OUTLINER":
                screen.areas[i].spaces.active.use_filter_object = True
        del scene[STATE]
    return False


def light_changed(self, context):
    try:
        sync(context.scene)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] light outliner: {exc}")


def register():
    pass


def unregister():
    if bpy.app.timers.is_registered(_collapse):
        bpy.app.timers.unregister(_collapse)
