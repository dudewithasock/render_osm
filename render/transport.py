"""Roads and railways: z-levels (tunnels, ground, bridges), casings, dashes, rail ties and neon glow."""
from __future__ import annotations

import numpy as np
import skia

from osm.parse import FLAG_BRIDGE, FLAG_MINOR, FLAG_TUNNEL, LayerGeo

from .paint import color4, visible

# Drawn in this order within a level: minor first, so major roads end up on top at junctions.
ROAD_CLASSES = [  # (layer, style suffix)
    ("tracks", "track"), ("paths", "path"), ("roads_service", "service"),
    ("roads_minor", "minor"), ("roads_medium", "medium"), ("roads_major", "major"),
]


class TransportMixin:
    """Mixed into Renderer; uses its helpers (on, P, lw, st, stroke_paths, ...)."""

    def draw_transport(self):
        """Roads and railways, optionally with a neon glow."""
        st = self.st
        glow = float(st["roads.glow"])
        rec = None
        canvas = self.c
        if glow > 0.01:
            # For the glow, record the drawing once as a Picture (a replayable display list) instead of
            # rendering it into an offscreen image; it is then replayed blurred and sharp below.
            rec = skia.PictureRecorder()
            canvas = rec.beginRecording(skia.Rect.MakeWH(self.W, self.H))
        self._draw_roads(canvas)
        self._draw_rail(canvas)
        if rec is not None:
            pic = rec.finishRecordingAsPicture()
            r = float(st["roads.glow_radius"]) * self.u
            # Three blurred copies (wide halo, glow, core) added with kPlus: light adds up like real light,
            # which is what makes it read as neon on a dark background.
            for rad, a in ((r * 2.2, 0.55), (r, 0.8), (r * 0.35, 0.9)):
                p = skia.Paint(ImageFilter=skia.ImageFilters.Blur(rad, rad), BlendMode=skia.BlendMode.kPlus)
                p.setAlphaf(min(1.0, glow * a))
                self.c.drawPicture(pic, None, p)
            self.c.drawPicture(pic)

    def _road_levels(self) -> list[int]:
        """All z-levels present in the enabled road layers, bottom to top."""
        levels = set()
        for key, _ in ROAD_CLASSES:
            pr = self.P(key) if self.on(key) else None
            if pr is not None:
                levels.update(self._level_of(pr.geo).tolist())
        return sorted(levels)

    @staticmethod
    def _level_of(g: LayerGeo) -> np.ndarray:
        """Drawing level per feature: tunnels <= -1, ground 0, bridges >= 1.

        The OSM layer tag alone is unreliable (layer=1 on non-bridges, tunnels without layer), so
        it is combined with the bridge/tunnel flags."""
        lv = np.clip(g.z.astype(np.int32), -3, 5)
        lv = np.where((g.flags & FLAG_TUNNEL) != 0, np.minimum(lv, -1), lv)
        lv = np.where(((g.flags & FLAG_BRIDGE) != 0) & (lv < 1), 1, lv)
        lv = np.where(((g.flags & (FLAG_BRIDGE | FLAG_TUNNEL)) == 0) & (lv > 0), 0, lv)
        lv = np.where(((g.flags & FLAG_TUNNEL) == 0) & (lv < 0), 0, lv)
        return lv

    def _draw_roads(self, canvas: skia.Canvas):
        st = self.st
        casing = bool(st["roads.casing"]) and visible(st["roads.casing_color"])
        cw = float(st["roads.casing_width"]) * self.lw
        # Per level: all casings first, then all fills. Drawing casings of every class before any fill
        # makes junctions merge cleanly instead of showing casing lines across intersections.
        for level in self._road_levels():
            alpha = float(st["roads.tunnel_alpha"]) if level < 0 else 1.0
            if alpha <= 0.01:
                continue
            batches = []
            for key, suf in ROAD_CLASSES:
                if not self.on(key):
                    continue
                pr = self.P(key)
                if pr is None:
                    continue
                w = float(st[f"roads.width_{suf}"]) * self.lw
                if w <= 0:
                    continue
                m = self._level_of(pr.geo) == level
                parts = pr.parts_for(m, pad=w * 2)
                if len(parts) == 0:
                    continue
                batches.append((suf, w, pr.paths_chunked(parts, False)))
            # Bridges always get a casing (dark if the style has none) so they read as passing over.
            is_bridge = level > 0
            if casing or is_bridge:
                ccol = st["roads.casing_color"] if casing else "#00000060"
                for suf, w, paths in batches:
                    if suf in ("path", "track") and not is_bridge:
                        continue
                    self.stroke_paths(paths, ccol, w + 2 * max(cw, 0.4 * self.lw), alpha,
                                      cap=skia.Paint.kButt_Cap if is_bridge else skia.Paint.kRound_Cap,
                                      seed=300, canvas=canvas)
            for suf, w, paths in batches:
                dash = None
                if suf in ("path", "track") and st["roads.path_dash"]:
                    dash = [max(1.0, w * 3.0), max(1.0, w * 2.0)]
                if level < 0:  # tunnels: dashed and faint (alpha) under everything else
                    dash = [max(2.0, w * 1.5), max(2.0, w * 1.0)]
                self.stroke_paths(paths, st[f"roads.{suf}"], w, alpha, dash=dash, seed=320, canvas=canvas)

    def _draw_rail(self, canvas: skia.Canvas):
        st = self.st
        for key, col_key, w_key in (("railways", "rail.color", "rail.width"),
                                     ("tram", "rail.tram_color", "rail.tram_width")):
            if not self.on(key):
                continue
            pr = self.P(key)
            if pr is None:
                continue
            w = float(st[w_key]) * self.lw
            if w <= 0:
                continue
            g = pr.geo
            tunnel = (g.flags & FLAG_TUNNEL) != 0
            minor = (g.flags & FLAG_MINOR) != 0
            # Three passes: tunnels (faint), sidings/yards (thinner), main lines.
            for sel, wmul, alpha in ((tunnel, 0.8, float(st["roads.tunnel_alpha"]) * 0.7),
                                     (~tunnel & minor, 0.6, 0.8), (~tunnel & ~minor, 1.0, 1.0)):
                parts = pr.parts_for(sel, pad=w * 3)
                if len(parts) == 0 or alpha <= 0.01:
                    continue
                paths = pr.paths_chunked(parts, False)
                ww = w * wmul
                style = st["rail.style"] if key == "railways" else "solid"
                if style == "solid" or np.all(tunnel[pr.part_feat[parts]]):
                    self.stroke_paths(paths, st[col_key], ww, alpha, cap=skia.Paint.kButt_Cap, seed=400,
                                      canvas=canvas)
                elif style == "dashed":
                    # Classic map railway: a dark line with a lighter dashed line on top.
                    self.stroke_paths(paths, st[col_key], ww, alpha, cap=skia.Paint.kButt_Cap, seed=400,
                                      canvas=canvas)
                    self.stroke_paths(paths, st["rail.dash_color"], ww * 0.55, alpha,
                                      dash=[ww * 3.0, ww * 3.0], cap=skia.Paint.kButt_Cap, seed=401, canvas=canvas)
                else:  # ties
                    self.stroke_paths(paths, st[col_key], max(0.4, ww * 0.45), alpha, cap=skia.Paint.kButt_Cap,
                                      seed=400, canvas=canvas)
                    tie = skia.Path()
                    tl, tw = ww * 1.4, max(0.35, ww * 0.28)
                    tie.addRect(skia.Rect.MakeXYWH(-tw / 2, -tl / 2, tw, tl))
                    # Path1DPathEffect stamps the tie shape every 2.2w along the path, rotated with the track.
                    eff = skia.Path1DPathEffect.Make(tie, ww * 2.2, 0, skia.Path1DPathEffect.Style.kRotate_Style)
                    p = skia.Paint(AntiAlias=True, PathEffect=eff)
                    p.setColor4f(color4(st[col_key], alpha))
                    for path in paths:
                        canvas.drawPath(path, p)
