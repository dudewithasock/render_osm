"""The render view: a scrollable, zoomable canvas showing the rendered map.

Navigation (trackpad friendly):
  two-finger scroll / mouse wheel ... zoom at cursor (smoothly animated)
  drag (one finger, left or middle) . pan
  (setting "Scrolling zooms" off: scrolling pans and Cmd/Ctrl + scroll zooms)
  double-click / Alt+double-click ... zoom in / out
  F or 0 = fit, 1 = 100 %, + / - = zoom, arrow keys = pan, scroll bars as usual

Coordinates: "doc" pixels are pixels of the final output image. A preview rendered at
50 % is simply stretched over the full document, so the view does not jump when the
full-resolution render arrives. 100 % means one output pixel per physical screen pixel.
"""
from __future__ import annotations

import math

from imgui_bundle import ImVec2, imgui

from .texture import Texture

ZOOM_MIN, ZOOM_MAX = 0.01, 32.0
# Zoom factor per scroll unit. Trackpads deliver many fractional units, mouse wheels whole ones;
# 1.15 suits both, and the "Zoom speed" setting scales it. The Region Picker uses the same.
ZOOM_PER_SCROLL = 1.15
# Pan distance per scroll unit (points) when "Scrolling zooms" is off; also the picker's.
SCROLL_PAN_PT = 42.0
# Speed (1/s) of the exponential zoom animation, also the picker's: about 0.2 s to settle.
ZOOM_RATE = 16.0
# Above this many physical pixels per image pixel (300 %), show crisp pixels instead of smoothing.
NEAREST_ABOVE = 3.0
# Keyboard: zoom factor per +/- press, and arrow-key panning speed (points per second).
KEY_ZOOM = 1.25
KEY_PAN_PT_S = 600.0


def _col(r, g, b, a=1.0) -> int:
    return imgui.get_color_u32(imgui.ImVec4(r, g, b, a))


class MapView:
    """Scrollable, zoomable view of the rendered image (one textured quad drawn with ImDrawList)."""
    def __init__(self, settings):
        self.settings = settings
        self.tex: Texture | None = None
        self.doc_w = self.doc_h = 0
        self.zoom = 1.0          # points per doc pixel
        self.target = 1.0
        self.anchor_screen = ImVec2(0, 0)
        self.anchor_doc = (0.0, 0.0)
        self.scroll = [0.0, 0.0]
        self._set_scroll: ImVec2 | None = None
        self._fit_pending = True
        self._win_pos = ImVec2(0, 0)
        self._avail = ImVec2(1, 1)
        self.hover_doc: tuple[float, float] | None = None
        self.last_frame = -1         # ImGui frame in which the view was last drawn (-1: never)
        self._vis = ImVec2(1, 1)     # visible canvas size (points), without scrollbars
        self.pad = 28.0  # margin around the image (points) so its edges and drop shadow stay visible

    # ---------------------------------------------------------------------------------- image
    def set_image(self, img, doc_w: int, doc_h: int):
        """Show a new render. `doc_*` is the final output size; previews are stretched to it."""
        new = Texture(img, mipmaps=True)
        if self.tex is not None:
            self.tex.release()
        self.tex = new
        if (doc_w, doc_h) != (self.doc_w, self.doc_h):
            self.doc_w, self.doc_h = doc_w, doc_h
            self._fit_pending = True

    def clear(self):
        if self.tex is not None:
            self.tex.release()
        self.tex = None

    @property
    def fb(self) -> float:
        return max(1.0, imgui.get_io().display_framebuffer_scale.x)

    def zoom_percent(self) -> float:
        return self.zoom * self.fb * 100.0

    # ---------------------------------------------------------------------------------- commands
    def fit(self):
        self._fit_pending = True

    def actual_size(self):
        """100 %: one output pixel per physical screen pixel (half a point on Retina displays)."""
        self._zoom_to(1.0 / self.fb, self._view_center())

    def zoom_by(self, factor: float, screen_pt: ImVec2 | None = None):
        self._zoom_to(self.target * factor, screen_pt or self._view_center())

    def _view_center(self) -> ImVec2:
        return ImVec2(self._win_pos.x + self._avail.x / 2, self._win_pos.y + self._avail.y / 2)

    def _doc_at(self, screen_pt: ImVec2, zoom: float | None = None) -> tuple[float, float]:
        """Document (output image) coordinates under a screen point."""
        z = zoom or self.zoom
        offx, offy = self._offsets(z)
        x = (screen_pt.x - self._win_pos.x - offx + self.scroll[0]) / z
        y = (screen_pt.y - self._win_pos.y - offy + self.scroll[1]) / z
        return x, y

    def _zoom_to(self, z: float, screen_pt: ImVec2):
        """Start an animated zoom to `z` that keeps the document point under `screen_pt` fixed."""
        z = min(ZOOM_MAX, max(self._min_zoom(), z))
        self.anchor_screen = screen_pt
        self.anchor_doc = self._doc_at(screen_pt)
        self.target = z

    def _min_zoom(self) -> float:
        if self.doc_w <= 0:
            return ZOOM_MIN
        return max(ZOOM_MIN, min(self._fit_zoom() * 0.5, 1.0))

    def _fit_zoom(self) -> float:
        if self.doc_w <= 0 or self.doc_h <= 0:
            return 1.0
        return max(ZOOM_MIN, min((self._avail.x - 2 * self.pad) / self.doc_w,
                                 (self._avail.y - 2 * self.pad) / self.doc_h))

    def _content(self, z: float) -> tuple[float, float]:
        """Scrollable content size: the zoomed image plus padding, at least the visible area (minus the
        scrollbar thickness, so a fitting image never triggers a needless scrollbar)."""
        sb = imgui.get_style().scrollbar_size
        return (max(self.doc_w * z + 2 * self.pad, self._avail.x - sb),
                max(self.doc_h * z + 2 * self.pad, self._avail.y - sb))

    def _offsets(self, z: float) -> tuple[float, float]:
        """Image position inside the content: centered when smaller than the view."""
        cw, ch = self._content(z)
        return (cw - self.doc_w * z) / 2, (ch - self.doc_h * z) / 2

    def _apply_zoom(self, z: float):
        """Set zoom and scroll so that anchor_doc stays under anchor_screen."""
        self.zoom = z
        offx, offy = self._offsets(z)
        cw, ch = self._content(z)
        # Solve  screen = window_pos + offset - scroll + doc × z  for scroll, with doc and screen fixed.
        sx = self._win_pos.x + offx + self.anchor_doc[0] * z - self.anchor_screen.x
        sy = self._win_pos.y + offy + self.anchor_doc[1] * z - self.anchor_screen.y
        sx = min(max(0.0, sx), max(0.0, cw - self._avail.x))
        sy = min(max(0.0, sy), max(0.0, ch - self._avail.y))
        self.scroll = [sx, sy]
        self._set_scroll = ImVec2(sx, sy)

    def _pan(self, dx: float, dy: float):
        """Scroll by (dx, dy) points; applied through set_next_window_scroll on the next frame."""
        cw, ch = self._content(self.zoom)
        sx = min(max(0.0, self.scroll[0] + dx), max(0.0, cw - self._avail.x))
        sy = min(max(0.0, self.scroll[1] + dy), max(0.0, ch - self._avail.y))
        self.scroll = [sx, sy]
        self._set_scroll = ImVec2(sx, sy)

    # ---------------------------------------------------------------------------------- gui
    def gui(self, hud=None, empty_text: str = ""):
        io = imgui.get_io()
        avail = imgui.get_content_region_avail()
        if avail.x < 20 or avail.y < 20:
            return
        self._avail = avail
        self.last_frame = imgui.get_frame_count()
        if self._fit_pending and self.doc_w > 0:
            self._fit_pending = False
            z = self._fit_zoom()
            self.zoom = self.target = z
            cw, ch = self._content(z)
            self.scroll = [(cw - avail.x) / 2 if cw > avail.x else 0.0, (ch - avail.y) / 2 if ch > avail.y else 0.0]
            self._set_scroll = ImVec2(*self.scroll)
        # smooth zoom animation (log-space interpolation)
        # Exponential approach to the target zoom in log space: equally smooth at 10 % and 1000 %, and
        # frame-rate independent because it uses delta_time.
        if abs(math.log(self.target / self.zoom)) > 1e-4:
            k = 1.0 - math.exp(-io.delta_time * ZOOM_RATE)
            z = math.exp(math.log(self.zoom) + (math.log(self.target) - math.log(self.zoom)) * k)
            if abs(math.log(self.target / z)) < 0.002:
                z = self.target
            self._apply_zoom(z)
        z = self.zoom
        cw, ch = self._content(z)
        # Declaring the content size (instead of submitting a huge dummy item) lets ImGui draw native
        # scrollbars of the right size; set_next_window_scroll applies our pan/zoom scroll position.
        imgui.set_next_window_content_size(ImVec2(cw, ch))
        if self._set_scroll is not None:
            imgui.set_next_window_scroll(self._set_scroll)
            self._set_scroll = None
        imgui.push_style_var(imgui.StyleVar_.window_padding, ImVec2(0, 0))
        imgui.push_style_color(imgui.Col_.child_bg, imgui.ImVec4(0.11, 0.115, 0.125, 1.0))
        # no_scroll_with_mouse: ImGui's own wheel scrolling is coarse; _handle_wheel does it smoothly.
        flags = (imgui.WindowFlags_.horizontal_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse |
                 imgui.WindowFlags_.no_move)
        imgui.begin_child("##map_canvas", avail, imgui.ChildFlags_.none, flags)
        imgui.pop_style_color()
        imgui.pop_style_var()
        # Read back: the user may have dragged a scrollbar.
        self.scroll = [imgui.get_scroll_x(), imgui.get_scroll_y()]
        self._win_pos = imgui.get_window_pos()
        wp = self._win_pos
        wsize = imgui.get_window_size()
        dl = imgui.get_window_draw_list()
        offx, offy = self._offsets(z)
        tl = ImVec2(wp.x + offx - self.scroll[0], wp.y + offy - self.scroll[1])
        br = ImVec2(tl.x + self.doc_w * z, tl.y + self.doc_h * z)

        if self.tex is not None and self.doc_w > 0:
            # Soft drop shadow from three translucent rounded rects.
            for i, a in ((10, 0.05), (6, 0.08), (3, 0.12)):
                dl.add_rect_filled(ImVec2(tl.x - i + 3, tl.y - i + 5), ImVec2(br.x + i + 3, br.y + i + 5),
                                   _col(0, 0, 0, a), i)
            self.tex.set_nearest(z * self.fb > NEAREST_ABOVE)
            dl.add_image(self.tex.ref, tl, br)
        elif empty_text:
            ts = imgui.calc_text_size(empty_text)
            dl.add_text(ImVec2(wp.x + (avail.x - ts.x) / 2, wp.y + (avail.y - ts.y) / 2), _col(0.7, 0.7, 0.72, 1),
                        empty_text)

        # input surface covering the visible area (scrollbars stay usable)
        sb = imgui.get_style().scrollbar_size
        vis_w = wsize.x - (sb if ch > wsize.y else 0)
        vis_h = wsize.y - (sb if cw > wsize.x else 0)
        self._vis = ImVec2(vis_w, vis_h)
        imgui.set_cursor_pos(ImVec2(self.scroll[0], self.scroll[1]))
        # An invisible button captures clicks and drags without stealing them from the scrollbars.
        imgui.invisible_button("##map_input", ImVec2(max(1, vis_w), max(1, vis_h)),
                               imgui.ButtonFlags_.mouse_button_left | imgui.ButtonFlags_.mouse_button_middle)
        hovered = imgui.is_item_hovered()
        active = imgui.is_item_active()
        mouse = io.mouse_pos
        self.hover_doc = None
        if hovered and self.doc_w > 0:
            dx, dy = (mouse.x - tl.x) / z, (mouse.y - tl.y) / z
            if 0 <= dx < self.doc_w and 0 <= dy < self.doc_h:
                self.hover_doc = (dx, dy)
        if hovered:
            self._handle_wheel(io, mouse)
            if imgui.is_mouse_double_clicked(imgui.MouseButton_.left):
                self.zoom_by(0.5 if io.key_alt else 2.0, mouse)
            if imgui.is_window_focused() or hovered:
                self._handle_keys(io)
        if active and (imgui.is_mouse_dragging(imgui.MouseButton_.left, 1.0) or
                       imgui.is_mouse_dragging(imgui.MouseButton_.middle, 1.0)):
            d = io.mouse_delta
            self._pan(-d.x, -d.y)
            imgui.set_mouse_cursor(imgui.MouseCursor_.resize_all)
        elif hovered and self.tex is not None:
            imgui.set_mouse_cursor(imgui.MouseCursor_.hand)
        if hud is not None:
            hud(dl, wp, ImVec2(vis_w, vis_h))
        imgui.end_child()

    def visible_doc_rect(self) -> tuple[float, float, float, float] | None:
        """The part of the document (output image pixels) currently visible, clipped to the image."""
        if self.doc_w <= 0 or self.last_frame < 0:
            return None
        z = self.zoom
        offx, offy = self._offsets(z)
        # inverse of the drawing transform: screen = window_pos + offset - scroll + doc * z
        x0, y0 = (self.scroll[0] - offx) / z, (self.scroll[1] - offy) / z
        x1, y1 = x0 + self._vis.x / z, y0 + self._vis.y / z
        return max(0.0, x0), max(0.0, y0), min(float(self.doc_w), x1), min(float(self.doc_h), y1)

    def _handle_wheel(self, io, mouse):
        """Two-finger scrolling / the mouse wheel zooms at the cursor; dragging pans (see gui()).

        Only the vertical scroll component zooms, so a sideways swipe does nothing. Trackpads deliver
        many small fractional steps (GLFW reports 1/10 of a 'line' per pixel), mouse wheels whole
        steps; 1.15 per step works for both, and "Zoom speed" scales it."""
        wy, wx = io.mouse_wheel, io.mouse_wheel_h
        if wy == 0 and wx == 0:
            return
        # On macOS ImGui maps Cmd to Ctrl; accept both so Ctrl+scroll also works.
        zoom_mod = io.key_ctrl or io.key_super
        if self.settings.scroll_zooms or zoom_mod:
            if wy != 0:
                self.zoom_by(math.pow(ZOOM_PER_SCROLL, wy * self.settings.zoom_speed), mouse)
        else:
            step = SCROLL_PAN_PT * self.settings.pan_speed
            self._pan(-wx * step, -wy * step)

    def _handle_keys(self, io):
        if io.want_text_input:
            return
        K = imgui.Key
        if imgui.is_key_pressed(K.f, False) or imgui.is_key_pressed(K._0, False):
            self.fit()
        if imgui.is_key_pressed(K._1, False):
            self.actual_size()
        if imgui.is_key_pressed(K.equal) or imgui.is_key_pressed(K.keypad_add):
            self.zoom_by(KEY_ZOOM)
        if imgui.is_key_pressed(K.minus) or imgui.is_key_pressed(K.keypad_subtract):
            self.zoom_by(1.0 / KEY_ZOOM)
        step = KEY_PAN_PT_S * io.delta_time
        if imgui.is_key_down(K.left_arrow):
            self._pan(-step, 0)
        if imgui.is_key_down(K.right_arrow):
            self._pan(step, 0)
        if imgui.is_key_down(K.up_arrow):
            self._pan(0, -step)
        if imgui.is_key_down(K.down_arrow):
            self._pan(0, step)
