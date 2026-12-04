# Blender R5 Map Loader 0.29.0

Loads R5Reloaded, R5Flowstate (s21/s30) and Apex Legends map exports into Blender.

##  B3D version and hardware spec recommendations
Br5ML is working on every versions of B3D from 4.2 to the latest 5.3 release including LTS versions.
Keep in min that this add-on require a high end device : loading full `.mprt` is around **450 000 props** and **2 000 000 triangles**, 
so it takes a lot of computing ressource. Having the _RECOMMENDED_ system specs is a must have.


System Requirements | MINIMUM | RECOMMENDED
--- | --- | ---
VRAM | 6 GB | 16 GB
RAM | 32 GB | 64 GB
CPU | 6 cores | 10 cores

<ins> **For RTX users ONLY:** </ins>\
I recommend using the latest 5.3 version since they integrates DLSS 4.5 Ray Reconstruction as a new denoiser.
This will help your pc to load and move in the viewport rendered scene so much faster and smoother than
using OptiX or OID (it's more efficient if you're working on huge scene like full Apex maps).
> [!CAUTION]
> B3D DLSS 4.5 require to use the latest 621.40 NVIDIA Driver release.\
> DO NOT USE ANY PRE 621.40 VERSION\
> They have an excessive SSD-writing bug that can damage your SSD.

## Install
Blender > Edit > Preferences > Get Extensions > ▾ (top right) > **Install from Disk…** >
`Blender-R5-Map-Loader-0.27.0.zip`.
Uninstall the previous version first, **restart Blender**, then import the map into an empty file.
The panels are in 3D View > Sidebar (N) > **R5 Map Loader**. The importer is also in File > Import.
While a map loads, a progress bar shows the current step in Blender's status bar.

## Load a map
Use **r5mex** (coming soon...) or [Legion+](https://github.com/r-ex/LegionPlus) and export the map in `.mprt` format.

> [!WARNING]
Using Legion+ is not a good idea since the tool is deprecated.\
This can result in missing files and broken map import.

```
mp_rr_desertlands_hu/
  mp_rr_desertlands_hu_LOD0.mprt     <- static prop placements (pick this file)
  mp_rr_desertlands_hu_LOD0.cast     <- map geometry (loaded automatically)
  mp_rr_desertlands_hu_skybox.mprt   <- 3D skybox (loaded automatically)
  _images/                           <- geometry textures
  _models/<model>/<model>_LOD0.cast
  entities/                          <- doors, loot bins, ziplines, POIs, rotators, lights
```
- **Replace the loaded map**: the button under *Import* (or the option in the file browser) removes the map
  already in the file before importing the new one. Sky and render settings are kept; Ctrl+Z brings it back.
- **One POI only**: after selecting the `.mprt`, pick a POI in *Import only one POI* (file browser sidebar, N).
  Only the props and the map geometry inside it are imported (*Radius x* enlarges the area).
- Models not found in `_models` (*missing*) and model files that could not be read (*import failed*) are listed
  in the Blender text `APX_missing_models`. Exports with paths longer than 259 characters load too.
- The *Models* field accepts several folders separated by `;`.
- Materials exported without textures take them by name from the other exports next to this one
  (*Textures from other exports*, Map > Import settings > Materials & textures): keep your exports side by side (`maps-export-main/<season>/<map>`).
  Retail terrain layers get theirs from the blend materials of the same export.
- Legion+ / RSX exports also load (without entities, vertex colours or skybox).
- ReMap maps (`.nut`): pick the `.nut` in the same importer, with a *Models* folder holding their props. Import the
  base map first to see both together.

> [!TIP]
> - Use **Geometry Nodes** instancing for a full map; *Empties* only for *Import an area only*.
> - For fast navigation, use Solid mode with *Color: Texture*.
> - Decals are invisible in Solid mode: they only show in Material Preview / Rendered.
> - The add-on turns on *Render > Lock Interface*: it keeps animation renders of big maps stable.
> - The 3D skybox is a backdrop, as in game: it casts no shadow and blocks no light, and its sky dome is drawn
  unlit. The map is lit by the sun and the world (*Sky* panel).
> - The skybox gets the map's own skybox fog (sky_camera: 50% night blue on E-District), so the far scenery
  fades into the sky as in game. *Sky > Skybox fog* changes it live (0 = none). In Solid mode, the skybox
  cards faded by their vertex alpha (moving clouds, traffic) are hidden instead of showing as opaque panels.
> - *In-game lighting* (Import, on by default) lights the map like the game: a lamp for every `light` /
  `light_spot` entity (15,700 on E-District: neons, street lamps, windows) with the game's colour, brightness,
  range and cone, the sun or moon and the ambient sky light of `light_environment`, and the map's fog with
  the lamps glowing in it. The *In-game lighting* panel switches the lamps, the sky light and the fog on and
  off separately. Only the brightest lamps cast shadows (*Lamps with shadows*, 48 by default): thousands of
  shadowed lamps crash the GPU in EEVEE.
> - Window glass (`ts_window`, `*_glass*`) is see-through with reflections at grazing angles; glass named
  `_opaque` stays opaque, as in game.
> - Scale: 1 game unit = 0.0254 m.

## Supported maps

Map (+alt versions) | Geometry | Props | Textures | Skybox | Lights | Atmospheric | Movers and Animations | Effects
--- | --- | --- | --- | --- | --- | --- | --- | ---
`mp_rr_district` | 🟢 | 🟢 | 🟢 | 🟡 | 🟡 | 🟡 | 🟢 | 🟢
`mp_rr_district_mu1` / `_night ; _uh` | 🟢 | 🟡 | 🟡 | 🟢 | 🟡 | 🟡 | 🟢 | 🟢
`mp_rr_olympus_mu3` `_uh ; _uh_snapback ; _uh_winter` | 🟢 | 🟢 | 🟡 | 🟢 | 🟡 | 🟡 | 🟢 | 🟡
`mp_rr_canyonlands_staging` | 🟢 | 🟢 | 🟡 | 🟢 | 🟡 | 🟡 | 🟢 | 🟡
`mp_rr_canyonlands_staging_mu1` | 🟢 | 🟢 | 🟡 | 🟢 | 🟡 | 🟡 | 🟢 | 🟡
`mp_rr_desertlands_64k_x_64k` / `_mv ; _nx ; _tt` | 🟢 | 🟢 | 🟢 | 🟡 | 🟡 | 🟡 | 🟣 | 🟡
`mp_rr_desertlands_holiday` | 🟢 | 🟢 | 🟢 | 🟣 | 🟣 | 🟣 | 🟣 | 🟣
`mp_rr_desertlands_mu1` `_tt` | 🟢 | 🟢 | 🟢 | 🟣 | 🟣 | 🟣 | 🟣 | 🟣
`mp_rr_desertlands_mu2` | 🟢 | 🟢 | 🟢 | 🟣 | 🟣 | 🟣 | 🟣 | 🟣
`mp_rr_desertlands_mu5` | 🟢 | 🟢 | 🟢 | 🟣 | 🟣 | 🟣 | 🟡 | 🟣
`mp_rr_divided_moon_mu1` / `_uh` | 🟡 | 🟢 | 🟢 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡
`mp_rr_canyonlands_mu1` / `_night` | 🟡 | 🟡 | 🟡 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴
`mp_rr_canyonlands_mu2` / `_tt` | 🟡 | 🟡 | 🟡 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴
`mp_rr_tropic_island_mu2` / `_hopscotch ; _landscape` | 🟡 | 🟡 | 🟡 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴
`mp_rr_canyonlands_hu_avt` | 🟡 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴 | 🔴


🔴 not working\
🟡 work in progress\
🟢 working\
🟣 coming soon 
