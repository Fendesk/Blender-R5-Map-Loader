"""Progress bar of the map import.

Blender does not redraw while an operator runs, so the import refreshes the progress itself: a bar + text in
Blender's status bar, and the EX window when it is open. Every object the import adds tags the 3D views for a
redraw, so a refresh also redraws them and evaluates the scene being built (~0.6 s on a full map): the refreshes
are spaced by 10x their own duration (at least 0.5 s), which keeps them under ~10% of the import time.
"""
import sys
import time

import bpy

STATE = {"depth": 0, "title": "", "text": "", "frac": 0.0, "span": (0.0, 1.0), "t0": 0.0, "t_draw": 0.0, "cost": 0.0,
         "t_alive": 0.0}
INTERVAL = 0.5          # shortest time between two refreshes (s)
ALIVE_EVERY = 1.0       # Windows: tell the system Blender is alive at least this often (s)
MAX_SHARE = 0.1         # a refresh waits 1 / MAX_SHARE times its own duration: at most ~10% of the import time


def active():
    return STATE["depth"] > 0


def begin(title):
    STATE["depth"] += 1
    if STATE["depth"] == 1:
        STATE.update(title=title, text="Starting", frac=0.0, span=(0.0, 1.0), t0=time.monotonic(), t_draw=0.0,
                     cost=0.0)
        _overlay_add()
        _refresh(force=True)


def stage(text, start, end):
    """A part of the work, from `start` to `end` of the whole bar (0..1)."""
    if not active():
        return
    STATE["span"] = (start, end)
    STATE["text"] = text
    STATE["frac"] = max(STATE["frac"], start)
    print(f"[R5] {text}")
    keep_alive(force=True)
    _refresh(force=True)


def update(f, text=None):
    """f: 0..1 inside the current stage."""
    if not active():
        return
    s, e = STATE["span"]
    STATE["frac"] = max(STATE["frac"], s + (e - s) * min(max(f, 0.0), 1.0))
    if text is not None:
        STATE["text"] = text
    _refresh()
    keep_alive()


def end():
    if STATE["depth"] == 0:
        return
    STATE["depth"] -= 1
    if STATE["depth"] == 0:
        STATE["frac"] = 1.0
        _overlay_remove()
        for win in bpy.context.window_manager.windows:
            _status_text(win, None)
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()


def label():
    el = time.monotonic() - STATE["t0"]
    return f"{STATE['text']}  ·  {100 * STATE['frac']:.0f}%  ·  {el:.0f}s"


# --------------------------------------------------------------------------
def _status_text(win, text):
    """The status bar is a global area (not in screen.areas): setting its text is what makes it redraw."""
    try:
        with bpy.context.temp_override(window=win):
            win.workspace.status_text_set(text)
    except Exception:  # noqa: BLE001
        pass


def _refresh(force=False):
    if bpy.app.background:
        return
    now = time.monotonic()
    if not force and now - STATE["t_draw"] < max(INTERVAL, STATE["cost"] / MAX_SHARE):
        return
    try:
        wm = bpy.context.window_manager
        target = None           # a region away from the 3D views, for the context of the redraw
        for win in wm.windows:
            areas = win.screen.areas
            if any(a.type == "VIEW_3D" for a in areas):
                _status_text(win, f"{STATE['title']}  ▸  {label()}")
            for area in areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()                # the loading panel in the middle of the view
                    continue
                for reg in area.regions:
                    if area.type == "TEXT_EDITOR" and reg.type == "WINDOW":
                        reg.tag_redraw()            # the EX window
                        target = (win, area, reg)
                    elif target is None and reg.type == "HEADER":
                        target = (win, area, reg)
        if target is not None:
            win, area, reg = target
            with bpy.context.temp_override(window=win, area=area, region=reg):
                # draws the tagged regions only (status bar, EX window), then swaps the windows
                bpy.ops.wm.redraw_timer(type="DRAW_SWAP", iterations=1)
        # every object the import adds also tags the 3D views: they are drawn too (and the scene evaluated)
        STATE["t_draw"] = time.monotonic()
        STATE["cost"] = STATE["t_draw"] - now
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] progress: {exc}")


# --------------------------------------------------------------------------
# Loading panel in the middle of the 3D views
# --------------------------------------------------------------------------
_OVERLAY = []


def _overlay_add():
    if bpy.app.background or _OVERLAY:
        return
    try:
        _OVERLAY.append(bpy.types.SpaceView3D.draw_handler_add(_draw_overlay, (), "WINDOW", "POST_PIXEL"))
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] progress panel: {exc}")


def _overlay_remove():
    while _OVERLAY:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_OVERLAY.pop(), "WINDOW")
        except Exception:  # noqa: BLE001
            pass


def _fit(blf, font, text, width):
    if blf.dimensions(font, text)[0] <= width:
        return text
    while text and blf.dimensions(font, text + "…")[0] > width:
        text = text[:-1]
    return text + "…"


def _draw_overlay():
    if not active():
        return
    try:
        import blf
        import gpu
        from gpu_extras.batch import batch_for_shader
        region = bpy.context.region
        ui = bpy.context.preferences.system.ui_scale
        w, h = region.width, region.height
        pw = min(560 * ui, w - 40 * ui)
        ph = 104 * ui
        if pw < 120 * ui or h < ph + 20 * ui:
            return
        x0, y0 = (w - pw) / 2, (h - ph) / 2
        sh = gpu.shader.from_builtin("UNIFORM_COLOR")

        def rect(x, y, rw, rh, col):
            b = batch_for_shader(sh, "TRIS", {"pos": [(x, y), (x + rw, y), (x + rw, y + rh), (x, y + rh)]},
                                 indices=[(0, 1, 2), (0, 2, 3)])
            sh.bind()
            sh.uniform_float("color", col)
            b.draw(sh)
        gpu.state.blend_set("ALPHA")
        rect(x0, y0, pw, ph, (0.07, 0.07, 0.08, 0.9))
        pad = 20 * ui
        bx, by, bw, bh = x0 + pad, y0 + 26 * ui, pw - 2 * pad, 12 * ui
        rect(bx, by, bw, bh, (0.22, 0.22, 0.25, 1.0))
        rect(bx, by, bw * min(max(STATE["frac"], 0.0), 1.0), bh, (0.28, 0.56, 0.96, 1.0))
        gpu.state.blend_set("NONE")
        font = 0
        blf.color(font, 1.0, 1.0, 1.0, 1.0)
        blf.size(font, 17 * ui)
        blf.position(font, bx, y0 + ph - 32 * ui, 0)
        blf.draw(font, _fit(blf, font, STATE["title"] or "Loading the map", bw))
        blf.size(font, 13 * ui)
        blf.color(font, 0.8, 0.8, 0.82, 1.0)
        right = f"{100 * STATE['frac']:.0f}%  ·  {time.monotonic() - STATE['t0']:.0f} s"
        rw = blf.dimensions(font, right)[0]
        blf.position(font, bx, y0 + ph - 56 * ui, 0)
        blf.draw(font, _fit(blf, font, STATE["text"], bw - rw - 16 * ui))
        blf.position(font, bx + bw - rw, y0 + ph - 56 * ui, 0)
        blf.draw(font, right)
    except Exception as exc:  # noqa: BLE001
        print(f"[R5] progress panel: {exc}")
        _overlay_remove()


def _status_bar(self, context):
    if not active():
        return
    row = self.layout.row(align=True)
    sub = row.row(align=True)
    sub.ui_units_x = 12
    if hasattr(sub, "progress"):            # the step and the time are in the status text next to it
        sub.progress(factor=STATE["frac"], type="BAR", text=f"{100 * STATE['frac']:.0f}%")


def register():
    bpy.types.STATUSBAR_HT_header.prepend(_status_bar)


def unregister():
    _overlay_remove()
    try:
        bpy.types.STATUSBAR_HT_header.remove(_status_bar)
    except Exception:  # noqa: BLE001
        pass
    STATE["depth"] = 0


# --------------------------------------------------------------------------
# Windows "Not responding"
# --------------------------------------------------------------------------
# An import runs in one go on Blender's main thread. Windows considers a program hung when it has not looked at
# its message queue for 5 s: it then replaces the window with a frozen, greyed copy titled "(Not Responding)",
# which also hides the progress bar. PeekMessage with PM_NOREMOVE only looks: the queued clicks and keys stay
# where they are, Blender handles them after the import, as before.
_PEEK = []


def _peek_fn():
    if not _PEEK:
        fn = None
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes
                fn = ctypes.windll.user32.PeekMessageW
                fn.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                               wintypes.UINT]
                fn.restype = wintypes.BOOL
                msg = wintypes.MSG()
                fn = (fn, ctypes.byref(msg))
            except Exception:  # noqa: BLE001
                fn = None
        _PEEK.append(fn)
    return _PEEK[0]


def keep_alive(force=False):
    """Call often during long work: at most once per ALIVE_EVERY seconds it tells Windows Blender is alive."""
    now = time.monotonic()
    if not force and now - STATE["t_alive"] < ALIVE_EVERY:
        return
    STATE["t_alive"] = now
    if bpy.app.background:
        return
    p = _peek_fn()
    if p is not None:
        fn, msg = p
        try:
            fn(msg, None, 0, 0, 0)          # PM_NOREMOVE
        except Exception:  # noqa: BLE001
            pass
