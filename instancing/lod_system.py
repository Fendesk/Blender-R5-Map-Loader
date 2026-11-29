"""Dynamic LOD + culling (can be switched off).

Two instancing modes:
  - Geometry Nodes: only the APX_LOD_Probe empty is moved (location, rotation, field of view);
    the node group does the rest (see gn_instancer).
  - Empties: every prop is an empty instancing a collection; levels are computed in bulk with
    numpy and only the props whose level changes are touched.

Culling: outside the field of view (frustum), too small on screen, beyond a distance, outside
the active region. Updates wait until the view stops moving (debounce) so navigation stays smooth.
"""

import math
import time

import bpy
import numpy as np
from mathutils import Quaternion, Vector

from ..importer import library

LEVEL_CULLED = -1

# Empties mode: the empties are sorted into cells of the map and, in each cell, into classes of prop size (radius
# in Blender units). A class collection is switched off in the viewports once none of its props is drawn.
SIZE_EDGES = (1.0, 4.0, 16.0)
SIZE_NAMES = ("under1m", "1to4m", "4to16m", "over16m")
PROPS_TAG = "apx_props"         # the collection holding the cells (value: side of a cell)
BUCKET_TAG = "apx_bucket"       # a size class of a cell (value: index in SIZE_NAMES)


# --------------------------------------------------------------------------
# View state
# --------------------------------------------------------------------------
class View:
    __slots__ = ("eye", "quat", "tanx", "tany", "mode")

    def __init__(self, eye, quat, tanx, tany, mode):
        self.eye, self.quat, self.tanx, self.tany, self.mode = eye, quat, tanx, tany, mode

    def differs(self, other, move, angle):
        if other is None:
            return True
        if (self.eye - other.eye).length >= move:
            return True
        if self.quat.rotation_difference(other.quat).angle >= angle:
            return True
        if abs(self.tanx - other.tanx) > 0.02 * other.tanx or abs(self.tany - other.tany) > 0.02 * other.tany:
            return True
        return self.mode != other.mode


def _largest_view3d():
    wm = bpy.context.window_manager
    best, best_area = None, -1
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type != "VIEW_3D":
                continue
            r3d = area.spaces.active.region_3d
            if r3d is None:
                continue
            a = area.width * area.height
            if a > best_area:
                best_area, best = a, r3d
    return best


def viewport_view():
    r3d = _largest_view3d()
    if r3d is None:
        return None
    if r3d.view_perspective != "CAMERA":
        # from the view's own values: view_matrix is only updated when the view is drawn, so right after the
        # import framed the map (operators._frame_views) it still held the previous view
        q = r3d.view_rotation
        eye = r3d.view_location + q @ Vector((0.0, 0.0, r3d.view_distance))
        inv = q.to_matrix().to_4x4()
        inv.translation = eye
    else:
        inv = r3d.view_matrix.inverted()
    wmx = r3d.window_matrix
    if r3d.is_perspective and abs(wmx[0][0]) > 1e-6 and abs(wmx[1][1]) > 1e-6:
        return View(inv.translation.copy(), inv.to_quaternion(), 1.0 / abs(wmx[0][0]), 1.0 / abs(wmx[1][1]), 1.0)
    return View(inv.translation.copy(), inv.to_quaternion(), 1.0, 1.0, 0.0)   # ortho: no culling


def camera_view(scene, frustum=True):
    cam = scene.camera
    if cam is None:
        return None
    mw = cam.matrix_world
    tanx = tany = 1.0
    mode = 1.0 if frustum else 0.5
    if cam.type == "CAMERA" and cam.data.type == "PERSP":
        r = scene.render
        try:
            pm = cam.calc_matrix_camera(bpy.context.evaluated_depsgraph_get(),
                                        x=r.resolution_x, y=r.resolution_y,
                                        scale_x=r.pixel_aspect_x, scale_y=r.pixel_aspect_y)
            tanx, tany = 1.0 / abs(pm[0][0]), 1.0 / abs(pm[1][1])
        except Exception:  # noqa: BLE001
            tanx = tany = math.tan(cam.data.angle / 2)
    elif cam.type == "CAMERA":
        mode = 0.0
    return View(mw.translation.copy(), mw.to_quaternion(), tanx, tany, mode)


def current_view(scene):
    s = scene.r5_settings
    if s.lod_source == "CAMERA" and scene.camera is not None:
        return camera_view(scene)
    v = viewport_view()
    if v is None and scene.camera is not None:
        v = camera_view(scene)
    return v


def current_eye(scene):
    v = current_view(scene)
    return v.eye if v else None


# --------------------------------------------------------------------------
# Empties mode (numpy)
# --------------------------------------------------------------------------
class _Cache:
    def __init__(self):
        self.valid = False
        self.objs = []
        self.pos = None
        self.size = None
        self.model_idx = None
        self.models = []
        self.n_lods = None
        self.has_bounds = None
        self.current = None
        self.last_view = None
        self.forced_applied = None
        self.bucket_idx = None      # per empty: its size class collection (index in buckets), -1 = none
        self.buckets = []
        self.bucket_shown = None


_cache = _Cache()


def bucket_collections(scene):
    """The size class collections of the empties in the scene."""
    out = []
    for c in scene.collection.children_recursive:
        if PROPS_TAG in c:
            out.extend(b for b in c.children_recursive if BUCKET_TAG in b)
    return out


def show_all_buckets(scene):
    """Every size class back in the viewports (no view to cull from, LOD system off...)."""
    n = 0
    for b in bucket_collections(scene):
        if b.hide_viewport:
            b.hide_viewport = False
            n += 1
    _cache.bucket_shown = None
    return n


def invalidate():
    _cache.valid = False
    _cache.last_view = None
    _cache.forced_applied = None
    hidden_dirty()


# --------------------------------------------------------------------------
# How many props the LODs / culling currently hide (LOD & streaming panel)
# --------------------------------------------------------------------------
HIDDEN = {"total": 0, "drawn": 0, "valid": False, "dirty": True, "at": 0.0}


def hidden_dirty():
    HIDDEN["dirty"] = True
    HIDDEN["at"] = time.monotonic()


def _gn_drawn(ev):
    """Instances made by an evaluated Geometry Nodes instancer, or None (Blender < 4.3)."""
    get = getattr(ev, "evaluated_geometry", None)
    if get is None:
        return None
    try:
        geo = get()                 # (kept alive: the point cloud belongs to it)
        pc = geo.instances_pointcloud()
        return len(pc.points) if pc is not None else 0
    except (ReferenceError, RuntimeError, AttributeError):
        return None


def count_hidden(scene):
    """Props placed vs props drawn now (sky props excluded). Geometry Nodes: instances of each instancer;
    Empties: empties showing a collection. A prop drawn in two LODs (cross-fade) counts once."""
    from . import gn_instancer
    dg = bpy.context.evaluated_depsgraph_get()
    total = drawn = 0
    slow = []
    for o in gn_instancer.instancer_objects(scene):
        if o.get("apx_sky"):
            continue
        n = len(o.data.vertices)
        total += n
        k = _gn_drawn(o.evaluated_get(dg))
        if k is None:
            slow.append(o)
        else:
            drawn += min(k, n)
    if slow:           # Blender 4.2: count the instances of the depsgraph
        per = {o.name: 0 for o in slow}
        for di in dg.object_instances:
            if di.is_instance and di.parent is not None:
                nm = di.parent.original.name
                if nm in per:
                    per[nm] += 1
        drawn += sum(min(per[o.name], len(o.data.vertices)) for o in slow)
    if _cache.valid and _cache.current is not None:
        # (the levels the LOD system set: no loop over the empties, 433,000 on World's Edge)
        total += len(_cache.objs)
        drawn += int(np.count_nonzero(_cache.current >= 0))
    else:
        for o in scene.objects:
            if o.type == "EMPTY" and "apx_model" in o:
                total += 1
                if o.instance_type == "COLLECTION" and o.instance_collection is not None and not o.hide_viewport:
                    drawn += 1
    HIDDEN.update(total=total, drawn=drawn, valid=True, dirty=False)
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                for r in area.regions:
                    if r.type == "UI":
                        r.tag_redraw()
    return total - drawn


def rebuild(scene):
    from ..importer import progress
    c = _cache
    objs, pos, size, midx, bidx = [], [], [], [], []
    model_lookup, models = {}, []
    buckets = bucket_collections(scene)
    in_bucket = {}
    for i, b in enumerate(buckets):
        for o in b.objects:
            in_bucket[o.as_pointer()] = i
    for o in scene.objects:
        key = o.get("apx_model")
        if key is None or o.type != "EMPTY":
            continue
        if len(objs) % 20000 == 0:
            progress.keep_alive()
        if key not in model_lookup:
            lods = library.get_model_lods(key)
            if not lods:
                continue
            model_lookup[key] = len(models)
            models.append((lods, library.bounds_collection(key), library.model_radius(key)))
        mi = model_lookup[key]
        bidx.append(in_bucket.get(o.as_pointer(), -1))
        objs.append(o)
        # (its own location: matrix_world is only computed by the depsgraph, never for the empties of a size
        # class switched off in the viewports since the import, which all read (0, 0, 0))
        pos.append(o.location[:] if o.parent is None else o.matrix_world.translation[:])
        size.append(models[mi][2] * max(o.scale))
        midx.append(mi)
    c.objs = objs
    c.pos = np.array(pos, dtype=np.float32).reshape(-1, 3)
    c.size = np.array(size, dtype=np.float32)
    c.model_idx = np.array(midx, dtype=np.int32)
    c.models = models
    c.n_lods = np.array([len(m[0]) for m in models], dtype=np.int32)
    c.has_bounds = np.array([m[1] is not None for m in models], dtype=bool)
    c.current = np.full(len(objs), -2, dtype=np.int32)
    c.bucket_idx = np.array(bidx, dtype=np.int32)
    c.buckets = buckets
    c.bucket_shown = None
    c.valid = True
    c.last_view = None
    c.forced_applied = None


def _region_mask(scene, pos):
    """True for points outside the active region (every shown POI disc)."""
    from .regions import outside_mask
    return outside_mask(pos)


def _compute_levels(scene, view, s):
    c = _cache
    if len(c.objs) == 0:
        return np.zeros(0, dtype=np.int32)
    rel = c.pos - np.asarray(view.eye, dtype=np.float32)
    raw = np.linalg.norm(rel, axis=1)
    d = raw
    if s.lod_size_scaling:
        factor = np.clip(c.size / max(s.lod_reference_size, 1e-3), 0.25, 20.0)
        d = d / factor
    d = d / max(s.lod_bias, 1e-3)

    thresholds = np.array(sorted(s.lod_distances), dtype=np.float32)
    level = np.searchsorted(thresholds, d, side="right").astype(np.int32)
    nl = c.n_lods[c.model_idx]
    level = np.minimum(level, nl - 1)
    if s.use_bounds_level:
        hb = c.has_bounds[c.model_idx]
        level = np.where(hb & (d >= s.bounds_distance), nl, level)

    culled = np.zeros(len(level), dtype=bool)
    if s.use_culling:
        culled |= raw >= s.cull_distance
    if s.cull_small_props and view.mode > 0.25 and s.min_screen_pct > 0:
        small = c.size / np.maximum(raw * view.tany, 1e-4) < s.min_screen_pct / 100.0
        if s.cull_keep_radius > 0:
            small &= c.size < s.cull_keep_radius        # (c.size = model radius x prop scale)
        culled |= small
    if s.use_frustum and view.mode > 0.75:
        rmat = np.array(view.quat.to_matrix(), dtype=np.float32)    # columns = view axes
        vl = rel @ rmat                                              # view-space coordinates
        fwd = -vl[:, 2]
        m = s.frustum_margin
        sz = c.size * 1.5
        inside = ((np.abs(vl[:, 0]) <= fwd * view.tanx * m + sz) &
                  (np.abs(vl[:, 1]) <= fwd * view.tany * m + sz) & (fwd >= -sz))
        culled |= ~inside
    culled |= _region_mask(scene, c.pos)
    return np.where(culled, LEVEL_CULLED, level)


def _apply(levels):
    # Culling switches the instancing off (instance_type NONE) instead of using hide_viewport /
    # hide_render: every hide_* change re-syncs the whole view layer (~0.2 ms x number of objects, i.e.
    # hours for 400k empties), whereas instance_type / instance_collection only tag the depsgraph.
    from ..importer import progress
    c = _cache
    changed = np.nonzero(levels != c.current)[0]
    try:
        for k, i in enumerate(changed):
            if k % 20000 == 0:
                progress.keep_alive()
            o = c.objs[i]
            lv = int(levels[i])
            lods, bounds, _r = c.models[c.model_idx[i]]
            if lv == LEVEL_CULLED:
                if o.instance_type != "NONE":
                    o.instance_type = "NONE"
            else:
                col = bounds if lv >= len(lods) else lods[lv]
                if o.instance_collection != col:
                    o.instance_collection = col
                if o.instance_type != "COLLECTION":
                    o.instance_type = "COLLECTION"
            c.current[i] = lv
    except ReferenceError:
        invalidate()
        return 0
    return len(changed)


def _apply_buckets(levels):
    """A size class collection is shown in the viewports when at least one of its props is drawn. Every switch
    makes Blender rebuild its viewport scene once (with the shown props only), as a LOD change does. Not from
    the render thread (render_pre): the classes only hide in the viewports anyway (hide_viewport)."""
    c = _cache
    if not c.buckets:
        return 0
    bi = c.bucket_idx
    m = bi >= 0
    shown = np.bincount(bi[m], weights=(levels[m] >= 0).astype(np.float64), minlength=len(c.buckets)) > 0
    old = c.bucket_shown
    n = 0
    try:
        for i, b in enumerate(c.buckets):
            want = bool(shown[i])
            if old is not None and bool(old[i]) == want:
                continue
            if b.hide_viewport == want:
                b.hide_viewport = not want
                n += 1
    except ReferenceError:
        invalidate()
        return 0
    c.bucket_shown = shown
    return n


def apply_forced(scene, level, buckets=True):
    """LOD disabled: every prop uses the same level, without culling (the region still applies)."""
    if not _cache.valid:
        rebuild(scene)
    c = _cache
    if len(c.objs) == 0:
        _cache.forced_applied = level
        return 0
    nl = c.n_lods[c.model_idx]
    levels = np.minimum(np.full(len(c.objs), level, dtype=np.int32), nl - 1)
    levels = np.where(_region_mask(scene, c.pos), LEVEL_CULLED, levels)
    n = _apply(levels)
    if buckets:
        _apply_buckets(levels)
    _cache.forced_applied = level
    _cache.last_view = None
    return n


def update_empties(scene, view, buckets=True):
    if not _cache.valid:
        rebuild(scene)
    _cache.forced_applied = None
    _cache.last_view = view
    if len(_cache.objs) == 0:
        return 0
    levels = _compute_levels(scene, view, scene.r5_settings)
    n = _apply(levels)
    if buckets:
        _apply_buckets(levels)
    return n


def update_from_eye(scene, eye, force=False):
    """Compatibility helper: update from an eye position using the current view orientation."""
    v = current_view(scene) or View(Vector(eye), Quaternion(), 1.0, 1.0, 0.0)
    v.eye = Vector(eye)
    return update_empties(scene, v)


# --------------------------------------------------------------------------
# Global apply
# --------------------------------------------------------------------------
def _gn_present():
    from . import gn_instancer
    ng = bpy.data.node_groups.get(gn_instancer.GROUP)
    return ng is not None and ng.users > 0


def apply_view(scene, view):
    from . import gn_instancer
    hidden_dirty()
    n = update_empties(scene, view)
    if _gn_present():
        gn_instancer.set_probe(scene, view.eye, view.quat, view.tanx, view.tany, view.mode)
    return n


def apply_all(scene):
    """Apply the LOD state right now (empties + Geometry Nodes)."""
    from . import gn_instancer
    s = scene.r5_settings
    invalidate()
    n = 0
    if _gn_present():
        n += gn_instancer.apply_settings(scene)
    if not s.use_lod:
        n += apply_forced(scene, s.forced_lod)
    else:
        v = current_view(scene)
        if v is not None:
            n += apply_view(scene, v)
            _state.applied = v
        else:
            show_all_buckets(scene)     # (no view to cull from: background scripts, no 3D view)
    return n


# --------------------------------------------------------------------------
# Timer (debounced) & handlers
# --------------------------------------------------------------------------
class _State:
    applied = None      # last applied view
    last_seen = None    # view at the previous tick
    changed_at = 0.0    # time of the last movement
    applied_at = 0.0


_state = _State()
_rendering = False
_render_started = 0.0
TICK = 0.1


def _empties_present(scene):
    if _cache.valid:
        return len(_cache.objs) > 0
    return any(o.type == "EMPTY" and "apx_model" in o for o in scene.objects)


_render_sig = [None]


def _camera_signature(scene):
    """What the final render values depend on besides the settings (see gn_instancer.render_values)."""
    cam, r = scene.camera, scene.render
    d = cam.data if cam is not None and cam.type == "CAMERA" else None
    return (cam.name if cam else None, d.type if d else None, d.lens if d else 0, d.sensor_width if d else 0,
            d.sensor_height if d else 0, d.sensor_fit if d else None, r.resolution_x, r.resolution_y,
            r.pixel_aspect_x, r.pixel_aspect_y)


def _map_loaded(scene):
    return _gn_present() or scene.get("apx_offset") is not None or any(
        c.name.startswith("APX_Map_") for c in scene.collection.children)


def ensure_render_lock(scene):
    """Render > Lock Interface on. The render handlers below change the props (Geometry Nodes inputs, empties)
    from the render thread before every frame of an animation; if the 3D views redraw at the same time, Blender
    crashes in its draw code (EXCEPTION_ACCESS_VIOLATION in GPU_batch_draw_parameter_get / workbench). Lock
    Interface stops the interface from redrawing the scene while a render runs. It is read when the render
    starts, so it is set as soon as a map is in the file. Returns True when it was switched on."""
    r = scene.render
    if r.use_lock_interface:
        return False
    r.use_lock_interface = True
    print("[R5] Render > Lock Interface switched on (needed for animation renders of the map)")
    return True


def _render_job():
    try:
        return bpy.app.is_job_running("RENDER")
    except (AttributeError, TypeError, ValueError):
        return False


def _render_running():
    try:
        return bpy.app.is_job_running("RENDER")
    except (AttributeError, TypeError, ValueError):
        return True


def _timer():
    global _rendering
    scene = bpy.context.scene
    if scene is None or not hasattr(scene, "r5_settings"):
        return 1.0
    s = scene.r5_settings
    if not _rendering and _render_job():
        # a render started and render_pre has not run yet: the render thread is copying the scene, nothing may
        # change now (changing the props here crashed Blender 5.3 at the start of animation renders)
        return 0.5
    if _rendering:
        # render_post / render_cancel are not always called (crashed or aborted render, add-ons rendering
        # in their own way): never leave the LODs frozen because of a render that is no longer running.
        if time.monotonic() - _render_started < 2.0 or _render_running():
            return 0.5
        _rendering = False
        _state.applied = None
        _cache.last_view = None
    try:
        if not scene.render.use_lock_interface and _map_loaded(scene):
            ensure_render_lock(scene)       # (files saved by older versions, or switched off by hand)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] lock interface: {exc}")
    try:
        # camera, lens or resolution changed: refresh the final render values of the modifiers (main thread)
        sig = _camera_signature(scene)
        if sig != _render_sig[0]:
            _render_sig[0] = sig
            if _gn_present():
                from . import gn_instancer
                gn_instancer.apply_settings(scene)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] render values: {exc}")
    now = time.monotonic()
    if HIDDEN["dirty"] and now - HIDDEN["at"] > 0.5 and now - _state.changed_at > 0.5:
        try:
            count_hidden(scene)         # (panel: "N props hidden"), once the view and the LODs settled
        except Exception as exc:  # noqa: BLE001
            HIDDEN["dirty"] = False
            print(f"[R5] hidden props count: {exc}")
    try:
        if not s.use_lod:
            if _cache.forced_applied != s.forced_lod:
                apply_forced(scene, s.forced_lod)
            return 0.5
        if not s.lod_auto_update:
            return 0.5
        v = current_view(scene)
        if v is None:
            return 0.5
        now = time.monotonic()
        moving = v.differs(_state.last_seen, 0.05, math.radians(0.5))
        _state.last_seen = v
        if moving:
            _state.changed_at = now
        need = v.differs(_state.applied, s.update_move_threshold, math.radians(s.update_angle_threshold))
        if need:
            settled = (now - _state.changed_at) >= s.update_settle
            overdue = s.update_interval > 0 and (now - _state.applied_at) >= s.update_interval
            if settled or overdue:
                apply_view(scene, v)
                _state.applied = v
                _state.applied_at = now
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] LOD timer: {exc}")
        invalidate()
    return TICK


@bpy.app.handlers.persistent
def _on_load(_dummy):
    invalidate()
    _state.applied = None
    # A saved map reopened: same video-memory protection as on import
    try:
        scene = bpy.context.scene
        if scene is not None and hasattr(scene, "r5_settings") and scene.r5_settings.setup_viewport_on_import \
                and (bpy.data.node_groups.get("APX_Instancer") or any("apx_model" in o for o in bpy.data.objects)):
            from . import optimize
            optimize.apply_texture_limit(scene.r5_settings.texture_limit)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] load: {exc}")


@bpy.app.handlers.persistent
def _on_undo(_dummy):
    invalidate()
    _state.applied = None


@bpy.app.handlers.persistent
def _render_pre(scene, _dg=None):
    global _rendering, _render_started
    _rendering = True
    _render_started = time.monotonic()
    # Geometry Nodes instancing: nothing to do. The modifiers already hold the final render values ("R ..."
    # inputs, written from the main thread by gn_instancer.apply_settings) and read the active camera
    # themselves on every frame. Changing them here, from the render thread, crashed animation renders.
    # Empties mode (small areas only) still switches its empties here.
    if not _empties_present(scene):
        return
    s = scene.r5_settings
    try:
        if not s.use_lod or s.render_mode == "LOD0":
            apply_forced(scene, s.forced_lod if not s.use_lod else 0, buckets=False)
        elif s.render_mode == "CAMERA" and scene.camera is not None:
            update_empties(scene, camera_view(scene, frustum=s.render_frustum), buckets=False)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] render_pre: {exc}")


@bpy.app.handlers.persistent
def _render_post(scene, _dg=None):
    global _rendering
    _rendering = False
    _cache.last_view = None
    _cache.forced_applied = None
    _state.applied = None           # the timer re-applies the viewport state (main thread)


_HANDLERS = (
    ("load_post", _on_load),
    ("undo_post", _on_undo),
    ("redo_post", _on_undo),
    ("render_pre", _render_pre),
    # once at the end, not after every frame: in an animation, render_post runs between two frames and would
    # put the viewport settings back only for render_pre to change them again (from the render thread)
    ("render_complete", _render_post),
    ("render_cancel", _render_post),
)


def register():
    # handlers left by an older version of the add-on (render_post before 0.16.1)
    for name in ("render_post", "render_pre", "render_complete", "render_cancel"):
        lst = getattr(bpy.app.handlers, name)
        for fn in list(lst):
            if getattr(fn, "__module__", "").endswith(".lod_system") and (name, fn) not in _HANDLERS:
                lst.remove(fn)
    for name, fn in _HANDLERS:
        lst = getattr(bpy.app.handlers, name)
        if fn not in lst:
            lst.append(fn)
    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=1.0, persistent=True)


def unregister():
    for name, fn in _HANDLERS:
        lst = getattr(bpy.app.handlers, name)
        if fn in lst:
            lst.remove(fn)
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    invalidate()
