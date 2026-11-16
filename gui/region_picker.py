"""Interactive region picker on top of slippy-map tiles.

  two-finger scroll / wheel ... zoom          drag on the map ..... pan
  drag the rectangle .......... move region   (setting "Scrolling zooms" off: scroll pans)
  drag a corner handle ........ resize         Shift/right drag .... draw a new region
  double-click ................ center the region here
"""
from __future__ import annotations

import math
import time

from imgui_bundle import ImVec2, hello_imgui, imgui

from config import TILE_SERVERS

from .panels.common import fmt_bytes
from .services import LRU, TileManager
from .texture import Texture


def lonlat_to_world(lon: float, lat: float) -> tuple[float, float]:
    """lon/lat -> normalized Web Mercator 'world' coordinates in [0, 1] (x east, y south),
    the coordinate system of slippy-map tiles: tile (z, x, y) covers [x, x+1] / 2^z."""
    lat = max(-85.05112878, min(85.05112878, lat))
    x = (lon + 180.0) / 360.0
    s = math.sin(math.radians(lat))
    y = 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)
    return x, y


def world_to_lonlat(x: float, y: float) -> tuple[float, float]:
    """Inverse of lonlat_to_world()."""
    lon = x * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y))))
    return lon, lat


def _col(r, g, b, a=1.0) -> int:
    return imgui.get_color_u32(imgui.ImVec4(r, g, b, a))


class RegionPicker:
    """Slippy map with the editable region rectangle. State: view center (cx, cy) in world
    coordinates and a fractional zoom level z."""
    def __init__(self, app):
        self.app = app
        self.tiles = TileManager(app.settings)
        self.cache = LRU(500, on_evict=lambda t: t.release())  # decoded tiles as GL textures
        r = app.project.region
        self.cx, self.cy = lonlat_to_world(r.center_lon, r.center_lat)
        self.z = 13.0
        self.target_z = 13.0
        self.anchor = None
        self.mode = None
        self.drag_data = None
        self._origin = ImVec2(0, 0)
        self._size = ImVec2(1, 1)
        self.hover_lonlat: tuple[float, float] | None = None
        self.last_frame = -1  # ImGui frame in which the picker was last drawn (-1: never)
        self._needs_frame = True
        self._pan_target: tuple[float, float] | None = None  # world point the view glides to
        self._flash_until = 0.0  # the highlighted cached area pulses until then

    # ------------------------------------------------------------------------------ transforms
    @property
    def fb(self) -> float:
        return max(1.0, imgui.get_io().display_framebuffer_scale.x)

    def scale(self, z=None) -> float:
        """Points per world unit: the whole world is 256 × 2^z points wide, like tile zoom levels."""
        return 256.0 * (2.0 ** (self.z if z is None else z))

    def w2s(self, x, y) -> ImVec2:
        s = self.scale()
        return ImVec2(self._origin.x + self._size.x / 2 + (x - self.cx) * s,
                      self._origin.y + self._size.y / 2 + (y - self.cy) * s)

    def s2w(self, p: ImVec2) -> tuple[float, float]:
        s = self.scale()
        return (self.cx + (p.x - self._origin.x - self._size.x / 2) / s,
                self.cy + (p.y - self._origin.y - self._size.y / 2) / s)

    def frame_region(self):
        """Center the view on the current region with a comfortable zoom."""
        self._needs_frame = True

    def show_area(self, bbox):
        """Center the view on an (s, w, n, e) box at the current zoom and make its highlight pulse
        (Cache tab → Show; the box is highlighted while it is the Cache tab's selection)."""
        s, w, n, e = bbox
        x0, y1 = lonlat_to_world(w, s)
        x1, y0 = lonlat_to_world(e, n)
        tx, ty = (x0 + x1) / 2, (y0 + y1) / 2
        self._needs_frame = False      # an explicit Show wins over a pending "center on region"
        self.anchor, self.target_z = None, self.z  # stop a running zoom animation; the zoom stays
        # Glide when the area is near (keeps the sense of direction), jump when it is far away:
        # a long glide would only request tiles all along the way.
        dist = max(abs(tx - self.cx), abs(ty - self.cy)) * self.scale()
        if dist < 2 * max(self._size.x, self._size.y):
            self._pan_target = (tx, ty)
        else:
            self.cx, self.cy, self._pan_target = tx, ty, None
        self._flash_until = time.time() + 1.5

    def _do_frame(self):
        r = self.app.project.region
        (s, w, n, e) = r.bbox(self.app.map_aspect())
        self._pan_target = None
        x0, y1 = lonlat_to_world(w, s)
        x1, y0 = lonlat_to_world(e, n)
        self.cx, self.cy = (x0 + x1) / 2, (y0 + y1) / 2
        span = max(1e-9, max((x1 - x0) / max(1, self._size.x), (y1 - y0) / max(1, self._size.y)))
        # Zoom so the region fills about half of the view (factor 1.8 leaves context around it).
        self.z = self.target_z = max(2.0, min(18.5, math.log2(1.0 / (span * 256.0 * 1.8))))

    # ------------------------------------------------------------------------------ region rect
    def visible_bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) of the map area visible in the picker."""
        x0, y0 = self.s2w(self._origin)
        x1, y1 = self.s2w(ImVec2(self._origin.x + self._size.x, self._origin.y + self._size.y))
        lon_w, lat_n = world_to_lonlat(x0, max(0.0, y0))
        lon_e, lat_s = world_to_lonlat(x1, min(1.0, y1))
        return lat_s, lon_w, lat_n, lon_e

    def region_rect(self) -> tuple[ImVec2, ImVec2]:
        r = self.app.project.region
        s, w, n, e = r.bbox(self.app.map_aspect())
        x0, y1 = lonlat_to_world(w, s)
        x1, y0 = lonlat_to_world(e, n)
        return self.w2s(x0, y0), self.w2s(x1, y1)

    def _set_region_from_world(self, x0, y0, x1, y1):
        """Region from a world-space rectangle (width defines the size, center from the rect)."""
        r = self.app.project.region
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        lon, lat = world_to_lonlat(cx, cy)
        width_merc = abs(x1 - x0) * 2 * math.pi * 6378137.0
        # world units -> Mercator meters (×2πR) -> ground meters (×cos lat)
        width_km = width_merc * math.cos(math.radians(lat)) / 1000.0
        r.center_lat, r.center_lon = lat, lon
        r.width_km = max(0.1, min(80.0, width_km))
        self.app.on_region_changed()

    # ------------------------------------------------------------------------------ gui
    def toolbar(self):
        if imgui.button("Center on region"):
            self.frame_region()
        imgui.same_line()
        imgui.set_next_item_width(140)
        if imgui.begin_combo("##tiles", self.tiles.server):
            for name in TILE_SERVERS:
                if imgui.selectable(name, name == self.tiles.server)[0]:
                    self.app.settings.tile_server = name
            imgui.end_combo()
        imgui.same_line()
        imgui.text_disabled("(?)")
        if imgui.is_item_hovered():
            imgui.set_tooltip(
                "Two-finger scroll: zoom    Drag map: pan\n"
                "Drag rectangle: move region    Drag corner: resize\n"
                "Shift-drag or right-drag: draw a new region    Double-click: center region here")
        r = self.app.project.region
        asp = self.app.map_aspect()
        imgui.same_line()
        imgui.text_disabled(f"Region {r.width_km:.2f} × {r.width_km * asp:.2f} km")
        imgui.same_line()
        _, self.app.settings.show_cached_areas = imgui.checkbox("Cached areas", self.app.settings.show_cached_areas)
        imgui.set_item_tooltip("Outline the areas whose map data is already cached (no download needed)")

    def gui(self):
        self.toolbar()
        io = imgui.get_io()
        avail = imgui.get_content_region_avail()
        if avail.x < 20 or avail.y < 20:
            return
        self._origin = imgui.get_cursor_screen_pos()
        self._size = avail
        self.last_frame = imgui.get_frame_count()
        if self._needs_frame:
            self._needs_frame = False
            self._do_frame()
        imgui.invisible_button("##picker", avail, imgui.ButtonFlags_.mouse_button_left |
                               imgui.ButtonFlags_.mouse_button_right)
        hovered, active = imgui.is_item_hovered(), imgui.is_item_active()
        dl = imgui.get_window_draw_list()
        dl.push_clip_rect(self._origin, ImVec2(self._origin.x + avail.x, self._origin.y + avail.y), True)
        dl.add_rect_filled(self._origin, ImVec2(self._origin.x + avail.x, self._origin.y + avail.y),
                           _col(0.86, 0.86, 0.84))
        self._animate(io)
        self._draw_tiles(dl)
        self._draw_cached(dl)
        self._draw_region(dl)
        self._interact(io, hovered, active)
        self._attribution(dl)
        dl.pop_clip_rect()

    def _animate(self, io):
        if self._pan_target is not None:
            tx, ty = self._pan_target
            k = 1.0 - math.exp(-io.delta_time * 10.0)
            self.cx += (tx - self.cx) * k
            self.cy += (ty - self.cy) * k
            if max(abs(tx - self.cx), abs(ty - self.cy)) * self.scale() < 0.5:
                self.cx, self.cy, self._pan_target = tx, ty, None
        zooming = abs(self.target_z - self.z) > 1e-4 and self.anchor is not None
        if zooming or self._pan_target is not None or time.time() < self._flash_until:
            hello_imgui.request_refresh()  # full frame rate while animating, even without input
        if zooming:
            k = 1.0 - math.exp(-io.delta_time * 16.0)
            nz = self.z + (self.target_z - self.z) * k
            if abs(self.target_z - nz) < 0.002:
                nz = self.target_z
            sp, wpt = self.anchor
            self.z = nz
            s = self.scale()
            # Keep the world point under the cursor fixed while zooming.
            self.cx = wpt[0] - (sp.x - self._origin.x - self._size.x / 2) / s
            self.cy = wpt[1] - (sp.y - self._origin.y - self._size.y / 2) / s
        self.cy = min(1.0, max(0.0, self.cy))

    def zoom_at(self, screen_pt: ImVec2, dz: float):
        self._pan_target = None
        self.target_z = max(2.0, min(19.0, self.target_z + dz))
        self.anchor = (screen_pt, self.s2w(screen_pt))

    def _draw_tiles(self, dl):
        # upload a few freshly downloaded tiles per frame
        # Upload at most 8 freshly downloaded tiles per frame so a burst never causes a frame hitch.
        for _ in range(8):
            try:
                key, img = self.tiles.ready.get_nowait()
            except Exception:  # noqa: BLE001
                break
            self.cache.put(key, Texture(img, mipmaps=False))
        # Tile level such that one tile pixel ≈ one physical screen pixel (+1 level on Retina).
        tz = int(max(0, min(19, round(self.z + math.log2(self.fb) - 0.2))))
        n = 2 ** tz
        x0, y0 = self.s2w(self._origin)
        x1, y1 = self.s2w(ImVec2(self._origin.x + self._size.x, self._origin.y + self._size.y))
        tx0, tx1 = int(math.floor(x0 * n)), int(math.floor(x1 * n))
        ty0, ty1 = max(0, int(math.floor(y0 * n))), min(n - 1, int(math.floor(y1 * n)))
        server = self.tiles.server
        wanted = set()
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                wx = tx % n
                key = (server, tz, wx, ty)
                wanted.add(key)
                p0 = self.w2s(tx / n, ty / n)
                p1 = self.w2s((tx + 1) / n, (ty + 1) / n)
                tex = self.cache.get_touch(key)
                if tex is not None:
                    dl.add_image(tex.ref, p0, p1)
                    continue
                self.tiles.request(tz, wx, ty)
                # fallback: draw a parent tile region while loading
                # The matching quarter (or smaller part) of an already loaded lower-zoom tile, via UVs: zooming
                # never shows empty squares, just briefly blurrier ones.
                for up in range(1, 6):
                    pz = tz - up
                    if pz < 0:
                        break
                    px, py = wx >> up, ty >> up
                    ptex = self.cache.get_touch((server, pz, px, py))
                    if ptex is not None:
                        k = 1 << up
                        u0, v0 = (wx - px * k) / k, (ty - py * k) / k
                        dl.add_image(ptex.ref, p0, p1, ImVec2(u0, v0), ImVec2(u0 + 1 / k, v0 + 1 / k))
                        break
        self.tiles.wanted = wanted

    def _draw_cached(self, dl):
        """Outline the areas whose map data is cached (rendering there needs no download), and
        highlight the area selected in the Cache tab, also when the outlines are switched off."""
        selected = self.app.cache_panel.selected
        show_all = self.app.settings.show_cached_areas
        if not show_all and selected is None:
            return
        highlight = None
        for a in self.app.cache_panel.areas():
            if a.bbox == selected:
                highlight = a  # drawn last, on top of overlapping areas
            elif show_all:
                self._draw_area(dl, a, False)
        if highlight is not None:
            self._draw_area(dl, highlight, True)

    def _draw_area(self, dl, a, highlight: bool):
        s, w, n, e = a.bbox
        p0 = self.w2s(*lonlat_to_world(w, n))
        p1 = self.w2s(*lonlat_to_world(e, s))
        o, size = self._origin, self._size
        if p1.x < o.x or p0.x > o.x + size.x or p1.y < o.y or p0.y > o.y + size.y:
            return  # off-screen
        if not highlight:
            if p1.x - p0.x < 3:
                return  # too small to see
            line = _col(0.13, 0.5, 0.85, 0.9)
            dl.add_rect_filled(p0, p1, _col(0.13, 0.5, 0.85, 0.06))
            dl.add_rect(p0, p1, line, 0.0, 1.5)
            if p1.x - p0.x > 110 and p1.y - p0.y > 30:
                self._area_label(dl, f"cached · {fmt_bytes(a.size)}", p0, p1, line)
            return
        if p1.x - p0.x < 10:  # a tiny area (zoomed far out) still gets a visible marker
            c = ImVec2((p0.x + p1.x) / 2, (p0.y + p1.y) / 2)
            p0, p1 = ImVec2(c.x - 5, c.y - 5), ImVec2(c.x + 5, c.y + 5)
        # Pulse three times after Show (1.5 s), then stay highlighted while selected.
        left = self._flash_until - time.time()
        pulse = 0.5 - 0.5 * math.cos(left * 2 * math.pi * 2) if left > 0 else 0.0
        line = _col(0.02, 0.4, 0.95, 1.0)
        dl.add_rect_filled(p0, p1, _col(0.02, 0.4, 0.95, 0.14 + 0.12 * pulse))
        dl.add_rect(p0, p1, _col(1, 1, 1, 0.9), 0.0, 6.0 + 4.0 * pulse)  # white halo: visible on any tile
        dl.add_rect(p0, p1, line, 0.0, 3.0 + 2.0 * pulse)
        self._area_label(dl, f"{a.width_km:.1f} × {a.height_km:.1f} km · {fmt_bytes(a.size)}", p0, p1, line,
                         keep_visible=True)

    def _area_label(self, dl, txt, p0, p1, color, keep_visible=False):
        """Label in the area's bottom-left corner; keep_visible moves it into the view when the
        corner is off-screen (a large area seen up close)."""
        ts = imgui.calc_text_size(txt)
        x, y = p0.x + 4, p1.y - ts.y - 4
        if keep_visible:
            o, size = self._origin, self._size
            x = max(x, o.x + 6)
            y = min(y, o.y + size.y - ts.y - 30)  # stay above the attribution
            if p1.x - p0.x < ts.x + 8 or p1.y - p0.y < ts.y + 8:
                x, y = p0.x, p1.y + 6  # too small for the label: put it below the area
        dl.add_rect_filled(ImVec2(x - 2, y - 1), ImVec2(x + ts.x + 2, y + ts.y + 1), _col(1, 1, 1, 0.8), 2.0)
        dl.add_text(ImVec2(x, y), color, txt)

    def _draw_region(self, dl):
        a, b = self.region_rect()
        accent = _col(0.98, 0.45, 0.10, 1.0)
        dl.add_rect_filled(a, b, _col(0.98, 0.45, 0.10, 0.10))
        # dim outside
        o, s = self._origin, self._size
        dim = _col(0, 0, 0, 0.18)
        dl.add_rect_filled(o, ImVec2(o.x + s.x, a.y), dim)
        dl.add_rect_filled(ImVec2(o.x, b.y), ImVec2(o.x + s.x, o.y + s.y), dim)
        dl.add_rect_filled(ImVec2(o.x, a.y), ImVec2(a.x, b.y), dim)
        dl.add_rect_filled(ImVec2(b.x, a.y), ImVec2(o.x + s.x, b.y), dim)
        dl.add_rect(a, b, _col(1, 1, 1, 0.9), 0.0, 4.0)
        dl.add_rect(a, b, accent, 0.0, 2.0)
        c = ImVec2((a.x + b.x) / 2, (a.y + b.y) / 2)
        dl.add_line(ImVec2(c.x - 8, c.y), ImVec2(c.x + 8, c.y), accent, 1.5)
        dl.add_line(ImVec2(c.x, c.y - 8), ImVec2(c.x, c.y + 8), accent, 1.5)
        hs = 5.0
        for p in (a, b, ImVec2(a.x, b.y), ImVec2(b.x, a.y)):
            dl.add_rect_filled(ImVec2(p.x - hs, p.y - hs), ImVec2(p.x + hs, p.y + hs), _col(1, 1, 1))
            dl.add_rect(ImVec2(p.x - hs, p.y - hs), ImVec2(p.x + hs, p.y + hs), accent, 0.0, 1.5)
        name = self.app.project.region.name
        if name:
            dl.add_text(ImVec2(a.x + 6, a.y + 4), _col(0.1, 0.1, 0.1, 0.9), name)

    def _interact(self, io, hovered, active):
        mouse = io.mouse_pos
        self.hover_lonlat = world_to_lonlat(*self.s2w(mouse)) if hovered else None
        if hovered:
            wy, wx = io.mouse_wheel, io.mouse_wheel_h
            if wy or wx:
                if self.app.settings.scroll_zooms or io.key_ctrl or io.key_super:
                    # 0.2 zoom levels per scroll step = ×1.15, the same feel as the map view
                    if wy:
                        self.zoom_at(mouse, wy * 0.2 * self.app.settings.zoom_speed)
                else:
                    self._pan_target = None
                    s = self.scale()
                    step = 42.0 * self.app.settings.pan_speed
                    self.cx -= wx * step / s
                    self.cy -= wy * step / s
            if imgui.is_mouse_double_clicked(imgui.MouseButton_.left):
                x, y = self.s2w(mouse)
                lon, lat = world_to_lonlat(x, y)
                r = self.app.project.region
                r.center_lat, r.center_lon = lat, lon
                self.app.on_region_changed()
        a, b = self.region_rect()
        clicked_l = imgui.is_mouse_clicked(imgui.MouseButton_.left) and hovered
        clicked_r = imgui.is_mouse_clicked(imgui.MouseButton_.right) and hovered
        if clicked_l or clicked_r:
            corners = [a, b, ImVec2(a.x, b.y), ImVec2(b.x, a.y)]
            opposite = [b, a, ImVec2(b.x, a.y), ImVec2(a.x, b.y)]
            near = [i for i, p in enumerate(corners) if abs(p.x - mouse.x) < 9 and abs(p.y - mouse.y) < 9]
            # Decide the drag mode once, at mouse-down: draw / resize (corner) / move (inside) / pan.
            if clicked_r or io.key_shift:
                self.mode, self.drag_data = "draw", self.s2w(mouse)
            elif near:
                self.mode, self.drag_data = "resize", self.s2w(opposite[near[0]])
            elif a.x <= mouse.x <= b.x and a.y <= mouse.y <= b.y:
                cx, cy = self.s2w(ImVec2((a.x + b.x) / 2, (a.y + b.y) / 2))
                mx, my = self.s2w(mouse)
                self.mode, self.drag_data = "move", (cx - mx, cy - my)
            else:
                self.mode, self._pan_target = "pan", None
        if not active:
            self.mode = None
            if hovered:
                corners = [a, b, ImVec2(a.x, b.y), ImVec2(b.x, a.y)]
                if any(abs(p.x - mouse.x) < 9 and abs(p.y - mouse.y) < 9 for p in corners):
                    imgui.set_mouse_cursor(imgui.MouseCursor_.resize_nwse)
                elif a.x <= mouse.x <= b.x and a.y <= mouse.y <= b.y:
                    imgui.set_mouse_cursor(imgui.MouseCursor_.resize_all)
            return
        d = io.mouse_delta
        asp = self.app.map_aspect()
        if self.mode == "pan":
            s = self.scale()
            self.cx -= d.x / s
            self.cy -= d.y / s
        elif self.mode == "move":
            mx, my = self.s2w(mouse)
            ox, oy = self.drag_data
            lon, lat = world_to_lonlat(mx + ox, my + oy)
            r = self.app.project.region
            r.center_lat, r.center_lon = lat, lon
            self.app.on_region_changed()
            imgui.set_mouse_cursor(imgui.MouseCursor_.resize_all)
        elif self.mode in ("resize", "draw"):
            fx, fy = self.drag_data
            mx, my = self.s2w(mouse)
            w = abs(mx - fx)
            # mercator: aspect in world units ~ aspect in ground units at this latitude
            # The rectangle always has the output's aspect ratio; the width defines the region.
            h = w * asp
            sx = 1 if mx >= fx else -1
            sy = 1 if my >= fy else -1
            if w * self.scale() > 6:
                self._set_region_from_world(fx, fy, fx + sx * w, fy + sy * h)
            imgui.set_mouse_cursor(imgui.MouseCursor_.resize_nwse)

    def _attribution(self, dl):
        """Tile attribution required by the OSM and CARTO tile terms."""
        txt = "© OpenStreetMap contributors" + (" · © CARTO" if "CARTO" in self.tiles.server else "")
        ts = imgui.calc_text_size(txt)
        o, s = self._origin, self._size
        p = ImVec2(o.x + s.x - ts.x - 8, o.y + s.y - ts.y - 4)
        dl.add_rect_filled(ImVec2(p.x - 4, p.y - 2), ImVec2(p.x + ts.x + 4, p.y + ts.y + 2), _col(1, 1, 1, 0.75))
        dl.add_text(p, _col(0.2, 0.2, 0.2), txt)
