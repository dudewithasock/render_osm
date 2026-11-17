"""Cache panel: where the OSM data and map tiles are cached, how big they are, and which areas."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from imgui_bundle import ImVec2, ImVec4, hello_imgui, imgui
from imgui_bundle import icons_fontawesome_6 as fa

from config import OVERPASS_CACHE_DIR, PBF_INDEX_DIR, TILE_CACHE_DIR
from osm import cache_info, duck
from project import PROJECT_FILE

from .common import ACCENT, GREEN, em, fmt_bytes, help_marker, reveal, short_path

SELECTED_ROW = ImVec4(0.02, 0.4, 0.95, 0.35)  # the Region Picker highlights the area in this blue
# Rescan intervals (s) while the tab or the picker outlines are shown: the OSM cache folder (a quick
# directory listing), the saved projects (to tell which areas they use), and the tile and index
# folders (thousands of files, summed up in a thread).
CACHE_RESCAN_S, PROJECTS_RESCAN_S, FOLDERS_RESCAN_S = 5, 10, 30


def _intersects(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class CachePanel:
    """Storage locations and sizes, cached areas (Show / Delete), stale-file cleanup.

    The area selected with Show is highlighted in the table and in the Region Picker."""

    def __init__(self, app):
        self.app = app
        self.summary: cache_info.CacheSummary | None = None
        self._version = -1
        self.tiles: tuple[int, int] | None = None
        self.index: tuple[int, int] | None = None  # (bytes, index files) of the DuckDB PBF index folder
        self._tiles_busy = False
        self._tiles_at = 0.0
        self.selected: tuple | None = None  # bbox of the area chosen with Show
        self._projects: list[tuple[str, float, float]] = []
        self._projects_at = 0.0
        self.confirm = None  # area (or "stale") waiting for confirmation

    # ------------------------------------------------------------------ data
    def refresh(self, force: bool = False):
        """Rescan when data changed or every few seconds (a scan takes well under a millisecond)."""
        s = self.summary
        if (force or s is None or self._version != self.app.data.version
                or time.time() - s.scanned_at > CACHE_RESCAN_S):
            self.summary = cache_info.scan()
            self._version = self.app.data.version
            if self.selected is not None and all(a.bbox != self.selected for a in self.summary.areas):
                self.selected = None  # deleted (here or by hand)

    def areas(self) -> list:
        """Cached areas, also used by the Region Picker to outline them."""
        self.refresh()
        return self.summary.areas

    def _refresh_tiles(self):
        """Tile cache size in a thread: thousands of small files take a moment to stat."""
        if self._tiles_busy:
            return
        self._tiles_busy, self._tiles_at = True, time.time()

        def run():
            try:
                self.tiles = cache_info.dir_size(TILE_CACHE_DIR)
                size, _files = cache_info.dir_size(PBF_INDEX_DIR)
                self.index = (size, len(duck.index_files()))
            finally:
                self._tiles_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _project_centers(self) -> list[tuple[str, float, float]]:
        """(name, lat, lon) of saved projects, to tell which areas they use (re-read every 10 s)."""
        if time.time() - self._projects_at > PROJECTS_RESCAN_S:
            out = []
            for f in Path(self.app.settings.projects_dir).glob(f"*/{PROJECT_FILE}"):
                try:
                    d = json.loads(f.read_text())
                    r = d.get("region", {})
                    out.append((d.get("name", f.parent.name), float(r["center_lat"]), float(r["center_lon"])))
                except (OSError, ValueError, KeyError):
                    continue
            self._projects, self._projects_at = out, time.time()
        return self._projects

    # ------------------------------------------------------------------ gui
    def gui(self):
        # Storage on top, the cached areas below. Both sections size to their content and the tab
        # scrolls as a whole, so nothing is cut off in the short bottom dock.
        self.refresh()
        if self.tiles is None or time.time() - self._tiles_at > FOLDERS_RESCAN_S:
            self._refresh_tiles()
        self._storage_gui()
        self._areas_gui()
        self._confirm_popup()

    def _storage_gui(self):
        s = self.summary
        imgui.separator_text(f"{fa.ICON_FA_HARD_DRIVE} Storage")
        if not imgui.begin_table("##storage", 5, imgui.TableFlags_.sizing_fixed_fit):
            return
        self._storage_row("OSM data", OVERPASS_CACHE_DIR, s.total_bytes, s.n_files, "files")
        imgui.table_next_column()
        imgui.begin_disabled(not s.stale)
        label = f"({len(s.stale)}, {fmt_bytes(s.stale_bytes)})" if s.stale else "(none)"
        if imgui.small_button(f"{fa.ICON_FA_BROOM} Remove stale files {label}"):
            self.confirm = "stale"
        imgui.end_disabled()
        help_marker("Stale files are parse caches written by older versions of the app and leftovers of "
                    "interrupted downloads. They are never used again and can always be removed.")
        tb, tn = self.tiles if self.tiles else (None, None)
        self._storage_row("Map tiles", TILE_CACHE_DIR, tb, tn, "tiles")
        ib, in_ = self.index if self.index else (None, None)
        self._storage_row("PBF index", PBF_INDEX_DIR, ib, in_, "files")
        imgui.table_next_column()
        imgui.begin_disabled(not ib)
        if imgui.small_button(f"{fa.ICON_FA_TRASH} Delete##index"):
            self.confirm = "index"
        imgui.end_disabled()
        imgui.end_table()
        self._index_option()

    def _index_option(self):
        """Checkbox for the DuckDB index of local .osm.pbf files (Settings: pbf_index)."""
        st = self.app.settings
        ok = duck.available()
        imgui.begin_disabled(not ok)
        _, st.pbf_index = imgui.checkbox("Index local .osm.pbf files with DuckDB (faster)", st.pbf_index and ok)
        imgui.end_disabled()
        if not ok:
            imgui.same_line()
            imgui.text_disabled("needs: pip install duckdb")
        help_marker("Off: every new area is read by scanning the whole file (about half a minute for a "
                    "225 MB district file); nothing else is stored.\n\n"
                    "On: the file is imported once into a DuckDB database (about 10 s), and every area "
                    "after that loads in about a second. The database takes about twice the file's size "
                    "(Köln district, 225 MB: ~460 MB); DuckDB's spatial extension (~80 MB) is downloaded "
                    "once for the import. Both are stored in the PBF index folder shown above and can be "
                    "deleted at any time; the app then scans the file again.")
    def _areas_gui(self):
        s = self.summary
        imgui.separator_text(f"{fa.ICON_FA_MAP} Cached areas ({len(s.areas)})")
        if not s.areas:
            imgui.text_disabled("Nothing cached yet. Data is cached per downloaded area when a region is loaded.")
        else:
            self._areas_table(s.areas)

    def _storage_row(self, label, path, size, count, unit):
        imgui.table_next_row()
        imgui.table_next_column()
        imgui.text(label)
        imgui.table_next_column()
        if imgui.text_link(f"{short_path(str(path))}##{label}"):
            reveal(str(path))
        imgui.set_item_tooltip(f"{path}\nClick to open the folder")
        imgui.table_next_column()
        imgui.text(fmt_bytes(size) if size is not None else "…")
        imgui.table_next_column()
        if count is not None:
            imgui.text_disabled(f"{count:,} {unit if count != 1 else unit.removesuffix('s')}")

    def _areas_table(self, areas):
        app = self.app
        fetch = app.fetch_bbox()
        projects = self._project_centers()
        flags = (imgui.TableFlags_.borders_inner_h | imgui.TableFlags_.row_bg | imgui.TableFlags_.resizable |
                 imgui.TableFlags_.sizing_stretch_prop)
        if not imgui.begin_table("##areas", 7, flags):
            return
        for name, w in (("Area", 1.6), ("Center", 1.6), ("Layer groups", 2.6), ("Data", 0.9),
                        ("Downloaded", 1.4), ("Used by", 2.0), ("", 1.4)):
            imgui.table_setup_column(name, 0, w)
        imgui.table_headers_row()
        for i, a in enumerate(areas):
            imgui.push_id(i)
            imgui.table_next_row()
            if a.bbox == self.selected:  # RowBg1 is meant for selection marking; same blue as in the picker
                imgui.table_set_bg_color(imgui.TableBgTarget_.row_bg1, imgui.get_color_u32(SELECTED_ROW))
            imgui.table_next_column()
            imgui.text(f"{a.width_km:.1f} × {a.height_km:.1f} km")
            imgui.table_next_column()
            lat, lon = a.center
            imgui.text(f"{lat:.4f}, {lon:.4f}")
            imgui.table_next_column()
            imgui.text(", ".join(sorted(a.groups)))
            if imgui.is_item_hovered():
                imgui.set_tooltip("\n".join(f"{g}: {fmt_bytes(b)}" for g, b in sorted(a.groups.items())))
            imgui.table_next_column()
            imgui.text(fmt_bytes(a.size))
            imgui.table_next_column()
            imgui.text(time.strftime("%Y-%m-%d %H:%M", time.localtime(a.mtime)))
            imgui.table_next_column()
            users = [n for n, plat, plon in projects
                     if a.bbox[0] <= plat <= a.bbox[2] and a.bbox[1] <= plon <= a.bbox[3]]
            if _intersects(a.bbox, fetch):
                imgui.text_colored(GREEN, "current region")
                if users:
                    imgui.same_line()
            if users:
                imgui.text_disabled(", ".join(users[:3]) + (" …" if len(users) > 3 else ""))
                if imgui.is_item_hovered():  # the column is often too narrow for the names
                    imgui.set_tooltip("Saved projects in this area:\n" + "\n".join(users))
            imgui.table_next_column()
            if imgui.small_button(f"{fa.ICON_FA_LOCATION_CROSSHAIRS} Show"):
                self.selected = a.bbox
                app.show_picker(reframe=False)
                app.picker.show_area(a.bbox)
            imgui.set_item_tooltip("Center the Region Picker on this area (the zoom stays) and highlight it")
            imgui.same_line()
            if imgui.small_button(f"{fa.ICON_FA_TRASH}"):
                self.confirm = a
            imgui.set_item_tooltip("Delete this area's cached data")
            imgui.pop_id()
        imgui.end_table()

    def _confirm_popup(self):
        if self.confirm is not None:
            imgui.open_popup("Delete cached data?")
        opened, _ = imgui.begin_popup_modal("Delete cached data?", None, imgui.WindowFlags_.always_auto_resize)
        if not opened:
            return
        c = self.confirm
        if c == "index":
            ib = self.index[0] if self.index else 0
            imgui.text(f"Delete the DuckDB index of the local .osm.pbf files ({fmt_bytes(ib)})?")
            imgui.text_disabled("It is built again (about 10 s per file) when the option is on and a\n"
                                "region needs data from a local file; cached areas are not affected.")
        elif c == "stale":
            imgui.text(f"Remove {len(self.summary.stale)} stale files ({fmt_bytes(self.summary.stale_bytes)})?")
            imgui.text_disabled("Old parse caches and leftovers of interrupted downloads; nothing is lost.")
        elif c is not None:
            imgui.text(f"Delete the cached data of the {c.width_km:.1f} × {c.height_km:.1f} km area "
                       f"({fmt_bytes(c.size)})?")
            imgui.text_disabled("It is downloaded or extracted again when a region needs it. Saved projects\n"
                                "with map data restore their part when they are opened.")
            if _intersects(c.bbox, self.app.region_bbox()):
                if self.app.has_project_data():
                    imgui.text_colored(GREEN, "The open project's stored map data is copied back into the "
                                              "cache right away,\nso the project stays available offline.")
                else:
                    imgui.text_colored(ACCENT, "The current region uses this area and the open project has no "
                                               "stored map data:\nit has to be downloaded again. Save the "
                                               "project with map data first to keep an offline copy.")
        if imgui.button("Delete", ImVec2(em(6), 0)):
            if c == "index":
                files = [p for p in PBF_INDEX_DIR.rglob("*") if p.is_file()]
            else:
                files = self.summary.stale if c == "stale" else (c.files if c is not None else [])
            freed = cache_info.delete(files)
            if c == "index":
                self._refresh_tiles()
            self.app.data.invalidate()
            self.app.restore_project_data(force=True)  # the open project's part comes back offline
            self.refresh(force=True)
            hello_imgui.log(hello_imgui.LogLevel.info, f"Freed {fmt_bytes(freed)} of cache")
            self.confirm = None
            imgui.close_current_popup()
        imgui.same_line()
        if imgui.button("Cancel", ImVec2(em(6), 0)):
            self.confirm = None
            imgui.close_current_popup()
        imgui.end_popup()
