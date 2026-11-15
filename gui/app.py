"""Render OSM - application state: project, rendering, data, styles and projects (GUI in window.py)."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from imgui_bundle import hello_imgui, imgui
from imgui_bundle import portable_file_dialogs as pfd

from config import APP_TITLE, SESSION_FILE, USER_STYLES_DIR, AppSettings, ensure_dirs
from engine import EngineClient
from geo import MapFrame, Region, expand_bbox
from osm import pbf
from osm.layers import groups_for_layers
from project import Project, delete_project, load_project, save_project
from render import style as S
from render.layout import page_layout

from . import texture
from .map_view import MapView
from .panels.layers import LayersPanel
from .panels.output import OutputPanel
from .panels.projects import ProjectsPanel
from .panels.region import RegionPanel
from .panels.style import StylePanel
from .region_picker import RegionPicker
from .services import DataManager, GeoSearch
from .window import WindowMixin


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
        self.region_panel = RegionPanel(self)
        self.layers_panel = LayersPanel(self)
        self.style_panel = StylePanel(self)
        self.output_panel = OutputPanel(self)
        self.projects_panel = ProjectsPanel(self)
        self._fonts: list[str] | None = None
        self._pbf_cov: dict[str, tuple] = {}
        self._dialogs: list = []
        # render state
        self.job: int | None = None
        self.progress, self.progress_msg = 0.0, ""
        self.export_job: int | None = None
        self.export_progress, self.export_msg = 0.0, ""
        self.image: np.ndarray | None = None
        self.image_scale = 1.0
        # Signatures (hashes of the full project state) of the image on screen and of the last request:
        # comparing them decides when to re-render (see _auto_render).
        self.rendered_sig = ""
        self.requested_sig = ""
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
        self._waiting_data = False
        self._pending = None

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

    def fetch_bbox(self):
        """The bbox to load: visible region plus margin, snapped (see geo.expand_bbox)."""
        return expand_bbox(self.project.region.bbox(self.map_aspect()))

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
        self.requested_sig = ""

    def show_picker(self):
        self.picker.frame_region()
        hello_imgui.get_runner_params().docking_params.focus_dockable_window("Region Picker")

    def go_to_place(self, place, use_extent: bool):
        r = self.project.region
        r.center_lat, r.center_lon = place.lat, place.lon
        if use_extent and place.bbox:
            s, w, n, e = place.bbox
            from geo import haversine_m
            wkm = haversine_m(place.lat, w, place.lat, e) / 1000.0
            r.width_km = max(0.4, min(30.0, wkm))
        r.name = place.name.split(",")[0].strip()
        self.on_region_changed(reframe=True)
        log(f"Region: {place.name}")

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
    def signature(self, scale: float) -> str:
        """Hash of everything that affects the image, including the data version: equal = up to date."""
        p = self.project
        d = [p.region.to_dict(), p.layers, p.style, p.output.to_dict(), scale, self.data.version]
        return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()

    def render_busy(self) -> bool:
        return self.job is not None

    def request_render(self, full: bool = False, force: bool = False):
        """Send a render to the engine with the data that is cached now; request missing data.

        Rendering partial data immediately gives quick feedback; when the download finishes, the data
        version changes the signature and a complete render follows automatically."""
        p = self.project
        scale = 1.0 if full else self.settings.preview_scale
        sig = self.signature(scale)
        if not force and sig == self.requested_sig:
            return
        W, H = p.output.width, p.output.height
        Wp, Hp = max(64, int(round(W * scale))), max(64, int(round(H * scale)))
        bbox = self.fetch_bbox()
        groups = groups_for_layers(p.layers)
        files, missing = self.data.files_for(bbox, groups)
        self.requested_sig = sig
        if missing and (self.settings.auto_fetch or force):
            self.data.request(bbox, missing)
        if not files:
            self._waiting_data = bool(missing)
            if missing:
                self.progress_msg = "Waiting for OSM data…"
            return
        self._waiting_data = bool(missing)
        self.job = self.engine.render(files, p.region.to_dict(), Wp, Hp, p.style, p.layers, scale)
        self._pending = (sig, scale, (W, H), Region.from_dict(p.region.to_dict()), dict(p.style))
        self.progress, self.progress_msg = 0.0, "Starting"

    def export_dialog(self):
        p = self.project
        default = str(Path(self.settings.projects_dir) / f"{p.name or 'map'} - {p.style_name}.png")
        self.open_dialog(pfd.save_file("Export map image", default,
                                       ["PNG image", "*.png", "JPEG image", "*.jpg *.jpeg", "TIFF", "*.tif *.tiff"]),
                         self._export_to)

    def _export_to(self, path: str):
        if not path:
            return
        if Path(path).suffix.lower() not in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            path += ".png"
        p = self.project
        bbox = self.fetch_bbox()
        files, missing = self.data.files_for(bbox, groups_for_layers(p.layers))
        if missing:
            log(f"Exporting without missing data groups: {', '.join(missing)}", error=True)
        self.export_job = self.engine.export(files, p.region.to_dict(), p.output.width, p.output.height,
                                             p.style, p.layers, path, p.output.dpi)
        self.export_progress, self.export_msg = 0.0, "Starting export"
        log(f"Exporting {p.output.width}×{p.output.height} px to {path}")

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
                    self._show_image(img, 1.0, (self.project.output.width, self.project.output.height),
                                     self.project.region, self.project.style)
                    self.rendered_sig = self.signature(1.0)
                elif job == self.job:
                    self.job = None
                    sig, scale, doc, region, style = self._pending
                    self._show_image(img, scale, doc, region, style)
                    self.rendered_sig = sig
                    h, w = img.shape[:2]
                    self.last_info = f"Last render: {w}×{h} px in {info.get('render_time', 0):.2f}s"
            elif t == "cancelled":
                if job == self.job:
                    self.job = None
            elif t == "error":
                if is_export:
                    self.export_job = None
                if job == self.job or job == -1:
                    self.job = None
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
        sig = self.signature(self.settings.preview_scale)
        now = time.time()
        if sig != self._last_sig:
            self._last_sig = sig
            self._last_change = now
            return
        if sig != self.rendered_sig and sig != self.requested_sig and now - self._last_change > 0.3:
            self.request_render()
        # new data arrived while waiting: retry
        if self._waiting_data and not self.data.status.busy and self.requested_sig != sig:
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
        except OSError as ex:
            log(f"Saving failed: {ex}", error=True)

    def load_project(self, folder):
        try:
            p, img_path = load_project(Path(folder))
        except (OSError, ValueError, KeyError) as ex:
            log(f"Could not open project: {ex}", error=True)
            return
        self.project = p
        self.settings.add_recent(str(folder))
        if img_path is not None:
            img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if img is not None:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2RGBA)
                scale = img.shape[1] / max(1, p.output.width)
                self._show_image(img, scale, (p.output.width, p.output.height), p.region, p.style)
                self.view.fit()
                # the saved render matches the saved settings: no need to re-render right away
                # Marking the signature as rendered avoids an immediate (and possibly offline) re-render.
                sig = self.signature(self.settings.preview_scale)
                self.rendered_sig = self.requested_sig = self._last_sig = sig
        self.picker.frame_region()
        log(f"Opened project '{p.name}'")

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
        self._poll_dialogs()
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
