bl_info = {
    "name": "Blender R5 Map Loader",
    "author": "Fendesk",
    "version": (0, 32, 1),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar (N) > R5 Map Loader  |  File > Import",
    "description": "Loads R5Reloaded / Apex map exports (.mprt, .cast, .ent, .vpk, .nut) with instancing, "
                   "switchable dynamic LODs, off-screen unloading, regions / POIs, sky and Cycles setup",
    "category": "Import-Export",
}
TITLE = f"{bl_info['name']} {'.'.join(str(x) for x in bl_info['version'])}"


import importlib as _importlib  # noqa: E402
import sys as _sys  # noqa: E402

_ORDER = ("importer.progress", "formats.placement", "formats.remap", "formats.castfile", "formats.castwriter", "formats.vpk",
          "importer.library", "instancing.regions", "instancing.gn_instancer",
          "instancing.lod_system", "world.motion", "world.effects", "world.banners", "world.maplights", "importer.outliner",
          "instancing.optimize", "instancing.visibility", "world.sky", "world.cycles_setup", "world.camera",
          "interface.properties", "importer.remap_build", "importer.operators", "interface.ui")
_EXTRA = sorted(k[len(__name__) + 1:] for k in _sys.modules
                if k.startswith(f"{__name__}.") and k.count(".") > __name__.count(".") + 1
                and k[len(__name__) + 1:] not in _ORDER)
for _n in _EXTRA + list(_ORDER):
    _m = _sys.modules.get(f"{__name__}.{_n}")
    if _m is not None:
        try:
            _importlib.reload(_m)
        except Exception as _exc:  # noqa: BLE001
            print(f"[R5] reload {_n}: {_exc}")

import bpy  # noqa: E402

from .formats import placement, castfile, castwriter  # noqa: E402
from .importer import library  # noqa: E402
from .instancing import regions, gn_instancer, lod_system  # noqa: E402
from .world import motion, effects, banners, maplights  # noqa: E402
from .importer import outliner  # noqa: E402
from .instancing import optimize, visibility  # noqa: E402
from .formats import vpk  # noqa: E402
from .world import sky, cycles_setup, camera  # noqa: E402
from .importer import progress  # noqa: E402
from .interface import properties  # noqa: E402
from .importer import operators  # noqa: E402
from .interface import ui  # noqa: E402

_MODULES = (regions, properties, operators, motion, optimize, visibility, sky, cycles_setup, camera, progress, ui,
            lod_system, effects, banners, outliner, maplights)


def register():
    for m in _MODULES:
        m.register()


def _force_unregister(m):
    for c in reversed(getattr(m, "CLASSES", ())):
        if getattr(c, "is_registered", False):
            try:
                bpy.utils.unregister_class(c)
            except Exception:  # noqa: BLE001
                pass


def unregister():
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
