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


class Graticule:
    """Meridians and parallels of the map, as edge crossings and line segments in image pixels.

    Lines of constant longitude or latitude are straight in Web Mercator. On a rotated map they are
    still straight but slanted, so instead of x/y positions this keeps where each line crosses each
    edge of the map rect. The top/bottom edges are labelled with the family that crosses them more
    steeply (meridians unless the map is turned by more than 45°), the left/right edges with the other.
    """

    def __init__(self, r, target: int = 5):
        self.r = r
        lay, fr = r.lay, r.frame
        self.rect = (lay.map_x, lay.map_y, lay.map_x + lay.map_w, lay.map_y + lay.map_h)
        s, w, n, e = fr.bbox()
        self.bbox = (s, w, n, e)
        self.step = nice_step(e - w, target)
        a = math.radians(fr.rotation)
        self.h_lon = abs(math.cos(a)) >= abs(math.sin(a))  # meridians cross the top/bottom edges

    def values(self, is_lon: bool, step: float) -> np.ndarray:
        s, w, n, e = self.bbox
        lo, hi = (w, e) if is_lon else (s, n)
        return np.arange(math.ceil(lo / step) * step, hi, step)

    def segment(self, v: float, is_lon: bool):
        """Two image points far apart on the line (the map clip trims it)."""
        s, w, n, e = self.bbox
        dy, dx = n - s, e - w
        a = (v, s - dy) if is_lon else (w - dx, v)
        b = (v, n + dy) if is_lon else (e + dx, v)
        return self.r.frame.project_one(*a), self.r.frame.project_one(*b)

    def crossings(self, edge: str, step: float | None = None) -> list[tuple[float, float, bool]]:
        """(value, position along the edge, is_lon) of the lines crossing an edge, by position.
        Top/bottom positions are x, left/right positions are y."""
        is_lon = self.h_lon if edge in ("top", "bottom") else not self.h_lon
        x0, y0, x1, y1 = self.rect
        out = []
        for v in self.values(is_lon, step or self.step):
            (ax, ay), (bx, by) = self.segment(float(v), is_lon)
            if edge in ("top", "bottom"):
                y = y0 if edge == "top" else y1
                if abs(by - ay) < 1e-9:
                    continue
                pos = ax + (y - ay) / (by - ay) * (bx - ax)
                if x0 <= pos <= x1:
                    out.append((float(v), pos, is_lon))
            else:
                x = x0 if edge == "left" else x1
                if abs(bx - ax) < 1e-9:
                    continue
                pos = ay + (x - ax) / (bx - ax) * (by - ay)
                if y0 <= pos <= y1:
                    out.append((float(v), pos, is_lon))
        return sorted(out, key=lambda c: c[1])


def graticule(r) -> Graticule:
    return Graticule(r)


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
    g = graticule(r)
    c = r.c
    col = st["grid.color"]
    p = stroke(col, 0.6 * r.u)
    pf = stroke(col, 0.35 * r.u, 0.45)
    # fine grid (fifths of the step) for a drafting look, then the main lines
    for step, paint in ((g.step / 5, pf), (g.step, p)):
        for is_lon in (True, False):
            for v in g.values(is_lon, step):
                (ax, ay), (bx, by) = g.segment(float(v), is_lon)
                c.drawLine(ax, ay, bx, by, paint)
    if st["grid.labels"]:
        font = make_font(st["labels.font"], 7 * r.u)
        tp = fill(st["grid.color"], 1.0 / max(0.05, parse_color(col)[3]))
        x0, y0 = g.rect[0], g.rect[1]
        for v, x, is_lon in g.crossings("top"):
            c.drawString(_deg_label(v, g.step, not is_lon), x + 2 * r.u, y0 + 9 * r.u, font, tp)
        for v, y, is_lon in g.crossings("left"):
            c.drawString(_deg_label(v, g.step, not is_lon), x0 + 2 * r.u, y - 2 * r.u, font, tp)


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


def _bands(g: Graticule, edge: str, lo: float, hi: float) -> list[tuple[float, float]]:
    """Dark intervals of the alternating border along one edge: every other fifth of the graticule
    step, counted globally (value / (step/5)) so the pattern lines up at the corners and with the
    coordinates, whichever way the map is turned."""
    fine = g.step / 5
    cr = g.crossings(edge, fine)
    if not cr:
        return [(lo, hi)]
    ks = [round(v / fine) for v, _pos, _f in cr]
    pos = [q for _v, q, _f in cr]
    rising = len(ks) < 2 or ks[1] > ks[0]
    marks = [lo] + pos + [hi]
    # band index of each interval: the lower fine line bounding it
    idx = [ks[0] - 1 if rising else ks[0]]
    idx += [min(ks[i], ks[i + 1]) for i in range(len(ks) - 1)]
    idx += [ks[-1] if rising else ks[-1] - 1]
    return [(marks[i], marks[i + 1]) for i in range(len(marks) - 1) if idx[i] % 2 == 0 and marks[i + 1] > marks[i]]


def _frame_ticks(r, rect: skia.Rect, col, fw):
    """Antique border: alternating dark/light bands marking graticule subdivisions."""
    c, u = r.c, r.u
    bw = 6 * u
    outer = rect.makeOutset(bw, bw)
    g = graticule(r)
    # Paper-colored band between the outer and inner frame rect (even-odd: the map stays visible).
    band = skia.Path()
    band.setFillType(skia.PathFillType.kEvenOdd)
    band.addRect(outer)
    band.addRect(rect)
    c.drawPath(band, fill(r.st["background"]))
    # Every other subdivision is filled dark: the classic alternating border of engraved maps.
    dark = fill(col)
    for a, b in _bands(g, "top", rect.left(), rect.right()):
        c.drawRect(skia.Rect.MakeLTRB(a, outer.top(), b, rect.top()), dark)
    for a, b in _bands(g, "bottom", rect.left(), rect.right()):
        c.drawRect(skia.Rect.MakeLTRB(a, rect.bottom(), b, outer.bottom()), dark)
    for a, b in _bands(g, "left", rect.top(), rect.bottom()):
        c.drawRect(skia.Rect.MakeLTRB(outer.left(), a, rect.left(), b), dark)
    for a, b in _bands(g, "right", rect.top(), rect.bottom()):
        c.drawRect(skia.Rect.MakeLTRB(rect.right(), a, outer.right(), b), dark)
    c.drawRect(rect, stroke(col, fw * 0.7))
    c.drawRect(outer, stroke(col, fw * 0.7))
    c.drawRect(outer.makeOutset(3 * u, 3 * u), stroke(col, fw * 1.6))
    # Degree labels only if the margin has room for them.
    if r.lay.margin > 16 * u:
        font = make_font(r.st["title.font"], 6.5 * u, italic=True)
        p = fill(col)
        for edge, y in (("top", outer.top() - 6 * u), ("bottom", outer.bottom() + 12 * u)):
            for v, x, is_lon in g.crossings(edge):
                t = _deg_label(v, g.step, not is_lon)
                c.drawString(t, x - font.measureText(t) / 2, y, font, p)
        for v, y, is_lon in g.crossings("left"):
            t = _deg_label(v, g.step, not is_lon)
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
    gr = graticule(r)
    tick = stroke(col, fw * 0.8)
    font = make_font("JetBrains Mono", 6.0 * u)  # bundled (render/fonts)
    p = fill(col)
    for v, x, is_lon in gr.crossings("top"):
        c.drawLine(x, outer.top(), x, rect.top(), tick)
        c.drawString(_deg_label(v, gr.step, not is_lon), x + 1.5 * u, outer.top() - 2.5 * u, font, p)
    for _v, x, _f in gr.crossings("bottom"):
        c.drawLine(x, rect.bottom(), x, outer.bottom(), tick)
    for v, y, is_lon in gr.crossings("left"):
        c.drawLine(outer.left(), y, rect.left(), y, tick)
        c.save()
        c.translate(outer.left() - 2.5 * u, y - 1.5 * u)
        c.rotate(-90)
        c.drawString(_deg_label(v, gr.step, not is_lon), 0, 0, font, p)
        c.restore()
    for _v, y, _f in gr.crossings("right"):
        c.drawLine(rect.right(), y, outer.right(), y, tick)
    # registration crosses in the corners
    s = 5 * u
    for x, y in ((outer.left(), outer.top()), (outer.right(), outer.top()),
                 (outer.left(), outer.bottom()), (outer.right(), outer.bottom())):
        c.drawLine(x - s, y, x + s, y, tick)
        c.drawLine(x, y - s, x, y + s, tick)
        c.drawCircle(x, y, s * 0.55, tick)
