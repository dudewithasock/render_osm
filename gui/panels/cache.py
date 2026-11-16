"""Cache panel: where the OSM data and map tiles are cached, how big they are, and which areas."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from imgui_bundle import ImVec2, hello_imgui, imgui
from imgui_bundle import icons_fontawesome_6 as fa

from config import OVERPASS_CACHE_DIR, TILE_CACHE_DIR
from osm import cache_info
from project import PROJECT_FILE

from .common import ACCENT, DIM, GREEN, em, fmt_bytes, help_marker, reveal, short_path


def _intersects(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class CachePanel:
    """Storage locations and sizes, cached areas (Show / Delete), stale-file cleanup."""

    def __init__(self, app):
        self.app = app
        self.summary: cache_info.CacheSummary | None = None
        self._version = -1
        self.tiles: tuple[int, int] | None = None
        self._tiles_busy = False
        self._projects: list[tuple[str, float, float]] = []
        self._projects_at = 0.0
        self.confirm = None  # area (or "stale") waiting for confirmation

    # ------------------------------------------------------------------ data
    def refresh(self, force: bool = False):
        """Rescan when data changed or every few seconds (a scan takes well under a millisecond)."""
        s = self.summary
        if force or s is None or self._version != self.app.data.version or time.time() - s.scanned_at > 5:
            self.summary = cache_info.scan()
            self._version = self.app.data.version

    def areas(self) -> list:
        """Cached areas, also used by the Region Picker to outline them."""
        self.refresh()
        return self.summary.areas

    def _refresh_tiles(self):
        """Tile cache size in a thread: thousands of small files take a moment to stat."""
        if self._tiles_busy:
            return
        self._tiles_busy = True

        def run():
            try:
                self.tiles = cache_info.dir_size(TILE_CACHE_DIR)
            finally:
                self._tiles_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _project_centers(self) -> list[tuple[str, float, float]]:
        """(name, lat, lon) of saved projects, to tell which areas they use (re-read every 10 s)."""
        if time.time() - self._projects_at > 10:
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
        self.refresh()
        if self.tiles is None:
            self._refresh_tiles()
        # The panel usually lives in the short, wide bottom dock: storage on the left, the areas table
        # on the right using the full height. Narrow docks stack the two sections instead.
        side_by_side = imgui.get_content_region_avail().x > em(60)
        if side_by_side:
            imgui.begin_child("##cache_left", ImVec2(em(24), 0))
        self._storage_gui()
        if side_by_side:
            imgui.end_child()
            imgui.same_line()
            imgui.begin_child("##cache_right", ImVec2(0, 0))
        self._areas_gui()
        if side_by_side:
            imgui.end_child()
        self._confirm_popup()

    def _storage_gui(self):
        app = self.app
        s = self.summary
        imgui.separator_text(f"{fa.ICON_FA_HARD_DRIVE} Storage")
        if imgui.begin_table("##storage", 4, imgui.TableFlags_.sizing_fixed_fit):
            self._storage_row("OSM data", OVERPASS_CACHE_DIR, s.total_bytes, s.n_files, "files")
            tb, tn = self.tiles if self.tiles else (None, None)
            self._storage_row("Map tiles", TILE_CACHE_DIR, tb, tn, "tiles")
            imgui.end_table()
        if imgui.button(fa.ICON_FA_ARROWS_ROTATE):
            self.refresh(force=True)
            self._refresh_tiles()
        imgui.set_item_tooltip("Rescan the cache folders")
        imgui.same_line()
        imgui.begin_disabled(not s.stale)
        label = f"({len(s.stale)}, {fmt_bytes(s.stale_bytes)})" if s.stale else "(none)"
        if imgui.button(f"{fa.ICON_FA_BROOM} Remove stale files {label}"):
            self.confirm = "stale"
        imgui.end_disabled()
        help_marker("Stale files are parse caches written by older versions of the app and leftovers of "
                    "interrupted downloads. They are never used again and can always be removed.")
        _, app.settings.show_cached_areas = imgui.checkbox("Outline cached areas in the picker",
                                                           app.settings.show_cached_areas)
        imgui.set_item_tooltip("Draw the cached areas as blue outlines in the Region Picker")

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
        imgui.text_disabled(f"{count:,} {unit}" if count is not None else "")

    def _areas_table(self, areas):
        app = self.app
        fetch = app.fetch_bbox()
        projects = self._project_centers()
        flags = (imgui.TableFlags_.borders_inner_h | imgui.TableFlags_.row_bg | imgui.TableFlags_.resizable |
                 imgui.TableFlags_.scroll_y | imgui.TableFlags_.sizing_stretch_prop)
        if not imgui.begin_table("##areas", 7, flags, ImVec2(0, imgui.get_content_region_avail().y)):
            return
        imgui.table_setup_scroll_freeze(0, 1)
        for name, w in (("Area", 1.6), ("Center", 1.6), ("Layer groups", 2.6), ("Data", 0.9),
                        ("Downloaded", 1.4), ("Used by", 2.0), ("", 1.4)):
            imgui.table_setup_column(name, 0, w)
        imgui.table_headers_row()
        for i, a in enumerate(areas):
            imgui.push_id(i)
            imgui.table_next_row()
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
            if imgui.small_button(f"{fa.ICON_FA_MAP} Show"):
                app.picker.frame_bbox(a.bbox)
                app.show_picker(reframe=False)
            imgui.set_item_tooltip("Show this area in the Region Picker")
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
        if c == "stale":
            imgui.text(f"Remove {len(self.summary.stale)} stale files ({fmt_bytes(self.summary.stale_bytes)})?")
            imgui.text_disabled("Old parse caches and leftovers of interrupted downloads; nothing is lost.")
        elif c is not None:
            imgui.text(f"Delete the cached data of the {c.width_km:.1f} × {c.height_km:.1f} km area "
                       f"({fmt_bytes(c.size)})?")
            imgui.text_colored(ACCENT if _intersects(c.bbox, self.app.fetch_bbox()) else DIM,
                               "It is downloaded or extracted again when a region needs it. Saved projects\n"
                               "with map data restore their part when they are opened.")
        if imgui.button("Delete", ImVec2(em(6), 0)):
            files = self.summary.stale if c == "stale" else (c.files if c is not None else [])
            freed = cache_info.delete(files)
            self.app.data.invalidate()
            self.refresh(force=True)
            hello_imgui.log(hello_imgui.LogLevel.info, f"Freed {fmt_bytes(freed)} of cache")
            self.confirm = None
            imgui.close_current_popup()
        imgui.same_line()
        if imgui.button("Cancel", ImVec2(em(6), 0)):
            self.confirm = None
            imgui.close_current_popup()
        imgui.end_popup()
