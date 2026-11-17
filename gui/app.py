"""Render OSM - application state: project, rendering, data, styles and projects (GUI in window.py)."""
from __future__ import annotations

import hashlib
import json
import math
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from imgui_bundle import hello_imgui, imgui
from imgui_bundle import portable_file_dialogs as pfd

from config import APP_TITLE, SESSION_FILE, USER_STYLES_DIR, AppSettings, ensure_dirs
from engine import EngineClient
from geo import MAX_WIDTH_KM, MIN_WIDTH_KM, MapFrame, Region, expand_bbox, merc, unmerc
from osm import bundle, pbf
from osm.layers import groups_for_layers
from project import MAX_IMAGE_PX, MIN_IMAGE_PX, Project, delete_project, load_project, save_project
from render import style as S
from render.layout import height_for_aspect, page_layout

from . import texture
from .map_view import MapView
from .panels.cache import CachePanel
from .panels.common import FULL_SCALE
from .panels.layers import LayersPanel
from .panels.output import OutputPanel
from .panels.projects import ProjectsPanel
from .panels.region import RegionPanel
from .panels.style import StylePanel
from .region_picker import RegionPicker
from .services import DataManager, GeoSearch
from .window import WindowMixin

# Auto-render waits until nothing has changed for this long (s): dragging a slider sends one render
# when the user pauses, not one per frame.
AUTO_RENDER_DEBOUNCE_S = 0.3
# Automatic region names: asked for once the region has rested this long (s); a failed lookup is
# retried once after NAME_RETRY_S.
NAME_DEBOUNCE_S = 1.2
NAME_RETRY_S = 10.0
# A place found by search sets the map width to its extent, kept within this range (km).
PLACE_WIDTH_KM = (0.4, 30.0)
# Smallest preview image side (px), however low the preview quality.
MIN_PREVIEW_PX = 64


def log(msg: str, error: bool = False):
    """Append to Hello ImGui's log window (the 'Log' tab)."""
    hello_imgui.log(hello_imgui.LogLevel.error if error else hello_imgui.LogLevel.info, msg)


class App(WindowMixin):
    """Application state and logic. The window around it (menus, layout, runner) is WindowMixin.

    There is no observer/event system: panels mutate `self.project` directly, and every frame
    _auto_render() compares a signature of the whole project with the last rendered one."""
    def __init__(self, screenshot: str | None = None, frames: int = 0):
        ensure_dirs()
        self.settings = AppSettings.load()
        # Started before the window opens: spawning the engine process and importing skia there takes
        # a moment, which then overlaps with GUI start-up.
        self.settings.discover_pbf()
        self.project = self._load_session()
        self.engine = EngineClient()
        self.data = DataManager(self.settings, log)
        self.search = GeoSearch()
        self.view = MapView(self.settings)
        self.picker = RegionPicker(self)
        self.user_styles = S.load_user_styles(USER_STYLES_DIR)
        if self.project.path:  # session restore: the project's data may be gone from the cache
            self._import_project_data(self.project.path)
        self.region_panel = RegionPanel(self)
        self.layers_panel = LayersPanel(self)
        self.style_panel = StylePanel(self)
        self.output_panel = OutputPanel(self)
        self.projects_panel = ProjectsPanel(self)
        self.cache_panel = CachePanel(self)
        self._fonts: list[str] | None = None
        self._pbf_cov: dict[str, tuple] = {}
        self._dialogs: list = []
        self._ask_attribution = False  # export requested with the OSM attribution off: ask first
        # render state
        self.job: int | None = None
        self.progress, self.progress_msg = 0.0, ""
        self.export_job: int | None = None
        self.export_progress, self.export_msg = 0.0, ""
        self.image: np.ndarray | None = None
        self.image_scale = 1.0
        # (content signature, scale) of the image on screen and of the last render request. The content
        # signature hashes everything that affects the picture except its resolution, so a full-resolution
        # render also counts as an up-to-date preview (see _auto_render).
        self.rendered: tuple[str, float] = ("", 0.0)
        self.requested: tuple[str, float] = ("", 0.0)
        self._last_sig = ""
        self._last_change = 0.0
        self._render_doc = (0, 0)
        self._render_region = Region()
        self._render_style: dict = {}
        self.counts: dict[str, int] = {}
        self.last_info = ""
        self._frame = 0
        self._screenshot = screenshot
        self._frames = frames
        self._pending = None
        self._export_pending = None
        self._export_rerender = False  # credit just added: re-render before saving the export
        self._export_waiting: str | None = None  # export path waiting for that render
        self._export_saving = False
        self._export_result: tuple[bool, str] | None = None  # set by the saving thread
        self._restored_key = None
        # automatic region names: last seen region key, when it last changed, last key looked up
        self._name_key = self._named_key = self._region_key()
        self._name_change = 0.0
        self._name_retry_key = None

    # ======================================================================================== session
    def _load_session(self) -> Project:
        try:
            d = json.loads(SESSION_FILE.read_text())
            p = Project.from_dict(d)
            p.path = d.get("path", "")
            return p
        # First start (or unreadable session): open Köln in the Vintage style.
        except (OSError, ValueError, KeyError):
            p = Project()
            p.region = Region(50.9413, 6.9583, 3.0, "Köln")
            p.name = "Köln"
            p.style_name = "Vintage"
            p.style = S.preset_params("Vintage")
            return p

    def save_session(self):
        try:
            d = self.project.to_dict()
            d["path"] = self.project.path
            SESSION_FILE.write_text(json.dumps(d, indent=2, ensure_ascii=False))
        except OSError:
            pass
        self.settings.save()

    # ======================================================================================== helpers
    def map_aspect(self) -> float:
        """Height/width of the map area for the current output size and style (margins, title band)."""
        o = self.project.output
        return page_layout(o.width, o.height, self.project.style).aspect

    def set_map_aspect(self, aspect: float):
        """Give the map area a new height/width ratio by changing the image height (the width in
        pixels stays). Used when the region is resized freely (aspect ratio unlocked)."""
        o = self.project.output
        h = max(MIN_IMAGE_PX, min(MAX_IMAGE_PX, height_for_aspect(o.width, aspect, self.project.style)))
        if h != o.height:
            o.height = h
            self.on_output_changed()

    def region_bbox(self):
        """(s, w, n, e) of the area the map shows."""
        return self.project.region.bbox(self.map_aspect())

    def fetch_bbox(self):
        """The bbox to load: visible region plus margin, snapped (see geo.expand_bbox)."""
        return expand_bbox(self.region_bbox())

    def map_files(self):
        """({group: [cached files]}, groups missing in the region) for the current project."""
        return self.data.files_for(self.fetch_bbox(), groups_for_layers(self.project.layers), self.region_bbox())

    def load_missing_data(self):
        """Fill the gaps: the open project's stored map data first, then a download (or PBF)."""
        self.restore_project_data(force=True)
        files, missing = self.map_files()
        if missing:
            self.data.request(self.fetch_bbox(), missing, self.region_bbox())

    def pbf_coverage(self, path: str):
        if path not in self._pbf_cov:
            self._pbf_cov[path] = pbf.coverage(path)
        return self._pbf_cov[path]

    def font_families(self) -> list[str]:
        """Installed font families for the font pickers (skia's font manager, cached)."""
        if self._fonts is None:
            try:
                import skia
                fm = skia.FontMgr.RefDefault() if hasattr(skia.FontMgr, "RefDefault") else skia.FontMgr()
                self._fonts = sorted({fm.getFamilyName(i) for i in range(fm.countFamilies())
                                      if not fm.getFamilyName(i).startswith(".")})
            except Exception:  # noqa: BLE001
                self._fonts = ["Helvetica", "Times New Roman", "Courier New"]
        return self._fonts

    def open_dialog(self, dialog, callback):
        """Register a portable-file-dialogs dialog; `callback(result)` runs when the user closes it."""
        self._dialogs.append((dialog, callback))

    def _poll_dialogs(self):
        for d in list(self._dialogs):
            dlg, cb = d
            # Native dialogs run asynchronously; poll with a zero timeout so the frame never blocks.
            if dlg.ready(0):
                self._dialogs.remove(d)
                try:
                    cb(dlg.result())
                except Exception as ex:  # noqa: BLE001
                    log(f"{type(ex).__name__}: {ex}", error=True)

    def load_thumbnail(self, path: Path):
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            return None
        return texture.Texture(cv2.cvtColor(img, cv2.COLOR_BGR2RGBA), mipmaps=True)

    # ======================================================================================== change hooks
    # The hooks below are mostly empty: the signature check notices every change anyway. They exist
    # for actions that must happen immediately (re-framing the picker, dropping cached coverage).
    def on_region_changed(self, reframe: bool = False):
        if reframe:
            self.picker.frame_region()

    def on_layers_changed(self):
        pass

    def on_style_changed(self):
        pass

    def on_output_changed(self):
        pass

    def on_data_settings_changed(self):
        self._pbf_cov.clear()
        self.requested = ("", 0.0)  # let the next auto-render retry with the new data source

    def show_picker(self, reframe: bool = True):
        """Bring the Region Picker tab to the front (centered on the region unless reframe=False)."""
        if reframe:
            self.picker.frame_region()
        hello_imgui.get_runner_params().docking_params.focus_dockable_window("Region Picker")

    def go_to_place(self, place, use_extent: bool):
        r = self.project.region
        r.center_lat, r.center_lon = place.lat, place.lon
        if use_extent and place.bbox:
            s, w, n, e = place.bbox
            from geo import haversine_m
            wkm = haversine_m(place.lat, w, place.lat, e) / 1000.0
            r.width_km = max(PLACE_WIDTH_KM[0], min(PLACE_WIDTH_KM[1], wkm))
        r.name = place.name.split(",")[0].strip()
        r.name_auto = True
        self.on_region_changed(reframe=True)
        self.mark_region_named()  # the searched name is the best name for this spot
        log(f"Region: {place.name}")

    def region_from_view(self):
        """Set the region to the area visible in the Region Picker or in the (zoomed) Map view.

        Uses whichever of the two was drawn most recently (the active center tab), preferring the
        picker when both are visible. The new region keeps the output's aspect ratio and is the
        largest one that fits inside the visible area."""
        picker_frame, view_frame = self.picker.last_frame, self.view.last_frame
        r = self.project.region
        if picker_frame >= 0 and picker_frame >= view_frame:
            s, w, n, e = self.picker.visible_bbox()
            source = "Region Picker"
        else:
            rect = self.view.visible_doc_rect()
            if rect is None or self._render_doc[0] <= 0:
                log("No view to take the region from: open the Region Picker or render a map first", error=True)
                return
            W, H = self._render_doc
            lay = page_layout(W, H, self._render_style or self.project.style)
            # only the map area of the page counts, not margins or the title band
            x0, y0 = max(rect[0], lay.map_x), max(rect[1], lay.map_y)
            x1, y1 = min(rect[2], lay.map_x + lay.map_w), min(rect[3], lay.map_y + lay.map_h)
            if x1 - x0 < 2 or y1 - y0 < 2:
                log("The visible part of the image contains no map", error=True)
                return
            # The image shows the rendered region upright: the visible rect is a rectangle turned by
            # that region's rotation, so the new region takes the same rotation and fits in image space.
            fr = MapFrame(self._render_region, lay.map_w, lay.map_h, lay.map_x, lay.map_y)
            lon_c, lat_c = fr.unproject((x0 + x1) / 2, (y0 + y1) / 2)
            w_px = min(x1 - x0, (y1 - y0) / max(1e-6, self.map_aspect()))
            r.center_lat, r.center_lon = float(lat_c), float(lon_c)
            r.rotation = fr.rotation
            r.width_km = max(MIN_WIDTH_KM, min(MAX_WIDTH_KM, w_px * fr.meters_per_px / 1000.0))
            self.on_region_changed(reframe=True)
            log(f"Region set from the Map view: {r.width_km:.2f} km wide")
            return
        # The picker is Web Mercator, north up: take the center in Mercator space and convert the
        # visible size to ground kilometers with the scale factor at that latitude. A rotated region
        # keeps its rotation and becomes the largest one whose turned rectangle fits in the view.
        mx0, my0 = merc(w, s)
        mx1, my1 = merc(e, n)
        lon_c, lat_c = unmerc((mx0 + mx1) / 2, (my0 + my1) / 2)
        k = 1.0 / math.cos(math.radians(float(lat_c)))
        vis_w_km = abs(float(mx1 - mx0)) / k / 1000.0
        vis_h_km = abs(float(my1 - my0)) / k / 1000.0
        asp = max(1e-6, self.map_aspect())
        a = math.radians(r.rotation)
        ca, sa = abs(math.cos(a)), abs(math.sin(a))
        r.center_lat, r.center_lon = float(lat_c), float(lon_c)
        r.width_km = max(MIN_WIDTH_KM, min(MAX_WIDTH_KM, min(vis_w_km / (ca + asp * sa), vis_h_km / (sa + asp * ca))))
        # coming from the Map view, move the picker to the new region; from the picker, keep its view
        self.on_region_changed(reframe=source == "Map view")
        log(f"Region set from the {source}: {r.width_km:.2f} km wide")

    # ======================================================================================== region names
    def _region_key(self) -> tuple:
        r = self.project.region
        return round(r.center_lat, 4), round(r.center_lon, 4), round(r.width_km, 2)

    def mark_region_named(self):
        """The current name fits the current region (preset, search, loaded project): no lookup."""
        self._name_key = self._named_key = self._region_key()

    def request_region_name(self):
        """Look up a name for the region on the next opportunity (e.g. after the field was cleared)."""
        self._named_key = None

    def _auto_name(self):
        """Keep an automatic region name in sync with the region's location.

        When the region has not moved for NAME_DEBOUNCE_S, ask Nominatim (reverse geocoding) for a place name.
        Names the user typed are never replaced. The project name follows too while it still equals
        the old region name (i.e. it was never renamed by the user)."""
        r = self.project.region
        key = self._region_key()
        if key != self._name_key:
            self._name_key, self._name_change = key, time.time()
        res = self.search.named
        if res is not None:
            self.search.named = None
            rkey, name = res
            if name is None and rkey == key and self._name_retry_key != key:
                # lookup failed (offline, server busy): retry once for this position, politely later
                self._name_retry_key, self._named_key = key, None
                self._name_change = time.time() + NAME_RETRY_S
            if name and r.name_auto and rkey == key and name != r.name:
                old, r.name = r.name, name
                if not self.project.name or self.project.name == old:
                    self.project.name = name
                log(f"Region name: {name}")
        # debounce: one lookup per settled position, not one per frame while dragging
        if r.name_auto and key != self._named_key and time.time() - self._name_change > NAME_DEBOUNCE_S:
            if self.search.reverse(key, r.center_lat, r.center_lon, r.width_km):
                self._named_key = key

    # ======================================================================================== styles
    def style_base(self) -> dict:
        """Parameters of the preset or user style the current style was derived from (for Reset)."""
        name = self.project.style_name
        for us in self.user_styles:
            if us["name"] == name:
                return S.resolve(us["params"])
        if name in S.PRESET_BY_NAME:
            return S.preset_params(name)
        return S.resolve({})

    def style_modified(self) -> bool:
        base = self.style_base()
        return any(base.get(k) != v for k, v in self.project.style.items())

    def style_description(self) -> str:
        name = self.project.style_name
        for us in self.user_styles:
            if us["name"] == name:
                return us.get("description") or "Saved style"
        p = S.PRESET_BY_NAME.get(name)
        return p["description"] if p else ""

    def is_user_style(self, name: str) -> bool:
        return any(us["name"] == name for us in self.user_styles)

    def apply_style(self, name: str, params: dict):
        self.project.style_name = name
        self.project.style = S.resolve(params)
        self.on_style_changed()

    def reset_style(self):
        self.project.style = dict(self.style_base())
        self.on_style_changed()

    def save_user_style(self, name: str):
        S.save_user_style(USER_STYLES_DIR, name, self.project.style, f"Based on {self.project.style_name}")
        self.user_styles = S.load_user_styles(USER_STYLES_DIR)
        self.project.style_name = name
        log(f"Saved style '{name}'")

    def delete_user_style(self, name: str):
        for us in self.user_styles:
            if us["name"] == name and us.get("path"):
                Path(us["path"]).unlink(missing_ok=True)
        self.user_styles = S.load_user_styles(USER_STYLES_DIR)
        log(f"Deleted style '{name}'")

    # ======================================================================================== rendering
    def content_signature(self) -> str:
        """Hash of everything that affects the picture, including the data version, but not its resolution.

        The render scale is deliberately not part of it: a full-resolution render shows the same content
        as a preview and must not be replaced by one."""
        p = self.project
        d = [p.region.to_dict(), p.layers, p.style, p.output.to_dict(), self.data.version]
        return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()

    def render_busy(self) -> bool:
        return self.job is not None

    def request_render(self, full: bool = False, force: bool = False):
        """Send a render to the engine with the data that is cached now; request missing data.

        Rendering partial data immediately gives quick feedback; when the download finishes, the data
        version changes the signature and a complete render follows automatically."""
        p = self.project
        scale = 1.0 if full else self.settings.preview_scale
        csig = self.content_signature()
        if not force and self.requested == (csig, scale):
            return
        W, H = p.output.width, p.output.height
        Wp, Hp = max(MIN_PREVIEW_PX, int(round(W * scale))), max(MIN_PREVIEW_PX, int(round(H * scale)))
        files, missing = self.map_files()
        if missing and self.restore_project_data():  # the project's stored data first: offline
            files, missing = self.map_files()
        self.requested = (csig, scale)
        if missing and (self.settings.auto_fetch or force):
            self.data.request(self.fetch_bbox(), missing, self.region_bbox())
        if not files:
            # Nothing cached yet: the finished download bumps the data version, which changes the
            # content signature and triggers the render then.
            if missing:
                self.progress_msg = "Waiting for OSM data…"
            return
        self.job = self.engine.render(files, p.region.to_dict(), Wp, Hp, p.style, p.layers, scale)
        self._pending = (csig, scale, (W, H), Region.from_dict(p.region.to_dict()), dict(p.style))
        self.progress, self.progress_msg = 0.0, "Starting"

    def export_dialog(self, confirmed: bool = False):
        """Choose a file and save the image shown in the Map view, as it is: a preview or a full
        render (with the DPI scaled, so the print size stays the same). Without an image on screen,
        the export renders at full resolution. With the OSM attribution switched off, the window
        first asks whether to add it (WindowMixin._attribution_popup calls back with confirmed=True)."""
        p = self.project
        if not confirmed and not p.style.get("attribution", True):
            self._ask_attribution = True
            return
        default = str(Path(self.settings.projects_dir) / f"{p.name or 'map'} - {p.style_name}.png")
        self.open_dialog(pfd.save_file("Export map image", default,
                                       ["PNG image", "*.png", "JPEG image", "*.jpg *.jpeg", "TIFF", "*.tif *.tiff"]),
                         self._export_to)

    def _export_to(self, path: str):
        if not path:
            self._export_rerender = False
            return
        if Path(path).suffix.lower() not in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            path += ".png"
        if self._export_rerender:
            # The credit was just switched on: the image on screen does not show it yet. Render it at
            # the quality on screen, then save (see _process_engine).
            self._export_rerender = False
            self.request_render(full=self.image is None or self.image_scale >= FULL_SCALE, force=True)
            if self.job is not None:
                self._export_waiting = path
                self.export_msg = "Rendering with the credit before saving…"
                return
        if self.image is not None:
            self._save_shown(path)
            return
        p = self.project
        files, missing = self.map_files()
        if missing:
            log(f"Exporting without missing data groups: {', '.join(missing)}", error=True)
        self.export_job = self.engine.export(files, p.region.to_dict(), p.output.width, p.output.height,
                                             p.style, p.layers, path, p.output.dpi)
        # remember what was exported: the settings may change while the export runs
        self._export_pending = (self.content_signature(), (p.output.width, p.output.height),
                                Region.from_dict(p.region.to_dict()), dict(p.style))
        self.export_progress, self.export_msg = 0.0, "Starting export"
        log(f"Exporting {p.output.width}×{p.output.height} px to {path}")

    def _save_shown(self, path: str):
        """Save the image on screen in a thread (compressing a poster-sized PNG takes seconds)."""
        img, scale = self.image, self.image_scale
        dpi = max(1, round(self.project.output.dpi * scale))  # a preview prints at the same size
        h, w = img.shape[:2]
        self._export_saving, self._export_result = True, None
        self.export_progress, self.export_msg = 0.0, f"Saving {Path(path).name}…"

        def run():
            from engine import _save_image
            try:
                _save_image(img, path, dpi)
                kind = "full render" if scale >= FULL_SCALE else f"preview ({scale * 100:.0f} %)"
                self._export_result = (True, f"Exported the {kind}, {w}×{h} px at {dpi} dpi, to {path}")
            except Exception as ex:  # noqa: BLE001
                self._export_result = (False, f"Export failed: {ex}")
        threading.Thread(target=run, name="export-writer", daemon=True).start()

    def export_busy(self) -> bool:
        return self.export_job is not None or self._export_saving or self._export_waiting is not None

    def _poll_export(self):
        res = self._export_result
        if res is not None:
            self._export_result, self._export_saving = None, False
            log(res[1], error=not res[0])

    def _process_engine(self):
        """Handle engine events (progress, stats, results, errors); results of stale jobs are ignored."""
        for m in self.engine.poll():
            t = m["type"]
            job = m.get("job")
            is_export = job == self.export_job
            if t == "progress":
                if is_export:
                    self.export_progress, self.export_msg = m["frac"], m["msg"]
                elif job == self.job:
                    self.progress, self.progress_msg = m["frac"], m["msg"]
            elif t == "stats":
                self.counts = m["counts"]
            elif t == "done":
                info = m.get("info", {})
                img = m["image"]
                if is_export:
                    self.export_job = None
                    log(f"Exported {info.get('saved')} in {info.get('render_time', 0):.1f}s")
                    csig, doc, region, style = self._export_pending
                    self._show_image(img, 1.0, doc, region, style)
                    self.rendered = (csig, 1.0)
                elif job == self.job:
                    self.job = None
                    csig, scale, doc, region, style = self._pending
                    self._show_image(img, scale, doc, region, style)
                    self.rendered = (csig, scale)
                    h, w = img.shape[:2]
                    self.last_info = f"Last render: {w}×{h} px in {info.get('render_time', 0):.2f}s"
                    if self._export_waiting:
                        path, self._export_waiting = self._export_waiting, None
                        self._save_shown(path)
            elif t == "cancelled":
                if job == self.job:
                    self.job = None
                    if self._export_waiting:
                        self._export_waiting = None
                        log("Export cancelled with the render", error=True)
            elif t == "error":
                if is_export:
                    self.export_job = None
                if job == self.job or job == -1:
                    self.job = None
                    self._export_waiting = None
                log(f"Render error: {m.get('error')}", error=True)
                if m.get("trace"):
                    print(m["trace"], file=sys.stderr)

    def _show_image(self, img, scale, doc, region, style):
        self.image = img
        self.image_scale = scale
        self.view.set_image(img, doc[0], doc[1])
        self._render_doc = doc
        self._render_region = region
        self._render_style = style

    def _auto_render(self):
        """Debounced auto-render: render once the project has been unchanged for 0.3 s.

        While a slider is being dragged the signature changes every frame, so nothing is sent until
        the user pauses; the engine additionally drops superseded requests."""
        if not self.settings.auto_render:
            return
        csig = self.content_signature()
        now = time.time()
        if csig != self._last_sig:
            self._last_sig, self._last_change = csig, now
            return
        if now - self._last_change <= AUTO_RENDER_DEBOUNCE_S:
            return
        # Nothing to do if the image on screen shows the current content as a full render (never
        # replaced automatically) or as a preview at the current preview quality, or if such a render
        # has already been requested (in flight, waiting for data, or cancelled by the user, who then
        # decides). Changing the preview quality therefore re-renders a preview in both directions.
        def current(scale):
            return scale >= FULL_SCALE or abs(scale - self.settings.preview_scale) < 1e-6
        shown = self.image is not None and self.rendered[0] == csig and current(self.rendered[1])
        coming = self.requested[0] == csig and current(self.requested[1])
        if not shown and not coming:
            self.request_render()

    def hover_lonlat(self):
        """lat/lon under the mouse in the map view, using the frame of the image on screen."""
        if self.view.hover_doc is None or self._render_doc[0] <= 0:
            return None
        W, H = self._render_doc
        lay = page_layout(W, H, self._render_style or self.project.style)
        fr = MapFrame(self._render_region, lay.map_w, lay.map_h, lay.map_x, lay.map_y)
        x, y = self.view.hover_doc
        if not (lay.map_x <= x <= lay.map_x + lay.map_w and lay.map_y <= y <= lay.map_y + lay.map_h):
            return None
        lon, lat = fr.unproject(x, y)
        return lat, lon

    # ======================================================================================== projects
    def save_project(self, as_new: bool = False):
        p = self.project
        folder = Path(p.path) if (p.path and not as_new) else None
        if as_new:
            p.path = ""
        try:
            f = save_project(p, Path(self.settings.projects_dir), self.image, folder)
            self.settings.add_recent(str(f))
            self.projects_panel.refresh()
            log(f"Saved project '{p.name}' to {f}")
            if self.settings.store_project_data:
                files, missing = self.map_files()
                if missing:
                    log(f"Map data not complete for: {', '.join(missing)} (saved what is cached)", error=True)
                if files:
                    self.data.save_bundle(str(f), files, self.fetch_bbox())
        except OSError as ex:
            log(f"Saving failed: {ex}", error=True)

    def load_project(self, folder):
        try:
            p, img_path = load_project(Path(folder))
        except (OSError, ValueError, KeyError) as ex:
            log(f"Could not open project: {ex}", error=True)
            return
        self.project = p
        self.mark_region_named()  # keep the saved name until the user moves the region
        self.settings.add_recent(str(folder))
        self._import_project_data(folder)
        if img_path is not None:
            img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if img is not None:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2RGBA)
                scale = img.shape[1] / max(1, p.output.width)
                self._show_image(img, scale, (p.output.width, p.output.height), p.region, p.style)
                self.view.fit()
                # The saved render matches the saved settings: mark it as up to date (whatever its
                # resolution, like a full render) to avoid an immediate, possibly offline, re-render.
                csig = self.content_signature()
                self.rendered = self.requested = (csig, 1.0)
                self._last_sig = csig
        self.picker.frame_region()
        log(f"Opened project '{p.name}'")

    def _import_project_data(self, folder) -> bool:
        """Copy the project's stored map data into the cache where it is missing.

        Synchronous on purpose: it must finish before the first render request, or that request
        would start a download of data that is about to be imported. Usually instant (nothing to do)."""
        try:
            imported = bundle.import_bundle(folder)
        except (OSError, ValueError) as ex:
            log(f"Could not read the project's map data: {ex}", error=True)
            return False
        if imported:
            self.data.invalidate()
            log(f"Restored map data from the project: {', '.join(imported)}")
        return bool(imported)

    def has_project_data(self) -> bool:
        """Whether the open project has its map data stored in its folder (saved with map data)."""
        return bool(self.project.path) and bool(bundle.bundle_files(self.project.path))

    def restore_project_data(self, force: bool = False) -> bool:
        """Fill gaps in the cache from the open project's stored map data, e.g. after a cached area
        was deleted. Tried once per project and cache state (unless forced); True if data came back."""
        if not self.has_project_data():
            return False
        key = (self.project.path, self.data.version, self.data.generation)
        if key == self._restored_key and not force:
            return False
        restored = self._import_project_data(self.project.path)
        self._restored_key = (self.project.path, self.data.version, self.data.generation)
        return restored

    def open_project_dialog(self):
        self.open_dialog(pfd.open_file("Open project", self.settings.projects_dir,
                                       ["Render OSM project", "project.json", "All files", "*"]),
                         lambda res: res and self.load_project(Path(res[0]).parent))

    def new_project(self):
        p = Project()
        p.region = Region.from_dict(self.project.region.to_dict())
        p.style_name, p.style = self.project.style_name, dict(self.project.style)
        p.name = p.region.name or "Untitled map"
        self.project = p
        log("New project (region and style kept)")

    def delete_project(self, folder):
        try:
            delete_project(Path(folder))
            if self.project.path and Path(self.project.path) == Path(folder):
                self.project.path = ""
            log(f"Deleted project {folder}")
        except OSError as ex:
            log(f"Delete failed: {ex}", error=True)

    # ======================================================================================== gui callbacks
    def pre_frame(self):
        """Per-frame housekeeping, called first in every frame (before any window is drawn)."""
        texture.collect_garbage()
        self._process_engine()
        self._poll_export()
        self._poll_dialogs()
        self._auto_name()
        self._auto_render()
        self._shortcuts()
        self._frame += 1
        if self._frames and self._frame >= self._frames:
            hello_imgui.get_runner_params().app_shall_exit = True

    def _shortcuts(self):
        io = imgui.get_io()
        # Single-key shortcuts (R) must not fire while typing in a text field.
        if io.want_text_input:
            return
        cmd = io.key_ctrl or io.key_super
        K = imgui.Key
        if cmd and imgui.is_key_pressed(K.s, False):
            self.save_project()
        elif cmd and imgui.is_key_pressed(K.o, False):
            self.open_project_dialog()
        elif cmd and imgui.is_key_pressed(K.e, False):
            self.export_dialog()
        elif not cmd and imgui.is_key_pressed(K.r, False):
            self.request_render(full=io.key_shift, force=True)


def main(argv: list[str] | None = None):
    import argparse
    ap = argparse.ArgumentParser(prog="main.py", description=f"{APP_TITLE} - artistic OpenStreetMap renderer")
    ap.add_argument("--screenshot", help="save a screenshot of the app window when it exits")
    ap.add_argument("--frames", type=int, default=0, help="exit after N frames (testing)")
    args = ap.parse_args(argv)
    App(screenshot=args.screenshot, frames=args.frames).run()
