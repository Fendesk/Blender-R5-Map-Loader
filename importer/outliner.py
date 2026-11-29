"""Outliner: the collections of a map are shown closed after an import, and the "light Outliner" of the big
Empties mode maps.

Closed collections: a map adds hundreds of collections (the model library, the cells of the Empties mode, the
skybox...). Blender has no Python access to the open / closed state of the Outliner rows, so the Outliner's own
"Show One Level" is used: closed level by level from the deepest one, then the first level opened again (the
Scene Collection shows its collections, each one closed). It runs just after the import, once the Outliner has
drawn the new collections (a row only exists once it has been drawn).

Light Outliner: Blender rebuilds the whole Outliner tree every time it draws it, closed rows included. With the
433,000 empties of World's Edge that is 1.2 s per draw (measured, Blender 4.5), and the Outliner redraws on
every selection, every LOD update, every mouse move over it: each click on a prop froze the window ~1.2 s. Only
the Outliner's "Objects" filter keeps it from listing the objects (0.04 s; hiding the Empties type alone does
not help, it filters after building). With more than BIG props in Empties mode, that filter is switched off
in every Outliner (collections still shown), and switched back on when the map is removed or the option off.
"""
import json

import bpy

LEVELS = 12         # deeper than any map hierarchy (Scene > APX_Map > props > cell > size class > object > ...)
BIG = 50000         # Empties mode props above which the Outliner is made light (50,000: ~0.14 s per draw)
STATE = "r5_outliner_light"     # scene property: the Outliners whose Objects filter the add-on switched off


def collapse_soon(delay=0.5):
    if bpy.app.background:
        return
    if bpy.app.timers.is_registered(_collapse):
        bpy.app.timers.unregister(_collapse)
    bpy.app.timers.register(_collapse, first_interval=delay)


def collapse_all():
    """Close every row of every Outliner (View Layer / Scenes display), keep the first level open."""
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


# --------------------------------------------------------------------------
# Light Outliner
# --------------------------------------------------------------------------
def empties_count(scene):
    from ..instancing.lod_system import bucket_collections
    return sum(len(b.objects) for b in bucket_collections(scene))


def _outliners():
    """(screen name, area index, space) of every Outliner of the file."""
    for scr in bpy.data.screens:
        for i, area in enumerate(scr.areas):
            if area.type == "OUTLINER":
                yield scr.name, i, area.spaces.active


def is_light(scene):
    return bool(scene.get(STATE))


def sync(scene):
    """Switch the Outliners' Objects filter off / back on as the option and the size of the map ask.
    Returns True when the Outliner is light now."""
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
