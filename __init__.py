bl_info = {
    "name": "Blender R5 Map Loader",
    "author": "Fendesk",
    "version": (0, 25, 1),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar (N) > R5 Map Loader  |  File > Import",
    "description": "Loads R5Reloaded / Apex map exports (.mprt, .cast, .ent, .vpk, .nut) with instancing, "
                   "switchable dynamic LODs, off-screen unloading, regions / POIs, sky and Cycles setup",
    "category": "Import-Export",
}

# Layout of the add-on:
#   formats/     readers / writers of the export files (.cast, .mprt, .ent, .nut, VPK)
#   importer/    the map import (operators), the model library, the progress bar, the Outliner
#   instancing/  Geometry Nodes instancers, LODs and culling, regions / POIs, visibility, optimisation
#   world/       sky and fog, city lights, effects and water, movers, banners, camera, Cycles setup
#   interface/   the settings (scene properties) and the sidebar panels

# Installing a new version over a loaded one (or Reload Scripts) can leave the OLD submodules in sys.modules:
# "from . import x" would then mix old and new code (e.g. old settings without the new properties).
# Reload every submodule already imported, dependencies first.
import importlib as _importlib  # noqa: E402
import sys as _sys  # noqa: E402

_ORDER = ("importer.progress", "formats.placement", "formats.castfile", "formats.castwriter", "formats.vpk",
          "importer.library", "world.lights", "instancing.regions", "instancing.gn_instancer",
          "instancing.lod_system", "world.motion", "world.effects", "world.banners", "importer.outliner",
          "instancing.optimize", "instancing.visibility", "world.sky", "world.cycles_setup", "world.camera",
          "interface.properties", "importer.operators", "interface.ui")
for _n in _ORDER:
    _m = _sys.modules.get(f"{__name__}.{_n}")
    if _m is not None:
        try:
            _importlib.reload(_m)
        except Exception as _exc:  # noqa: BLE001
            print(f"[R5] reload {_n}: {_exc}")

import bpy  # noqa: E402

# (same order as before the sub-packages: some modules import others while they load)
from .formats import placement, castfile, castwriter  # noqa: E402
from .importer import library  # noqa: E402
from .world import lights  # noqa: E402
from .instancing import regions, gn_instancer, lod_system  # noqa: E402
from .world import motion, effects, banners  # noqa: E402
from .importer import outliner  # noqa: E402
from .instancing import optimize, visibility  # noqa: E402
from .formats import vpk  # noqa: E402
from .world import sky, cycles_setup, camera  # noqa: E402
from .importer import progress  # noqa: E402
from .interface import properties  # noqa: E402
from .importer import operators  # noqa: E402
from .interface import ui  # noqa: E402

# regions first: its POI type is used by the settings (properties also registers the light type of lights.py).
_MODULES = (regions, properties, operators, motion, optimize, visibility, sky, cycles_setup, camera, progress, ui, lights,
            lod_system, effects, banners, outliner)


def register():
    for m in _MODULES:
        m.register()


def _force_unregister(m):
    """Fallback when a module's unregister() failed halfway: drop whatever is still registered."""
    for c in reversed(getattr(m, "CLASSES", ())):
        if getattr(c, "is_registered", False):
            try:
                bpy.utils.unregister_class(c)
            except Exception:  # noqa: BLE001
                pass


def unregister():
    # Never raise here: Blender aborts the uninstall / disable when unregister() fails.
    for m in reversed(_MODULES):
        try:
            m.unregister()
        except Exception as exc:  # noqa: BLE001
            print(f"[R5] unregister {m.__name__}: {exc}")
            _force_unregister(m)
    if hasattr(bpy.types.Scene, "r5_settings"):
        try:
            del bpy.types.Scene.r5_settings
        except Exception:  # noqa: BLE001
            pass
