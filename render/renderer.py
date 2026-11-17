"""The map renderer: features + region + style -> RGBA image.

Pipeline: background -> land -> land use -> greens -> water (+ sea, waterlines) -> piers ->
buildings -> roads & rail (optional glow) -> points -> labels -> grid -> frame / title /
compass / scale bar -> raster finishing (paper, stains, sepia, vignette, grain).
"""
from __future__ import annotations

import math
import time
from typing import Callable

import numpy as np
import skia

from geo import MapFrame, Region
from osm.parse import FLAG_TUNNEL, LayerGeo

from . import fx
from .layout import page_layout
from .paint import color4, visible
from .pathutil import Projected
from .sea import sea_path
from .style import parse_color, resolve
from .transport import TransportMixin


class RenderCancelled(Exception):
    """Raised from progress() when the GUI requested a newer render."""
    pass


# Drawing order within a stage: big, low-importance areas first so smaller, more important
# ones (parks over grass, forest last for its pattern) end up on top.
# "Scale lines with map extent": line widths × (AUTO_LINE_REF_KM / width km) ^ AUTO_LINE_EXP, kept
# within AUTO_LINE_RANGE. A 10 km map is then not a solid block of roads and a 1 km map not spidery;
# the exponent keeps the change gentle.
AUTO_LINE_REF_KM = 2.5
AUTO_LINE_EXP = 0.4
AUTO_LINE_RANGE = (0.4, 1.8)

LANDUSE_ORDER = ["farmland", "residential", "commercial", "industrial", "parking", "cemetery"]
GREEN_ORDER = ["grass", "sand", "wetland", "parks", "sports", "forest"]


class Renderer(TransportMixin):
    """Renders one image. Create one per render: it holds the canvas, projected layers and caches."""
    def __init__(self, features: dict[str, LayerGeo], region: Region, W: int, H: int, style: dict,
                 enabled: dict[str, bool], progress: Callable[[float, str], None] | None = None,
                 cancel: Callable[[], bool] | None = None, fonts=None):
        self.features = features
        self.region = region
        self.W, self.H = int(W), int(H)
        self.st = resolve(style)
        self.enabled = enabled
        self._progress = progress
        self._cancel = cancel
        self.lay = page_layout(self.W, self.H, self.st)
        self.u = self.lay.u
        self.frame = MapFrame(region, self.lay.map_w, self.lay.map_h, self.lay.map_x, self.lay.map_y)
        auto = 1.0
        if self.st["auto_scale"]:
            lo, hi = AUTO_LINE_RANGE
            auto = min(hi, max(lo, (AUTO_LINE_REF_KM / max(0.05, region.width_km)) ** AUTO_LINE_EXP))
        self.auto = auto
        self.lw = self.u * float(self.st["line_scale"]) * auto
        self.seed = int(self.st["seed"])
        # RGBA byte order matches numpy/OpenGL directly (no channel swizzle when reading back).
        info = skia.ImageInfo.Make(self.W, self.H, skia.kRGBA_8888_ColorType, skia.kPremul_AlphaType)
        self.surface = skia.Surface.MakeRaster(info)
        self.c = self.surface.getCanvas()
        self._proj: dict[str, Projected | None] = {}  # layers are projected lazily, once per render
        self.watercolor = float(self.st["fx.watercolor"]) > 0.01
        self._wc = None
        self.timings: dict[str, float] = {}
        self.fonts = fonts

    # ------------------------------------------------------------------------------------- helpers
    def progress(self, frac: float, msg: str):
        """Report progress; also the cancellation point (between stages)."""
        if self._cancel is not None and self._cancel():
            raise RenderCancelled()
        if self._progress:
            self._progress(frac, msg)

    def on(self, key: str) -> bool:
        return bool(self.enabled.get(key, False))

    def P(self, key: str) -> Projected | None:
        """Projected (pixel) version of a layer, or None if it has no features."""
        if key not in self._proj:
            g = self.features.get(key)
            if g is None or g.n == 0:
                self._proj[key] = None
            else:
                self._proj[key] = Projected(g, self.frame.project, self.W, self.H)
        return self._proj[key]

    def wobble(self, seed_offset: int = 0, amount: float | None = None) -> skia.PathEffect | None:
        """Hand-drawn look: DiscretePathEffect splits a path into short segments and jitters their
        vertices. Each caller passes its own seed offset so layers do not wobble in sync."""
        a = float(self.st["fx.wobble"]) if amount is None else amount
        if a <= 0.01:
            return None
        seg = max(3.0, 7.0 * self.u)
        return skia.DiscretePathEffect.Make(seg, a * self.u * 1.6, self.seed * 31 + seed_offset)

    def fill_paint(self, color, alpha: float = 1.0, effect=None) -> skia.Paint:
        p = skia.Paint(AntiAlias=True)
        p.setColor4f(color4(color, alpha))
        if effect is not None:
            p.setPathEffect(effect)
        return p

    def stroke_paint(self, color, width: float, alpha: float = 1.0, cap=skia.Paint.kRound_Cap,
                     join=skia.Paint.kRound_Join, effect=None) -> skia.Paint:
        p = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=max(0.0, width))
        p.setColor4f(color4(color, alpha))
        p.setStrokeCap(cap)
        p.setStrokeJoin(join)
        if effect is not None:
            p.setPathEffect(effect)
        return p

    def stroke_paths(self, paths: list[skia.Path], color, width: float, alpha: float = 1.0,
                     dash: list[float] | None = None, cap=skia.Paint.kRound_Cap, seed: int = 0,
                     canvas: skia.Canvas | None = None):
        """Stroke with optional dashes and the 'sketch' multi-pass jitter."""
        if not paths or width <= 0 or not visible(color):
            return
        c = canvas or self.c
        # Sketch styles draw every line several times with different jitter at lower alpha: overlapping
        # imperfect strokes read as pencil work.
        passes = max(1, int(self.st["fx.sketch_passes"]))
        for i in range(passes):
            effect = self.wobble(seed + i * 101)
            if dash:
                d = skia.DashPathEffect.Make(dash, 0)
                effect = skia.PathEffect.MakeCompose(d, effect) if effect else d
            a = alpha if passes == 1 else alpha * (0.75 if i == 0 else 0.45)
            w = width if i == 0 else width * 0.8
            p = self.stroke_paint(color, w, a, cap=cap, effect=effect)
            for path in paths:
                c.drawPath(path, p)

    def area_path(self, key: str, feat_mask=None) -> skia.Path | None:
        """One path for all visible features of an area layer (non-zero fill handles holes)."""
        pr = self.P(key)
        if pr is None:
            return None
        parts = pr.parts_for(feat_mask, pad=4 * self.lw)
        if len(parts) == 0:
            return None
        return pr.path(parts, closed=True)

    @staticmethod
    def union(paths: list[skia.Path]) -> list[skia.Path]:
        """Union of (possibly overlapping) area paths; falls back to the input on failure."""
        merged = skia.Path()
        for p in paths:
            merged.addPath(p)
        try:
            # PathOps Simplify resolves overlaps into the union outline (no internal seams when stroked).
            u = skia.Simplify(merged)
            if u is not None and not u.isEmpty():
                return [u]
        except Exception:  # noqa: BLE001
            pass
        return paths

    @property
    def wc(self) -> fx.WatercolorContext:
        if self._wc is None:
            self._wc = fx.WatercolorContext(self.W, self.H, self.u, self.seed)
        return self._wc

    def fill_area(self, path: skia.Path | None, color, seed: int, outline=None, outline_w=0.0,
                  pattern: str = "none", pattern_color=None, pattern_spacing=6.0, alpha=1.0):
        if path is None:
            return
        st = self.st
        if visible(color):
            if self.watercolor:
                self.wash(path, color, seed)
            else:
                self.c.drawPath(path, self.fill_paint(color, alpha, self.wobble(seed)))
        if pattern and pattern != "none" and pattern_color is not None and visible(pattern_color):
            self.pattern_fill(path, pattern, pattern_color, pattern_spacing, seed)
        if outline is not None and visible(outline) and outline_w > 0:
            self.stroke_paths([path], outline, outline_w * self.lw, seed=seed)
        _ = st

    def wash(self, path: skia.Path, color, seed: int, bleed_mul: float = 1.0):
        """Rasterize the path to a mask, turn it into a watercolor layer and multiply it onto the canvas."""
        mask = fx.render_mask(path, self.W, self.H)
        img = fx.watercolor_wash(self.wc, mask, color, float(self.st["fx.watercolor"]),
                                 float(self.st["fx.watercolor_edge"]),
                                 float(self.st["fx.watercolor_bleed"]) * bleed_mul, self.seed * 7 + seed)
        if img is not None:
            p = skia.Paint(BlendMode=skia.BlendMode.kMultiply)
            self.c.drawImage(img, 0, 0, skia.SamplingOptions(), p)

    def pattern_fill(self, path: skia.Path, kind: str, color, spacing: float, seed: int):
        """Fill a path with a tiled pattern shader (hatch, dots, ...), on top of its normal fill."""
        sp = spacing * self.u * self.auto
        width = max(0.35, 0.45 * self.lw)
        for sh in fx.pattern_shader(kind, sp, color, width, seed=self.seed + seed):
            p = skia.Paint(AntiAlias=True)
            p.setShader(sh)
            eff = self.wobble(seed + 5)
            if eff:
                p.setPathEffect(eff)
            self.c.drawPath(path, p)

    # ------------------------------------------------------------------------------------- stages
    def run(self) -> np.ndarray:
        st, c, lay = self.st, self.c, self.lay
        t0 = time.time()
        self.progress(0.02, "Preparing")
        c.clear(color4(st["background"]))
        c.save()
        map_rect = skia.Rect.MakeXYWH(lay.map_x, lay.map_y, lay.map_w, lay.map_h)
        # Everything map-related is clipped to the map rect; frames and titles are drawn after restore().
        c.clipRect(map_rect, True)
        c.drawRect(map_rect, self.fill_paint(st["land"]))

        self.progress(0.08, "Land use")
        for i, key in enumerate(LANDUSE_ORDER):
            if self.on(key):
                self.fill_area(self.area_path(key), st[f"areas.{key}"], 100 + i,
                               st["areas.stroke"], float(st["areas.stroke_width"]))
        self.progress(0.16, "Parks & nature")
        self.draw_greens()
        if self.on("pedestrian"):
            self.fill_area(self.area_path("pedestrian"), st["areas.pedestrian"], 140,
                           st["areas.stroke"], float(st["areas.stroke_width"]) * 0.6)
        self.progress(0.28, "Water")
        self.draw_water()
        if self.on("pier"):
            self.fill_area(self.area_path("pier"), st["areas.pier"], 150, st["water.stroke"],
                           float(st["water.stroke_width"]) * 0.7)
        self.progress(0.40, "Buildings")
        self.draw_buildings()
        self.progress(0.55, "Roads & rail")
        self.draw_transport()
        self.progress(0.70, "Points")
        self.draw_points()
        self.progress(0.76, "Labels")
        # Labels, grid and overlays are separate modules that operate on this renderer (passed as self).
        from .labels import LabelPlacer
        LabelPlacer(self).run()
        from . import frames, overlays
        frames.draw_grid(self)
        c.restore()
        self.progress(0.86, "Frame & title")
        overlays.draw_overlays(self)
        self.progress(0.90, "Finishing")
        # Vector work is done; the finishing pass works on pixels in numpy.
        img = self.surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)
        img = fx.finish(img, st, self.u, self.seed, parse_color(st["background"]))
        img[..., 3] = 255  # the page is opaque; drop any alpha left by the finishing math
        self.timings["total"] = time.time() - t0
        self.progress(1.0, "Done")
        return img

    def draw_greens(self):
        st = self.st
        pat = st["areas.green_pattern"]
        for i, key in enumerate(GREEN_ORDER):
            if not self.on(key):
                continue
            path = self.area_path(key)
            # Patterns go on forest and parks only; on every green they turn into noise.
            p_kind = pat if key in ("forest", "parks") and pat not in ("trees",) else "none"
            pcol = st["areas.pattern_color"]
            if key == "parks" and p_kind != "none":
                r, g, b, a = parse_color(pcol)
                pcol = (r, g, b, a * 0.6)
            self.fill_area(path, st[f"areas.{key}"], 120 + i, st["areas.stroke"],
                           float(st["areas.stroke_width"]), p_kind, pcol, float(st["areas.pattern_spacing"]))
            if pat == "trees" and key in ("forest", "parks") and path is not None:
                self.tree_symbols(path, dense=(key == "forest"))

    def tree_symbols(self, path: skia.Path, dense: bool):
        """Stamp little tree symbols inside a forest/park area (antique map convention).

        Sample a jittered hex-like grid over the area's bounds and keep points inside the
        rasterized area mask. One path holds all canopies, so drawing stays a few calls."""
        st = self.st
        sp = float(st["areas.pattern_spacing"]) * self.u * self.auto * (1.0 if dense else 1.7)
        if sp < 2.5:
            return
        b = path.computeTightBounds()
        x0, y0 = max(0, int(b.left())), max(0, int(b.top()))
        x1, y1 = min(self.W, int(b.right()) + 1), min(self.H, int(b.bottom()) + 1)
        if x1 <= x0 or y1 <= y0:
            return
        mask = fx.render_mask(path, self.W, self.H)
        rng = np.random.default_rng(self.seed + (3 if dense else 5))
        gx = np.arange(x0 + sp / 2, x1, sp)
        gy = np.arange(y0 + sp / 2, y1, sp * 0.87)
        if len(gx) * len(gy) > 400_000:
            return
        X, Y = np.meshgrid(gx, gy)
        # Offset every other row (hex-like packing) and jitter, so the grid does not look mechanical.
        X = X + (np.arange(len(gy))[:, None] % 2) * sp / 2
        X = X + rng.uniform(-0.3, 0.3, X.shape) * sp
        Y = Y + rng.uniform(-0.3, 0.3, Y.shape) * sp
        X, Y = X.ravel(), Y.ravel()
        ok = (X >= 0) & (X < self.W - 1) & (Y >= 0) & (Y < self.H - 1)
        X, Y = X[ok], Y[ok]
        inside = mask[Y.astype(int), X.astype(int)] > 0.9
        X, Y = X[inside], Y[inside]
        if len(X) == 0:
            return
        r = sp * 0.33
        ink = st["areas.pattern_color"]
        canopy = skia.Path()
        trunks = skia.Path()
        sizes = rng.uniform(0.75, 1.2, len(X))
        for x, y, s in zip(X.tolist(), Y.tolist(), sizes.tolist()):
            rr = r * s
            canopy.addCircle(x, y - rr * 0.4, rr)
            trunks.moveTo(x, y + rr * 0.55)
            trunks.lineTo(x, y + rr * 1.2)
        fillc = parse_color(st["areas.forest"])
        shade = (fillc[0] * 0.82, fillc[1] * 0.85, fillc[2] * 0.78, 1.0)  # canopy: a darker shade of the forest fill
        self.c.drawPath(canopy, self.fill_paint(shade, 0.85))
        self.c.drawPath(canopy, self.stroke_paint(ink, max(0.4, 0.5 * self.lw), effect=self.wobble(77, 0.15)))
        self.c.drawPath(trunks, self.stroke_paint(ink, max(0.4, 0.55 * self.lw)))

    def draw_water(self):
        st = self.st
        paths = []
        if self.on("sea"):
            coast = self.P("coastline")
            if coast is not None:
                t = time.time()
                sp = sea_path(coast, self.W, self.H)  # raster flood + trace (see sea.py)
                self.timings["sea"] = time.time() - t
                if sp is not None:
                    paths.append(sp)
        if self.on("water"):
            wp = self.area_path("water")
            if wp is not None:
                paths.append(wp)
        if paths:
            if self.watercolor:
                for i, p in enumerate(paths):
                    self.wash(p, st["water.fill"], 160 + i)
            else:
                pe = self.wobble(160)
                for p in paths:
                    self.c.drawPath(p, self.fill_paint(st["water.fill"], effect=pe))
            # Waterlines need a raster mask of all water (distance transform), drawn as an image.
            n_lines = int(st["water.waterlines"])
            if n_lines > 0:
                mask = fx.render_mask(paths, self.W, self.H)
                img = fx.waterlines(mask, n_lines, float(st["water.waterline_spacing"]) * self.u * self.auto,
                                    max(0.85, 0.75 * self.lw), st["water.waterline_color"])
                if img is not None:
                    self.c.drawImage(img, 0, 0)
            if st["water.pattern"] != "none":
                for p in paths:
                    self.pattern_fill(p, st["water.pattern"], st["water.pattern_color"],
                                      float(st["water.pattern_spacing"]), 170)
            if visible(st["water.stroke"]) and float(st["water.stroke_width"]) > 0:
                # stroke the union outline so touching water polygons show no inner seams
                outline = self.union(paths)
                self.stroke_paths(outline, st["water.stroke"], float(st["water.stroke_width"]) * self.lw, seed=171)
        if self.on("waterways"):
            pr = self.P("waterways")
            if pr is not None:
                self.c.save()
                if paths:  # river centerlines only where there is no water area already
                    for p in paths:
                        # Rivers are mapped as an area AND a centerline. Clipping the areas out of the line drawing
                        # shows the line only where no river polygon exists (small rivers, or gaps in the data).
                        self.c.clipPath(p, skia.ClipOp.kDifference, True)
                base = float(st["waterways.width"]) * self.lw
                for cls_set, mul in ((("ditch", "drain"), 0.35), (("stream", "tidal_channel"), 0.55),
                                     (("canal",), 1.0), (("river",), 1.4)):
                    m = np.isin(pr.geo.cls, cls_set) & ((pr.geo.flags & FLAG_TUNNEL) == 0)
                    parts = pr.parts_for(m, pad=base * 2)
                    if len(parts):
                        self.stroke_paths(pr.paths_chunked(parts, False), st["waterways.color"], base * mul,
                                          seed=180)
                self.c.restore()

    def draw_buildings(self):
        if not self.on("buildings"):
            return
        st = self.st
        pr = self.P("buildings")
        if pr is None:
            return
        n = pr.geo.n
        allmask = np.ones(n, bool)
        parts_all = pr.parts_for(allmask, pad=10 * self.lw)
        if len(parts_all) == 0:
            return
        # shadows (offset copies; length grows with the number of levels)
        sh = float(st["buildings.shadow"])
        if sh > 0.01 and visible(st["buildings.shadow_color"]):
            levels = pr.geo.num.copy()
            levels[levels <= 0] = 2.0  # untagged buildings: assume 2 levels
            levels = np.clip(levels, 1, 12)
            ang = math.radians(float(st["buildings.shadow_angle"]))
            L = float(st["buildings.shadow_length"]) * self.lw * 1.2
            p = self.fill_paint(st["buildings.shadow_color"], sh)
            p.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, max(0.3, 0.6 * self.u)))
            for lo, hi in ((0, 2.5), (2.5, 4.5), (4.5, 7.5), (7.5, 99)):
                m = (levels > lo) & (levels <= hi)
                path = self.area_path("buildings", m)
                if path is None:
                    continue
                # Shadows grouped into 4 height buckets: one offset path per bucket instead of one per
                # building, which keeps it a handful of draw calls even for 100 k buildings.
                d = L * (lo + min(hi, 12)) / 2
                self.c.save()
                self.c.translate(math.cos(ang) * d, math.sin(ang) * d)
                self.c.drawPath(path, p)
                self.c.restore()
        # fills, possibly from a random palette
        # Random palette fills: each building gets one palette color (seeded, so stable between renders).
        # One path per color keeps the draw calls few.
        palette = [x.strip() for x in str(st["buildings.palette"]).split(",") if x.strip()]
        mix = float(st["buildings.palette_mix"])
        rng = np.random.default_rng(self.seed + 991)
        if palette and mix > 0:
            pick = rng.integers(0, len(palette), n)
            use = rng.random(n) < mix
            groups = [(st["buildings.fill"], ~use)] + [(col, use & (pick == i)) for i, col in enumerate(palette)]
        else:
            groups = [(st["buildings.fill"], allmask)]
        for gi, (col, m) in enumerate(groups):
            path = self.area_path("buildings", m)
            if path is None or not visible(col):
                continue
            if self.watercolor:
                self.wash(path, col, 200 + gi, bleed_mul=0.45)
            else:
                self.c.drawPath(path, self.fill_paint(col, effect=self.wobble(200 + gi)))
        full = pr.path(parts_all, closed=True)
        if st["buildings.pattern"] != "none":
            self.pattern_fill(full, st["buildings.pattern"], st["buildings.pattern_color"],
                              float(st["buildings.pattern_spacing"]), 230)
        if visible(st["buildings.stroke"]) and float(st["buildings.stroke_width"]) > 0:
            paths = pr.paths_chunked(parts_all, True, chunk=2000)
            self.stroke_paths(paths, st["buildings.stroke"], float(st["buildings.stroke_width"]) * self.lw,
                              cap=skia.Paint.kButt_Cap, seed=240)

    def draw_points(self):
        st = self.st
        rng = np.random.default_rng(self.seed + 555)
        ps = float(st["points.size"]) * self.u
        if self.on("trees"):
            pr = self.P("trees")
            if pr is not None and len(pr.pts):
                r0 = float(st["points.tree_size"]) * self.u * self.auto
                path = skia.Path()
                # Varied crown sizes look natural; per-point loop, but tree counts are only thousands.
                rs = rng.uniform(0.7, 1.25, len(pr.pts)) * r0
                for (x, y), r in zip(pr.pts.tolist(), rs.tolist()):
                    if -r <= x <= self.W + r and -r <= y <= self.H + r:
                        path.addCircle(x, y, r)
                col = st["points.tree"]
                if self.watercolor:
                    self.wash(path, col, 600)
                else:
                    self.c.drawPath(path, self.fill_paint(col, effect=self.wobble(600, 0.2)))
                    r, g, b, a = parse_color(col)
                    self.c.drawPath(path, self.stroke_paint((r * 0.6, g * 0.6, b * 0.6, a * 0.6), 0.35 * self.lw))
        for key, col_key, shape in (("traffic", "points.traffic", "circle"), ("transit", "points.transit", "square"),
                                    ("pois", "points.poi", "circle")):
            if not self.on(key):
                continue
            pr = self.P(key)
            if pr is None or not len(pr.pts):
                continue
            path = skia.Path()
            for (x, y) in pr.pts.tolist():
                if 0 <= x <= self.W and 0 <= y <= self.H:
                    if shape == "circle":
                        path.addCircle(x, y, ps)
                    else:
                        path.addRect(skia.Rect.MakeXYWH(x - ps, y - ps, 2 * ps, 2 * ps))
            col = st[col_key]
            self.c.drawPath(path, self.fill_paint(col))
            self.c.drawPath(path, self.stroke_paint(st["labels.halo"], max(0.5, ps * 0.35)))


def render(features: dict[str, LayerGeo], region: Region, W: int, H: int, style: dict,
           enabled: dict[str, bool], progress=None, cancel=None) -> np.ndarray:
    """Convenience wrapper: render one image with a fresh Renderer."""
    return Renderer(features, region, W, H, style, enabled, progress, cancel).run()
