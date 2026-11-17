"""Projects panel: save/open and the thumbnail gallery."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from imgui_bundle import ImVec2, ImVec4, imgui
from imgui_bundle import icons_fontawesome_6 as fa
from imgui_bundle import portable_file_dialogs as pfd

from project import list_projects

from .common import em, reveal, short_path

# The projects folder is listed again at most this often (s) while the panel is shown.
SCAN_INTERVAL_S = 3.0


class ProjectsPanel:
    """Project bar (name, save, open, new) and a horizontally scrolling thumbnail gallery."""
    def __init__(self, app):
        self.app = app
        self.items = []
        self._scan_time = 0.0
        self.thumbs: dict[str, object] = {}
        self.confirm_delete = None

    def refresh(self):
        """Rescan the projects folder on the next frame (it is also rescanned every 3 s)."""
        self._scan_time = 0.0

    def gui(self):
        app = self.app
        if time.time() - self._scan_time > SCAN_INTERVAL_S:
            self.items = list_projects(Path(app.settings.projects_dir))
            self._scan_time = time.time()
        p = app.project
        imgui.set_next_item_width(em(14))
        _, p.name = imgui.input_text("##pname", p.name)
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_FLOPPY_DISK} Save"):
            app.save_project()
        if imgui.is_item_hovered():
            imgui.set_tooltip("Save region, layers, style, output size and the current render (Cmd+S)")
        imgui.same_line()
        if imgui.button("Save as new"):
            app.save_project(as_new=True)
        imgui.same_line()
        _, app.settings.store_project_data = imgui.checkbox("with map data", app.settings.store_project_data)
        imgui.set_item_tooltip("Also store the project's OSM data (cropped to the region, gzip-compressed) in its\n"
                               "folder, so the project opens offline and on other machines without downloading.")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_FOLDER_OPEN} Open…"):
            app.open_project_dialog()
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_FILE} New"):
            app.new_project()
        imgui.same_line()
        imgui.text_disabled(f"{len(self.items)} saved in")
        imgui.same_line()
        if imgui.text_link(short_path(app.settings.projects_dir)):
            reveal(app.settings.projects_dir)
        if imgui.is_item_hovered():
            imgui.set_tooltip(f"{app.settings.projects_dir}\nClick to open the folder")
        imgui.same_line()
        if imgui.small_button("Change…"):
            app.open_dialog(pfd.select_folder("Projects folder", app.settings.projects_dir), self._set_dir)

        card_h = max(em(6), imgui.get_content_region_avail().y - em(2.6))
        imgui.begin_child("##gallery", ImVec2(0, 0), imgui.ChildFlags_.none, imgui.WindowFlags_.horizontal_scrollbar)
        if not self.items:
            imgui.text_disabled("No saved projects yet. Press Save to keep the current map with its settings.")
        for i, it in enumerate(self.items):
            if i:
                imgui.same_line()
            self.card(it, card_h)
        imgui.end_child()
        self._delete_popup()

    def card(self, it, h):
        app = self.app
        imgui.begin_group()
        # Thumbnail textures are cached by path + mtime, so re-saving a project refreshes its card.
        key = f"{it.thumb}:{it.thumb.stat().st_mtime if it.thumb and it.thumb.exists() else 0}"
        tex = self.thumbs.get(key)
        if tex is None and it.thumb is not None:
            tex = app.load_thumbnail(it.thumb)
            self.thumbs[key] = tex
        th = max(em(3), h - em(2.4))
        tw = th * (tex.w / tex.h if tex else 1.33)
        current = app.project.path and Path(app.project.path) == it.folder
        if current:
            imgui.push_style_color(imgui.Col_.button, ImVec4(0.98, 0.55, 0.2, 0.9))
        if tex:
            clicked = imgui.image_button(f"##card{it.folder}", tex.ref, ImVec2(tw, th))
        else:
            clicked = imgui.button(f"{it.name}##card{it.folder}", ImVec2(tw, th))
        if current:
            imgui.pop_style_color()
        if clicked:
            app.load_project(it.folder)
        if imgui.is_item_hovered():
            imgui.set_tooltip(f"{it.name}\nStyle: {it.style_name}\nSaved: {it.modified.replace('T', ' ')}\n"
                              f"{it.folder}\n\nClick to open · right-click for more")
        if imgui.begin_popup_context_item(f"ctx{it.folder}"):
            if imgui.menu_item("Open", "", False)[0]:
                app.load_project(it.folder)
            if imgui.menu_item(f"Reveal in {'Finder' if sys.platform == 'darwin' else 'file manager'}", "",
                               False)[0]:
                reveal(str(it.folder))
            imgui.separator()
            if imgui.menu_item("Delete…", "", False)[0]:
                self.confirm_delete = it
            imgui.end_popup()
        name = it.name if len(it.name) < 28 else it.name[:26] + "…"
        imgui.text(name)
        imgui.text_disabled(it.style_name)
        imgui.end_group()

    def _delete_popup(self):
        if self.confirm_delete is not None:
            imgui.open_popup("Delete project?")
        opened, _ = imgui.begin_popup_modal("Delete project?", None, imgui.WindowFlags_.always_auto_resize)
        if opened:
            it = self.confirm_delete
            imgui.text(f"Delete '{it.name if it else ''}' and its rendered image?")
            imgui.text_disabled(str(it.folder) if it else "")
            if imgui.button("Delete", ImVec2(em(6), 0)):
                self.app.delete_project(it.folder)
                self.confirm_delete = None
                self.refresh()
                imgui.close_current_popup()
            imgui.same_line()
            if imgui.button("Cancel", ImVec2(em(6), 0)):
                self.confirm_delete = None
                imgui.close_current_popup()
            imgui.end_popup()

    def _set_dir(self, result):
        if result:
            self.app.settings.projects_dir = result
            self.refresh()
