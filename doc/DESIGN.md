# Render OSM: design document

State of version 0.4.1 (November 2026). This document explains how
the application is built and why: the GUI stack, the libraries, the data pipeline, the renderer and
its artistic effects, persistence, and where the CPU time goes. It is meant for anyone changing the
code. File references are relative to the repository root.

**Contents**

1. [Overview](#1-overview)
2. [GUI framework: Dear ImGui, imgui-bundle and Dear PyGui](#2-gui-framework-dear-imgui-imgui-bundle-and-dear-pygui)
3. [Libraries and external services](#3-libraries-and-external-services)
4. [What runs natively and what runs in Python](#4-what-runs-natively-and-what-runs-in-python)
5. [OSM data pipeline](#5-osm-data-pipeline)
6. [Rendering](#6-rendering)
7. [Style system and artistic effects](#7-style-system-and-artistic-effects)
8. [GUI implementation and controls](#8-gui-implementation-and-controls)
9. [Projects and persistence](#9-projects-and-persistence)
10. [Performance](#10-performance)
11. [Testing and verification](#11-testing-and-verification)
12. [Known limitations and future work](#12-known-limitations-and-future-work)

---

## 1. Overview

Render OSM loads OpenStreetMap (OSM) data for a rectangular region and renders it as a raster image
in one of several styles, from a clean technical map to watercolor or an antique engraving. A desktop
GUI lets you choose the region, the feature layers and the style, shows the result with smooth
pan and zoom, saves projects and exports print-resolution images.

Design goals, in priority order:

1. **The GUI never stutters.** Rendering, parsing and downloads all run off the GUI thread, and
   heavy CPU work runs in separate processes.
2. **Artistic quality.** Anti-aliased vector drawing (skia), real typography and raster effects (numpy, OpenCV).
3. **Offline first.** Local `.osm.pbf` extracts are the primary data source and everything is cached.
   The public Overpass API is a fallback.
4. **Reproducible projects.** A project stores everything needed to re-render the same map.
5. **Previews look like the final output.** All sizes scale with the image, so a 50 % preview is a
   faithful miniature of the export.

### 1.1 Module map

| Module | Responsibility |
|---|---|
| [`main.py`](../main.py) | Entry point: GUI, or `main.py render …` for the CLI |
| [`config.py`](../config.py) | App name and version, per-platform folders, `AppSettings` |
| [`geo.py`](../geo.py) | Web Mercator projection, `Region`, `MapFrame` (lon/lat to pixels) |
| [`engine.py`](../engine.py) | Render worker process and its client (queues, shared memory) |
| [`project.py`](../project.py) | Project model, save/load, size and region presets |
| [`cli.py`](../cli.py) | Headless rendering |
| [`osm/layers.py`](../osm/layers.py) | Layer catalogue, fetch groups, Overpass selectors, tag classification |
| [`osm/overpass.py`](../osm/overpass.py) | Overpass client: queries, retries, per-group disk cache |
| [`osm/pbf.py`](../osm/pbf.py) | Extraction from local `.osm.pbf` files (pyosmium) |
| [`osm/duck.py`](../osm/duck.py) | Optional DuckDB index of local `.osm.pbf` files: built once, ~1 s per area |
| [`osm/bundle.py`](../osm/bundle.py) | Project data bundles: cropped, gzipped copies of the cache in the project folder |
| [`osm/cache_info.py`](../osm/cache_info.py) | Cache scan: downloaded areas, sizes, stale files (Cache tab) |
| [`osm/parse.py`](../osm/parse.py) | Overpass-style JSON to numpy layers, multipolygon assembly |
| [`render/style.py`](../render/style.py) | Style parameter schema, presets, colors, user styles |
| [`render/layout.py`](../render/layout.py) | Page layout (margins, title band), shared by GUI and renderer |
| [`render/pathutil.py`](../render/pathutil.py) | Projection, simplification, culling, numpy to skia path |
| [`render/paint.py`](../render/paint.py) | Color and paint helpers |
| [`render/renderer.py`](../render/renderer.py) | Render pipeline: areas, water, buildings, points, orchestration |
| [`render/transport.py`](../render/transport.py) | Roads and railways (mixin of `Renderer`) |
| [`render/sea.py`](../render/sea.py) | Sea polygons from coastlines |
| [`render/labels.py`](../render/labels.py) | Label placement and text layout |
| [`render/frames.py`](../render/frames.py) | Coordinate grid and frames |
| [`render/typefaces.py`](../render/typefaces.py) | Bundled fonts (render/fonts/, SIL OFL): family → files |
| [`render/overlays.py`](../render/overlays.py) | Compass, scale bar, titles, attribution |
| [`render/fx.py`](../render/fx.py) | Noise, watercolor, waterlines, patterns, finishing pass |
| [`gui/app.py`](../gui/app.py) | Application state, render scheduling, styles, projects |
| [`gui/window.py`](../gui/window.py) | Window: toolbar, HUD, menus, status bar, dock layout, runner |
| [`gui/map_view.py`](../gui/map_view.py) | Zoomable, scrollable view of the rendered image |
| [`gui/region_picker.py`](../gui/region_picker.py) | Slippy map with the editable region rectangle |
| [`gui/services.py`](../gui/services.py) | Data loading, place search, tile loading (background) |
| [`gui/texture.py`](../gui/texture.py) | numpy to OpenGL textures |
| [`gui/panels/`](../gui/panels/) | Region, Layers, Style, Output, Projects and Cache panels |

Modules are top-level (flat layout) and run from the repository root; sub-packages use relative
imports internally and absolute imports (`from render import style`) across packages.

### 1.2 Processes and threads

```mermaid
flowchart LR
  subgraph GUI["GUI process"]
    MT["Main thread<br/>Dear ImGui frame loop<br/>(GLFW + OpenGL)"]
    DL["data-loader thread<br/>DataManager"]
    TP["tile threads (2)<br/>TileManager"]
    NS["search thread<br/>Nominatim"]
    LS["engine-listener thread"]
  end
  ENG["render-engine process<br/>parse + render (skia, numpy, OpenCV)"]
  PBF["PBF extraction process<br/>(pyosmium), per area"]
  CACHE[("Disk cache<br/>overpass/*.json, *.pkl, tiles")]
  OVP(("Overpass API"))
  NOM(("Nominatim"))
  TIL(("Tile servers"))

  MT -- "render command (Queue)" --> ENG
  ENG -- "progress / stats / image name (Queue)" --> LS
  ENG -. "RGBA image (shared memory)" .-> LS
  LS -- "events (queue.Queue)" --> MT
  MT -- "request(bbox, groups)" --> DL
  DL -- spawn --> PBF
  DL -- HTTP --> OVP
  DL --> CACHE
  PBF --> CACHE
  ENG -- "reads" --> CACHE
  TP -- HTTP --> TIL
  TP --> CACHE
  NS -- HTTP --> NOM
```

| Unit | Kind | Why it is separate |
|---|---|---|
| Main thread | thread | Dear ImGui must run on the thread that owns the OpenGL context. Python GUI code costs about 0.8 ms per frame ([§10.4](#104-gui-frame-cost)) |
| Render engine | **process** (`multiprocessing`, spawn) | skia-python keeps the GIL while it draws. In a thread, a 1–2 s render would freeze the GUI ([§4](#4-what-runs-natively-and-what-runs-in-python)) |
| PBF extraction | **process**, one per extraction | Iterates millions of OSM objects in Python for about 60 s |
| data-loader | thread | Network I/O (releases the GIL), cache lookups, supervises the PBF process |
| tile threads | thread pool (2) | Download and decode map tiles; 2 workers per the OSM tile policy |
| search | thread | One Nominatim request at a time |
| engine-listener | thread | Blocks on the engine's result queue and copies images out of shared memory |

---

## 2. GUI framework: Dear ImGui, imgui-bundle and Dear PyGui

### 2.1 Dear ImGui

[Dear ImGui](https://github.com/ocornut/imgui) (Omar Cornut) is a C++ **immediate-mode** GUI
library. There are no widget objects: every frame the application calls functions such as
`Button("Render")` or `SliderFloat(...)`, which draw the widget and return its interaction result in
the same call. The library keeps only a small amount of state (window positions, open tree nodes,
active items) keyed by hashed IDs. This makes UIs whose structure depends on data very simple to
write: the code that draws the UI *is* the UI logic.

**Docking** (dragging windows into tabbed or split dock nodes) and **multi-viewports** are developed
on the long-lived `docking` branch of the Dear ImGui repository. It is kept in sync with `master` and
is what most applications, including this one, use. Dear ImGui also ships `ShowDemoWindow()`, the
canonical interactive demo of every widget, reachable here via *Help → Dear ImGui Demo*.

### 2.2 imgui-bundle

[imgui-bundle](https://github.com/pthom/imgui_bundle) by Pascal Thomet (`pthom`) packages Dear ImGui
(docking branch) with a curated set of add-ons and gives them Python bindings that follow the C++ API
closely (`imgui.button(...)`, `imgui.slider_float(...)`). Version 1.93 is used here.

* **Bindings:** generated with pthom's binding generator *litgen* (the `.pyi` stubs carry
  `litgen_stub` markers) on top of **nanobind**. The C++ API maps nearly one-to-one, so ImGui's
  C++ documentation applies directly.
* **Hello ImGui:** an application framework included in the bundle. This app uses it for the
  runner (window, GLFW, OpenGL 3 backend), **programmatic docking layouts** (`DockingParams`,
  `DockingSplit`, `DockableWindow`), menu and status bars, the View menu (windows, layouts,
  themes), ini persistence of window geometry and layout, icon fonts (FontAwesome 6), FPS idling and
  `final_app_window_screenshot()` (used for automated GUI screenshots).
* **ImmApp:** starts Hello ImGui with add-ons. Here it is `immapp.run(runner_params,
  AddOnsParams(with_implot=True))` so that the ImPlot demo is available.
* **Other add-ons** (ImPlot, ImPlot3D, imgui-node-editor, ImGuizmo, ImmVision, imgui_md,
  portable-file-dialogs, …). Only ImPlot (demo) and **portable-file-dialogs** (native
  open/save/folder dialogs, polled asynchronously) are used.
* **Version notes (1.93):** `GetContentRegionMax()` no longer exists (use `get_content_region_avail()`),
  `ImDrawList.add_rect(p0, p1, col, rounding, thickness)` takes rounding before thickness, and the
  backend enum is `RendererBackendType.open_gl3`. Textures are passed as `imgui.ImTextureRef(gl_texture_id)`.

### 2.3 Comparison with Dear PyGui

[Dear PyGui](https://github.com/hoffstadt/DearPyGui) (DPG, Jonathan Hoffstadt) is also built on
Dear ImGui, but wraps it in a different programming model. The facts below were checked against
DPG 2.3.1.

| Aspect | imgui-bundle | Dear PyGui 2.3 |
|---|---|---|
| Programming model | Immediate mode, the Dear ImGui API itself | **Retained mode**: create items once (`add_window`, `add_slider_float`, … – 177 `add_*` functions), then mutate them (`configure_item`, `set_value`) and react in callbacks |
| API fidelity | Almost 1:1 with C++ ImGui, incl. `imgui.internal` | DPG's own API; ImGui internals are not exposed |
| Docking | Full docking branch, plus Hello ImGui's **code-defined layouts** (splits, ratios, which window goes where, several named layouts, "restore layout") | `configure_app(docking=True, docking_space=True)`; the layout is only persisted through an init file (`init_file`, `load_init_file`); there is no API to build a dock layout in code |
| Demos | `imgui.show_demo_window()`, `implot.show_demo_window()`, plus a large bundle demo | DPG's own demo (`dearpygui.demo.show_demo()`) **and** `show_imgui_demo()` / `show_implot_demo()` |
| Custom drawing | `ImDrawList` per window (lines, images with UVs, clipping), direct `ImGuiIO` access (e.g. `mouse_wheel_h` for horizontal trackpad scrolling) | Drawing items (`draw_line`, `draw_image`, …) in a drawlist item; input through handler registries and callbacks |
| Textures | Any GL texture id via `ImTextureRef`; we upload `uint8` RGBA with mipmaps via PyOpenGL | Texture registry; raw/dynamic textures are float data (`mvFormat_Float_rgba` by default) |
| Extras | Many add-ons (node editor, gizmo, markdown, image inspector, file dialogs) | Plots (ImPlot) and node editor built in |

**Why imgui-bundle for this app:** the map view needs custom input handling (horizontal and
vertical trackpad deltas, modifier-dependent zoom, drag) and custom drawing (textured quads with
exact UVs, HUD overlays). The window needs a docking layout that is defined in code and restorable.
Both are natural in immediate mode with the raw Dear ImGui API and Hello ImGui. Uploading large
`uint8` images to our own mipmapped GL textures also avoids float32 texture data, which would be four
times larger (a 3000×2250 RGBA image is 27 MB as `uint8` and 108 MB as `float32`). DPG remains a
good choice for form-like tools where a retained widget tree is convenient.

---

## 3. Libraries and external services

| Library | Version | Role | Why chosen (alternatives considered) |
|---|---|---|---|
| **imgui-bundle** | 1.93.0 | GUI, docking, menus, dialogs, demos | See [§2](#2-gui-framework-dear-imgui-imgui-bundle-and-dear-pygui) |
| **PyOpenGL** | 3.1.10 | Create and update GL textures, mipmaps, filters | Direct control over texture format, mipmaps (smooth zoom-out) and filtering. The bundle's `immvision.GlTexture` would have been an alternative |
| **skia-python** | 144.1 | All vector drawing: paths, strokes, dashes, path effects, shaders, text, image filters, blend modes | Highest-quality anti-aliasing, real typography with system fonts, `DiscretePathEffect` (hand-drawn wobble), `Path1DPathEffect` (rail ties), `RSXform` text, blur filters and `kMultiply`/`kPlus` blending. Alternatives: pycairo (no path effects such as jitter or stamped dashes), PIL `ImageDraw` (no anti-aliased thick lines), matplotlib (slow for this volume, chart-oriented), OpenCV drawing (no proper joins, alpha blending or typography) |
| **numpy** | 2.5 | Geometry arrays, all raster math | Vectorized projection, culling and simplification; effects as array math |
| **OpenCV** (headless) | 5.0 | Gaussian blur, `remap` (displacement), distance transform, connected components, contours, polygon fill, image codecs | Fast C++ image operations that release the GIL; headless wheels have no GUI dependencies |
| **Pillow** | 13.0 | Save exports with DPI metadata (PNG/JPEG/TIFF) | Writes DPI metadata; OpenCV `imwrite` does not |
| **requests** | 2.34 | HTTP for Overpass, Nominatim and tiles (streaming, retries) | Simple streaming downloads with progress |
| **osmium** (pyosmium) | 4.3.2 | Read `.osm.pbf` with node locations and C++ tag filters | The reference OSM library (libosmium) with prebuilt wheels; **optional** |
| **duckdb** + spatial extension | 2.0.0 | Optional index of `.osm.pbf` files (`ST_ReadOSM`, SQL area queries) | Reads PBF on all cores (~1 s for 24.7 M objects); after a one-time import an area is a range query instead of a full scan. **Optional** (Cache panel); falls back to pyosmium |
| stdlib `multiprocessing` | – | Engine and PBF processes (spawn), `Queue`, `Value`, `shared_memory` | Process isolation from the GIL; shared memory avoids pickling large images |
| stdlib `threading`, `concurrent.futures` | – | Background I/O | I/O releases the GIL |

**Fonts** are not a library dependency: nine SIL Open Font License families from Google Fonts are
bundled in [`render/fonts/`](../render/fonts/) (§6.6).

Not used, on purpose: shapely/GEOS (geometry is never needed as objects; numpy arrays plus skia
paths are faster), orjson (optional; `osm/parse.py` uses it when installed).

**External services**

| Service | Used for | Policy compliance in the app |
|---|---|---|
| [Overpass API](https://wiki.openstreetmap.org/wiki/Overpass_API) | OSM data fallback | Only enabled groups, one combined query, cached; no `maxsize`, 120 s timeout; 30 s pause after HTTP 429; exponential backoff on 502/503/504; fallback servers. See README "Data sources" |
| [Geofabrik downloads](https://download.geofabrik.de) | `.osm.pbf` extracts (manual download) | No automatic downloads |
| [Nominatim](https://operations.osmfoundation.org/policies/nominatim/) | Place search; reverse geocoding for automatic region names | Searches only on request; one reverse lookup after the region has rested for 1.2 s, cached per position; ≥ 1.1 s between requests; identifying User-Agent |
| [OSM tiles](https://operations.osmfoundation.org/policies/tiles/) / CARTO | Region picker background | Visible tiles only, 2 parallel downloads, disk cache for 30 days, attribution shown |

All HTTP requests send `User-Agent: RenderOSM/<version> (artistic OpenStreetMap renderer; python-requests)`.

---

## 4. What runs natively and what runs in Python

| Area | Native (C/C++) | Python |
|---|---|---|
| GUI | Dear ImGui layout, widgets, draw lists, GLFW events, OpenGL rendering, docking | Per-frame calls that describe the UI (≈0.8 ms/frame), state logic |
| Map display | GPU: the rendered image is one textured quad; pan and zoom only change its screen rectangle | Zoom and scroll math |
| Rasterization | skia: path filling and stroking, path effects, text shaping and rasterization, shaders, blur | Orchestration, paint setup, per-symbol loops (trees, POI dots) |
| Geometry preparation | numpy: projection, simplification, culling, gathering; skia: path deserialization | Building index arrays and headers (vectorized) |
| Raster effects | numpy ufuncs, OpenCV (blur, remap, distance transform, contours) | Composition of the steps |
| Labels | skia: text measurement, `TextBlob` from `RSXform`s | **Placement logic: merging street segments, glyph layout along lines, collision grid** |
| Data parsing | `json` C decoder (or orjson), pickle | Per-element conversion of JSON dicts to arrays, ring assembly |
| PBF extraction | libosmium: decoding, node-location index, tag filters | Per-object bbox tests and tag dicts for the objects that pass the filters |

**The GIL decision.** In a test, a Python thread incrementing a counter made almost no progress
while another thread was inside a single 2 s skia `drawPath` call. skia-python (pybind11) does not
release the GIL during draw calls. Rendering therefore
runs in its own process; the GUI process stays responsive at the display refresh rate (120 FPS
measured) during renders.

---

## 5. OSM data pipeline

### 5.1 Layers, groups and classification

[`osm/layers.py`](../osm/layers.py) defines about 30 user-facing **layers** (`LayerDef`: key, label,
category, fetch groups, geometry kind, default on/off). Layers are fetched in **groups**, one
Overpass query or cache file each:

| Group | Contains |
|---|---|
| `water` | `natural=water`, `waterway=riverbank/dock/basin`, `landuse=reservoir/basin` areas; river/canal/stream lines; `natural=coastline` |
| `areas` | parks, sports, forest, grass, farmland, wetland, sand, cemetery, land use, parking, piers (`AREA_RULES`) |
| `buildings` | everything with `building=*` |
| `roads` | `highway=*` classes (`HIGHWAY_CLASS` maps them to 6 road layers), pedestrian areas |
| `rail` | `railway=rail/subway/tram/light_rail/…` |
| `trees`, `traffic`, `transit`, `pois`, `places` | point features and place names |

`groups_for_layers()` turns the enabled layers into the groups to load, so disabling buildings
avoids downloading the largest group. Classifier functions (`classify_area`, `classify_road`, …)
map an element's tags to `(layer, class)`, e.g. `highway=primary_link` becomes `("roads_major", "primary")`.
`matches_group()` mirrors the Overpass selectors in Python so that one combined download can be
split into per-group cache files.

### 5.2 Overpass client and cache

[`osm/overpass.py`](../osm/overpass.py):

* **Query:** `[out:json][timeout:120];( <selectors with bbox> )->.a; node.a; out qt; way.a; out tags geom qt; rel.a; out geom qt;`.
  `out tags geom` returns ways with tags and inline coordinates but without node id lists, which
  makes responses smaller. Relations come with full member geometry.
* **Combined requests:** all missing groups of a region are fetched in **one** query
  (`download_groups`), then split with `matches_group` into `<group>__<s>_<w>_<n>_<e>.json` files.
  Areas larger than about 30 km² (0.004 deg²) are fetched group by group instead.
* **Cache lookup and difference fetching:** `plan(group, bbox)` treats the cache files of a group as
  *pieces* (their bbox is encoded in the file name). A greedy set cover picks the pieces that cover
  most of the request (skipping pieces more than 40× its size), and `uncovered()` computes what is
  still missing as a few rectangles. The edges of all pieces split the bbox into grid cells, uncovered
  cells are merged into runs per row and identical runs of adjacent rows into rectangles. Only those
  rectangles are downloaded (one combined query per rectangle), so moving a region fetches just the
  newly exposed strips; nudging a 24 km San Francisco region previously re-downloaded ~340 MB.
  The fetch bbox is the visible bbox plus 8 %, snapped outward to a 0.002° grid.
* **Margin gaps are not missing:** `plan(group, bbox, core=region_bbox)` drops uncovered rectangles
  that do not overlap the region itself by more than ~20 m (`_needed`). The margin only completes
  features at the edge; without this rule a slightly changed map aspect (style or output size)
  left a thin uncovered strip in the margin, so every render tried to download it, and each
  download added a thin cached area.
* **Robustness:** streaming to a temporary file with progress callbacks; HTTP 429 means a pause of
  at least 30 s; 502/503/504 trigger exponential backoff (5, 10, 20, 40, 60 s) and then the next
  endpoint; a `remark` with a runtime error at the end of the JSON counts as failure.

### 5.3 Local PBF extraction

[`osm/pbf.py`](../osm/pbf.py) produces the **same cache files** as the Overpass client, so the rest
of the pipeline does not know where the data came from. `extract(path, bbox)` runs in a spawned
process and scans the file in two passes with pyosmium:

1. **Relations pass:** `FileProcessor(path, RELATION)` with a C++ `KeyFilter` on relevant keys;
   collects multipolygon relations that match a group and the ids of their member ways.
2. **Nodes and ways pass:** a `SimpleHandler` with `apply_file(locations=True)` and the key filter
   **enabled only for nodes** (`KeyFilter(...).enable_for(NODE)`). Ways cannot be key-filtered
   because untagged ways can be multipolygon members, so all 3.6 M ways of the Köln file reach
   Python: the per-way work decides the scan time.
   * Nodes inside the bbox that match a group are kept.
   * Ways: integer coordinates (`NodeRef.x/.y`, 1e-7°; an invalid location is 2³¹−1 and falls
     outside every box, so no `valid()` call). All margins are ground distances converted to degrees
     at the area's pole-ward edge (a degree of longitude is 70 km at 51° but 38 km at 70°), so they
     are at least as wide as stated at any latitude. A way of up to 8 nodes (¾ of all ways) is
     rejected when its first and last node lie beyond the same side of the area by 10 km (in the
     Köln file 99.99 % of such ways are under 1.2 km, the longest 11.7 km; a long straight way that
     crosses the area has its ends on opposite sides). Otherwise the **bounding box of sampled
     nodes** (first, middle, last; at least every 4th node of long ways) is compared with the area
     grown by 0.5 km, which also keeps ways that cross or surround the area between samples (the
     earlier point-in-area test missed e.g. a straight 2-node road crossing the area). Member ways'
     coordinates are always stored for step 3, and a multipolygon is kept when the exact extent of
     one of its members touches the area.
3. **Assembly:** relations whose member geometry touches the bbox are emitted in Overpass format.

The GUI and CLI extract a padded area with **all** layer groups (bbox grown by 60 % per side,
snapped outward to 0.01° ≈ 0.7 × 1.1 km, clipped to the file's header bbox), so nearby regions and
other layer selections are already cached: a scan costs about the same for any bbox. For a small
region the cached area is therefore several times its size (an 0.83 km Köln region: 3.5 × 3.3 km).

**Measured** on the 225 MB *Regierungsbezirk Köln* file for that 3.5 × 3.3 km area: iterating all
objects with node locations and an empty Python callback takes ~11 s, which is the floor with
pyosmium. The earlier version (point samples against the area grown by 0.03°, a generator loop)
took 51 s, 25 s of it in the sampled test, and kept every way within ~3 km of the area (57.5 MB of
JSON). The current version takes ~35–38 s and writes 17.6 MB; it keeps every object the exact DuckDB
selection (§5.3.1) keeps for the same area.

### 5.3.1 Optional DuckDB index

With *Index local .osm.pbf files with DuckDB* (Cache panel, `AppSettings.pbf_index`, off by default)
[`osm/duck.py`](../osm/duck.py) answers the same request from a database instead of a scan:

* **Import, once per file:** DuckDB's spatial extension reads the PBF with `ST_ReadOSM` on all
  cores into `nodes(id, lat, lon)`, `tagged_nodes(id, lat, lon, tags)`, `ways(id, tags, refs)`,
  multipolygon `rels(id, tags, refs, ref_types, ref_roles)` and `way_bbox(id, s, w, n, e)` (the
  extent of every way, from one join of all way node refs with the nodes). Köln district (225 MB,
  21 M nodes, 3.6 M ways): ~8 s, a 459 MB database. The file name carries the PBF's size and
  modification time, so a replaced file gets a new index (the old one is removed). The extension
  (~80 MB) is downloaded once into `PBF_INDEX_DIR/extensions`, not `~/.duckdb`.
* **Area query (~1–2 s):** tagged nodes in the area; ways whose extent touches the area and that
  carry a relevant key; multipolygons with a member way touching the area; then one join for the
  coordinates of all those ways and of every member of the selected multipolygons. Results are
  sorted by id (the file's order), so draw order and the seeds of hand-drawn effects match the scan.
  The objects are written with the same `write_cache()` as the scan; renders from both are the
  same apart from label choices (the scan keeps a little more around the area).
* **Area size:** about a second per query, so the GUI extracts only the area plus 25 % (snapped to
  0.005°) instead of the scan's 60 % (0.01°): the cache stays small.
* **Fallback:** without `duckdb`, or when the index cannot be built or read (e.g. the extension
  cannot be downloaded offline), the data manager logs it and scans with pyosmium.

### 5.4 Parsing into numpy layers

[`osm/parse.py`](../osm/parse.py) converts a group file into a dict of `LayerGeo` objects:

```text
LayerGeo
  kind       'area' | 'line' | 'point'
  pts        (N, 2) float64   lon/lat of ALL coordinates of ALL features, concatenated
  part_off   (P+1,) int64     part p (a ring or a polyline) is pts[part_off[p]:part_off[p+1]]
  feat_part  (F+1,) int64     feature f consists of parts feat_part[f]:feat_part[f+1]
  cls        (F,) str         class, e.g. 'primary', 'residential', 'tree'
  z          (F,) int16       OSM layer tag
  flags      (F,) uint8       bridge = 1, tunnel = 2, minor rail = 4
  names      list[str|None]   name tag
  num        (F,) float32     building levels / population
  ids        (F,) int64       OSM element id * 4 + type (node 0, way 1, relation 2)
```

This flat layout makes projection, culling and path building fully vectorized: there is no Python
loop over features at render time. Details:

* **Multipolygons:** member ways are joined into rings by matching endpoints (hash map keyed by
  coordinates rounded to 1e-7°); outer rings are oriented counter-clockwise and inner rings
  clockwise, so holes work with **non-zero winding**. This also keeps overlapping features of
  one layer filled, which even-odd filling would turn into holes.
* **Pickle cache:** the parsed result is stored next to the JSON as `*.v4.pkl` (`PARSE_VERSION`)
  and reused while it is newer than the JSON. The pickle refers to the `osm.parse` module path, so
  a module move invalidates it (it is then re-parsed once).
* `merge_layers()` concatenates layers from several groups or cache pieces and **drops duplicate
  elements** by `ids` (a feature crossing a piece border is returned by both queries), keeping the
  first, i.e. newest, occurrence (`LayerGeo.subset()` rebuilds the offset arrays).

### 5.5 DataManager (GUI side)

[`gui/services.py`](../gui/services.py) `DataManager` runs a worker thread waiting on a condition
variable. `request(bbox, groups, core)` replaces any pending request. For each request it plans the cache
coverage per group and loads what is missing from a covering PBF (data source *Auto* or *Local only*,
extracted with generous padding) or, from Overpass, only the uncovered rectangles. Then it increments
`version`, which is part of the render signature, so new data triggers a re-render. `DataStatus`
records the running job's `source` (PBF file name or "Overpass API") and `online`; its `display`
prefixes every progress message with a drive or cloud icon and that source (Region panel, map
overlay, status bar), and the "Data ready" log line names the source as well.
`files_for(bbox, groups, core)` returns `{group: [piece paths]}` plus the groups not fully covered
inside the region `core` (partial data is rendered right away) and is memoized for 3 s because the
panels call it every frame (`App.map_files()` wraps it for the open project). `invalidate()` clears
the memo and bumps `generation` when files were added or deleted outside the downloader.
`save_bundle()` writes a project's data bundle in a background process (§9.1).

---

## 6. Rendering

### 6.1 The engine process

```mermaid
sequenceDiagram
  participant G as GUI main thread
  participant E as engine process
  participant L as listener thread
  G->>E: cmd_q.put(render job 42: files, region, W, H, style, layers)
  Note over G,E: current_preview (shared Value) = 42
  E->>E: drain queue, keep only the newest render
  E->>E: load + parse groups (LRU of 40 parsed files)
  E-->>L: res_q: stats (feature counts)
  loop at each stage
    E-->>L: res_q: progress (frac, message)
    E->>E: cancelled if current_preview != 42
  end
  E->>E: SharedMemory(create) and copy RGBA
  E-->>L: res_q: done (shm name, shape, timings)
  L->>L: attach, copy to numpy, unlink
  L-->>G: events queue
  G->>G: upload GL texture (mipmaps), update view
```

[`engine.py`](../engine.py):

* `EngineClient` starts `_worker_main` with the **spawn** start method (safe with GUI libraries on
  macOS). Commands are dicts on a `multiprocessing.Queue`.
* **Coalescing:** the worker drains all queued commands and executes non-render commands (exports)
  plus only the **newest** render. Dragging a slider therefore never queues up stale renders.
* **Cancellation:** a shared `Value('q')` holds the newest preview job id. The renderer's
  `progress()` callback raises `RenderCancelled` when it differs, so cancellation takes effect at the
  next stage boundary. Exports have their own cancel flag.
* **Result transfer:** the image goes into `multiprocessing.shared_memory.SharedMemory` (with
  `track=False`, Python 3.13+), and only its name and shape go through the queue. The listener thread
  in the GUI copies it out and unlinks the segment, so the GUI thread never blocks on a pipe.
* **Data:** render commands carry `{group: [piece paths]}`; the engine keeps up to 40 parsed pieces in
  an LRU, so re-renders skip loading entirely, and merges the pieces with de-duplication.

### 6.2 Coordinate systems and units

* **Region:** center lat/lon, ground width in km and a rotation (degrees clockwise on the north-up
  map). The height follows the output aspect ratio ([`render/layout.py`](../render/layout.py)
  `page_layout()`), so the region always fills the map area exactly. With *Lock aspect ratio* off,
  resizing the region in the picker changes the image height instead (`height_for_aspect()` solves
  the layout for a wanted map aspect by bisection; the width in pixels stays).
* **Page layout:** margin = `frame.margin × short side`; an optional title band of
  `title.size × u × 2.4`. The **map rect** is what remains; the GUI uses the same function to compute
  the bbox to fetch.
* **Projection** ([`geo.py`](../geo.py) `MapFrame`): Web Mercator. Scale factor
  `k = 1/cos(lat_center)`; `merc_width = width_km × 1000 × k`; `s = map_w / merc_width` pixels per
  Mercator meter. `project()` converts an `(N, 2)` lon/lat array in one vectorized call.
  **Rotation** turns the frame around its center: with north-up pixel offsets `(dx, dy)` from the
  center, the image offsets are `(cos·dx + sin·dy, −sin·dx + cos·dy)`. Web Mercator is conformal, so
  this is an exact rotation; everything drawn goes through `project()` and turns with it, while
  horizontal labels stay upright. `bbox()` is the axis-aligned box around the turned frame (its
  corners suffice, because lines of constant lon/lat are straight in Mercator): the area to load.
* **Size unit `u`** = short image side / 1000. All style sizes (line widths, fonts, spacings) are in
  `u`, so a 50 % preview is an exact miniature of the export.
* **Line unit** `lw = u × line_scale × auto`, with `auto = clamp((2.5 km / width_km)^0.4, 0.4, 1.8)`
  when *Scale lines with map extent* is on: wide regions get thinner lines, close-ups thicker ones.

### 6.3 From numpy arrays to skia paths

[`render/pathutil.py`](../render/pathutil.py):

1. **`Projected(geo, frame.project, W, H)`** projects all points of a layer at once.
2. **Simplification:** points are quantized to a 0.35 px grid; consecutive points in the same cell
   are dropped, except each part's first and last point (vectorized with `np.add.reduceat`).
3. **Culling:** per-part bounding boxes via `np.minimum/maximum.reduceat`; `visible_parts()` keeps
   parts that intersect the image (plus a padding of a few line widths).
4. **Path building:** skia-python offers no bulk API, and adding points one by one from Python is
   slow. `path_from_parts()` therefore writes **SkPath's binary serialization (version 5)** directly
   and loads it with `Path.readFromMemory()`:

   ```text
   int32 header  = 5 | (fillType << 8)        # version 5, 0 = winding, 1 = even-odd
   int32 nPoints, int32 nConics (0), int32 nVerbs
   float32[2 × nPoints]                       # points
   uint8[nVerbs]  0 = move, 1 = line, 5 = close (padded to 4 bytes)
   ```

   For 20 000 polylines with 600 000 points this takes **0.011 s versus 0.58 s** with `addPoly`
   (about 50×).
5. **Chunking:** strokes are drawn in chunks of about 256 parts (`paths_chunked`). One huge stroked
   path was about 2× slower to rasterize: for 600 k random-walk points, chunks of 1–200 polylines
   took 0.88–1.27 s versus 2.0–2.4 s for one path (miter and round joins); chunks of 2000 were in
   between. Fills are fast
   either way (0.06 s for 30 000 polygons).

### 6.4 Pipeline

`Renderer.run()` in [`render/renderer.py`](../render/renderer.py):

```mermaid
flowchart TD
  A["clear canvas: background color"] --> B["clip to map rect, fill land"]
  B --> C["land use: farmland, residential, commercial, industrial, parking, cemetery"]
  C --> D["greens: grass, sand, wetland, parks, sports, forest + patterns / tree symbols"]
  D --> E["pedestrian areas"]
  E --> F["water: sea from coastlines + water areas, waterlines, patterns, shore line; rivers"]
  F --> G["piers"]
  G --> H["buildings: shadows, fills/palette, patterns, outlines"]
  H --> I["transport: roads by z-level, railways (optional glow)"]
  I --> J["points: trees, traffic, transit, POIs"]
  J --> K["labels: places, areas, streets, rivers, POIs"]
  K --> L["coordinate grid; end clip"]
  L --> M["frame, compass, scale bar, title, attribution"]
  M --> N["finishing pass (numpy): saturation, sepia, paper, stains, vignette, grain"]
```

The canvas is a skia raster surface (`kRGBA_8888`, premultiplied). The finishing pass reads it back
as a numpy array (`makeImageSnapshot().toarray()`), which is the image returned to the GUI.
Watercolor washes are numpy-generated images composited back into the skia canvas mid-pipeline.

### 6.5 Element by element

**Areas** (`fill_area`): one path per layer (all features, culled) filled with the layer color, or
turned into a watercolor wash ([§7.4](#74-watercolor-washes)), then an optional pattern fill
([§7.3](#73-patterns-hatch-crosshatch-waves-dots-stipple)) and an optional outline. The fill uses
non-zero winding; holes come from ring orientation ([§5.4](#54-parsing-into-numpy-layers)).

**Water and sea:**

* The **sea** comes from `natural=coastline`, which has land on its left
  ([`render/sea.py`](../render/sea.py)). Assembling coastline fragments into polygons along the map
  edge is fragile with clipped or incomplete data, so a raster method is used:
  1. Rasterize all coastlines as 1 px 8-connected barriers (2× supersampled up to 9 MP).
  2. Label the remaining pixels with `cv2.connectedComponents` (4-connectivity, so diagonal steps in
     a barrier cannot leak).
  3. For three points per coastline segment, sample 2.5 px to the right (sea side) and to the left
     (land side); each sample votes for the component it hits. Components with more sea votes than
     land votes are sea.
  4. Absorb barrier pixels touching sea, smooth, trace with `cv2.findContours(RETR_CCOMP)`, simplify
     with `approxPolyDP(0.6)` and build an even-odd skia path.

  This has not been exercised on real coastal data yet ([§12](#12-known-limitations-and-future-work)).
* **Water areas** and the sea are filled (or washed); then waterlines, patterns and the shore line
  follow. The shore line strokes the **union** of all water paths (`skia.Simplify`), so adjacent
  water polygons show no internal seams.
* **Waterways** (river, canal, stream, ditch with width multipliers 1.4, 1.0, 0.55, 0.35) are stroked
  with the water areas clipped out (`clipPath(..., kDifference)`), so a river's centerline only shows
  where no river polygon exists.

**Buildings:**

* **Shadows:** buildings are grouped by height buckets (≤ 2.5, ≤ 4.5, ≤ 7.5, more levels; `num` holds
  `building:levels` or height / 3.2 m). Each bucket is drawn offset along `buildings.shadow_angle` by
  `shadow_length × lw × 1.2 × mid-level`, with a small blur mask filter. This gives a cheap 2.5D look.
* **Palette fill:** with `buildings.palette` set, each building gets a random palette color with
  probability `palette_mix`; there is one path per color. The random generator is seeded, so results
  are stable between renders.
* Optional hatch/crosshatch pattern, then the outline stroke (butt caps), chunked.

**Transport** ([`render/transport.py`](../render/transport.py)):

* **Z-levels** from the `layer` tag and the bridge/tunnel flags: tunnels ≤ −1, ground 0,
  bridges ≥ 1. Levels are drawn bottom-up; within a level all casings are drawn first, then all
  fills from minor to major roads, so junctions merge cleanly.
* Casing width = road width + 2 × max(casing width, 0.4 lw). Bridges always get butt-capped casings;
  tunnels are drawn with `roads.tunnel_alpha` and dashes.
* Paths and tracks are optionally dashed ([3w, 2w]).
* **Rail styles:**
  * *solid*
  * *dashed:* the classic black-and-white pattern; a dark stroke with a lighter dashed stroke on top
  * *ties:* a thin line plus a `Path1DPathEffect` stamping a 1.4w × 0.28w rectangle every 2.2w,
    rotated with the track

  Sidings and yards are drawn at 60 % width; tunnels are faint.
* **Neon glow:** roads and rails are recorded into a `skia.Picture`, drawn three times with
  `ImageFilters.Blur` (radius 2.2r, r, 0.35r at alpha 0.55, 0.8, 0.9 × glow) using the **additive**
  blend mode `kPlus`, then drawn once more sharply.

**Points:** trees are circles with ±25 % random radius (a wash in watercolor mode); traffic and POI
features are dots and transit stops squares, all with a halo outline. These use per-point Python loops
(`path.addCircle`); with up to ~10 k points that costs a few milliseconds.

### 6.6 Text and labels

**Fonts:** the styles use nine families bundled in [`render/fonts/`](../render/fonts/), all under the
SIL Open Font License (free look-alikes of the macOS fonts the styles were designed with; see the
folder's README). [`render/typefaces.py`](../render/typefaces.py) maps each family to its files.
`make_font()` loads a bundled family with `skia.Typeface.MakeFromFile` and any other name from the
system via `skia.Typeface.MakeFromName(family, FontStyle)` (unknown names fall back to the default
font). Bundled fonts render identically on every OS and may be used for commercial work; system
fonts are still offered in the font picker, below the bundled ones. A variant a bundled family
lacks is synthesized: bold with `Font.setEmbolden`, italic with `Font.setSkewX(-0.2)` (not for the
script and handwriting families). Characters a title font has no glyph for (Jost, Libre
Baskerville and Kalam have no primes for DMS coordinates) are replaced by ASCII stand-ins
(`drawable_text`). Text is built as
`skia.TextBlob.MakeFromRSXform(text, xforms, font)`: one rotation/scale/translation per glyph. The
same code renders horizontal text with letter spacing and curved text along streets. A halo is a
stroked copy of the blob (round joins) drawn under the fill.

**Placement** ([`render/labels.py`](../render/labels.py), `LabelPlacer`):

* **Collisions:** a boolean occupancy grid with cells of 3u. A label is placed only if all of its
  glyph boxes are free and inside the map rect; placed boxes are padded. Areas for the compass, scale
  bar, cartouche or title block and the attribution are reserved first.
* **Priority order:** place names, area names, street names, river names, POI names.
* **Place names:** ranked by place type (city > town > suburb > quarter/village > neighbourhood > …)
  with size factors `[1.7, 1.45, 1.2, 1.0, 0.85, 0.75, 0.7]`, uppercase and letter-spaced for districts.
  City or town labels are skipped when the whole map lies inside that place (width < 12 km or < 4 km).
  Long names wrap at the space nearest the middle.
* **Area names** (water, parks, forest, cemeteries): the label point is the **pole of inaccessibility**
  approximated on a raster. Rasterize the feature at 96 px over its largest dimension, clip it to the
  visible map, run `cv2.distanceTransform`, and use the maximum distance as the point. The label is
  placed only if it fits the inscribed circle (with tolerance).
* **Street names:**
  1. Segments with the same name are joined into long chains (`join_lines`, endpoints matched within u).
  2. Chains are processed longest first per road class; font sizes are 1.1/1.0/0.88/0.8/0.75 × base.
  3. Candidate label centers: the middle of the chain, or evenly repeated every
     `size × 40 / density` along long chains.
  4. **Glyph layout along the line:** glyph advances give each glyph's center arc-length s_i; the
     position comes from `np.interp` over the cumulative length; the tangent is the chord between
     s_i ± w_i/2. If the text would run right to left (mean tangent x < 0), the chain is reversed.
     A candidate is rejected if consecutive glyph angles differ by more than 0.5 rad or the total
     turning exceeds 1.3 rad. The glyph origin is `center − t × w/2 + n × cap/2`, which centers the
     text vertically on the line.
* **Rivers:** like streets, in italic and the water label color, with wider spacing.

### 6.7 Map furniture

[`render/frames.py`](../render/frames.py), [`render/overlays.py`](../render/overlays.py):

* **Graticule:** a "nice" step from 0.0002° to 5° chosen for about 5 lines across the map; the grid
  adds fifths as fine lines. `Graticule` keeps where each meridian and parallel crosses each edge of
  the map rect, so frames and labels also work on a rotated map, where the lines are slanted. The
  top/bottom edges carry the family that crosses them more steeply (meridians up to 45° of rotation),
  the left/right edges the other.
* **Frames:**
  * *line* and *double*
  * *ticks:* antique; a band with alternating dark segments at fifths of the graticule step and
    degree labels in the margin
  * *blueprint:* outer and inner rectangles, coordinate ticks and labels in Menlo, registration
    crosses in the corners
* **Compass:** an arrow (two-tone triangle with an N) or a rose (8 two-tone points, two rings,
  5° ticks, N/E/S/W), turned by −rotation so it points to true north.
* **Scale bar:** a "nice" length (5 m … 100 km) closest to 18 % of the map width, four alternating
  segments on a semi-transparent plate.
* **Titles** (`title.position`):
  * *band:* letter-spaced text under the map with a subtitle
  * *overlay:* a gradient fade over the bottom 24 % of the map
  * *cartouche:* an ornamented box
  * *block:* a technical title block with coordinates, scale at 300 dpi, width and date

  `_fit_font` shrinks the title in 10 % steps until it fits. The subtitle placeholders are
  `{coords}`, `{dms}`, `{date}`, `{scale}` and `{width}`.
* **Attribution:** "© OpenStreetMap contributors · openstreetmap.org/copyright" is drawn unless
  switched off. The ODbL asks for a notice that the data comes from OpenStreetMap and is available
  under the ODbL; the copyright page says both, and on a print the address has to be spelled out.
  `attribution_layout()` computes its position once for drawing and for the label reservation.
  Exporting with the attribution off asks first (`WindowMixin._attribution_popup`: add it, export
  without, or cancel); the CLI prints a note.

---

## 7. Style system and artistic effects

### 7.1 Style parameters

[`render/style.py`](../render/style.py) defines a **flat schema** of 121 `Param`s (key, kind, label,
default, group, range, choices, help) in 10 groups. A style is a flat dict such as
`{"water.fill": "#aad3df", "fx.paper": 0.4, …}`.

* `resolve(params)` overlays a dict on the schema defaults. Saved styles store **only the differences**
  from the defaults, so new parameters added later get sensible values in old files.
* The GUI's style editor is generated from the schema: colors use `color_edit4`, floats use sliders
  (logarithmic where flagged), and there are combos, checkboxes and a searchable font list (bundled
  fonts first, then the system's). Nothing is
  hand-written per parameter.
* The 9 presets are dicts of overrides (`_preset(...)` checks that every key exists).
  User styles are JSON files in the config folder.
* Colors are `#rrggbb` or `#rrggbbaa` strings; an alpha of 0 disables a fill or stroke.

### 7.2 Hand-drawn wobble and sketch passes

* **Wobble:** `skia.DiscretePathEffect.Make(segLength = max(3, 7u), deviation = fx.wobble × 1.6u, seed)`
  chops paths into short segments and displaces the vertices randomly. It applies to strokes and fills;
  each layer uses its own seed offset.
* **Sketch passes** (`fx.sketch_passes`): every stroke is drawn N times with different wobble seeds;
  the first pass at 75 % alpha, the others at 45 % alpha and 80 % width. Overlapping jittered lines
  look like pencil work.

### 7.3 Patterns: hatch, crosshatch, waves, dots, stipple

[`render/fx.py`](../render/fx.py) `pattern_shader()` builds a small **tile image** and uses it as a
repeating `skia.Shader` with a local matrix, so patterns cost one shader fill instead of thousands
of lines:

* **hatch:** a tile with one horizontal line, rendered at 4× resolution, scaled by 1/4 and rotated
  by the hatch angle in the local matrix (any angle stays seamless).
* **crosshatch:** two hatch shaders at ±angle, the second 10 % wider spaced.
* **waves:** one sine period per 3 × spacing-wide tile.
* **dots:** two staggered dots per tile.
* **stipple:** random dots in a tile of max(64, 16 × spacing) px (seeded).

The path is filled with the shader paint (optionally with wobble), so patterns are clipped exactly to
the features.

### 7.4 Watercolor washes

`watercolor_wash()` turns a hard coverage mask into a pigment layer. All noise fields come from a
shared `WatercolorContext` (one per render), so washes behave like one sheet of paper:

1. **Mask:** the layer path is rasterized into an A8 skia surface, giving a float coverage `m` in [0, 1].
2. **Displacement:** `cv2.remap` warps the mask by two low-frequency noise fields (feature size
   60u) with amplitude `bleed × 1.2u`. Edges wander organically.
3. **Bleed:** Gaussian blur with σ = max(0.6, bleed × 0.6u).
4. **Noisy threshold:** `m2 = clip((blur − 0.5 + 0.18 × blotch) × 4 + 0.5)`, where `blotch` is fractal
   noise at 30u, shifted per layer. This gives the irregular, granulating outline of a wet wash.
   A light blur (0.7u) anti-aliases it.
5. **Edge darkening:** pigment collects at the drying edge: `rim = clip(m2 − blur(m2, 6u)) × 2.2`.
6. **Density:** `d = m2 × (0.62 + 0.28 × blotch + 0.10 × fine) + rim × edge × 0.9`, times the color
   alpha and `fx.watercolor`; `fine` is noise at 5u.
7. **Composite:** the layer image is the pigment color premultiplied by `d`, drawn with
   **`BlendMode.kMultiply`**. With premultiplied source `(c × d, d)`, multiply gives
   `dst × (1 − d × (1 − c))`: subtractive glazing like real watercolor, where overlapping washes darken.

Buildings use 45 % of the bleed so small houses stay recognizable. Roads are drawn afterwards as light
lines with a faint ink casing (masking-fluid look). Each wash is a full-image numpy pipeline, so
watercolor cost grows with the number of washed layers × pixels ([§10](#10-performance)).

### 7.5 Waterlines (antique engraving)

`waterlines()` draws lines inside water parallel to the shore, fading toward open water:

```text
d         = cv2.distanceTransform(water_mask)          # distance to the shore in pixels
k         = d / spacing
nearest   = round(k)                                   # index of the nearest line
dist_line = |k − nearest| × spacing                    # distance to that line in pixels
alpha     = clip(width/2 + 0.5 − dist_line, 0, 1)      # anti-aliased line profile
          × [1 ≤ nearest ≤ n] × clip(1 − (nearest−1)/n, 0.15, 1)
```

Because the distance transform also runs around bridge piers and islands, concentric rings appear
there automatically, as on engraved maps.

### 7.6 Tree symbols

With the green pattern `trees`, forest and park masks are sampled on a jittered hex-like grid
(spacing `pattern_spacing × u × auto`, 1.7× sparser in parks). Points inside the mask get a canopy
circle (radius 0.33 × spacing × U(0.75, 1.2)) in a darker shade of the forest color, an ink outline
with slight wobble, and a short trunk.

### 7.7 Finishing pass

`fx.finish()` works on the whole RGBA image as float32 numpy arrays, in this order:

| Effect | Algorithm |
|---|---|
| Saturation | Mix with luma: `L + (rgb − L) × sat`, L = 0.299R + 0.587G + 0.114B |
| Sepia | Classic sepia matrix, blended by `fx.sepia` |
| Paper | Multiply by `1 − paper × (0.035 × tooth + 0.03 × fibers + 0.05 × mottling)`. **Tooth** is Gaussian noise blurred by 0.6u and normalized; **fibers** is noise at 3u; **mottling** is 4-octave noise at 80u |
| Stains | Noise at 140u thresholded: `spots = clip((n − 0.35) × 3)`, `rim = spots − blur(spots, 8u)`, darkening toward a brown stain color. **Foxing**: random points blurred into small brown spots |
| Vignette | Radial `clip((r − 0.45)/0.55)^1.6 × strength`, modulated by noise when stains are on, multiplied with the vignette color |
| Grain | Gaussian noise blurred by 0.5u, ±3.5 % × grain, added |

### 7.8 Noise

`value_noise(h, w, scale, rng, octaves)` sums octaves of **bicubically upsampled random lattices**:
a `(h/s + 3) × (w/s + 3)` grid of normal-distributed values is enlarged with `cv2.resize(INTER_CUBIC)`
and randomly offset. The scale halves and the amplitude decays (persistence 0.5) per octave. This is
fast (one small random array and one resize per octave) and smooth enough for paper and pigment effects.

---

## 8. GUI implementation and controls

### 8.1 Frame loop and state

`App` ([`gui/app.py`](../gui/app.py)) holds the state; `WindowMixin` ([`gui/window.py`](../gui/window.py))
builds the window around it. Hello ImGui calls these callbacks every frame:

* `show_gui` → **`pre_frame()`**:
  1. delete textures released in the previous frame (GL calls must happen in the GL thread);
  2. process engine events (progress, stats, done → upload the texture);
  3. poll file dialogs;
  4. **auto-render**;
  5. global shortcuts (R, Shift+R, Cmd+S/O/E).
* `show_menus`, `show_status`, and one `gui_function` per dockable window (only visible ones are called).

**Auto-render** compares a **content signature**: SHA-1 over region, layers, style, output size and
the data version, deliberately *without* the render scale. The app remembers `(signature, scale)` of the
image on screen and of the last request. A change resets a 0.3 s debounce timer; once the signature is
stable, a preview is requested unless the image on screen already shows this content as a **full
render** or as a preview at the **current preview quality**, or such a render was already requested.
A full-resolution render therefore stays on screen, and changing the preview quality re-renders the
preview in both directions. Earlier, the scale was part of the signature, and auto-render replaced
every full render with a new preview. `request_render()` collects the cached files, restores missing
data from the open project's bundle (`restore_project_data()`, once per project and cache state),
asks the DataManager for what is still missing (only when *Download missing data automatically* is
on, or for an explicit Preview / Full Render) and sends a render command. Renders start with whatever
groups are already cached, and a new data version re-renders when downloads finish.

**Export** saves the image on screen (`App._save_shown`, in a thread: compressing a poster-sized
PNG takes seconds), preview or full render, with `dpi × scale` so a preview prints at the same size.
Only without an image does it render at full resolution in the engine. When the credit was just
switched on in the attribution question, the image is re-rendered at the same quality first and
saved when that render arrives (`_export_waiting`).

**Docking layout:** `_layout()` defines three splits of the main dock space (bottom 20 %, left 21 %,
right 28 %) and the dockable windows, each group tabbed: Region and Layers (left), Map and Region
Picker (center), Style and Output (right), Projects, Cache and Log (bottom), plus the hidden
*Dear ImGui Demo* and *ImPlot Demo*. **The first window added to a dock space becomes its
active tab.** Hello ImGui saves the user's arrangement to `layout.ini`; *View → Restore Layout*
returns to the code-defined layout.

### 8.2 Map view

[`gui/map_view.py`](../gui/map_view.py). The rendered image is a texture drawn with
`ImDrawList.add_image` inside a child window that has **native scrollbars**:

* **Units:** `zoom` = screen points per *document* pixel, where the document is the final output size.
  A preview rendered at 50 % is stretched over the same document, so the view does not jump when the
  full-resolution image arrives. "100 %" means one output pixel per **physical** pixel (zoom = 1/framebuffer
  scale; 0.5 pt on Retina).
* **Scrolling:** before `begin_child`, `set_next_window_content_size(image size × zoom + padding)` and,
  when the program changed it, `set_next_window_scroll()`. Scroll changes from scrollbar dragging are
  read back each frame. `no_scroll_with_mouse` disables ImGui's own (coarse) wheel scrolling.
* **Anchored zoom:** zooming keeps the document point under the cursor fixed:
  `scroll = window_pos + offset(z) + anchor_doc × z − anchor_screen`, clamped to the scroll range.
  The zoom animates in log space, `z ← exp(log z + (log target − log z)(1 − e^(−16 dt)))`, which feels
  equally fast at every magnification.
* **Input** on an invisible button covering the visible area (so scrollbars stay usable):
  * two-finger scroll / mouse wheel: zoom by 1.15^units of `io.mouse_wheel` (× zoom speed); only the
    vertical component zooms. Trackpads deliver many small fractional units (GLFW: 1/10 per pixel).
  * drag (one finger on the trackpad, left or middle button): pan
  * with *Render → Scrolling zooms* off: `mouse_wheel`/`mouse_wheel_h` pan by 42 pt per unit (× pan
    speed) and Cmd/Ctrl + scroll zooms
  * double-click: × 2; with Alt: ÷ 2
  * keys: F/0 fit, 1 actual pixels, +/− zoom, arrows pan
* **Rendering quality:** the texture has mipmaps (`GL_LINEAR_MIPMAP_LINEAR`) for clean zoom-out; it
  switches to `GL_NEAREST` above 300 % to show crisp pixels. Images larger than `GL_MAX_TEXTURE_SIZE`
  (16384 on Apple Silicon) are downscaled for display only.
* **HUD:** progress plate and bar (busy data or render), and an "outdated" badge when auto-render is
  off. The status bar shows the cursor's lat/lon (computed by inverting the `MapFrame` of the
  displayed image) and the zoom.

### 8.3 Region picker

[`gui/region_picker.py`](../gui/region_picker.py) is a small slippy map:

* **World coordinates:** normalized Web Mercator x, y ∈ [0, 1]. `scale = 256 × 2^z` points per world
  unit, with fractional, animated `z`.
* **Tile level:** `tz = round(z + log2(framebuffer_scale) − 0.2)`, so tiles map about 1:1 to
  physical pixels on Retina displays. Missing tiles are requested; meanwhile the nearest cached
  **parent tile** (up to 5 levels up) is drawn with the matching UV sub-rectangle, so zooming never
  shows blank areas. At most 8 decoded tiles are uploaded per frame. GL textures live in an LRU of 500
  (evicted textures are released).
* **TileManager:** 2 download threads, tiles requested only while visible (`wanted` set), disk cache
  `tiles/<server>/<z>/<x>/<y>.png` reused for 30 days, failures retried after 30 s.
* **Region rectangle:** the region for the current output aspect, turned by its rotation, with the
  outside dimmed, corner handles, a center (move) handle, a rotation handle and the name. The region
  lives in local coordinates along its own edges: `world = center + R·local`. The outside of the
  turned rectangle is dimmed as convex pieces that do not overlap (each outside point belongs to the
  first edge it lies outside of; Sutherland-Hodgman clipping), so the translucent dim is even. A
  rotated region also shows its axis-aligned box dashed: the area whose data is loaded.
* **Interactions** (the drag mode is decided at mouse-down):
  * drag the center handle: move the region. Only the handles act on the region; dragging anywhere
    else pans, so a region that fills the view does not get in the way.
  * drag a corner: resize (the opposite corner stays fixed; sizes are measured along the region's
    own axes). Locked aspect: the width decides; unlocked: width and height are free and
    `App.set_map_aspect()` adapts the image height, so the size preset shows *Custom*.
  * drag the round handle above the top edge (a stem and knob, as in drawing programs): rotate;
    the angle is the mouse direction around the center, Shift snaps to 15°, a double-click on the
    handle resets to 0°. The angle is shown next to the knob while dragging.
  * Shift-drag or right-drag: draw a new rectangle (aligned with the current rotation)
  * double-click: re-center the region; scroll zooms (0.2 levels per unit, ×1.15 like the map view)

  Region width in km is derived from the world-space width: `w × 2πR × cos(lat)`.
* **Use current view** (Region panel, `App.region_from_view()`): takes the area visible in the picker,
  or, if the Map tab was drawn more recently, the visible part of the rendered map (clipped to the map
  area and unprojected with the `MapFrame` of the image on screen). Both views record the ImGui frame
  in which they were last drawn, which tells which center tab is showing. From the picker, the new
  region keeps its rotation and is the largest turned rectangle with the output's aspect ratio that
  fits the view. From the Map view, the visible image rect is itself a turned rectangle: the region
  takes the rendered rotation and is fitted in image space.
* **Region name** (shown in the picker's rectangle, the default map title and the name of new projects):
  automatic names follow the region. `App._auto_name()` waits until the region has not moved for 1.2 s,
  then asks Nominatim's reverse geocoder (`GeoSearch.reverse`, shared 1 request/s budget, cached per
  position) for the address at the center and picks the city/town, or the quarter/neighbourhood for
  regions under 1.2 km. A failed lookup is retried once after 10 s. A name typed in the Name field is
  never replaced (`Region.name_auto = False`); clearing the field makes it automatic again. Presets,
  search results and loaded projects count as already named for their position. The project name
  follows while it still equals the old region name.
* **Cached areas** (toolbar checkbox *Cached areas*, `AppSettings.show_cached_areas`): every
  downloaded area of the OSM cache is outlined in blue, labelled with its size when large enough
  on screen. The areas come from the Cache panel's scan (below), so the overlay costs nothing extra.
  The area selected with *Show* in the Cache tab (`CachePanel.selected`) is drawn on top with a thick
  outline and a white halo, also when the outlines are off. `show_area()` centers it at the current
  zoom: a short exponential glide when it is within two view sizes, otherwise a jump (a long glide
  would only request tiles along the way). The highlight pulses for 1.5 s; while the view glides,
  zooms or pulses, `hello_imgui.request_refresh()` keeps the frame rate up even without input.
  Panning or zooming by hand cancels a running glide.

### 8.4 Panels, dialogs and textures

* **Panels** ([`gui/panels/`](../gui/panels/)) are small classes with a `gui()` method, called only
  when visible. They mutate `app.project` directly and call change hooks; there is no
  observer/event system, because the signature check notices every change.
* **Cache panel** ([`gui/panels/cache.py`](../gui/panels/cache.py), *Cache* tab in the bottom dock):
  * Storage: the OSM data, tile cache and PBF index folders (click to open), their size and file
    count; the PBF index can be deleted, and the checkbox below turns the DuckDB index on or off
    (§5.3.1), with the disk space it costs in its help text.
  * Cached areas: one row per downloaded area with its size, center, layer groups, download time,
    and whether the current region or a saved project lies in it; *Show* selects it (row and
    picker highlight) and centers the Region Picker on it without changing the zoom; the trash
    button deletes its files after a confirmation, which says whether the open project has an
    offline copy (bundle); that copy is restored into the cache right after the deletion.
  * *Remove stale files*: old-version parse caches and leftovers of interrupted downloads.

  Both sections are stacked and size to their content; the tab scrolls as a whole. There is no
  Refresh button: the scans below repeat on their own.

  The cache needs no index: [`osm/cache_info.py`](../osm/cache_info.py) groups the files by the
  bbox encoded in their names (`<group>__<s>_<w>_<n>_<e>.json`), and all files with the same bbox
  are one area (one Overpass request, PBF extract or restored project bundle). A scan is a single
  directory listing with `stat` calls (well under a millisecond for ~100 files). It runs when
  `DataManager.version` changes, or every 5 s while the tab or the picker's outlines are visible.
  The selection is cleared when its area disappears. The tile cache (thousands of small files) is
  summed up in a background thread every 30 s. Deleting files calls `DataManager.invalidate()` so
  the coverage plans are recomputed.
* **File dialogs** use portable-file-dialogs objects (`pfd.save_file`, `open_file`, `select_folder`).
  They run asynchronously; the app keeps `(dialog, callback)` pairs and polls `ready(0)` every frame.
* **Textures** ([`gui/texture.py`](../gui/texture.py)): `glTexImage2D` with `GL_RGBA8` from `uint8`
  RGBA, `glGenerateMipmap`; deletion is deferred to the next frame's `collect_garbage()`.
* **Idling:** Hello ImGui lowers the frame rate to 12 FPS when nothing happens; input events wake it.
  Animations that run without input (the picker's zoom and glide, the cached-area pulse) call
  `hello_imgui.request_refresh()` every frame until they finish.

---

## 9. Projects and persistence

### 9.1 Project folders

A project is a folder `<projects_dir>/<slug(name)>/` ([`project.py`](../project.py)):

| File | Content |
|---|---|
| `project.json` | Settings (below) |
| `render.png` | The last displayed render (preview or full resolution), loaded instantly when the project opens |
| `thumb.jpg` | Gallery thumbnail, max 360 px, JPEG quality 88 |

`project.json` (format 2), abbreviated real example:

```json
{
  "format": 2,
  "app": "RenderOSM",
  "name": "Bonn Blueprint",
  "created": "2026-11-14T11:43:20",
  "modified": "2026-11-14T11:43:20",
  "region": {"center_lat": 50.734, "center_lon": 7.1, "width_km": 2.5, "name": "Bonn", "name_auto": true,
             "rotation": 0.0},
  "layers": {"sea": true, "water": true, "buildings": true, "trees": false, "...": "..."},
  "style_name": "Blueprint",
  "style": {"background": "#1c4f86", "line_scale": 0.8, "frame.style": "blueprint", "...": "..."},
  "output": {"width": 1200, "height": 1500, "dpi": 300, "lock_aspect": true}
}
```

* **`region`**: center, ground width, name, whether the name is automatic (`name_auto`; files
  without it load as automatic) and the rotation in degrees (files without it load upright).
* **`output`**: size in pixels, DPI and *Lock aspect ratio* (files without it load locked).
* **`layers`**: every layer key with its on/off state. On load, unknown keys are ignored and missing
  keys get their defaults.
* **`style`**: only the parameters that differ from the schema defaults (the Blueprint example has 76
  entries). On load, `resolve()` overlays them on the current defaults. `style_name` names the preset
  or user style the project was based on; *Reset* in the style panel restores that base.
* **`format`**: 2 since 0.3.0 (bundled fonts). Files with format 1 name macOS fonts; on
  load, `migrate_fonts()` replaces them with the bundled look-alikes (`style.LEGACY_FONTS`;
  Baskerville sizes × 0.8, because Libre Baskerville runs about 28 % wider). User style files get
  the same treatment (`"format": 2` from then on). Fonts picked later are never changed.
* **Map data bundle** (`osm/`, setting *with map data*, on by default; [`osm/bundle.py`](../osm/bundle.py)):
  on save, a background process writes `osm/<group>__<s>_<w>_<n>_<e>.json.gz`: every cached piece of
  every layer group the project uses, **cropped** to its overlap with the fetch bbox, named after that
  overlap and gzipped (a 3 km Köln project: 1.9 MB, cut from 242 MB of padded cache pieces). Like a
  cache file, a bundle file covers exactly the area its name states, also when the cache held only
  part of the region at saving time. (Until 0.4.0 the pieces were merged into one file per group
  named after the whole fetch bbox; saved from a partly cached region, such a file claimed data it
  did not have, and restoring it made the region look completely cached while it rendered nearly
  empty.) When the project is opened
  (or restored as the session at start), bundle files are copied into the cache wherever the cache
  does not already cover their area (gaps only in the bundle's margin are ignored). This happens
  synchronously, before the first render request, so no download is started for data that is about
  to be restored. Projects therefore open offline and on other machines. The same restore runs when
  the open project's data goes missing later: after a cached area is deleted in the Cache tab, before
  *Load missing data* downloads, and before a render requests a download. A 24 km San Francisco
  project bundles to 39.5 MB (34 s in the background process, 2 GB peak memory).
* **Saving:** *Save* writes into the project's folder (or a new slugged folder; `_2`, `_3`, … if
  taken); *Save as new* always creates a new folder.
* **Loading:** `load_project()` reads `project.json` and `render.png`. The view shows the stored
  image immediately and the app marks its signature as rendered, so it does not re-render
  until something changes. The gallery lists project folders sorted by `modified`.

### 9.2 Other persisted state

Locations on macOS; `RENDER_OSM_HOME=<dir>` moves everything except the window layout under
`<dir>/{config,cache,projects}`.

| What | Where | Format |
|---|---|---|
| App settings | `~/Library/Application Support/RenderOSM/settings.json` | `AppSettings` fields: projects folder, Overpass server, tile server, scroll/zoom/pan behaviour, auto-render, auto-fetch, preview scale, recent projects, data source, PBF files, project map data (`store_project_data`), cached-area outlines (`show_cached_areas`), DuckDB index (`pbf_index`) |
| Session | `…/RenderOSM/session.json` | The current project (same format as `project.json`) plus its folder; restored at start |
| User styles | `…/RenderOSM/styles/<name>.json` | `{"name", "description", "params": {diffs}}` |
| PBF folder | `…/RenderOSM/pbf/` and `<repo>/downloads/` | Searched for `*.pbf` at start |
| Window layout | `~/Library/Application Support/RenderOSM/layout.ini` | Hello ImGui / Dear ImGui ini (window geometry, docking, visibility, theme). Hello ImGui's config folder is fixed, so `RENDER_OSM_HOME` does not move it; `--frames` test runs use `layout_test.ini` |
| OSM data cache | `~/Library/Caches/RenderOSM/overpass/<group>__<s>_<w>_<n>_<e>.json` (+ `.v4.pkl`) | Overpass JSON pieces per group, pickled `LayerGeo` dicts; never pruned automatically, shown and deleted per area in the Cache tab (§8.4) |
| Tile cache | `~/Library/Caches/RenderOSM/tiles/<server>/<z>/<x>/<y>.png` | Raw tiles |
| PBF index | `~/Library/Caches/RenderOSM/pbf_index/<file>-<size>-<mtime>.v1.duckdb` (+ `extensions/`) | Optional DuckDB databases of local `.osm.pbf` files (§5.3.1) |

Exports are written with Pillow (`engine._save_image`), including DPI metadata (PNG
`compress_level=4`, JPEG quality 94).

---

## 10. Performance

All numbers were measured on Apple Silicon (macOS 15, Python 3.14) with the central Köln data set
(222 k features, 1.67 M coordinates).

### 10.1 Data loading

| Step | Time | Notes |
|---|---:|---|
| Overpass download | seconds to many minutes | Server load dominates (7 min with retries, or failure, observed) |
| PBF extraction (225 MB file, padded area) | ≈ 35 s | Once per area; Python callback for each of 3.6 M ways (floor ≈ 11 s) |
| JSON parse, all groups (97 MB) | 4.5 s | Buildings alone: 3.4 s for 65 MB. Once per cache file |
| Pickle cache load, all groups | 0.02 s | Every later load |
| Engine's in-memory LRU | 0 s | Re-renders reuse parsed data |

### 10.2 Render time per stage

Seconds; 1500 × 1125 is the default 50 % preview of a 3000 × 2250 output.

| Style, size | Land use | Greens | Water | Buildings | Roads & rail | Labels | Finishing | **Total** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Cartographic 1500×1125 | 0.00 | 0.01 | 0.00 | 0.20 | 0.10 | 0.50 | 0.00 | **0.83** |
| Vintage 1500×1125 | 0.00 | 0.03 | 0.05 | 0.21 | 0.12 | 0.44 | 0.38 | **1.24** |
| Watercolor 1500×1125 | 0.11 | 0.34 | 0.10 | 0.36 | 0.10 | 0.44 | 0.20 | **1.65** |
| Neon Night 1500×1125 | 0.00 | 0.01 | 0.01 | 0.17 | 0.32 | 0.50 | 0.17 | **1.17** |
| Vintage 3000×2250 (full) | 0.00 | 0.07 | 0.22 | 0.42 | 0.19 | 0.45 | 1.44 | **2.80** |

### 10.3 Where the CPU time goes

* **Labels (≈ 0.45–0.5 s, independent of resolution)** are the largest Python-bound stage. The profile
  shows street chain joining (`join_lines`, endpoint keys with `round()`, ~100 k calls), glyph layout
  (`along`, `_layout_along`, `_finish_along`, ~2–3 k candidates) and numpy overhead on many tiny arrays.
* **Finishing (scales with pixels)**: 0.38 s at 1.7 MP and 1.44 s at 6.75 MP for Vintage. This is
  numpy array arithmetic (several full-image float32 temporaries) plus noise generation; it dominates
  full-resolution exports of textured styles.
* **skia rasterization** is only ~0.12–0.23 s of `drawPath` per preview render, plus ~0.05 s for text blobs.
* **Watercolor** adds ~0.5 s per preview: 15 full-image washes, each with remap, three blurs and
  numpy math (~0.1 s of Gaussian blurs and ~0.11 s of premultiplication alone).
* Profiler split for Vintage at 1500 × 1125: 0.58 s inside native functions vs 0.91 s attributed to
  Python functions. cProfile counts numpy operator arithmetic (e.g. `f * shade`) as self-time of the
  calling Python function, so most of `fx.finish` (0.27 s) is really native numpy work. The genuinely
  interpreted part is mainly label placement and per-feature loops.

### 10.4 GUI frame cost

Measured over 600 frames with the Region, Map, Style, Output and Projects windows visible:
**≈ 0.8 ms of Python per frame**, against an 8.3 ms budget at 120 FPS. The largest part is the Region
panel at 0.42 ms, because it re-reads the PBF header each frame to check coverage (see §12). The map
view, including the HUD, costs 0.11 ms. Pan and zoom are pure GPU texture placement, so they stay
smooth regardless of image size.

### 10.5 Memory

* The engine holds parsed layers (`float64` coordinates: ~27 MB for 1.67 M points plus offsets) and up
  to 40 cached group files.
* A 3000 × 2250 RGBA image is 27 MB; the finishing pass creates several float32 copies (27–81 MB each).
* Watercolor allocates 6 full-image float32 noise and coordinate fields (≈ 160 MB at 6.75 MP). Very
  large posters (> 40 MP) need several GB, and the Output panel warns about them.

---

## 11. Testing and verification

There is no unit test suite yet; verification so far has been end to end:

* **Headless renders** via the CLI or `Renderer` directly; output images were inspected visually for
  all styles and several regions (`examples/`).
* **Pixel-identical regression check:** after the module split, renders were compared with
  pre-refactor renders (`max diff = 0`). Rendering is deterministic: all randomness is seeded from `seed`.
* **GUI screenshots:** `python main.py --frames N --screenshot out.png` runs N frames, exits and saves
  the window via `hello_imgui.final_app_window_screenshot()`. For specific states, a script subclasses
  `App`, drives it in `pre_frame()` (apply a style, search, focus a tab, zoom) and exits once rendered.
* **Engine protocol test:** two renders in a row (the first is coalesced away), an export with DPI
  metadata, and Nominatim search.
* Use `RENDER_OSM_HOME` to isolate test data. Scripts that start the engine must be files with an
  `if __name__ == "__main__"` guard: spawn re-imports the main module, which fails for stdin scripts.

Good next steps are pytest tests for `parse.assemble_rings`, `pathutil.path_from_parts`, `MapFrame`,
`page_layout`, the label glyph layout and golden-image comparisons per style on a small fixture data set.

---

## 12. Known limitations and future work

**Known limitations**

* **Sea fill untested on real data:** the available PBF has no coastline and Overpass was unavailable.
  Test with a coastal Geofabrik extract (e.g. a Dutch or Italian province).
* **No pinch-to-zoom:** GLFW does not deliver macOS magnify gestures. Two-finger scrolling is the
  zoom gesture instead.
* **Overpass reliability** is outside our control; the app degrades gracefully, but large areas need PBFs.
* **Cancellation granularity:** a superseded render stops only at the next stage boundary (up to
  ~0.5 s of wasted work).
* **Hand interactions** (trackpad feel, picker dragging, file dialogs) were verified only through
  automated runs and screenshots so far.

**Performance ideas** (by expected gain)

1. **Labels:** cache joined street chains and glyph metrics per (data, layout); vectorize chain
   joining; avoid `round()` keys (use integer arrays and `np.unique`). Could save ~0.3–0.4 s per render.
2. **Finishing:** compute in `float16` or at half resolution for low-frequency terms (mottling, stains,
   vignette are smooth); reuse paper textures between renders of the same size.
3. **Watercolor:** process each wash only inside the bounding box of its mask (most layers cover a
   fraction of the image); share blurs between layers.
4. **Region panel:** compute `covers` from the cached coverage instead of re-reading the PBF header
   every frame.
5. **Parsing:** convert JSON geometry with `np.fromiter` over flattened values, or store parsed groups
   directly from the PBF extractor (skip the JSON round trip).
6. **PBF extraction:** pre-cut the area with the `osmium` command-line tool (`osmium extract -b`, seconds)
   when it is installed, then run the existing scan on the small file.
7. **Parallel rendering:** render the finishing pass in horizontal bands across a process pool, or
   overlap data loading with rendering.

**Cache housekeeping:** the cache is never pruned automatically. The Cache tab lists the downloaded
areas and deletes them by hand (plus stale files in one click). An LRU size limit that keeps pieces
used by saved projects would remove the manual step. Areas fully covered by a newer, larger download
could also be detected and offered for deletion.

**Feature ideas**

* Vector export (SVG/PDF via `skia.SVGCanvas` / `skia.PDF`) for the purely vector styles.
* More styles (e.g. Japanese ink, mid-century screen print), style thumbnails in the preset combo.
* Rotated maps, custom paper sizes with bleed, multiple map insets.
* Label refinements: avoid labels over buildings in poster styles, curved area labels, better
  multi-line place names.
* Undo/redo for style edits (the signature dicts already capture full state).
* Packaging: a standalone app bundle (PyInstaller or Briefcase).
