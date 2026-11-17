"""Fast numpy -> skia.Path conversion.

skia-python's per-point API is slow from Python, so paths are assembled directly
in SkPath's binary serialization format (version 5) and loaded with
``Path.readFromMemory``. This is ~50x faster than ``addPoly`` for large datasets.
"""
from __future__ import annotations

import numpy as np
import skia

from osm.parse import LayerGeo, _ranges

# Geometry is simplified to this tolerance (pixels) before drawing: invisible at any zoom of the
# finished image, and it removes most points of detailed outlines in wide maps.
SIMPLIFY_TOL_PX = 0.35

# SkPath::Verb values as stored in the serialized format.
_VERB_MOVE, _VERB_LINE, _VERB_CLOSE = 0, 1, 5


def path_from_parts(pts: np.ndarray, starts: np.ndarray, lens: np.ndarray, closed: bool,
                    evenodd: bool = False) -> skia.Path:
    """Build one path from `len(starts)` polylines/rings stored in `pts` (float32 px)."""
    path = skia.Path()
    if len(starts) == 0:
        return path
    # Parts that cannot form a line (or a ring) would only add stray move verbs.
    keep = lens >= (3 if closed else 2)
    starts, lens = starts[keep], lens[keep]
    if len(starts) == 0:
        return path
    # Gather the selected parts' points into one contiguous float32 block (the serialized layout).
    idx = _ranges(starts, starts + lens)
    P = np.ascontiguousarray(pts[idx], dtype=np.float32)
    n = len(P)
    nparts = len(starts)
    nv = n + (nparts if closed else 0)
    # One verb per point: 'move' at each part start, 'line' for the rest, plus a 'close' after each
    # ring. vstart is the verb index of each part's first point (shifted by the close verbs before it).
    verbs = np.full(nv, _VERB_LINE, np.uint8)
    vstart = np.concatenate([[0], np.cumsum(lens)[:-1]])
    if closed:
        vstart = vstart + np.arange(nparts)
        verbs[vstart + lens] = _VERB_CLOSE
    verbs[vstart] = _VERB_MOVE
    # SkPath serialization v5: int32 header (version | fill type << 8), point/conic/verb counts,
    # then float32 points, then uint8 verbs padded to 4 bytes. Determined from Path.serialize()
    # output; if a future skia changes the format, readFromMemory returns 0 and we fall back below.
    hdr = np.array([5 | ((1 if evenodd else 0) << 8), n, 0, nv], np.int32).tobytes()
    vb = verbs.tobytes()
    vb += b"\0" * ((-len(vb)) % 4)
    if path.readFromMemory(hdr + P.tobytes() + vb) <= 0:  # pragma: no cover - defensive
        return skia.Path()
    return path


class Projected:
    """A LayerGeo projected to pixels, with per-part bounds for culling and simplification."""
    # Built once per layer and render; all later selections (by class, level, ...) only index into it.

    def __init__(self, geo: LayerGeo, project, W: float, H: float, tol: float = SIMPLIFY_TOL_PX):
        self.geo = geo
        self.W, self.H = W, H
        P = project(geo.pts) if len(geo.pts) else np.zeros((0, 2), np.float32)
        off = geo.part_off
        self.n_parts = len(off) - 1
        if self.n_parts > 0 and len(P) > 0:
            # Points closer than ~1/3 px add nothing visible but cost stroking time, which matters for
            # wide regions. Quantizing to a grid is a vectorizable stand-in for Douglas-Peucker; the first
            # and last point of every part are always kept so parts never collapse or disconnect.
            # simplify: drop consecutive points that fall in the same `tol` px cell
            q = np.floor(P / tol).astype(np.int64)
            same = np.zeros(len(P), bool)
            same[1:] = np.all(q[1:] == q[:-1], axis=1)
            same[off[:-1]] = False
            same[off[1:] - 1] = False
            keep = ~same
            new_lens = np.add.reduceat(keep.astype(np.int64), off[:-1])
            P = P[keep]
            off = np.concatenate([[0], np.cumsum(new_lens)])
            starts = off[:-1]
            # Per-part bounding boxes via reduceat (one C loop over all points) for cheap culling.
            self.minx = np.minimum.reduceat(P[:, 0], starts)
            self.maxx = np.maximum.reduceat(P[:, 0], starts)
            self.miny = np.minimum.reduceat(P[:, 1], starts)
            self.maxy = np.maximum.reduceat(P[:, 1], starts)
        else:
            self.minx = self.maxx = self.miny = self.maxy = np.zeros(0, np.float32)
        self.pts = P
        self.off = off
        # feature index of every part
        self.part_feat = np.repeat(np.arange(geo.n), np.diff(geo.feat_part)) if geo.n else np.zeros(0, np.int64)

    def visible_parts(self, parts: np.ndarray, pad: float = 0.0) -> np.ndarray:
        """Parts whose bbox intersects the image; `pad` covers stroke widths and effects reaching inward."""
        if len(parts) == 0:
            return parts
        m = ((self.maxx[parts] >= -pad) & (self.minx[parts] <= self.W + pad) &
             (self.maxy[parts] >= -pad) & (self.miny[parts] <= self.H + pad))
        return parts[m]

    def parts_for(self, feat_mask: np.ndarray | None = None, pad: float = 0.0) -> np.ndarray:
        """Visible parts of the features selected by a boolean mask (all features if None)."""
        if feat_mask is None:
            parts = np.arange(self.n_parts)
        else:
            parts = self.geo.parts_of(feat_mask)
        return self.visible_parts(parts, pad)

    def path(self, parts: np.ndarray, closed: bool, evenodd: bool = False) -> skia.Path:
        return path_from_parts(self.pts, self.off[parts], self.off[parts + 1] - self.off[parts], closed, evenodd)

    def paths_chunked(self, parts: np.ndarray, closed: bool, chunk: int = 256) -> list[skia.Path]:
        """Several smaller paths: skia strokes a few hundred polylines per path about 2x faster than
        one huge path (measured), while fills do not care."""
        return [self.path(parts[i:i + chunk], closed) for i in range(0, len(parts), chunk)]

    def part_coords(self, part: int) -> np.ndarray:
        return self.pts[self.off[part]:self.off[part + 1]]

    def feature_area_px(self) -> np.ndarray:
        """Approximate area of each feature (bbox of its first part), px^2."""
        if self.geo.n == 0:
            return np.zeros(0)
        first = self.geo.feat_part[:-1]
        return (self.maxx[first] - self.minx[first]) * (self.maxy[first] - self.miny[first])
