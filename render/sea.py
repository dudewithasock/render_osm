"""Sea polygons from OSM coastlines.

OSM coastlines are directed lines with land on the left and water on the right.
Instead of the fragile vector "close along the bbox" algorithm, we rasterize the
coastlines as barriers, label connected regions, and let samples taken on the
right/left side of each coastline segment vote whether a region is sea or land.
The sea mask is then traced back into a vector path (supersampled for smoothness).
"""
from __future__ import annotations

import cv2
import numpy as np
import skia

from .pathutil import Projected

# The coastline mask is traced at 2× resolution for a smooth outline, unless the image has more than
# this many pixels (the label image of a 2× poster would need gigabytes).
SUPERSAMPLE_MAX_PX = 9_000_000
# Vote samples are taken this far (mask pixels) on the water and land side of each coastline segment.
VOTE_OFFSET_PX = 2.5
# Douglas-Peucker tolerance (mask pixels) when tracing the sea mask back into a vector path.
TRACE_TOLERANCE_PX = 0.6


def sea_path(coast: Projected, W: int, H: int) -> skia.Path | None:
    parts = coast.parts_for(pad=max(W, H))
    if len(parts) == 0:
        return None
    s = 2 if W * H <= SUPERSAMPLE_MAX_PX else 1
    Ws, Hs = W * s + 2, H * s + 2
    lines = []
    seg_a, seg_b = [], []
    # Clip far-away coordinates: OpenCV drawing uses int32 and long coastlines extend way outside.
    lim = 4.0e6
    for p in parts:
        c = coast.part_coords(p).astype(np.float64)
        if len(c) < 2:
            continue
        cs = np.clip(c * s + 1.0, -lim, lim)
        lines.append(np.round(cs).astype(np.int32).reshape(-1, 1, 2))
        seg_a.append(cs[:-1])
        seg_b.append(cs[1:])
    if not lines:
        return None
    barrier = np.zeros((Hs, Ws), np.uint8)
    # 8-connected barrier lines + 4-connected flood regions: a region cannot leak through a
    # diagonal step of the line, so every coastline really separates the regions on its sides.
    cv2.polylines(barrier, lines, False, 255, thickness=1, lineType=cv2.LINE_8)
    free = (barrier == 0).astype(np.uint8)
    n, labels = cv2.connectedComponents(free, connectivity=4)
    if n <= 1:
        return None

    A, B = np.concatenate(seg_a), np.concatenate(seg_b)
    # sample several points along each segment
    # OSM convention: coastlines run with land on the left and water on the right. Sample both sides
    # of every segment; each sample votes for the region it lands in. Voting tolerates incomplete or
    # clipped coastlines where a strict polygon-closing algorithm would fail.
    ts = np.array([0.25, 0.5, 0.75])
    M = (A[:, None, :] * (1 - ts)[None, :, None] + B[:, None, :] * ts[None, :, None]).reshape(-1, 2)
    D = np.repeat(B - A, len(ts), axis=0)
    L = np.maximum(1e-9, np.hypot(D[:, 0], D[:, 1]))
    D = D / L[:, None]
    right = np.stack([-D[:, 1], D[:, 0]], axis=1)  # image coords (y down): water side
    off = VOTE_OFFSET_PX
    sea_pts = np.round(M + right * off).astype(np.int64)
    land_pts = np.round(M - right * off).astype(np.int64)

    def lab(pts):
        ok = (pts[:, 0] >= 0) & (pts[:, 0] < Ws) & (pts[:, 1] >= 0) & (pts[:, 1] < Hs)
        pts = pts[ok]
        v = labels[pts[:, 1], pts[:, 0]]
        return v[v > 0]

    sv = np.bincount(lab(sea_pts), minlength=n)
    lv = np.bincount(lab(land_pts), minlength=n)
    is_sea = sv > lv
    # Region 0 is the barrier itself, never sea.
    is_sea[0] = False
    if not is_sea.any():
        return None
    mask = is_sea[labels].astype(np.uint8)
    # absorb the 1px barrier into the sea where it touches sea pixels
    # Barrier pixels belong to neither region; give those next to sea to the sea, then smooth.
    grown = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    mask = np.where(barrier > 0, grown, mask).astype(np.uint8) * 255
    mask = cv2.GaussianBlur(mask, (3, 3), 0)
    mask = (mask > 127).astype(np.uint8)
    # Trace back to vector: outer contours plus holes (islands), filled even-odd.
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    path = skia.Path()
    path.setFillType(skia.PathFillType.kEvenOdd)
    for cnt in contours:
        if len(cnt) < 3:
            continue
        cnt = cv2.approxPolyDP(cnt, TRACE_TOLERANCE_PX, True)
        if len(cnt) < 3:
            continue
        # pixel center (+0.5), minus the 1 px border, back to image scale
        pts = (cnt.reshape(-1, 2).astype(np.float32) + 0.5 - 1.0) / s
        path.addPoly([tuple(map(float, q)) for q in pts], True)
    return path
