"""Style panel: preset choice and the generated parameter editor."""
from __future__ import annotations

from imgui_bundle import icons_fontawesome_6 as fa
from imgui_bundle import imgui

from render import style as S
from render.typefaces import bundled_families

from .common import em


class StylePanel:
    """Style preset selection and an editor generated from the style schema (render/style.py)."""
    def __init__(self, app):
        self.app = app
        self.filter = ""
        self.save_name = ""
        self.font_filter = ""

    def gui(self):
        app = self.app
        p = app.project
        modified = app.style_modified()
        label = p.style_name + (" (modified)" if modified else "")
        imgui.set_next_item_width(-em(4.5))
        if imgui.begin_combo("Style", label, imgui.ComboFlags_.height_large):
            imgui.separator_text("Built-in")
            for pr in S.PRESETS:
                if imgui.selectable(pr["name"], pr["name"] == p.style_name)[0]:
                    app.apply_style(pr["name"], pr["params"])
                if imgui.is_item_hovered():
                    imgui.set_tooltip(pr["description"])
            if app.user_styles:
                imgui.separator_text("My styles")
                for us in app.user_styles:
                    if imgui.selectable(f"{us['name']}##user", us["name"] == p.style_name)[0]:
                        app.apply_style(us["name"], us["params"])
            imgui.end_combo()
        desc = app.style_description()
        if desc:
            imgui.push_text_wrap_pos(0)
            imgui.text_disabled(desc)
            imgui.pop_text_wrap_pos()
        imgui.begin_disabled(not modified)
        if imgui.button(f"{fa.ICON_FA_ROTATE_LEFT} Reset"):
            app.reset_style()
        imgui.end_disabled()
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_FLOPPY_DISK} Save style as…"):
            self.save_name = p.style_name if modified or app.is_user_style(p.style_name) else p.style_name + " custom"
            imgui.open_popup("Save style")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_SHUFFLE}"):
            p.style["seed"] = (int(p.style["seed"]) * 7 + 13) % 1000
            app.on_style_changed()
        if imgui.is_item_hovered():
            imgui.set_tooltip("New random seed (wobble, paper, washes, palettes)")
        if app.is_user_style(p.style_name):
            imgui.same_line()
            if imgui.button(f"{fa.ICON_FA_TRASH}"):
                app.delete_user_style(p.style_name)
            if imgui.is_item_hovered():
                imgui.set_tooltip("Delete this saved style")
        self._save_popup()
        imgui.set_next_item_width(-1)
        _, self.filter = imgui.input_text_with_hint("##filter", f"{fa.ICON_FA_MAGNIFYING_GLASS} Filter settings…",
                                                    self.filter)
        imgui.separator()
        imgui.begin_child("##params")
        flt = self.filter.lower().strip()
        for gi, group in enumerate(S.GROUPS):
            params = [q for q in S.SCHEMA if q.group == group and (not flt or flt in q.label.lower()
                                                                     or flt in q.key.lower())]
            if not params:
                continue
            if flt:
                # While filtering, open every group that has matches.
                imgui.set_next_item_open(True)
            elif gi == 0:
                imgui.set_next_item_open(True, imgui.Cond_.once)
            if imgui.collapsing_header(group):
                imgui.push_id(group)
                for q in params:
                    self.param(q)
                imgui.pop_id()
        imgui.end_child()

    def _save_popup(self):
        app = self.app
        if imgui.begin_popup("Save style"):
            imgui.text("Name of the new style:")
            imgui.set_next_item_width(em(16))
            if imgui.is_window_appearing():
                imgui.set_keyboard_focus_here()
            ent, self.save_name = imgui.input_text("##sname", self.save_name, imgui.InputTextFlags_.enter_returns_true)
            if (imgui.button("Save") or ent) and self.save_name.strip():
                app.save_user_style(self.save_name.strip())
                imgui.close_current_popup()
            imgui.same_line()
            if imgui.button("Cancel"):
                imgui.close_current_popup()
            imgui.end_popup()

    def param(self, q: S.Param):
        """One editor row for a parameter; the widget follows `q.kind`. Right-click resets the value."""
        app = self.app
        st = app.project.style
        v = st.get(q.key, q.default)
        w = -em(9.5)
        changed = False
        imgui.set_next_item_width(w)
        if q.kind == "color":
            col = list(S.parse_color(v))
            # Compact swatch (no numeric inputs); the picker popup has an alpha bar because alpha 0 is
            # how styles switch elements off.
            flags = (imgui.ColorEditFlags_.alpha_bar | imgui.ColorEditFlags_.alpha_preview_half |
                     imgui.ColorEditFlags_.no_inputs)
            c, col = imgui.color_edit4(q.label, col, flags)
            if c:
                st[q.key] = S.to_hex(col)
                changed = True
        elif q.kind == "float":
            flags = imgui.SliderFlags_.logarithmic if q.log else 0
            c, nv = imgui.slider_float(q.label, float(v), q.lo, q.hi, q.fmt, flags)
            if c:
                st[q.key] = round(nv, 4)
                changed = True
        elif q.kind == "int":
            c, nv = imgui.slider_int(q.label, int(v), int(q.lo), int(q.hi))
            if c:
                st[q.key] = nv
                changed = True
        elif q.kind == "bool":
            c, nv = imgui.checkbox(q.label, bool(v))
            if c:
                st[q.key] = nv
                changed = True
        elif q.kind == "choice":
            if imgui.begin_combo(q.label, str(v)):
                for ch in q.choices:
                    if imgui.selectable(ch, ch == v)[0]:
                        st[q.key] = ch
                        changed = True
                imgui.end_combo()
        elif q.kind == "font":
            if imgui.begin_combo(q.label, str(v), imgui.ComboFlags_.height_largest):
                # Fresh filter and keyboard focus each time the font list opens: just start typing.
                if imgui.is_window_appearing():
                    self.font_filter = ""
                    imgui.set_keyboard_focus_here()
                imgui.set_next_item_width(-1)
                _, self.font_filter = imgui.input_text_with_hint("##ff", "filter fonts…", self.font_filter)
                # Bundled fonts first: identical on every computer and free for commercial use.
                bundled = bundled_families()
                sections = (("Included with the app · free for commercial use (OFL)", bundled),
                            ("Installed on this computer · check the license before selling prints",
                             [f for f in app.font_families() if f not in bundled]))
                for title, fams in sections:
                    shown = [f for f in fams if not self.font_filter or self.font_filter.lower() in f.lower()]
                    if not shown:
                        continue
                    imgui.separator_text(title)
                    for fam in shown:
                        if imgui.selectable(fam, fam == v)[0]:
                            st[q.key] = fam
                            changed = True
                imgui.end_combo()
        elif q.kind == "text":
            c, nv = imgui.input_text(q.label, str(v))
            if c:
                st[q.key] = nv
                changed = True
        if imgui.is_item_hovered(imgui.HoveredFlags_.delay_normal) and q.help:
            imgui.set_tooltip(q.help)
        if imgui.begin_popup_context_item(f"ctx_{q.key}"):
            if imgui.menu_item("Reset to style value", "", False)[0]:
                st[q.key] = app.style_base().get(q.key, q.default)
                changed = True
            if imgui.menu_item("Reset to default", "", False)[0]:
                st[q.key] = q.default
                changed = True
            imgui.end_popup()
        if changed:
            app.on_style_changed()
