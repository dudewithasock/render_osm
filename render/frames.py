"""Map frames and the coordinate grid: graticule, line/double/antique-tick/blueprint frames."""
from __future__ import annotations

import math

import numpy as np
import skia

from .labels import make_font
from .paint import fill, stroke
from .style import parse_color

# Graticule steps in degrees that read naturally (1, 2, 2.5, 5 × powers of ten).
NICE_DEG = [0.0002, 0.0005, 0.001, 0.002, 0.0025, 0.005, 0.01, 0.02, 0.025, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5]


def nice_step(span: float, target: int = 6) -> float:
    """The nice step closest (in log scale) to `span / target`, i.e. about `target` lines."""
    raw = span / max(1, target)
    return min(NICE_DEG, key=lambda s: abs(math.log(s / raw)))


def graticule(r):
    """(lon_ticks, lat_ticks, step) with pixel positions along the map rect."""
    s, w, n, e = r.frame.bbox()
    step = nice_step(e - w, 5)
    lons = np.arange(math.ceil(w / step) * step, e, step)
    lats = np.arange(math.ceil(s / step) * step, n, step)
    lx = [(float(lon), r.frame.project_one(lon, (s + n) / 2)[0]) for lon in lons]
    ly = [(float(lat), r.frame.project_one((w + e) / 2, lat)[1]) for lat in lats]
    return lx, ly, step


def _deg_label(v: float, step: float, lat: bool) -> str:
    """Degree label with just enough decimals to distinguish neighbouring lines: '6.95°E'."""
    dec = max(0, min(5, int(math.ceil(-math.log10(step))) if step < 1 else 0))
    hemi = ("N" if v >= 0 else "S") if lat else ("E" if v >= 0 else "W")
    return f"{abs(v):.{dec}f}°{hemi}"


def draw_grid(r):
    """Coordinate grid over the map (drawn inside the map clip, before labels are restored)."""
    st = r.st
    if not st["grid.show"]:
        return
    lay = r.lay
    lx, ly, step = graticule(r)
    c = r.c
    col = st["grid.color"]
    p = stroke(col, 0.6 * r.u)
    pf = stroke(col, 0.35 * r.u, 0.45)
    x0, y0, x1, y1 = lay.map_x, lay.map_y, lay.map_x + lay.map_w, lay.map_y + lay.map_h
    # fine grid (fifths) for a drafting look
    if len(lx) >= 2:
        dx = (lx[1][1] - lx[0][1]) / 5
        x = lx[0][1] - dx * 5
        while x < x1:
            if x > x0:
                c.drawLine(x, y0, x, y1, pf)
            x += dx
    if len(ly) >= 2:
        dy = (ly[1][1] - ly[0][1]) / 5
        y = ly[0][1] - dy * 5
        while (dy < 0 and y > y0) or (dy > 0 and y < y1):
            if y0 < y < y1:
                c.drawLine(x0, y, x1, y, pf)
            y += dy
            if abs(dy) < 1:
                break
    for _, x in lx:
        c.drawLine(x, y0, x, y1, p)
    for _, y in ly:
        c.drawLine(x0, y, x1, y, p)
    if st["grid.labels"]:
        font = make_font(st["labels.font"], 7 * r.u)
        tp = fill(st["grid.color"], 1.0 / max(0.05, parse_color(col)[3]))
        for v, x in lx:
            c.drawString(_deg_label(v, step, False), x + 2 * r.u, y0 + 9 * r.u, font, tp)
        for v, y in ly:
            c.drawString(_deg_label(v, step, True), x0 + 2 * r.u, y - 2 * r.u, font, tp)


# ----------------------------------------------------------------------------------------------- frames
def draw_frame(r):
    """Frame around the map rect in the configured style."""
    st = r.st
    style = st["frame.style"]
    if style == "none":
        return
    lay, u, c = r.lay, r.u, r.c
    col = st["frame.color"]
    fw = float(st["frame.width"]) * u
    rect = skia.Rect.MakeXYWH(lay.map_x, lay.map_y, lay.map_w, lay.map_h)
    if style == "line":
        c.drawRect(rect, stroke(col, fw))
    elif style == "double":
        c.drawRect(rect, stroke(col, fw * 0.6))
        g = 5 * u
        c.drawRect(rect.makeOutset(g, g), stroke(col, fw * 2.0))
    elif style == "ticks":
        _frame_ticks(r, rect, col, fw)
    elif style == "blueprint":
        _frame_blueprint(r, rect, col, fw)


def _frame_ticks(r, rect: skia.Rect, col, fw):
    """Antique border: alternating dark/light bands marking graticule subdivisions."""
    c, u = r.c, r.u
    bw = 6 * u
    outer = rect.makeOutset(bw, bw)
    lx, ly, step = graticule(r)
    # Paper-colored band between the outer and inner frame rect (even-odd: the map stays visible).
    band = skia.Path()
    band.setFillType(skia.PathFillType.kEvenOdd)
    band.addRect(outer)
    band.addRect(rect)
    c.drawPath(band, fill(r.st["background"]))
    # subdivisions: 5 per graticule step
    def edges(ticks, lo, hi):
        """Subdivision positions (fifths of the graticule step) covering [lo, hi], extended outward
        from the first graticule line so the pattern lines up with the coordinates."""
        if len(ticks) >= 2:
            d = (ticks[1][1] - ticks[0][1]) / 5
        else:
            d = (hi - lo) / 10 if hi > lo else 10
        pos = []
        start = ticks[0][1] if ticks else lo
        x = start
        while (x - lo) * (1 if d > 0 else -1) > 0 and abs(d) > 0.5:
            x -= d
        k = 0
        while (hi - x) * (1 if d > 0 else -1) > 0 and abs(d) > 0.5 and k < 2000:
            pos.append(x)
            x += d
            k += 1
        return pos
    xs = edges(lx, rect.left(), rect.right())
    ys = sorted(edges(ly, rect.bottom(), rect.top()))
    # Every other subdivision is filled dark: the classic alternating border of engraved maps.
    dark = fill(col)
    for i in range(len(xs)):
        a, b = max(rect.left(), xs[i]), min(rect.right(), xs[i + 1] if i + 1 < len(xs) else rect.right())
        if b > a and i % 2 == 0:
            c.drawRect(skia.Rect.MakeLTRB(a, outer.top(), b, rect.top()), dark)
            c.drawRect(skia.Rect.MakeLTRB(a, rect.bottom(), b, outer.bottom()), dark)
    for i in range(len(ys)):
        a, b = max(rect.top(), ys[i]), min(rect.bottom(), ys[i + 1] if i + 1 < len(ys) else rect.bottom())
        if b > a and i % 2 == 0:
            c.drawRect(skia.Rect.MakeLTRB(outer.left(), a, rect.left(), b), dark)
            c.drawRect(skia.Rect.MakeLTRB(rect.right(), a, outer.right(), b), dark)
    c.drawRect(rect, stroke(col, fw * 0.7))
    c.drawRect(outer, stroke(col, fw * 0.7))
    c.drawRect(outer.makeOutset(3 * u, 3 * u), stroke(col, fw * 1.6))
    # degree labels in the margin if there is room
    # Degree labels only if the margin has room for them.
    if r.lay.margin > 16 * u:
        font = make_font(r.st["title.font"], 6.5 * u, italic=True)
        p = fill(col)
        for v, x in lx:
            t = _deg_label(v, step, False)
            tw = font.measureText(t)
            c.drawString(t, x - tw / 2, outer.top() - 6 * u, font, p)
            c.drawString(t, x - tw / 2, outer.bottom() + 12 * u, font, p)
        for v, y in ly:
            t = _deg_label(v, step, True)
            c.save()
            c.translate(outer.left() - 6 * u, y)
            c.rotate(-90)
            c.drawString(t, -font.measureText(t) / 2, 0, font, p)
            c.restore()


def _frame_blueprint(r, rect: skia.Rect, col, fw):
    """Drafting frame: double line, coordinate ticks with labels, registration crosses."""
    c, u = r.c, r.u
    c.drawRect(rect, stroke(col, fw * 0.8))
    g = 7 * u
    outer = rect.makeOutset(g, g)
    c.drawRect(outer, stroke(col, fw * 1.6))
    lx, ly, step = graticule(r)
    tick = stroke(col, fw * 0.8)
    font = make_font("JetBrains Mono", 6.0 * u)  # bundled (render/fonts)
    p = fill(col)
    for v, x in lx:
        c.drawLine(x, outer.top(), x, rect.top(), tick)
        c.drawLine(x, rect.bottom(), x, outer.bottom(), tick)
        t = _deg_label(v, step, False)
        c.drawString(t, x + 1.5 * u, outer.top() - 2.5 * u, font, p)
    for v, y in ly:
        c.drawLine(outer.left(), y, rect.left(), y, tick)
        c.drawLine(rect.right(), y, outer.right(), y, tick)
        c.save()
        c.translate(outer.left() - 2.5 * u, y - 1.5 * u)
        c.rotate(-90)
        c.drawString(_deg_label(v, step, True), 0, 0, font, p)
        c.restore()
    # registration crosses in the corners
    s = 5 * u
    for x, y in ((outer.left(), outer.top()), (outer.right(), outer.top()),
                 (outer.left(), outer.bottom()), (outer.right(), outer.bottom())):
        c.drawLine(x - s, y, x + s, y, tick)
        c.drawLine(x, y - s, x, y + s, tick)
        c.drawCircle(x, y, s * 0.55, tick)
