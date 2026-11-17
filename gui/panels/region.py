"""Region panel: place search, presets, coordinates and OSM data source."""
from __future__ import annotations

import os
import time
from pathlib import Path

from imgui_bundle import ImVec2, imgui
from imgui_bundle import icons_fontawesome_6 as fa
from imgui_bundle import portable_file_dialogs as pfd

from config import OVERPASS_ENDPOINTS
from geo import MAX_LAT, MAX_WIDTH_KM, MIN_WIDTH_KM
from osm import pbf
from osm.layers import GROUP_LABELS, groups_for_layers
from project import REGION_PRESETS

from .common import ACCENT, DIM, GREEN, RED, em, fmt_bytes, help_marker, right_align

# Range of the width slider (km); Ctrl/Cmd+click types any width between MIN_WIDTH_KM and MAX_WIDTH_KM.
WIDTH_SLIDER_KM = (0.2, 60.0)
# Above this area (km²) a hint suggests fewer layers: downloads get slow and large.
LARGE_AREA_KM2 = 60.0

class RegionPanel:
    """Place search, region presets, center/size inputs and the OSM data source section."""
    def __init__(self, app):
        self.app = app
        self.query = ""
        self.use_extent = True

    def gui(self):
        app = self.app
        r = app.project.region
        imgui.separator_text(f"{fa.ICON_FA_MAGNIFYING_GLASS} Find a place")
        imgui.set_next_item_width(-em(5.5))
        entered, self.query = imgui.input_text_with_hint("##search", "City, district, landmark…", self.query,
                                                         imgui.InputTextFlags_.enter_returns_true)
        imgui.same_line()
        if imgui.button("Search", ImVec2(-1, 0)) or entered:
            app.search.search(self.query)
        s = app.search
        if s.busy:
            imgui.text_disabled("Searching…")
        elif s.error:
            imgui.text_colored(RED, s.error)
        if s.results:
            imgui.begin_child("##results", ImVec2(-1, em(7.5)), imgui.ChildFlags_.borders)
            for i, p in enumerate(s.results):
                if imgui.selectable(f"{p.name}##{i}", False)[0]:
                    app.go_to_place(p, self.use_extent)
                if imgui.is_item_hovered():
                    imgui.set_tooltip(f"{p.name}\n{p.kind}\n{p.lat:.5f}, {p.lon:.5f}")
            imgui.end_child()
            _, self.use_extent = imgui.checkbox("Use the place's extent as map width", self.use_extent)

        imgui.separator_text(f"{fa.ICON_FA_LOCATION_DOT} Region")
        imgui.set_next_item_width(-1)
        if imgui.begin_combo("##presets", "Interesting places…"):
            for name, lat, lon, w in REGION_PRESETS:
                if imgui.selectable(name, False)[0]:
                    r.center_lat, r.center_lon, r.width_km = lat, lon, w
                    r.name, r.name_auto = name.split(" – ")[0], True
                    app.on_region_changed(reframe=True)
                    app.mark_region_named()
            imgui.end_combo()
        changed = False
        imgui.set_next_item_width(-em(5))
        c, r.name = imgui.input_text("Name", r.name)
        if c:
            # A typed name stays fixed; clearing the field makes the name automatic again.
            r.name_auto = not r.name.strip()
            if r.name_auto:
                app.request_region_name()
        if imgui.is_item_hovered():
            imgui.set_tooltip("Region name: the map's default title and the name of new projects.\n"
                              + ("Automatic: follows the region's location when you move it.\n"
                                 "Type a name to keep it fixed." if r.name_auto else
                                 "Fixed (typed by you). Clear the field to name the region automatically."))
        changed |= c
        imgui.set_next_item_width(-em(5))
        c, lat = imgui.input_double("Latitude", r.center_lat, 0.0005, 0.01, "%.5f")
        if c:
            r.center_lat = max(-MAX_LAT, min(MAX_LAT, lat))
            changed = True
        imgui.set_next_item_width(-em(5))
        c, lon = imgui.input_double("Longitude", r.center_lon, 0.0005, 0.01, "%.5f")
        if c:
            r.center_lon = (lon + 180.0) % 360.0 - 180.0
            changed = True
        imgui.set_next_item_width(-em(5))
        # Logarithmic: equal control from a close-up to an overview.
        c, w = imgui.slider_float("Width km", r.width_km, *WIDTH_SLIDER_KM, "%.2f km",
                                  imgui.SliderFlags_.logarithmic)
        if c:
            r.width_km = max(MIN_WIDTH_KM, min(MAX_WIDTH_KM, w))
            changed = True
        asp = app.map_aspect()
        area = r.width_km * r.width_km * asp
        imgui.text_disabled(f"Height {r.width_km * asp:.2f} km · area {area:.1f} km²")
        if area > LARGE_AREA_KM2:
            imgui.text_colored(ACCENT, f"{fa.ICON_FA_TRIANGLE_EXCLAMATION} Large area: downloads can be slow;")
            imgui.text_colored(ACCENT, "   consider disabling buildings and points.")
        if imgui.button(f"{fa.ICON_FA_MAP} Show in picker"):
            app.show_picker()
        if imgui.is_item_hovered():
            imgui.set_tooltip("Show the region in the Region Picker tab")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_CROP_SIMPLE} Use current view"):
            app.region_from_view()
        if imgui.is_item_hovered():
            imgui.set_tooltip("Set the region to the area visible in the Region Picker, or in the Map view\n"
                              "when it shows a (zoomed) render. The region keeps the output's aspect\n"
                              "ratio and its rotation, and is the largest one that fits the visible area.")
        if changed:
            app.on_region_changed()

        imgui.separator_text(f"{fa.ICON_FA_DATABASE} OSM data")
        self.data_gui()

    def data_gui(self):
        """Data source (auto / Overpass / local PBF), PBF files with coverage, download status."""
        app = self.app
        st = app.settings
        sources = {"auto": "Auto (local file if it covers the region)", "overpass": "Overpass API only",
                   "pbf": "Local .osm.pbf files only"}
        imgui.set_next_item_width(-1)
        if imgui.begin_combo("##source", sources.get(st.data_source, st.data_source)):
            for k, v in sources.items():
                if imgui.selectable(v, k == st.data_source)[0]:
                    st.data_source = k
                    app.on_data_settings_changed()
            imgui.end_combo()
        bbox = app.fetch_bbox()
        if st.data_source != "overpass":
            if not pbf.available():
                imgui.text_colored(ACCENT, "pyosmium missing: pip install osmium")
            for i, path in enumerate(list(st.pbf_files)):
                ok = os.path.isfile(path)
                cov = app.pbf_coverage(path) if ok else None
                # Note: pbf.covers() re-reads the file header every frame, the largest part of this panel's
                # frame cost; caching it is listed in doc/DESIGN.md §12.
                covers = cov is not None and pbf.covers(path, bbox)
                icon = fa.ICON_FA_CHECK if covers else (fa.ICON_FA_MINUS if ok else fa.ICON_FA_TRIANGLE_EXCLAMATION)
                imgui.text_colored(GREEN if covers else DIM, icon)
                imgui.same_line()
                imgui.text(Path(path).name)
                if imgui.is_item_hovered():
                    tip = path + "\n"
                    if cov:
                        tip += f"Coverage: {cov[0]:.3f},{cov[1]:.3f} – {cov[2]:.3f},{cov[3]:.3f}\n"
                    tip += "Covers the current region" if covers else "Does not cover the current region"
                    imgui.set_tooltip(tip)
                right_align(imgui.calc_text_size(fa.ICON_FA_XMARK).x + imgui.get_style().frame_padding.x * 2)
                if imgui.small_button(f"{fa.ICON_FA_XMARK}##rm{i}"):
                    st.pbf_files.remove(path)
                    app.on_data_settings_changed()
            if imgui.button(f"{fa.ICON_FA_PLUS} Add .osm.pbf file…"):
                app.open_dialog(pfd.open_file("Choose an OSM extract", str(Path.home() / "Downloads"),
                                              ["OSM PBF", "*.pbf", "All files", "*"]), self._add_pbf)
            help_marker("Download regional extracts from https://download.geofabrik.de (e.g. a city or "
                        "district file). The region is extracted once and cached; nearby regions then load "
                        "instantly. Files placed in the app's 'downloads' folder are found automatically.")
        if st.data_source != "pbf":
            imgui.set_next_item_width(-1)
            if imgui.begin_combo("##overpass", st.overpass_url.split("/")[2]):
                for ep in OVERPASS_ENDPOINTS:
                    if imgui.selectable(ep.split("/")[2], ep == st.overpass_url)[0]:
                        st.overpass_url = ep
                imgui.end_combo()
            if imgui.is_item_hovered():
                imgui.set_tooltip("Preferred Overpass server (others are used as fallback)")
        _, st.auto_fetch = imgui.checkbox("Download missing data automatically", st.auto_fetch)
        ds = app.data.status
        groups = groups_for_layers(app.project.layers)
        files, missing = app.map_files()  # memoized in DataManager
        if ds.busy:
            if imgui.button(f"{fa.ICON_FA_XMARK} Cancel"):
                app.data.cancel()
            imgui.same_line()
            spin = "|/-\\"[int(time.time() * 8) % 4]
            el = time.time() - ds.started
            extra = f" · {fmt_bytes(ds.bytes)}" if ds.bytes else ""
            imgui.text_wrapped(f"{spin} {ds.display} ({el:.0f}s{extra})")
        else:
            imgui.begin_disabled(not missing)
            if imgui.button(f"{fa.ICON_FA_DOWNLOAD} Load missing data"):
                app.load_missing_data()
            imgui.set_item_tooltip("Restores the project's stored map data first (offline), then extracts\n"
                                   "the rest from a local .osm.pbf file or downloads it from Overpass")
            imgui.end_disabled()
            imgui.same_line()
            if missing:
                imgui.text_colored(ACCENT, f"{len(missing)} group(s) not fully cached")
            else:
                imgui.text_colored(GREEN, f"{fa.ICON_FA_CHECK} all data cached")
            if ds.error:
                imgui.push_text_wrap_pos(0)
                imgui.text_colored(RED, ds.error)
                imgui.pop_text_wrap_pos()
        if imgui.tree_node("Layer groups"):
            for g in groups:
                # complete, partly cached (part of the region still missing) or not cached at all
                ok, part = g in files and g not in missing, g in files and g in missing
                icon = fa.ICON_FA_CHECK if ok else (fa.ICON_FA_CIRCLE_HALF_STROKE if part else fa.ICON_FA_MINUS)
                imgui.text_colored(GREEN if ok else ACCENT, icon)
                imgui.same_line()
                imgui.text(GROUP_LABELS[g] + (" (partly cached)" if part else ""))
                if g in files and imgui.is_item_hovered():
                    imgui.set_tooltip(f"{len(files[g])} cached piece(s):\n" + "\n".join(Path(f).name for f in files[g]))
            imgui.tree_pop()

    def _add_pbf(self, result):
        st = self.app.settings
        for p in result or []:
            if p and p not in st.pbf_files:
                st.pbf_files.append(p)
        self.app.on_data_settings_changed()
