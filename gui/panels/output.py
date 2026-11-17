"""Output panel: image size, preview quality, render and export."""
from __future__ import annotations

from imgui_bundle import ImVec2, imgui
from imgui_bundle import icons_fontawesome_6 as fa

from geo import UPRIGHT_EPS_DEG, normalize_deg
from project import MAX_DPI, MAX_IMAGE_PX, MIN_DPI, MIN_IMAGE_PX, SIZE_PRESETS

from .common import ACCENT, FULL_SCALE, em, help_marker

# Above this many megapixels, warn that a full render needs a lot of memory (the effects allocate
# several full-size float images).
LARGE_RENDER_MP = 40


class OutputPanel:
    """Output size (presets or custom), DPI, preview quality, render and export controls."""
    def __init__(self, app):
        self.app = app

    def gui(self):
        app = self.app
        o = app.project.output
        imgui.separator_text(f"{fa.ICON_FA_IMAGE} Image size")
        # Show the matching preset name, or 'Custom' once the user edits the numbers.
        cur = next((lab for lab, w, h, d in SIZE_PRESETS if (w, h, d) == (o.width, o.height, o.dpi)), "Custom")
        imgui.set_next_item_width(-1)
        if imgui.begin_combo("##size", cur, imgui.ComboFlags_.height_large):
            for lab, w, h, d in SIZE_PRESETS:
                if imgui.selectable(lab, lab == cur)[0]:
                    o.width, o.height, o.dpi = w, h, d
                    app.on_output_changed()
            imgui.end_combo()
        changed = False
        imgui.set_next_item_width(em(4.5))
        c, w = imgui.input_int("##w", o.width, 0, 0)
        if c:
            o.width = max(MIN_IMAGE_PX, min(MAX_IMAGE_PX, w))
            changed = True
        imgui.same_line()
        imgui.text("×")
        imgui.same_line()
        imgui.set_next_item_width(em(4.5))
        c, h = imgui.input_int("px##h", o.height, 0, 0)
        if c:
            o.height = max(MIN_IMAGE_PX, min(MAX_IMAGE_PX, h))
            changed = True
        imgui.same_line()
        if imgui.button("Swap"):
            o.width, o.height = o.height, o.width
            changed = True
        imgui.set_next_item_width(em(4.5))
        c, d = imgui.input_int("DPI", o.dpi, 0, 0)
        if c:
            o.dpi = max(MIN_DPI, min(MAX_DPI, d))
        imgui.same_line()
        imgui.text_disabled(f"= {o.width / o.dpi * 2.54:.1f} × {o.height / o.dpi * 2.54:.1f} cm")
        _, o.lock_aspect = imgui.checkbox("Lock aspect ratio", o.lock_aspect)
        imgui.set_item_tooltip("On: resizing the region in the Region Picker keeps the image's proportions.\n"
                               "Off: the region can take any shape; the image height follows it (the width\n"
                               "in pixels stays), and the size preset shows Custom.")
        # Rotation belongs to the region (saved with it); it is set here because it decides how the
        # map sits in the image.
        r = app.project.region
        imgui.set_next_item_width(-em(7.5))
        c, rot = imgui.slider_float("Rotation", float(r.rotation), -180.0, 180.0, "%.1f°")
        if c:
            r.rotation = normalize_deg(rot)
            app.on_region_changed()
        imgui.set_item_tooltip("Turns the region clockwise on the map; the image shows it upright and the\n"
                               "compass points to true north. Also: drag the round handle above the region\n"
                               "in the Region Picker (Shift: 15° steps). Cmd/Ctrl+click to type a value.")
        imgui.same_line()
        imgui.begin_disabled(abs(r.rotation) < UPRIGHT_EPS_DEG)
        if imgui.small_button("0°"):
            r.rotation = 0.0
            app.on_region_changed()
        imgui.end_disabled()
        imgui.set_item_tooltip("Upright again (north up)")
        mp = o.width * o.height / 1e6
        if mp > LARGE_RENDER_MP:
            imgui.text_colored(ACCENT, f"{fa.ICON_FA_TRIANGLE_EXCLAMATION} {mp:.0f} MP: full renders need lots of RAM")
        if changed:
            app.on_output_changed()

        imgui.separator_text(f"{fa.ICON_FA_PLAY} Rendering")
        st = app.settings
        imgui.text("Preview quality")
        for lab, val in (("25 %", 0.25), ("50 %", 0.5), ("100 %", 1.0)):
            imgui.same_line()
            if imgui.radio_button(lab, abs(st.preview_scale - val) < 1e-3):
                st.preview_scale = val
                app.on_output_changed()
        help_marker("Previews are rendered at a fraction of the final size (everything scales "
                    "proportionally, so the look is the same). Export saves the image on screen: "
                    "use Full Render first for the final resolution.")
        _, st.auto_render = imgui.checkbox("Re-render automatically on changes", st.auto_render)
        bw = (imgui.get_content_region_avail().x - imgui.get_style().item_spacing.x) / 2
        if imgui.button(f"{fa.ICON_FA_PLAY} Preview", ImVec2(bw, 0)):
            app.request_render(full=False, force=True)
        imgui.set_item_tooltip("Render at preview quality (R)")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_IMAGE} Full Render", ImVec2(bw, 0)):
            app.request_render(full=True, force=True)
        imgui.set_item_tooltip("Render at the full output size (Shift+R); it stays until settings change")
        if app.render_busy():
            imgui.progress_bar(app.progress, ImVec2(-em(5), 0), app.progress_msg)
            imgui.same_line()
            if imgui.button(f"{fa.ICON_FA_STOP}##cancel"):
                app.engine.cancel_preview()
        imgui.separator_text(f"{fa.ICON_FA_DOWNLOAD} Export")
        if imgui.button(f"{fa.ICON_FA_FLOPPY_DISK} Export image…  (Cmd+E)", ImVec2(-1, 0)):
            app.export_dialog()
        imgui.set_item_tooltip("Save the image shown in the Map view as it is: the preview, or the full render after\nFull Render (the DPI is scaled with the preview, so the print size stays the same)")
        if app.image is not None:
            kind = "full render" if app.image_scale >= FULL_SCALE else f"preview at {app.image_scale * 100:.0f} %"
            h, w = app.image.shape[:2]
            imgui.text_disabled(f"Exports the {kind}: {w}×{h} px")
        if app.export_busy():
            imgui.progress_bar(app.export_progress, ImVec2(-em(5), 0), app.export_msg)
            if app.export_job is not None:  # only a render can be cancelled; saving is quick
                imgui.same_line()
                if imgui.button(f"{fa.ICON_FA_STOP}##cancelx"):
                    app.engine.cancel_export()
        if app.last_info:
            imgui.text_disabled(app.last_info)
