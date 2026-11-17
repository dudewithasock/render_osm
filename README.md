# Render OSM tiles in various graphical styles

A desktop app that loads OpenStreetMap data for a region and renders it as a map in
technical or artistic styles: clean cartography, blueprint, minimal posters, watercolor,
antique engraving, pencil sketch, neon and more. It has a Dear ImGui interface with a
docking layout, smooth trackpad navigation, saved projects and print-resolution export.

![Render OSM main window](examples/screenshot_main_window.jpg)

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py                  # start the GUI
```

On first start the app opens Köln in the *Vintage* style. If a matching `.osm.pbf` file
is available (see [Data sources](#data-sources)), no internet access is needed for the map data.

## Examples

All nine built-in styles on five places, rendered with the presets as they are (no manual
tweaking). Click an image for the full size; all files are in [`examples/`](examples/).

| | |
|:---:|:---:|
| <a href="examples/koeln_vintage.jpg"><img src="examples/koeln_vintage.jpg" width="420"></a><br>**Köln** · Vintage | <a href="examples/koeln_neon.jpg"><img src="examples/koeln_neon.jpg" width="420"></a><br>**Köln** · Neon Night |
| <a href="examples/aachen_pastel.jpg"><img src="examples/aachen_pastel.jpg" width="420"></a><br>**Aachen** · Pastel Blocks | <a href="examples/monschau_cartographic.jpg"><img src="examples/monschau_cartographic.jpg" width="420"></a><br>**Monschau** · Cartographic |

| | | |
|:---:|:---:|:---:|
| <a href="examples/koeln_noir.jpg"><img src="examples/koeln_noir.jpg" width="270"></a><br>**Köln** (6 km) · Noir Poster | <a href="examples/bonn_watercolor.jpg"><img src="examples/bonn_watercolor.jpg" width="270"></a><br>**Bonn** · Watercolor | <a href="examples/bonn_blueprint.jpg"><img src="examples/bonn_blueprint.jpg" width="270"></a><br>**Bonn** · Blueprint |
| <a href="examples/aachen_pencil.jpg"><img src="examples/aachen_pencil.jpg" width="270"></a><br>**Aachen** · Pencil Sketch | <a href="examples/bruehl_ivory.jpg"><img src="examples/bruehl_ivory.jpg" width="270"></a><br>**Brühl** · Ivory Poster | |

Each example was rendered with one command, for example:

```bash
python main.py render --lat 50.7340 --lon 7.1000 --width-km 2.5 --name Bonn \
       --style Watercolor --size 1440x1800 -o bonn_watercolor.png
```

## Screenshots

| | | |
|:---:|:---:|:---:|
| <a href="examples/screenshot_style_editor.jpg"><img src="examples/screenshot_style_editor.jpg" width="270" alt="Style editor"></a><br>**Style editor**: filter ~120 parameters; the preview re-renders as you edit | <a href="examples/screenshot_place_search.jpg"><img src="examples/screenshot_place_search.jpg" width="270" alt="Place search and region picker"></a><br>**Place search** and fine-tuning the region on the map | <a href="examples/screenshot_imgui_demo.jpg"><img src="examples/screenshot_imgui_demo.jpg" width="270" alt="Dear ImGui demo"></a><br>**Help → Dear ImGui Demo**, docked like any other panel |

More: [Blueprint at 100 % zoom with the layer filter](examples/screenshot_layers_zoom.jpg) ·
[region picker close-up](examples/screenshot_region_picker.jpg) ·
[main window](examples/screenshot_main_window.jpg)

## The window

| Panel | What it does |
|---|---|
| **Region** | Place search (Nominatim), interesting-place presets, a name that follows the region automatically (unless you type one), center and width, *Use current view* (take the region from the Region Picker or a zoomed Map view), data source, and a "load missing data" control |
| **Layers** | Feature filter: water, nature, land use, buildings, road classes, rail, points (trees, traffic signs and signals, stops, POIs) and labels, with live feature counts |
| **Output** | Image size presets (screen, A4/A3/A2 @ 300 dpi, posters), DPI, *Lock aspect ratio* (off: the region can take any shape), the region's rotation, preview quality, render and export |
| **Map** | The rendered map: scroll bars, smooth zoom, 100 % = one image pixel per screen pixel |
| **Region Picker** | OSM tile map with the region rectangle. Move it by its center handle, resize it at the corners, rotate it with the round handle, or draw a new one. A rotated region shows a dashed box: the area whose data is loaded. Cached areas are outlined in blue |
| **Style** | Style preset plus about 120 parameters (colors, widths, patterns, effects, frame and title); save your own styles |
| **Projects** | Save and load region + layers + style + output together with the render and, optionally, the map data (*with map data*); thumbnail gallery |
| **Log** | Messages, download and render errors |
| **Cache** | Where the OSM data and map tiles are cached and how much space they take; the cached areas with size, layer groups, download date and the projects using them; *Show* centers the Region Picker on an area and highlights it; delete areas or remove stale files |

Every panel is dockable: drag tabs to rearrange, and use *View → Restore Layout* to reset.
**Help → Dear ImGui Demo** opens the full ImGui demo (also *ImPlot Demo*, *Style Editor*, *Metrics*).

<img src="examples/screenshot_region_picker.jpg" width="640" alt="Region picker">

*The Region Picker: drag the center handle to move the region, a corner to resize it, the round
handle to rotate it; Shift-drag draws a new one. Dragging anywhere else pans the map. The rectangle
has the aspect ratio of the output image unless* Lock aspect ratio *is off.*

### Navigation (map view and region picker)

| Input | Action |
|---|---|
| Two-finger scroll / mouse wheel | zoom at the cursor (animated) |
| Drag (one finger, left or middle button) | pan |
| *Render → Scrolling zooms* switched off | scrolling pans, ⌘/Ctrl + scroll zooms |
| Double-click / ⌥ + double-click | zoom in / out |
| `F` or `0`, `1`, `+`/`-`, arrows | fit, actual pixels, zoom, pan |
| `R` / `Shift+R` | render preview / full resolution |
| ⌘S, ⌘O, ⌘E | save project, open project, export image |
| Picker: drag center handle / corner | move / resize the region (aspect follows the output unless unlocked) |
| Picker: drag round handle | rotate the region (Shift: 15° steps; double-click it: back to 0°) |
| Picker: Shift-drag or right-drag | draw a new region |
| Picker: double-click | center the region there |

Changes re-render automatically (debounced) at the preview quality you choose (25/50/100 %).
All sizes scale with the image, so a preview looks like the final export. *Export image…* saves
the image shown in the Map view: click *Full Render* first for the full resolution, or export the
preview as it is (its DPI is scaled, so it prints at the same size).

## Styles

| Style | Look |
|---|---|
| Cartographic | Clean technical map in the spirit of the standard OSM style |
| Blueprint | Cyanotype drafting sheet: coordinate frame, grid, title block, hatched water |
| Noir Poster / Ivory Poster | Minimal city posters with a letter-spaced title band |
| Watercolor | Washes with bleeding, blotchy pigment and edge darkening on textured paper |
| Vintage | Antique engraving: waterlines, hatched blocks, tree symbols, cartouche, compass rose, stains, sepia |
| Pencil Sketch | Multi-pass jittery graphite lines, cross-hatching, stippled parks |
| Neon Night | Glowing synthwave streets |
| Pastel Blocks | Flat, playful candy-colored buildings with soft shadows |

Each style is just a set of parameter values, so effects can be mixed freely: add watercolor
washes to the blueprint, or waterlines to a poster. *Save style as…* stores your variant in
the app's config folder (`styles/*.json`).

## Data sources

### Recommended: download an extract once, then work offline

1. Open <https://download.geofabrik.de> and drill down to the smallest file that contains
   your area (country → state → district). For example, *Regierungsbezirk Köln* is 225 MB
   and covers Köln, Bonn, Aachen and the Eifel.
2. Download the `.osm.pbf` file into the `downloads/` folder of this repository. It is found
   automatically. Alternatively, use *Region → Add .osm.pbf file…* for files stored elsewhere.
3. Keep the data source on *Auto*. Whenever a file covers the region, it is used instead of
   the internet.

The first render of an area scans the file once (about a minute for a 225 MB district file)
and caches a generous area around the region, so moving or resizing the region nearby loads
instantly. Because every scan reads the whole file anyway, it extracts about 60 % more on every
side (rounded to 0.01°) with all layer groups: for a small region the cached area is several times
larger than the region, and nearby regions or other layers need no further scan. While data loads,
the status shows its source: a drive icon and the file name for a local file, a cloud icon and
*Overpass API* for an online download. Reading `.osm.pbf` files needs the `osmium` package
(included in `requirements.txt`).

**Faster with a DuckDB index (optional):** in the **Cache** tab, *Index local .osm.pbf files with
DuckDB* imports a file once into a DuckDB database (about 10 s for the Köln district) and then loads
any area of it in about a second, instead of scanning the whole file each time (about half a minute).
The database takes about twice the file's size (Köln: ~460 MB), and DuckDB's spatial extension
(~80 MB) is downloaded once; both are listed in the Cache tab and can be deleted there. It needs the
`duckdb` package (in `requirements.txt`); without it, or with the option off, the app scans the file.
Geofabrik updates its extracts daily; download a new file whenever you want fresher data.

### Overpass API: quotas and limitations

Without a local file covering the region, the app falls back to the public
[Overpass API](https://wiki.openstreetmap.org/wiki/Overpass_API). It requests only the
layer groups you enable, in one combined query, and caches the result. That is fine for
an occasional small region, but the public servers are shared, free and often overloaded.
The main instance, overpass-api.de, publishes these
[fair-use rules](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html)
(as of November 2026):

| Limit | overpass-api.de |
|---|---|
| Daily fair use | fewer than 10,000 queries **and** less than 1 GB downloaded per day; for regular use the wiki suggests about 100× less (≈100 queries, ≈10 MB per day) |
| Concurrency | per-IP slots; each query blocks a slot for its run time plus a cool-down, which can be a multiple of the run time under load; no parallel scripts |
| Busy slots | a query waits up to 15 s for a free slot, then fails with **HTTP 429** |
| Per-query resources | default 180 s run time and 512 MiB memory; a query is only admitted if it needs at most half of the server's remaining resources, otherwise **HTTP 504** |
| After an error | pause 30 s before the next request |
| Bulk data | not intended for it; use extracts or planet files instead |

What this means in practice:

* **Volume adds up quickly.** Buildings dominate: about 40 km² of dense city (central Köln)
  is roughly 100 MB of Overpass JSON, 65 MB of it buildings. A single city centre with all
  layers already exceeds the suggested ≈10 MB per day for regular use.
* **Waiting and failures are normal.** While developing this app, one small query needed about
  7 minutes including retries, and at other times all public servers answered HTTP 502/504 ("at capacity")
  for over ten minutes.
* **What the app does about it:** it requests no extra memory and a 120 s timeout (modest
  limits are admitted more often), pauses at least 30 s after HTTP 429, backs off
  exponentially on 502/503/504, and then tries other public instances
  (overpass.private.coffee, maps.mail.ru). Every download is cached, and a region
  can be assembled from several cached pieces: moving or resizing it downloads only the newly
  exposed strips, not the whole area again. You can pick the preferred server in the Region panel.

### Other online services

* **Place search** uses [Nominatim](https://operations.osmfoundation.org/policies/nominatim/):
  at most one request per second, only when you press *Search*.
* **The Region Picker** shows tiles from tile.openstreetmap.org (or CARTO) following the
  [tile usage policy](https://operations.osmfoundation.org/policies/tiles/): it only loads
  visible tiles, at most two at a time, and caches them on disk for 30 days.

Sea areas are filled from `natural=coastline` lines: OSM coastlines have land on their left,
so samples on both sides of each coastline segment vote which areas of the map are sea.

## Headless rendering

```bash
python main.py render --lat 50.7340 --lon 7.1000 --width-km 2.5 --name Bonn \
       --style Watercolor --size 3508x4961 --dpi 300 -o bonn.png
python main.py render --lat 50.9385 --lon 6.958 --width-km 2 --rotation 30 --style Vintage -o koeln_30.png
python main.py render --project "~/Documents/RenderOSM Projects/Köln" -o koeln.png
python main.py render --help
```

## Where things are stored (macOS)

| What | Location |
|---|---|
| Projects | `~/Documents/RenderOSM Projects/<name>/` (`project.json`, `render.png`, `thumb.jpg`, and `osm/*.json.gz` with the map data, so projects open offline) |
| Settings, session, styles, window layout | `~/Library/Application Support/RenderOSM/` |
| OSM data and tile cache, DuckDB index | `~/Library/Caches/RenderOSM/` (see the **Cache** tab) |

Set `RENDER_OSM_HOME=/some/folder` to keep everything in one place instead.

## Architecture

```
main.py       entry point (GUI, or `main.py render …` for the CLI)
config.py     app name/version, paths, persistent settings
geo.py        Web Mercator projection, region → pixel frame
engine.py     render worker *process*; results come back through shared memory
project.py    project save/load, size and region presets
cli.py        headless rendering
gui/          imgui-bundle (Dear ImGui docking branch + Hello ImGui) user interface
render/       skia renderer: styles, layers, labels, overlays, raster effects (numpy / OpenCV)
osm/          Overpass + PBF loading, tag classification, numpy geometry parsing
downloads/    put .osm.pbf extracts here (git-ignored)
examples/     rendered examples used in this README
doc/          design documentation
```

Run everything from the repository root (`python main.py`); the modules import each
other as top-level modules (`from render import style`).

**For the full design (GUI stack, libraries, data pipeline, rendering, artistic effects,
project format and performance), see [`doc/DESIGN.md`](doc/DESIGN.md).**

* **Why imgui-bundle instead of Dear PyGui?** imgui-bundle exposes the real, current
  Dear ImGui (docking branch) in immediate mode, with dock layouts defined in code,
  direct access to input (e.g. horizontal trackpad scrolling) and draw lists, ImPlot and
  native file dialogs. Dear PyGui is a retained-mode wrapper (items plus callbacks); it can
  also show the ImGui demo, but dock layouts can only be restored from an init file.
* Skia keeps the Python GIL while drawing, so rendering runs in a separate process
  and the GUI stays at its normal frame rate during long renders.
* Geometry is stored as flat numpy arrays and converted to skia paths through skia's
  binary path format, about 50× faster than building paths point by point. A
  1600×1200 render of a dense city center takes about 1–2 s.

## Using and selling the maps

* **Map data:** © OpenStreetMap contributors, available under the
  [Open Database License (ODbL)](https://www.openstreetmap.org/copyright). Rendered maps may be
  used for anything, including selling them, as long as they credit OpenStreetMap. Every map
  carries *© OpenStreetMap contributors · openstreetmap.org/copyright* by default
  (*Style → Frame & title → OSM attribution*). If you switch it off, the app asks before exporting;
  then credit OpenStreetMap next to the image instead (e.g. on the back of a print).
* **Fonts:** the styles use fonts bundled with the app ([`render/fonts/`](render/fonts/)), all under
  the SIL Open Font License, which allows commercial use of what you make with them. The font
  picker lists them first. For other fonts installed on your computer, check their license before
  selling prints.
* **Styles and decorations** (paper, washes, hatching, compass rose, cartouche, frames) are drawn by
  the app's own code; no third-party images are used.
* **Region Picker tiles** are only shown in the app and never appear in renders. They come from the
  OSM tile servers under their [tile usage policy](https://operations.osmfoundation.org/policies/tiles/)
  and from CARTO, whose free basemaps are meant for non-commercial use.

This is general information, not legal advice.
