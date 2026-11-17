"""Label placement: place names, area names, street names along their streets, POI names.

Collision avoidance uses a coarse occupancy grid. Curved text is laid out glyph by glyph
with RSXforms (each glyph rotated to the local street direction).
"""
from __future__ import annotations

from collections import defaultdict

import cv2
import numpy as np
import skia

from .style import parse_color
from .typefaces import font_file

# A city (or town) label is left out when the map is narrower than this (km): the whole map is then
# inside that place, and the title names it already.
SKIP_CITY_LABEL_BELOW_KM, SKIP_TOWN_LABEL_BELOW_KM = 12.0, 4.0

# (typeface, synthesize bold, synthesize italic) per (family, bold, italic): loading is not free.
_TF_CACHE: dict[tuple, tuple[skia.Typeface, bool, bool]] = {}


def typeface(family: str, bold: bool = False, italic: bool = False) -> tuple[skia.Typeface, bool, bool]:
    """Bundled font (render/fonts, see typefaces.py) or else a system font by family name. Unknown
    names fall back to the default font instead of failing. Returns the typeface and whether bold /
    italic still have to be synthesized (bundled families without that variant)."""
    key = (family, bold, italic)
    hit = _TF_CACHE.get(key)
    if hit is None:
        found = font_file(family, bold, italic)
        tf = skia.Typeface.MakeFromFile(str(found[0])) if found else None
        if tf is not None:
            hit = (tf, found[1], found[2])
        else:
            if bold and italic:
                fs = skia.FontStyle.BoldItalic()
            elif bold:
                fs = skia.FontStyle.Bold()
            elif italic:
                fs = skia.FontStyle.Italic()
            else:
                fs = skia.FontStyle.Normal()
            hit = (skia.Typeface.MakeFromName(family, fs) or skia.Typeface.MakeDefault(), False, False)
        _TF_CACHE[key] = hit
    return hit


# ASCII stand-ins for typographic characters that some fonts lack (Jost, Libre Baskerville and Kalam
# have no primes for DMS coordinates); without them the characters would be drawn as boxes.
_STAND_INS = {"′": "'", "″": '"', "‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...",
              "×": "x", "·": "-"}


def drawable_text(text: str, *fonts: skia.Font) -> str:
    """`text` with the characters missing from any of `fonts` replaced by ASCII stand-ins."""
    out = text
    for font in fonts:
        ids = font.textToGlyphs(out)
        if len(ids) != len(out) or all(ids):  # (astral characters: leave the text as it is)
            continue
        out = "".join(_STAND_INS.get(ch, ch) if g == 0 else ch for ch, g in zip(out, ids))
    return out


def make_font(family: str, size: float, bold=False, italic=False) -> skia.Font:
    tf, fake_bold, fake_italic = typeface(family, bold, italic)
    f = skia.Font(tf, max(1.0, size))
    if fake_bold:
        f.setEmbolden(True)
    if fake_italic:
        f.setSkewX(-0.2)  # the usual oblique angle (about 11°)
    # Subpixel positioning: glyphs rotated along streets keep even spacing instead of snapping.
    f.setSubpixel(True)
    f.setEdging(skia.Font.Edging.kAntiAlias)
    return f


# Importance of place types: lower rank = placed first and drawn larger (PLACE_SIZE factors).
PLACE_RANK = {"city": 0, "town": 1, "suburb": 2, "quarter": 3, "village": 3, "neighbourhood": 4,
              "island": 4, "locality": 5, "square": 5, "hamlet": 5, "islet": 6}
PLACE_SIZE = [1.7, 1.45, 1.2, 1.0, 0.85, 0.75, 0.7]


class Occupancy:
    """Coarse boolean grid of occupied space; a label is placed only where all its cells are free.

    Cheap, conservative collision test: boxes are rounded outward to whole cells."""
    def __init__(self, W: int, H: int, cell: float, bounds: tuple | None = None):
        self.cell = max(2.0, cell)
        self.grid = np.zeros((int(H / self.cell) + 2, int(W / self.cell) + 2), bool)
        self.W, self.H = W, H
        # labels must stay fully inside these bounds (the map area)
        self.bounds = bounds or (0.0, 0.0, float(W), float(H))

    def _idx(self, x0, y0, x1, y1):
        c = self.cell
        return (max(0, int(y0 / c)), min(self.grid.shape[0], int(y1 / c) + 1),
                max(0, int(x0 / c)), min(self.grid.shape[1], int(x1 / c) + 1))

    def free(self, boxes) -> bool:
        bx0, by0, bx1, by1 = self.bounds
        for (x0, y0, x1, y1) in boxes:
            if x0 < bx0 or y0 < by0 or x1 > bx1 or y1 > by1:
                return False
            a, b, c, d = self._idx(x0, y0, x1, y1)
            if self.grid[a:b, c:d].any():
                return False
        return True

    def take(self, boxes, pad: float = 0.0):
        for (x0, y0, x1, y1) in boxes:
            a, b, c, d = self._idx(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
            self.grid[a:b, c:d] = True


def join_lines(lines: list[np.ndarray], tol: float = 1.0) -> list[np.ndarray]:
    """Greedily join polylines sharing endpoints (street segments with the same name)."""
    if len(lines) <= 1:
        return lines

    def k(p):
        return int(round(p[0] / tol)), int(round(p[1] / tol))

    # OSM splits a street into many ways (at every junction or tag change). Joining same-name pieces
    # by shared endpoints gives long chains, so a name can be placed once along its street instead of
    # being squeezed onto each short segment.
    ends = defaultdict(list)
    for i, l in enumerate(lines):
        ends[k(l[0])].append(i)
        ends[k(l[-1])].append(i)
    used = [False] * len(lines)
    out = []
    for i in range(len(lines)):
        if used[i]:
            continue
        used[i] = True
        chain = lines[i]
        # Extend at the end, then reverse and extend again (= at the start).
        for _side in range(2):
            while True:
                e = k(chain[-1])
                nxt = next((j for j in ends[e] if not used[j]), None)
                if nxt is None:
                    break
                used[nxt] = True
                s = lines[nxt]
                chain = np.concatenate([chain, s[1:] if k(s[0]) == e else s[::-1][1:]])
            chain = chain[::-1]
        out.append(chain)
    return out


class LabelPlacer:
    """Places and draws all labels of one render, most important first (see run())."""
    def __init__(self, r):
        self.r = r
        st = r.st
        self.st = st
        self.u = r.u
        self.family = st["labels.font"]
        self.size = float(st["labels.size"]) * r.u
        self.density = float(st["labels.density"])
        self.halo_w = float(st["labels.halo_width"]) * r.u
        lay = r.lay
        self.clip = (lay.map_x, lay.map_y, lay.map_x + lay.map_w, lay.map_y + lay.map_h)
        self.occ = Occupancy(r.W, r.H, 3 * r.u, self.clip)
        # leave room for overlays drawn later
        # Block the areas where compass, scale bar, title and attribution will be drawn later.
        self._reserve_overlays()

    def _reserve_overlays(self):
        lay, u = self.r.lay, self.u
        x0, y0, x1, y1 = self.clip
        boxes = []
        if self.st["compass.style"] != "none":
            s = 95 * u
            boxes.append((x1 - s - 10 * u, y0, x1, y0 + s + 10 * u))
        if self.st["scalebar.show"]:
            boxes.append((x0, y1 - 40 * u, x0 + lay.map_w * 0.3, y1))
        if self.st["title.position"] in ("cartouche", "block"):
            boxes.append((x1 - lay.map_w * 0.42, y1 - lay.map_h * 0.22, x1, y1))
        if self.st["title.position"] == "overlay":
            boxes.append((x0, y1 - lay.map_h * 0.2, x1, y1))
        if self.st["attribution"]:
            from .overlays import attribution_layout  # local import: overlays imports this module
            _, ax, ay, aw = attribution_layout(self.r)
            boxes.append((ax - 3 * u, ay - 8 * u, ax + aw + 3 * u, ay + 3 * u))
        self.occ.take(boxes)

    # -------------------------------------------------------------------------------- drawing
    def paints(self, color, alpha=1.0):
        """Fill paint and optional halo paint (a stroke drawn under the text for legibility)."""
        fill = skia.Paint(AntiAlias=True)
        r, g, b, a = parse_color(color)
        fill.setColor4f(skia.Color4f(r, g, b, a * alpha))
        halo = None
        hr, hg, hb, ha = parse_color(self.st["labels.halo"])
        if ha > 0.01 and self.halo_w > 0:
            halo = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=self.halo_w,
                              StrokeJoin=skia.Paint.kRound_Join)
            halo.setColor4f(skia.Color4f(hr, hg, hb, ha * alpha))
        return fill, halo

    def draw_blob(self, blob, color, alpha=1.0):
        if blob is None:
            return
        fill, halo = self.paints(color, alpha)
        if halo is not None:
            self.r.c.drawTextBlob(blob, 0, 0, halo)
        self.r.c.drawTextBlob(blob, 0, 0, fill)

    def horizontal(self, text: str, font: skia.Font, cx: float, cy: float, spacing: float = 0.0,
                   color=None, pad: float = 0.0, force: bool = False) -> bool:
        """Centered (multi-line) horizontal label with letter spacing. Returns True if placed."""
        lines = text.split("\n")
        m = font.getMetrics()
        cap = -m.fAscent * 0.72  # approx. cap height: used to center text vertically on its anchor
        lh = (m.fDescent - m.fAscent) * 1.05
        blobs, boxes = [], []
        total_h = lh * (len(lines) - 1)
        for li, line in enumerate(lines):
            glyphs = font.textToGlyphs(line)
            if len(glyphs) == 0:
                continue
            w = np.asarray(font.getWidths(glyphs), np.float64)
            tw = float(w.sum() + spacing * (len(w) - 1))
            x = cx - tw / 2
            y = cy - total_h / 2 + li * lh + cap / 2
            xs = x + np.concatenate([[0], np.cumsum(w[:-1] + spacing)])
            # One RSXform (rotation/scale + translation) per glyph, here unrotated: this gives full control
            # over letter spacing, which skia's plain text drawing does not offer.
            xf = [skia.RSXform(1, 0, float(px), float(y)) for px in xs]
            blobs.append(skia.TextBlob.MakeFromRSXform(line, xf, font))
            boxes.append((x - self.halo_w, y - cap - self.halo_w, x + tw + self.halo_w, y + m.fDescent * 0.5))
        if not boxes:
            return False
        if not force and not self.occ.free(boxes):
            return False
        self.occ.take(boxes, pad)
        for b in blobs:
            self.draw_blob(b, color or self.st["labels.color"])
        return True

    def along(self, pts: np.ndarray, text: str, font: skia.Font, color, spacing: float = 0.0,
              repeat: float = 0.0, max_labels: int = 3) -> int:
        """Place text along a polyline, as many times as fits (spaced by `repeat` px)."""
        glyphs = font.textToGlyphs(text)
        n = len(glyphs)
        if n == 0 or len(pts) < 2:
            return 0
        # Glyph advances (+ letter spacing) define where along the line each glyph goes.
        w = np.asarray(font.getWidths(glyphs), np.float64) + spacing
        total = float(w.sum())
        d = np.diff(pts.astype(np.float64), axis=0)
        seg = np.hypot(d[:, 0], d[:, 1])
        # Remove zero-length segments (duplicate points) so tangents are always defined.
        keep = seg > 1e-6
        if not keep.any():
            return 0
        pts = np.concatenate([pts[:1], pts[1:][keep]]).astype(np.float64)
        seg = seg[keep]
        cum = np.concatenate([[0], np.cumsum(seg)])
        length = cum[-1]
        if length < total * 1.2:
            return 0
        m = font.getMetrics()
        cap = -m.fAscent * 0.70
        # Candidate positions: the middle, or evenly repeated along long streets (`repeat` px apart).
        centers = [length / 2]
        if repeat > 0 and length > total + repeat:
            k = int((length - total) // repeat)
            if k >= 1:
                start = (length - k * repeat) / 2
                centers = [start + i * repeat for i in range(k + 1)]
        placed = 0
        for ctr in centers:
            if placed >= max_labels:
                break
            res = self._layout_along(pts, cum, ctr, w, cap)
            if res is None:
                continue
            xf, boxes = res
            if not self.occ.free(boxes):
                continue
            self.occ.take(boxes, self.size * 0.6)
            self.draw_blob(skia.TextBlob.MakeFromRSXform(text, xf, font), color)
            placed += 1
        return placed

    def _layout_along(self, pts, cum, ctr, w, cap):
        """Glyph transforms for text centered at arc length `ctr`, or None if the line is too curvy.

        Each glyph's center sits at its arc length; its angle is the chord between the points at
        ±half its width, which is smoother than the angle of a single segment."""
        total = w.sum()
        length = cum[-1]
        s0 = ctr - total / 2
        if s0 < 0 or s0 + total > length:
            return None
        sc = s0 + np.cumsum(w) - w / 2
        a = np.clip(sc - w / 2, 0, length)
        b = np.clip(sc + w / 2, 0, length)
        ax, ay = np.interp(a, cum, pts[:, 0]), np.interp(a, cum, pts[:, 1])
        bx, by = np.interp(b, cum, pts[:, 0]), np.interp(b, cum, pts[:, 1])
        tx, ty = bx - ax, by - ay
        tl = np.maximum(1e-9, np.hypot(tx, ty))
        tx, ty = tx / tl, ty / tl
        # Text running right-to-left would be upside down; flip the line instead.
        if tx.mean() < 0:  # keep text upright: lay it out on the reversed line
            rp = pts[::-1]
            rc = length - cum[::-1]
            return self._layout_along_dir(rp, rc, length - ctr, w, cap)
        return self._finish_along(pts, cum, sc, w, tx, ty, cap)

    def _layout_along_dir(self, pts, cum, ctr, w, cap):
        total = w.sum()
        s0 = ctr - total / 2
        sc = s0 + np.cumsum(w) - w / 2
        length = cum[-1]
        a = np.clip(sc - w / 2, 0, length)
        b = np.clip(sc + w / 2, 0, length)
        ax, ay = np.interp(a, cum, pts[:, 0]), np.interp(a, cum, pts[:, 1])
        bx, by = np.interp(b, cum, pts[:, 0]), np.interp(b, cum, pts[:, 1])
        tx, ty = bx - ax, by - ay
        tl = np.maximum(1e-9, np.hypot(tx, ty))
        return self._finish_along(pts, cum, sc, w, tx / tl, ty / tl, cap)

    def _finish_along(self, pts, cum, sc, w, tx, ty, cap):
        ang = np.arctan2(ty, tx)
        if len(ang) > 1:
            # Angle differences wrapped to [-π, π] via complex numbers. Reject sharp bends (> 0.5 rad between
            # neighbouring glyphs) and too much total turning: such labels become unreadable.
            da = np.abs(np.angle(np.exp(1j * np.diff(ang))))
            if da.max() > 0.5 or da.sum() > 1.3:
                return None
        cx, cy = np.interp(sc, cum, pts[:, 0]), np.interp(sc, cum, pts[:, 1])
        # Normal to the line. The glyph origin is moved back by half its width and down by half the cap
        # height, so the glyph is centered on the line in both directions.
        nx, ny = -ty, tx
        ox = cx - tx * w / 2 + nx * cap / 2
        oy = cy - ty * w / 2 + ny * cap / 2
        xf = [skia.RSXform(float(c), float(s), float(x), float(y)) for c, s, x, y in zip(tx, ty, ox, oy)]
        # Collision boxes: a square around each glyph center, which covers any rotation.
        hs = np.maximum(w, cap) * 0.6 + self.halo_w
        boxes = [(float(x - h), float(y - h), float(x + h), float(y + h)) for x, y, h in zip(cx, cy, hs)]
        return xf, boxes

    # -------------------------------------------------------------------------------- label kinds
    def run(self):
        """Priority order: places, area names, streets, rivers, POIs. Earlier labels win collisions."""
        r = self.r
        if r.on("place_labels"):
            self.places()
        if r.on("area_labels"):
            self.areas()
        if r.on("street_labels"):
            self.streets()
        if r.on("area_labels"):
            self.rivers()
        if r.on("poi_labels"):
            self.pois()

    def places(self):
        pr = self.r.P("place_labels")
        if pr is None:
            return
        g = pr.geo
        ranks = np.array([PLACE_RANK.get(c, 6) for c in g.cls])
        order = np.lexsort((-g.num, ranks))  # by rank, then by population (largest first)
        base = self.size * float(self.st["labels.place_scale"])
        upper = bool(self.st["labels.uppercase_places"])
        ls = float(self.st["labels.letter_spacing"])
        wkm = self.r.region.width_km
        for i in order:
            name = g.names[i]
            if not name:
                continue
            rk = int(ranks[i])
            if (rk == 0 and wkm < SKIP_CITY_LABEL_BELOW_KM) or (rk == 1 and wkm < SKIP_TOWN_LABEL_BELOW_KM):
                continue  # the whole map is inside this place; the title names it
            x, y = pr.pts[i]
            if not (self.clip[0] <= x <= self.clip[2] and self.clip[1] <= y <= self.clip[3]):
                continue
            size = base * PLACE_SIZE[min(rk, 6)]
            text = name.upper() if (upper and rk <= 4) else name
            # Wrap long names at the space nearest the middle.
            if len(text) > 16 and " " in text:
                mid = len(text) // 2
                cut = min((abs(j - mid), j) for j, ch in enumerate(text) if ch == " ")[1]
                text = text[:cut] + "\n" + text[cut + 1:]
            font = make_font(self.family, size, bold=rk <= 2)
            self.horizontal(text, font, float(x), float(y), spacing=size * (ls if rk <= 4 else 0.02),
                            pad=size * 0.8)

    def _interior_point(self, pr, feat: int):
        """Best label point inside an area: the pole of inaccessibility, approximated on a raster.

        Rasterize the feature (96 px on its longest side, clipped to the visible map), run a distance
        transform and take the pixel farthest from any edge. Unlike the centroid, this point is
        always inside, even for L-shaped parks or crescent lakes. Returns (x, y, inscribed radius)."""
        parts = np.arange(pr.geo.feat_part[feat], pr.geo.feat_part[feat + 1])
        if len(parts) == 0:
            return None
        rings = [pr.part_coords(p) for p in parts]
        allp = np.concatenate(rings)
        x0, y0 = allp.min(axis=0)
        x1, y1 = allp.max(axis=0)
        span = max(x1 - x0, y1 - y0)
        if span < 8:
            return None
        k = 96.0 / span
        mw, mh = int((x1 - x0) * k) + 3, int((y1 - y0) * k) + 3
        mask = np.zeros((mh, mw), np.uint8)
        cv2.fillPoly(mask, [np.round((rg - [x0, y0]) * k + 1).astype(np.int32) for rg in rings], 1)
        # clip to the visible map so labels do not end up off-screen
        cx0, cy0, cx1, cy1 = self.clip
        X0 = int(max(0, (cx0 - x0) * k + 1))
        Y0 = int(max(0, (cy0 - y0) * k + 1))
        X1 = int(min(mw, (cx1 - x0) * k + 1))
        Y1 = int(min(mh, (cy1 - y0) * k + 1))
        vis = np.zeros_like(mask)
        if X1 <= X0 or Y1 <= Y0:
            return None
        vis[Y0:Y1, X0:X1] = 1
        mask &= vis
        if mask.sum() < 4:
            return None
        dt = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
        yy, xx = np.unravel_index(int(np.argmax(dt)), dt.shape)
        return x0 + (xx - 1) / k, y0 + (yy - 1) / k, float(dt[yy, xx]) / k

    def areas(self):
        st = self.st
        jobs = []
        for key, italic, color in (("water", bool(st["labels.water_italic"]), st["labels.water_color"]),
                                   ("parks", False, None), ("forest", False, None), ("cemetery", False, None)):
            if not self.r.on(key):
                continue
            pr = self.r.P(key)
            if pr is None:
                continue
            area = pr.feature_area_px()
            for i in np.argsort(-area):
                nm = pr.geo.names[i]
                if nm and area[i] > (self.size * 6) ** 2 * (1.2 - self.density):
                    jobs.append((area[i], key, int(i), nm, italic, color, pr))
        jobs.sort(key=lambda j: -j[0])
        green = parse_color(st["areas.forest"])
        lab = parse_color(st["labels.color"])
        # Park names: the label color shifted towards a dark green derived from the style.
        park_col = tuple(lab[c] * 0.55 + green[c] * 0.45 * 0.6 for c in range(3)) + (lab[3],)
        for _a, key, i, nm, italic, color, pr in jobs[:200]:
            ip = self._interior_point(pr, i)
            if ip is None:
                continue
            x, y, rad = ip
            size = self.size * (1.05 if key == "water" else 0.95)
            font = make_font(self.family, size, italic=italic)
            tw = font.measureText(nm)
            text = nm
            if tw > rad * 3.2 and " " in nm:
                mid = len(nm) // 2
                cut = min((abs(j - mid), j) for j, ch in enumerate(nm) if ch == " ")[1]
                text = nm[:cut] + "\n" + nm[cut + 1:]
                tw = max(font.measureText(t) for t in text.split("\n"))
            # Only label areas that can hold the text (with some overflow allowed: text is wide, not round).
            if tw > rad * 3.4 or size > rad * 1.6:
                continue
            self.horizontal(text, font, x, y, spacing=size * 0.04, color=color or park_col, pad=size)

    def _named_lines(self, key: str, cls_filter=None):
        """(length, name, chain) of joined same-name lines of a layer, longest first."""
        pr = self.r.P(key)
        if pr is None:
            return []
        g = pr.geo
        by_name: dict[str, list[np.ndarray]] = defaultdict(list)
        for f in range(g.n):
            nm = g.names[f]
            if not nm or (cls_filter is not None and g.cls[f] not in cls_filter):
                continue
            for p in range(g.feat_part[f], g.feat_part[f + 1]):
                c = pr.part_coords(p)
                if len(c) >= 2:
                    by_name[nm].append(c)
        out = []
        for nm, ls in by_name.items():
            for chain in join_lines(ls, tol=max(0.5, self.u)):
                d = np.diff(chain, axis=0)
                L = float(np.hypot(d[:, 0], d[:, 1]).sum())
                out.append((L, nm, chain))
        out.sort(key=lambda t: -t[0])
        return out

    def streets(self):
        st = self.st
        color = st["labels.color"]
        spec = [("roads_major", None, 1.1, True), ("roads_medium", None, 1.0, False),
                ("roads_minor", None, 0.88, False), ("paths", {"pedestrian"}, 0.8, False),
                ("roads_service", None, 0.75, False)]
        # Long streets get their name repeated; the density setting controls how often.
        repeat_base = self.size * 40 / max(0.1, self.density)
        for key, flt, mul, bold in spec:
            if not self.r.on(key):
                continue
            size = self.size * mul
            font = make_font(self.family, size, bold=bold)
            for L, nm, chain in self._named_lines(key, flt):
                if L < size * 4:
                    break
                self.along(chain, nm, font, color, spacing=size * 0.02, repeat=repeat_base)

    def rivers(self):
        if not self.r.on("waterways"):
            return
        st = self.st
        size = self.size * 1.05
        font = make_font(self.family, size, italic=bool(st["labels.water_italic"]))
        for L, nm, chain in self._named_lines("waterways", {"river", "canal"}):
            if L < size * 8:
                break
            self.along(chain, nm, font, st["labels.water_color"], spacing=size * 0.12,
                       repeat=self.size * 60 / max(0.1, self.density), max_labels=2)

    def pois(self):
        pr = self.r.P("pois")
        if pr is None:
            return
        size = self.size * 0.78
        font = make_font(self.family, size)
        ps = float(self.st["points.size"]) * self.u
        g = pr.geo
        cnt = 0
        # POI names are the lowest priority and capped, otherwise they bury the map.
        limit = int(300 * self.density)
        for i in range(g.n):
            nm = g.names[i]
            if not nm:
                continue
            x, y = pr.pts[i]
            if not (self.clip[0] <= x <= self.clip[2] and self.clip[1] <= y <= self.clip[3]):
                continue
            tw = font.measureText(nm)
            if self.horizontal(nm, font, float(x + ps * 1.8 + tw / 2), float(y), color=self.st["points.poi"],
                               pad=size * 0.3):
                cnt += 1
                if cnt >= limit:
                    break
