"""Main window: map view toolbar and HUD, menus, status bar, docking layout and the Hello ImGui runner."""
from __future__ import annotations

import time

import cv2
from imgui_bundle import ImVec2, ImVec4, hello_imgui, imgui, immapp, implot
from imgui_bundle import icons_fontawesome_6 as fa

from config import APP_NAME, APP_TITLE, VERSION
from geo import format_coord
from render import style as S

from .panels.common import DIM, em


def _library_versions() -> str:
    """Versions of Python and the main libraries, read at runtime (About box)."""
    import platform

    import numpy as np
    import skia
    from imgui_bundle import __version__ as bundle_version
    return (f"Python {platform.python_version()} · imgui-bundle {bundle_version} (Dear ImGui {imgui.get_version()})\n"
            f"skia-python {getattr(skia, '__version__', '?')} · OpenCV {cv2.__version__} · numpy {np.__version__}")


class WindowMixin:
    """Mixed into App: everything that builds the window around the panels."""

    def map_window(self):
        """The 'Map' window: toolbar (zoom, render, export, quick style switch) above the map view."""
        v = self.view
        if imgui.button(f"{fa.ICON_FA_EXPAND} Fit"):
            v.fit()
        imgui.same_line()
        if imgui.button("1:1"):
            v.actual_size()
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_MINUS}"):
            v.zoom_by(0.8)
        imgui.same_line()
        imgui.text(f"{v.zoom_percent():5.0f} %")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_PLUS}"):
            v.zoom_by(1.25)
        imgui.same_line()
        imgui.text_disabled("|")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_PLAY} Preview"):
            self.request_render(force=True)
        imgui.set_item_tooltip("Render at preview quality (R)")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_IMAGE} Full Render"):
            self.request_render(full=True, force=True)
        imgui.set_item_tooltip("Render at the full output size (Shift+R)")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_FLOPPY_DISK} Export…"):
            self.export_dialog()
        imgui.set_item_tooltip("Save the image shown in the Map view as it is: the preview, or the full render after\nFull Render (the DPI is scaled with the preview, so the print size stays the same) (Cmd+E)")
        imgui.same_line()
        imgui.text_disabled("|")
        imgui.same_line()
        imgui.set_next_item_width(em(10))
        if imgui.begin_combo("##stylequick", self.project.style_name):
            for pr in S.PRESETS:
                if imgui.selectable(pr["name"], pr["name"] == self.project.style_name)[0]:
                    self.apply_style(pr["name"], pr["params"])
            for us in self.user_styles:
                if imgui.selectable(f"{us['name']}##u", us["name"] == self.project.style_name)[0]:
                    self.apply_style(us["name"], us["params"])
            imgui.end_combo()
        if self.image is not None and self.image_scale < 0.999:
            imgui.same_line()
            imgui.text_disabled(f"preview {self.image_scale * 100:.0f} %")
        v.gui(hud=self._hud, empty_text="Choose a region, then press Preview (R)")

    def _hud(self, dl, origin, size):
        """Overlay drawn on top of the map view: progress plate and the 'settings changed' badge."""
        col = imgui.get_color_u32
        outdated = (self.image is not None and self.rendered[0] != self.content_signature()
                    and not self.settings.auto_render)
        busy = self.job is not None or self.data.status.busy
        if busy:
            if self.data.status.busy:
                msg = self.data.status.display
                frac = None
            else:
                msg = self.progress_msg or "Rendering"
                frac = self.progress if self.job is not None else None
            w = min(size.x - 40, 460)
            p0 = ImVec2(origin.x + (size.x - w) / 2, origin.y + size.y - 46)
            dl.add_rect_filled(p0, ImVec2(p0.x + w, p0.y + 34), col(ImVec4(0.08, 0.08, 0.1, 0.85)), 8)
            dl.add_text(ImVec2(p0.x + 12, p0.y + 4), col(ImVec4(1, 1, 1, 0.95)), msg[:72])
            bar0 = ImVec2(p0.x + 12, p0.y + 23)
            bw = w - 24
            dl.add_rect_filled(bar0, ImVec2(bar0.x + bw, bar0.y + 4), col(ImVec4(1, 1, 1, 0.15)), 2)
            # Unknown duration (downloads, extraction): an indeterminate sliding bar.
            if frac is None:
                t = (time.time() * 0.8) % 1.0
                a = bar0.x + bw * max(0.0, t - 0.25)
                b = bar0.x + bw * min(1.0, t + 0.05)
                dl.add_rect_filled(ImVec2(a, bar0.y), ImVec2(b, bar0.y + 4), col(ImVec4(0.98, 0.6, 0.25, 1)), 2)
            else:
                dl.add_rect_filled(bar0, ImVec2(bar0.x + bw * frac, bar0.y + 4), col(ImVec4(0.98, 0.6, 0.25, 1)), 2)
        if outdated:
            txt = "Settings changed - press R to render"
            ts = imgui.calc_text_size(txt)
            p0 = ImVec2(origin.x + 10, origin.y + 10)
            dl.add_rect_filled(p0, ImVec2(p0.x + ts.x + 16, p0.y + ts.y + 10), col(ImVec4(0.9, 0.5, 0.1, 0.9)), 6)
            dl.add_text(ImVec2(p0.x + 8, p0.y + 5), col(ImVec4(1, 1, 1, 1)), txt)

    def status_bar(self):
        """Status bar: data/render status on the left, cursor coordinates and zoom on the right."""
        ds = self.data.status
        if ds.busy:
            spin = "|/-\\"[int(time.time() * 8) % 4]
            imgui.text(f"{spin} {ds.display[:90]}")
        elif ds.error:
            imgui.text_colored(ImVec4(1, 0.45, 0.4, 1), f"{fa.ICON_FA_TRIANGLE_EXCLAMATION} {ds.error[:90]}")
        else:
            imgui.text_disabled(ds.message[:80])
        if self.job is not None:
            imgui.same_line()
            imgui.text_disabled("|")
            imgui.same_line()
            imgui.progress_bar(self.progress, ImVec2(em(10), 0), self.progress_msg)
        ll = self.hover_lonlat() or (self.picker.hover_lonlat[::-1] if self.picker.hover_lonlat else None)
        right = f"zoom {self.view.zoom_percent():.0f} %"
        if ll:
            right = format_coord(ll[0], ll[1], 5) + "     " + right
        # hello_imgui draws its FPS / idling widgets at the right end of the status bar
        # Hello ImGui draws its FPS/idling widgets at the right end of the bar after this callback,
        # so leave them room.
        imgui.same_line(max(imgui.get_cursor_pos_x() + 20, imgui.get_window_width() - em(33)))
        imgui.text_disabled(right)

    def menus(self):
        """Menu bar. Hello ImGui provides the View menu (window visibility, layouts, themes)."""
        rp = hello_imgui.get_runner_params()
        if imgui.begin_menu("File"):
            if imgui.menu_item(f"{fa.ICON_FA_FILE} New project", "", False)[0]:
                self.new_project()
            if imgui.menu_item(f"{fa.ICON_FA_FOLDER_OPEN} Open project…", "Cmd+O", False)[0]:
                self.open_project_dialog()
            if imgui.begin_menu("Open recent", bool(self.settings.recent_projects)):
                for r in self.settings.recent_projects:
                    if imgui.menu_item(r, "", False)[0]:
                        self.load_project(r)
                imgui.end_menu()
            imgui.separator()
            if imgui.menu_item(f"{fa.ICON_FA_FLOPPY_DISK} Save project", "Cmd+S", False)[0]:
                self.save_project()
            if imgui.menu_item("Save project as new", "", False)[0]:
                self.save_project(as_new=True)
            imgui.separator()
            if imgui.menu_item(f"{fa.ICON_FA_IMAGE} Export image…", "Cmd+E", False)[0]:
                self.export_dialog()
            imgui.separator()
            if imgui.menu_item("Quit", "Cmd+Q", False)[0]:
                rp.app_shall_exit = True
            imgui.end_menu()
        if imgui.begin_menu("Render"):
            if imgui.menu_item("Render preview", "R", False)[0]:
                self.request_render(force=True)
            if imgui.menu_item("Render full resolution", "Shift+R", False)[0]:
                self.request_render(full=True, force=True)
            if imgui.menu_item("Cancel render", "", False, self.job is not None)[0]:
                self.engine.cancel_preview()
            imgui.separator()
            _, self.settings.auto_render = imgui.menu_item("Auto re-render on changes", "", self.settings.auto_render)
            imgui.separator()
            if imgui.menu_item("Fit to window", "F", False)[0]:
                self.view.fit()
            if imgui.menu_item("Actual pixels (100 %)", "1", False)[0]:
                self.view.actual_size()
            imgui.separator()
            _, self.settings.scroll_zooms = imgui.menu_item("Scrolling zooms (off: scrolling pans)", "",
                                                            self.settings.scroll_zooms)
            imgui.set_next_item_width(em(8))
            _, self.settings.zoom_speed = imgui.slider_float("Zoom speed", self.settings.zoom_speed, 0.2, 3.0)
            imgui.set_next_item_width(em(8))
            _, self.settings.pan_speed = imgui.slider_float("Pan speed", self.settings.pan_speed, 0.2, 3.0)
            imgui.end_menu()
        hello_imgui.show_view_menu(rp)
        if imgui.begin_menu("Help"):
            dp = rp.docking_params
            # The demos are dockable windows that start hidden; the menu toggles their visibility.
            for name in ("Dear ImGui Demo", "ImPlot Demo"):
                w = dp.dockable_window_of_name(name)
                if w is not None and imgui.menu_item(name, "", w.is_visible)[0]:
                    w.is_visible = not w.is_visible
                    if w.is_visible:
                        dp.focus_dockable_window(name)
            if imgui.menu_item("Dear ImGui Style Editor", "", self._show_style_editor)[0]:
                self._show_style_editor = not self._show_style_editor
            if imgui.menu_item("Dear ImGui Metrics/Debugger", "", self._show_metrics)[0]:
                self._show_metrics = not self._show_metrics
            imgui.separator()
            if imgui.menu_item("Controls…", "", False)[0]:
                self._show_controls = True
            if imgui.menu_item(f"About {APP_TITLE}", "", False)[0]:
                self._show_about = True
            imgui.end_menu()

    # Visibility of the floating tool windows opened from the Help menu.
    _show_style_editor = False
    _show_metrics = False
    _show_controls = False
    _show_about = False

    def floating_windows(self):
        """Non-docked tool windows and popups (style editor, metrics, controls, about)."""
        self._attribution_popup()
        if self._show_style_editor:
            opened, self._show_style_editor = imgui.begin("Dear ImGui Style Editor", self._show_style_editor)
            if opened:
                imgui.show_style_editor()
            imgui.end()
        if self._show_metrics:
            self._show_metrics = imgui.show_metrics_window(self._show_metrics)
        if self._show_controls:
            imgui.open_popup("Controls")
            self._show_controls = False
        if imgui.begin_popup("Controls"):
            imgui.text("Map view & region picker")
            imgui.separator()
            for a, b in (("Two-finger scroll / wheel", "zoom at cursor"),
                         ("Drag (one finger, left or middle button)", "pan"),
                         ("Double-click / Alt+double-click", "zoom in / out (map)"),
                         ("F or 0  /  1", "fit  /  actual pixels"), ("+ / -", "zoom"), ("Arrow keys", "pan"),
                         ("R  /  Shift+R", "render preview / full resolution"),
                         ("Cmd+S / Cmd+O / Cmd+E", "save / open / export"),
                         ("Picker: drag center handle", "move region"), ("Picker: drag corner", "resize region"),
                         ("Picker: drag round handle", "rotate (Shift: 15° steps)"),
                         ("Picker: double-click round handle", "rotation back to 0°"),
                         ("Picker: Shift-drag / right-drag", "draw new region"),
                         ("Picker: double-click", "center region here")):
                imgui.text(a)
                imgui.same_line(em(21))
                imgui.text_disabled(b)
            imgui.end_popup()
        if self._show_about:
            imgui.open_popup(f"About {APP_TITLE}")
            self._show_about = False
        if imgui.begin_popup(f"About {APP_TITLE}"):
            imgui.text(f"{APP_TITLE} {VERSION}")  # config.VERSION: the one place the version is set
            imgui.text_disabled(_library_versions())
            imgui.separator()
            imgui.text("Map data © OpenStreetMap contributors, ODbL.")
            imgui.text_link_open_url("openstreetmap.org/copyright", "https://www.openstreetmap.org/copyright")
            imgui.text("Map fonts: SIL Open Font License (render/fonts).")
            imgui.end_popup()

    def show_gui(self):
        self.pre_frame()
        self.floating_windows()

    # ======================================================================================== runner
    def run(self):
        """Configure Hello ImGui and run the main loop until the window closes."""
        rp = hello_imgui.RunnerParams()
        rp.app_window_params.window_title = f"{APP_TITLE} {VERSION}"
        rp.app_window_params.window_geometry.size = (1600, 1000)
        rp.app_window_params.restore_previous_geometry = True
        # OpenGL 3, because textures are created with PyOpenGL (gui/texture.py).
        rp.renderer_backend_type = hello_imgui.RendererBackendType.open_gl3
        rp.callbacks.default_icon_font = hello_imgui.DefaultIconFont.font_awesome6
        # One dock space filling the window; all panels are DockableWindows inside it.
        rp.imgui_window_params.default_imgui_window_type = (
            hello_imgui.DefaultImGuiWindowType.provide_full_screen_dock_space)
        rp.imgui_window_params.enable_viewports = False  # multi-viewports (windows dragged out of the app) stay off
        rp.imgui_window_params.show_menu_bar = True
        rp.imgui_window_params.show_menu_app = False
        rp.imgui_window_params.show_menu_view = False
        rp.imgui_window_params.show_status_bar = True
        rp.imgui_window_params.menu_app_title = APP_TITLE
        tt = rp.imgui_window_params.tweaked_theme
        tt.theme = hello_imgui.ImGuiTheme_.darcula_darker
        tt.tweaks.rounding = 5.0
        rp.callbacks.show_menus = self.menus
        rp.callbacks.show_status = self.status_bar
        rp.callbacks.show_gui = self.show_gui
        rp.callbacks.before_exit = self._before_exit
        # Idle at 12 FPS when nothing happens (saves battery); any input wakes it up immediately.
        rp.fps_idling.fps_idle = 12.0
        # The window layout is stored in the user's config folder, not in the working directory.
        rp.ini_folder_type = hello_imgui.IniFolderType.app_user_config_folder
        rp.ini_filename = f"{APP_NAME}/layout.ini"
        rp.docking_params = self._layout()
        # Automated test runs (--frames): no idling, and a separate layout file.
        if self._frames:
            rp.fps_idling.enable_idling = False
            rp.ini_filename = f"{APP_NAME}/layout_test.ini"
        # ImmApp creates the ImPlot context, needed by the ImPlot demo window.
        addons = immapp.AddOnsParams(with_implot=True)
        immapp.run(rp, addons)
        if self._screenshot:
            shot = hello_imgui.final_app_window_screenshot()
            cv2.imwrite(self._screenshot, cv2.cvtColor(shot, cv2.COLOR_RGB2BGR if shot.shape[2] == 3
                                                       else cv2.COLOR_RGBA2BGR))

    def _attribution_popup(self):
        """Asked before exporting a map without the OpenStreetMap credit (required by the ODbL)."""
        title = "Export without the OpenStreetMap credit?"
        if self._ask_attribution:
            self._ask_attribution = False
            imgui.open_popup(title)
        opened, _ = imgui.begin_popup_modal(title, None, imgui.WindowFlags_.always_auto_resize)
        if not opened:
            return
        imgui.text("The OSM attribution is switched off in this style.")
        imgui.spacing()
        imgui.text_colored(DIM, "The map data is © OpenStreetMap contributors, licensed under the Open Database\n"
                                "License (ODbL). Whenever you share, publish or sell the map, it must credit\n"
                                "OpenStreetMap: on the image, or next to it (e.g. on the back of a print or in\n"
                                "the product description).")
        imgui.spacing()
        if imgui.button(f"{fa.ICON_FA_CHECK} Add the credit and export"):
            self.project.style["attribution"] = True
            # The image on screen has no credit yet: re-render it (same quality), then save.
            self._export_rerender = self.image is not None
            imgui.close_current_popup()
            self.export_dialog()
        imgui.set_item_default_focus()
        imgui.same_line()
        if imgui.button("Export without"):
            imgui.close_current_popup()
            self.export_dialog(confirmed=True)
        imgui.set_item_tooltip("You credit OpenStreetMap next to the image yourself")
        imgui.same_line()
        if imgui.button("Cancel"):
            imgui.close_current_popup()
        imgui.end_popup()

    def _before_exit(self):
        self.save_session()
        self.engine.shutdown()
        self.data.cancel()

    def _layout(self) -> hello_imgui.DockingParams:
        """Default docking layout, defined in code (View → Restore Layout returns to it)."""
        def split(initial, new, direction, ratio):
            s = hello_imgui.DockingSplit()
            s.initial_dock, s.new_dock, s.direction, s.ratio = initial, new, direction, ratio
            return s

        # Split order matters: the bottom split first makes the bottom panel span the full width.
        splits = [
            split("MainDockSpace", "BottomSpace", imgui.Dir.down, 0.20),
            split("MainDockSpace", "LeftSpace", imgui.Dir.left, 0.21),
            split("MainDockSpace", "RightSpace", imgui.Dir.right, 0.28),
        ]

        def win(label, space, fn, visible=True, flags=0, remember=True):
            w = hello_imgui.DockableWindow()
            w.label, w.dock_space_name, w.gui_function = label, space, fn
            w.is_visible = visible
            w.remember_is_visible = remember
            if flags:
                w.imgui_window_flags = flags
            return w

        def picker_gui():
            self.picker.gui()

        windows = [
            # Tabs appear in this order; the first window added to a dock space is its active tab.
            win("Region", "LeftSpace", self.region_panel.gui),
            win("Layers", "LeftSpace", self.layers_panel.gui),
            win("Map", "MainDockSpace", self.map_window, flags=imgui.WindowFlags_.no_scrollbar),
            win("Region Picker", "MainDockSpace", picker_gui, flags=imgui.WindowFlags_.no_scrollbar),
            win("Style", "RightSpace", self.style_panel.gui),
            win("Output", "RightSpace", self.output_panel.gui),
            win("Projects", "BottomSpace", self.projects_panel.gui),
            win("Cache", "BottomSpace", self.cache_panel.gui),
            win("Log", "BottomSpace", hello_imgui.log_gui),
            win("Dear ImGui Demo", "MainDockSpace", imgui.show_demo_window, visible=False,
                flags=imgui.WindowFlags_.menu_bar),
            win("ImPlot Demo", "MainDockSpace", implot.show_demo_window, visible=False),
        ]
        dp = hello_imgui.DockingParams()
        dp.docking_splits = splits
        dp.dockable_windows = windows
        dp.layout_name = "Default"
        return dp
