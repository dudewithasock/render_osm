"""Interactive region picker on top of slippy-map tiles.

  two-finger scroll / wheel ... zoom            drag on the map (also inside the region) ... pan
  drag the center handle ...... move region     (setting "Scrolling zooms" off: scroll pans)
  drag a corner handle ........ resize          Shift/right drag .... draw a new region
  drag the round handle ....... rotate (Shift: 15° steps; double-click: back to 0°)
  double-click ................ center the region here
"""
from __future__ import annotations

import math
import time

from imgui_bundle import ImVec2, hello_imgui, imgui

from config import TILE_SERVERS
from geo import EARTH_R, MAX_LAT, MAX_WIDTH_KM, MIN_WIDTH_KM, UPRIGHT_EPS_DEG, normalize_deg

from .map_view import SCROLL_PAN_PT, ZOOM_PER_SCROLL, ZOOM_RATE
from .panels.common import fmt_bytes
from .services import LRU, TileManager
from .texture import Texture


def lonlat_to_world(lon: float, lat: float) -> tuple[float, float]:
    """lon/lat -> normalized Web Mercator 'world' coordinates in [0, 1] (x east, y south),
    the coordinate system of slippy-map tiles: tile (z, x, y) covers [x, x+1] / 2^z."""
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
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


WORLD_M = 2 * math.pi * EARTH_R  # Mercator meters per world unit
HANDLE_R = 9.0      # pick radius of the corner and center handles (points)
KNOB_DIST = 30.0    # distance of the rotation handle above the region's top edge (points)
# Zoom range of the picker (slippy-map levels) and the level it starts at.
Z_MIN, Z_MAX, Z_START = 2.0, 19.0, 13.0
# "Center on region": the region fills about 1/FRAME_FILL of the view, at most at level FRAME_Z_MAX.
FRAME_FILL, FRAME_Z_MAX = 1.8, 18.5
# Zoom levels per scroll unit: 2^0.2 = ×1.15, the same as the map view (ZOOM_PER_SCROLL).
Z_PER_SCROLL = math.log2(ZOOM_PER_SCROLL)
# Speed (1/s) of the glide to a cached area (Cache tab → Show).
GLIDE_RATE = 10.0
# Show: the highlighted cached area pulses this long (s).
FLASH_S = 1.5
# GPU textures kept for tiles (least recently used are released), freshly downloaded tiles uploaded
# per frame (a burst never causes a frame hitch), and how many levels up a loaded parent tile may
# stand in for a missing one (blurry rather than blank while zooming).
TILE_TEXTURES_MAX = 500
TILE_UPLOADS_PER_FRAME = 8
PARENT_TILE_LEVELS = 5
# Tile level = zoom + log2(framebuffer scale) - this bias, rounded: tiles map about 1:1 to physical
# pixels, with a slight preference for the coarser level (fewer downloads).
TILE_LEVEL_BIAS = 0.2
# Cached-area outlines get their size label only when at least this large on screen (points).
AREA_LABEL_MIN_W, AREA_LABEL_MIN_H = 110, 30


def _clip(poly: list, a: ImVec2, b: ImVec2, keep_inside: bool) -> list:
    """Sutherland-Hodgman: the part of a convex polygon on one side of the line a→b (inside = right
    of the edge in y-down coordinates, i.e. the region's interior for its clockwise corners)."""
    def side(p):
        return (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x)
    out = []
    for i, p in enumerate(poly):
        q = poly[(i + 1) % len(poly)]
        sp, sq = side(p), side(q)
        ip, iq = (sp >= 0, sq >= 0) if keep_inside else (sp <= 0, sq <= 0)
        if ip:
            out.append(p)
        if ip != iq and sp != sq:
            k = sp / (sp - sq)
            out.append(ImVec2(p.x + k * (q.x - p.x), p.y + k * (q.y - p.y)))
    return out


def _outside_parts(view: list, quad: list) -> list[list]:
    """The view minus a convex quad, as convex pieces without overlap (each outside point belongs to
    the first quad edge it lies outside of), so a translucent dim does not darken twice."""
    parts = []
    for i in range(4):
        poly = list(view)
        for j in range(i):
            poly = _clip(poly, quad[j], quad[(j + 1) % 4], True)
        poly = _clip(poly, quad[i], quad[(i + 1) % 4], False)
        if len(poly) >= 3:
            parts.append(poly)
    return parts


class RegionPicker:
    """Slippy map with the editable region rectangle. State: view center (cx, cy) in world
    coordinates and a fractional zoom level z."""
    def __init__(self, app):
        self.app = app
        self.tiles = TileManager(app.settings)
        self.cache = LRU(TILE_TEXTURES_MAX, on_evict=lambda t: t.release())  # decoded tiles as GL textures
        r = app.project.region
        self.cx, self.cy = lonlat_to_world(r.center_lon, r.center_lat)
        self.z = Z_START
        self.target_z = Z_START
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
        self._flash_until = time.time() + FLASH_S

    def _do_frame(self):
        r = self.app.project.region
        (s, w, n, e) = r.bbox(self.app.map_aspect())
        self._pan_target = None
        x0, y1 = lonlat_to_world(w, s)
        x1, y0 = lonlat_to_world(e, n)
        self.cx, self.cy = (x0 + x1) / 2, (y0 + y1) / 2
        span = max(1e-9, max((x1 - x0) / max(1, self._size.x), (y1 - y0) / max(1, self._size.y)))
        # Zoom so the region fills about half of the view (factor 1.8 leaves context around it).
        self.z = self.target_z = max(Z_MIN, min(FRAME_Z_MAX, math.log2(1.0 / (span * 256.0 * FRAME_FILL))))

    # ------------------------------------------------------------------------------ region rect
    def visible_bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) of the map area visible in the picker."""
        x0, y0 = self.s2w(self._origin)
        x1, y1 = self.s2w(ImVec2(self._origin.x + self._size.x, self._origin.y + self._size.y))
        lon_w, lat_n = world_to_lonlat(x0, max(0.0, y0))
        lon_e, lat_s = world_to_lonlat(x1, min(1.0, y1))
        return lat_s, lon_w, lat_n, lon_e

    # The region is a rectangle turned by `rotation` around its center. Local coordinates (lx, ly)
    # run along its edges (x right, y down, in world units); world = center + R·local with the
    # clockwise rotation R = [[cos, -sin], [sin, cos]] (y points down).
    def _geom(self) -> tuple[float, float, float, float, float, float]:
        """(cx, cy, half width, half height, cos, sin) of the region in world units."""
        r = self.app.project.region
        cx, cy = lonlat_to_world(r.center_lon, r.center_lat)
        k = 1.0 / math.cos(math.radians(max(-MAX_LAT, min(MAX_LAT, r.center_lat))))
        w = max(1e-9, r.width_km) * 1000.0 * k / WORLD_M
        a = math.radians(r.rotation)
        return cx, cy, w / 2, w * self.app.map_aspect() / 2, math.cos(a), math.sin(a)

    @staticmethod
    def _l2w(g, lx, ly) -> tuple[float, float]:
        cx, cy, _hw, _hh, c, s = g
        return cx + c * lx - s * ly, cy + s * lx + c * ly

    @staticmethod
    def _w2l(g, wx, wy) -> tuple[float, float]:
        cx, cy, _hw, _hh, c, s = g
        dx, dy = wx - cx, wy - cy
        return c * dx + s * dy, -s * dx + c * dy

    def region_corners(self, g=None) -> list[ImVec2]:
        """Screen corners of the region, clockwise: top-left, top-right, bottom-right, bottom-left."""
        g = g or self._geom()
        hw, hh = g[2], g[3]
        return [self.w2s(*self._l2w(g, sx * hw, sy * hh)) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]

    def _knob(self, g) -> tuple[ImVec2, ImVec2]:
        """(middle of the top edge, rotation handle) on screen."""
        top = self.w2s(*self._l2w(g, 0.0, -g[3]))
        c, s = g[4], g[5]
        return top, ImVec2(top.x + s * KNOB_DIST, top.y - c * KNOB_DIST)  # outward normal of the top edge

    def _set_region(self, cx, cy, w, h, rotation=None):
        """Region from a center and a size in world units. With an unlocked aspect ratio the image
        height follows the new shape (App.set_map_aspect); otherwise only the width counts."""
        r = self.app.project.region
        lon, lat = world_to_lonlat(cx, cy)
        # world units -> Mercator meters (×2πR) -> ground meters (×cos lat)
        r.center_lat, r.center_lon = lat, lon
        r.width_km = max(MIN_WIDTH_KM, min(MAX_WIDTH_KM, w * WORLD_M * math.cos(math.radians(lat)) / 1000.0))
        if rotation is not None:
            r.rotation = normalize_deg(rotation)
        if not self.app.project.output.lock_aspect and w > 0:
            self.app.set_map_aspect(h / w)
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
                "Two-finger scroll: zoom    Drag the map (also inside the region): pan\n"
                "Drag the center handle: move the region    Drag a corner: resize\n"
                "Drag the round handle: rotate (Shift: 15° steps, double-click: 0°)\n"
                "Shift-drag or right-drag: draw a new region    Double-click: center the region here\n"
                "Dashed box around a rotated region: the area whose map data is loaded")
        r = self.app.project.region
        asp = self.app.map_aspect()
        imgui.same_line()
        rot = f" · {r.rotation:.0f}°" if abs(r.rotation) >= UPRIGHT_EPS_DEG else ""
        imgui.text_disabled(f"Region {r.width_km:.2f} × {r.width_km * asp:.2f} km{rot}")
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
            k = 1.0 - math.exp(-io.delta_time * GLIDE_RATE)
            self.cx += (tx - self.cx) * k
            self.cy += (ty - self.cy) * k
            if max(abs(tx - self.cx), abs(ty - self.cy)) * self.scale() < 0.5:
                self.cx, self.cy, self._pan_target = tx, ty, None
        zooming = abs(self.target_z - self.z) > 1e-4 and self.anchor is not None
        if zooming or self._pan_target is not None or time.time() < self._flash_until:
            hello_imgui.request_refresh()  # full frame rate while animating, even without input
        if zooming:
            k = 1.0 - math.exp(-io.delta_time * ZOOM_RATE)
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
        self.target_z = max(Z_MIN, min(Z_MAX, self.target_z + dz))
        self.anchor = (screen_pt, self.s2w(screen_pt))

    def _draw_tiles(self, dl):
        # upload a few freshly downloaded tiles per frame
        # Upload at most 8 freshly downloaded tiles per frame so a burst never causes a frame hitch.
        for _ in range(TILE_UPLOADS_PER_FRAME):
            try:
                key, img = self.tiles.ready.get_nowait()
            except Exception:  # noqa: BLE001
                break
            self.cache.put(key, Texture(img, mipmaps=False))
        # Tile level such that one tile pixel ≈ one physical screen pixel (+1 level on Retina).
        tz = int(max(0, min(int(Z_MAX), round(self.z + math.log2(self.fb) - TILE_LEVEL_BIAS))))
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
                for up in range(1, PARENT_TILE_LEVELS + 1):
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
            if p1.x - p0.x > AREA_LABEL_MIN_W and p1.y - p0.y > AREA_LABEL_MIN_H:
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
        g = self._geom()
        quad = self.region_corners(g)
        accent = _col(0.98, 0.45, 0.10, 1.0)
        o, s = self._origin, self._size
        view = [o, ImVec2(o.x + s.x, o.y), ImVec2(o.x + s.x, o.y + s.y), ImVec2(o.x, o.y + s.y)]
        dl.add_convex_poly_filled(quad, _col(0.98, 0.45, 0.10, 0.10))
        # Dim everything outside the region (convex pieces, so no part is darkened twice).
        if abs(quad[1].x - quad[0].x) + abs(quad[1].y - quad[0].y) > 1:
            dim = _col(0, 0, 0, 0.18)
            for part in _outside_parts(view, quad):
                dl.add_convex_poly_filled(part, dim)
        rotated = abs(self.app.project.region.rotation) >= UPRIGHT_EPS_DEG
        if rotated:
            # The axis-aligned box around the region: the area whose OSM data is loaded.
            x0, x1 = min(q.x for q in quad), max(q.x for q in quad)
            y0, y1 = min(q.y for q in quad), max(q.y for q in quad)
            self._dashed_rect(dl, ImVec2(x0, y0), ImVec2(x1, y1), _col(0.98, 0.45, 0.10, 0.85))
        dl.add_polyline(quad, _col(1, 1, 1, 0.9), 4.0, imgui.ImDrawFlags_.closed)
        dl.add_polyline(quad, accent, 2.0, imgui.ImDrawFlags_.closed)
        # rotation handle: a stem from the top edge to a round knob (as in drawing programs)
        top, knob = self._knob(g)
        hot = self.mode == "rotate" or self._near(knob, HANDLE_R + 2)
        dl.add_line(top, knob, _col(1, 1, 1, 0.9), 3.5)
        dl.add_line(top, knob, accent, 1.5)
        dl.add_circle_filled(knob, HANDLE_R, accent if hot else _col(1, 1, 1))
        dl.add_circle(knob, HANDLE_R, accent, 0, 1.5)
        if self.mode == "rotate":
            txt = f"{self.app.project.region.rotation:.0f}°"
            dl.add_text(ImVec2(knob.x + HANDLE_R + 4, knob.y - HANDLE_R - 8), _col(0.1, 0.1, 0.1), txt)
        # corner handles (resize)
        hs = 5.0
        for p in quad:
            dl.add_rect_filled(ImVec2(p.x - hs, p.y - hs), ImVec2(p.x + hs, p.y + hs), _col(1, 1, 1))
            dl.add_rect(ImVec2(p.x - hs, p.y - hs), ImVec2(p.x + hs, p.y + hs), accent, 0.0, 1.5)
        # center handle (move): a filled disc with a cross, the only place that drags the region
        c = self.w2s(g[0], g[1])
        hot = self.mode == "move" or self._near(c, HANDLE_R + 2)
        dl.add_circle_filled(c, HANDLE_R, accent if hot else _col(1, 1, 1, 0.92))
        dl.add_circle(c, HANDLE_R, accent, 0, 1.5)
        cross = _col(1, 1, 1) if hot else accent
        dl.add_line(ImVec2(c.x - 5, c.y), ImVec2(c.x + 5, c.y), cross, 1.5)
        dl.add_line(ImVec2(c.x, c.y - 5), ImVec2(c.x, c.y + 5), cross, 1.5)
        name = self.app.project.region.name
        if name:
            # upright text at the top-left corner, nudged inward along the region's edges
            tl = quad[0]
            ux, uy = g[4], g[5]  # unit vector along the top edge (screen)
            dl.add_text(ImVec2(tl.x + 6 * ux - 4 * uy, tl.y + 6 * uy + 4 * ux),
                        _col(0.1, 0.1, 0.1, 0.9), name)

    @staticmethod
    def _dashed_rect(dl, a: ImVec2, b: ImVec2, col, dash=6.0, gap=4.0):
        for p, q in ((ImVec2(a.x, a.y), ImVec2(b.x, a.y)), (ImVec2(b.x, a.y), ImVec2(b.x, b.y)),
                     (ImVec2(b.x, b.y), ImVec2(a.x, b.y)), (ImVec2(a.x, b.y), ImVec2(a.x, a.y))):
            length = math.hypot(q.x - p.x, q.y - p.y)
            if length < 1:
                continue
            ux, uy = (q.x - p.x) / length, (q.y - p.y) / length
            d = 0.0
            while d < length:
                e = min(length, d + dash)
                dl.add_line(ImVec2(p.x + ux * d, p.y + uy * d), ImVec2(p.x + ux * e, p.y + uy * e), col, 1.2)
                d = e + gap

    @staticmethod
    def _near(p: ImVec2, radius: float) -> bool:
        m = imgui.get_io().mouse_pos
        return (m.x - p.x) ** 2 + (m.y - p.y) ** 2 <= radius * radius

    def _interact(self, io, hovered, active):
        mouse = io.mouse_pos
        self.hover_lonlat = world_to_lonlat(*self.s2w(mouse)) if hovered else None
        g = self._geom()
        quad = self.region_corners(g)
        center = self.w2s(g[0], g[1])
        _top, knob = self._knob(g)
        if hovered:
            wy, wx = io.mouse_wheel, io.mouse_wheel_h
            if wy or wx:
                if self.app.settings.scroll_zooms or io.key_ctrl or io.key_super:
                    if wy:
                        self.zoom_at(mouse, wy * Z_PER_SCROLL * self.app.settings.zoom_speed)
                else:
                    self._pan_target = None
                    s = self.scale()
                    step = SCROLL_PAN_PT * self.app.settings.pan_speed
                    self.cx -= wx * step / s
                    self.cy -= wy * step / s
            if imgui.is_mouse_double_clicked(imgui.MouseButton_.left):
                r = self.app.project.region
                if self._near(knob, HANDLE_R + 3):
                    r.rotation = 0.0  # double-click on the rotation handle: upright again
                else:
                    lon, lat = world_to_lonlat(*self.s2w(mouse))
                    r.center_lat, r.center_lon = lat, lon
                self.app.on_region_changed()
                self.mode = None
                return
        clicked_l = imgui.is_mouse_clicked(imgui.MouseButton_.left) and hovered
        clicked_r = imgui.is_mouse_clicked(imgui.MouseButton_.right) and hovered
        near = [i for i, p in enumerate(quad) if self._near(p, HANDLE_R)]
        if clicked_l or clicked_r:
            # Decide the drag mode once, at mouse-down. Only the handles act on the region; dragging
            # anywhere else pans, even inside a large region.
            if clicked_r:
                self.mode, self.drag_data = "draw", self.s2w(mouse)
            elif self._near(knob, HANDLE_R + 3):
                self.mode = "rotate"
            elif near:
                self.mode, self.drag_data = "resize", self._l2w(g, *self._opposite(g, near[0]))
            elif self._near(center, HANDLE_R + 3):
                mx, my = self.s2w(mouse)
                self.mode, self.drag_data = "move", (g[0] - mx, g[1] - my)
            elif io.key_shift:
                self.mode, self.drag_data = "draw", self.s2w(mouse)
            else:
                self.mode, self._pan_target = "pan", None
        if not active:
            self.mode = None
            if hovered:
                if self._near(knob, HANDLE_R + 3):
                    imgui.set_mouse_cursor(imgui.MouseCursor_.hand)
                elif near:
                    # diagonal cursor matching the corner's direction from the center
                    p = quad[near[0]]
                    nwse = (p.x - center.x) * (p.y - center.y) > 0
                    imgui.set_mouse_cursor(imgui.MouseCursor_.resize_nwse if nwse else imgui.MouseCursor_.resize_nesw)
                elif self._near(center, HANDLE_R + 3):
                    imgui.set_mouse_cursor(imgui.MouseCursor_.resize_all)
            return
        d = io.mouse_delta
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
        elif self.mode == "rotate":
            # angle of the mouse around the center, clockwise from "up" (y points down)
            ang = math.degrees(math.atan2(mouse.x - center.x, center.y - mouse.y))
            if io.key_shift:
                ang = round(ang / 15.0) * 15.0
            r = self.app.project.region
            if abs(normalize_deg(ang - r.rotation)) > 1e-6:
                r.rotation = normalize_deg(ang)
                self.app.on_region_changed()
            imgui.set_mouse_cursor(imgui.MouseCursor_.hand)
        elif self.mode in ("resize", "draw"):
            # The fixed corner (resize) or the start point (draw) stays; the size is measured along
            # the region's own (rotated) axes.
            fx, fy = self.drag_data
            mx, my = self.s2w(mouse)
            gl = (fx, fy) + g[2:]
            lx, ly = self._w2l(gl, mx, my)
            w = abs(lx)
            h = abs(ly) if not self.app.project.output.lock_aspect else w * self.app.map_aspect()
            sx = 1 if lx >= 0 else -1
            sy = 1 if ly >= 0 else -1
            if w * self.scale() > 6 and h * self.scale() > 6:
                cx, cy = self._l2w(gl, sx * w / 2, sy * h / 2)
                self._set_region(cx, cy, w, h)
            imgui.set_mouse_cursor(imgui.MouseCursor_.resize_nwse)

    @staticmethod
    def _opposite(g, i: int) -> tuple[float, float]:
        """Local coordinates of the corner opposite corner i (clockwise from the top-left)."""
        hw, hh = g[2], g[3]
        return [(hw, hh), (-hw, hh), (-hw, -hh), (hw, -hh)][i]

    def _attribution(self, dl):
        """Tile attribution required by the OSM and CARTO tile terms."""
        txt = "© OpenStreetMap contributors" + (" · © CARTO" if "CARTO" in self.tiles.server else "")
        ts = imgui.calc_text_size(txt)
        o, s = self._origin, self._size
        p = ImVec2(o.x + s.x - ts.x - 8, o.y + s.y - ts.y - 4)
        dl.add_rect_filled(ImVec2(p.x - 4, p.y - 2), ImVec2(p.x + ts.x + 4, p.y + ts.y + 2), _col(1, 1, 1, 0.75))
        dl.add_text(p, _col(0.2, 0.2, 0.2), txt)
