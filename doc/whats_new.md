# What's new

Changes in each release of Render OSM, newest first. For how things work inside, see
[DESIGN.md](DESIGN.md).

## Next release (unreleased)

### Fixes

* **Empty maps after restoring a project's map data:** a project saved while its region was only
  partly cached stored that partial data as if it covered the whole region. Once it was restored
  (e.g. after deleting a cached area in the Cache tab), the region looked completely cached, so no
  data was loaded and the map rendered nearly empty. The map data is now stored piece by piece, each
  piece named after the area it really covers, so the app still loads what is missing.

### Upgrading from 0.4.0

* A project saved with 0.4.0 or earlier from a partly cached region may carry incomplete map data.
  If a region renders nearly empty although the Region tab says "all data cached", delete the
  project's `osm` folder and the region's cached area (Cache tab), load the data again and save.

## 0.4.0

### Rotated regions and free proportions

* **Rotate the region:** drag the round handle above the region in the Region Picker (Shift snaps
  to 15°, a double-click on it turns the region upright again), or set the angle under *Output →
  Image size → Rotation*. The map shows the region upright, so the city is drawn at that angle; the
  compass turns to keep pointing north, and the coordinate frame and grid follow the slanted
  meridians and parallels. The rotation is saved with the project (`--rotation` on the command line).
* **Data area shown:** a rotated region shows a dashed box around it in the picker: the area whose
  map data is loaded, a bit more than the region itself.
* **Any proportions:** with *Output → Lock aspect ratio* switched off, resizing the region in the
  picker changes its shape freely; the image height follows (the width in pixels stays) and the
  size preset shows *Custom*. The setting is saved with the project.
* **Moving the region by its center:** the region now moves only by the handle in its center.
  Dragging anywhere else pans the map, so a region that fills the view no longer gets in the way.
* **Where the data comes from:** while map data loads, the progress message shows its source: a drive
  icon and the file name for a local `.osm.pbf` file, a cloud icon and *Overpass API* for an online
  download. The log names the source when the data is ready.

### Faster local map data

* **Faster file scan:** reading a new area from a local `.osm.pbf` file takes about a third less time
  (Köln district: ~35 s instead of ~50 s), and the cached area keeps only what touches it: about a
  third of the disk space for the same map.
* **Optional DuckDB index:** in the Cache tab, *Index local .osm.pbf files with DuckDB* imports a file
  once (about 10 s) and then loads any area of it in about a second. The index takes about twice
  the file's size (Köln: ~460 MB, plus a one-time ~80 MB download of DuckDB's spatial extension) and
  can be deleted in the Cache tab; with the option off, the app scans the file as before. Needs the
  `duckdb` package (`pip install -r requirements.txt`).

## 0.3.1

### Exporting, previews and offline data

* **Export saves what you see:** *Export image…* saves the image shown in the Map view as it is,
  the preview or the full render, instead of always rendering at full resolution. A preview is saved
  with its DPI scaled down, so it prints at the same size. For the final print-quality file, click
  *Full Render* first. The Output panel shows which image an export will save.
* **Changing the preview quality re-renders the preview**, in both directions (before, going back
  to a lower quality kept the sharper image). A full render on screen is still kept.
* **No downloads for the margin:** the app loads a margin of about 8 % around the region, so
  features at the edge are complete. Gaps that lie only in this margin, for example after the map's
  proportions changed slightly, no longer count as missing data. They used to start a download of a
  thin strip (and keep doing so while Overpass was busy).
* **Offline first:** when cached data is missing (e.g. after deleting a cached area in the Cache
  tab), the open project's stored map data is copied back into the cache right away, before any
  download. *Load missing data* uses it first as well. The delete confirmation tells you whether the
  open project has such an offline copy.

### Upgrading from 0.3.0

* Projects saved before 0.2.0, or saved while the *with map data* option was off, have no offline
  copy of their map data. Save them once (with *with map data* on) to add it.

## 0.3.0

### Ready for selling prints

* **Bundled fonts:** the styles now use nine fonts that come with the app, free look-alikes of the
  macOS fonts they were designed with (for example Libre Baskerville for Baskerville, Jost for
  Futura). All are under the SIL Open Font License, which allows commercial use of what you make
  with them, and they look the same on every computer. The font picker lists them first; fonts
  installed on your computer are still available below them. See `render/fonts/README.md`.
* **Complete OpenStreetMap credit:** maps now read *© OpenStreetMap contributors ·
  openstreetmap.org/copyright*, which also points to the data license (ODbL) as it requires.
* **Export check:** exporting a map with the credit switched off asks first: add the credit, export
  without it (when you credit OpenStreetMap next to the image yourself), or cancel.

### Upgrading from 0.2.0

* Projects and saved styles from 0.2.0 or earlier switch to the bundled fonts when they are opened
  (Vintage text becomes slightly smaller, so it keeps its size on the map). A font you pick from the
  installed fonts afterwards stays as chosen.

## 0.2.0

### Smarter caching of map data

* **Moving a region no longer downloads it again.** A region is now put together from all cached
  pieces that overlap it, and only the parts still missing are downloaded. Nudging or enlarging a
  region costs a thin strip of new data instead of the whole area. Features on the borders between
  pieces are loaded only once.
* **Projects keep their map data.** Saving a project also stores its OSM data in the project folder
  (`osm/*.json.gz`, cropped to the region and compressed: about 2 MB for a 3 km city center). Opening
  the project puts the data back into the cache, so the project opens offline, after a cache cleanup
  and on another computer. Turn it off with *with map data* next to the Save button.
* **New Cache tab** (bottom dock, next to Projects and Log):
  * where the OSM data and the map tiles are cached and how much space they take; click a path to
    open the folder
  * every cached area with its size, layer groups, download date and the projects that use it
  * *Show* selects an area: the Region Picker centers on it without changing the zoom and
    highlights it, also when the outlines are switched off; the trash button deletes it
  * *Remove stale files* deletes leftovers that are never read again
* **Cached areas in the Region Picker** are outlined in blue with their size. Toggle them with the
  *Cached areas* checkbox in the picker's toolbar.
* The *Layer groups* list in the Region panel marks groups that are only partly cached.

### Layout and smaller changes

* **New default layout:** Output is now a tab next to Style on the right, Region and Layers use the
  full height on the left, and the bottom dock holds Projects, Cache and Log. A layout you arranged
  yourself is kept; *View → Restore Layout* switches to the new default.
* Zooming in the Region Picker stays smooth until the animation ends, also with *Enable idling* on.
* The empty Map view now points to the renamed *Preview* button.

### Region names

* The region name (the map title, the name of new projects and the label in the Region Picker) now
  follows the region. After you move it, the app looks up the town or district at its center. A name
  you type stays as it is; clear the field to make it automatic again. Before, the name stayed
  "Köln" wherever the region went.

### Upgrading from 0.1.0

* The format of the parsed-data cache changed. Your downloaded data is kept and converted again when
  needed. The old parsed files show up as stale in the Cache tab and can be removed there.
* Projects saved with 0.1.0 have no map data in their folder. Save them once to add it.

## 0.1.0

The first release: the initial implementation with these core features.

* **Map data** from the Overpass API or from local `.osm.pbf` extracts (e.g. from Geofabrik), cached
  on disk; place search with Nominatim.
* **Nine built-in styles**, from clean cartography and blueprint to watercolor, antique engraving,
  pencil sketch and neon, with about 120 editable parameters and your own saved styles.
* **Layer filter:** water, nature and land use, buildings, roads, rail, points (trees, traffic signs,
  stops, POIs) and labels.
* **Desktop interface** built with Dear ImGui (imgui-bundle): docking layout, a zoomable and scrollable
  map view with trackpad gestures, a Region Picker on an OSM tile map, and the ImGui demo under Help.
* **Rendering** in a separate process: quick previews that update as you edit, and a full-resolution
  render on demand.
* **Projects:** save and open region, layers, style and output size together with the render, in a
  thumbnail gallery.
* **Export** to PNG, JPEG or TIFF up to poster size with DPI information, plus a command-line renderer
  (`python main.py render …`).
