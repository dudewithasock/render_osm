"""Map furniture: compass, scale bar, title treatments and attribution (frames live in frames.py)."""
from __future__ import annotations

import datetime as _dt
import math

import numpy as np
import skia

from geo import format_coord, format_dms

from .frames import draw_frame
from .labels import drawable_text, make_font
from .paint import color4, fill, stroke
from .style import parse_color


# ----------------------------------------------------------------------------------------------- compass
def draw_compass(r):
    """North arrow or compass rose in the top-right corner of the map, turned to true north."""
    st = r.st
    kind = st["compass.style"]
    if kind == "none":
        return
    lay, u, c = r.lay, r.u, r.c
    # A region turned clockwise on the map shows north turned counter-clockwise in the image.
    north = -r.frame.rotation
    col = st["compass.color"]
    bg = st["background"]
    if kind == "arrow":
        s = 26 * u
        cx, cy = lay.map_x + lay.map_w - s * 1.3, lay.map_y + s * 1.9
        c.save()
        c.rotate(north, cx, cy)
        left, right = skia.Path(), skia.Path()
        left.moveTo(cx, cy - s)
        left.lineTo(cx - s * 0.38, cy + s * 0.55)
        left.lineTo(cx, cy + s * 0.25)
        left.close()
        right.moveTo(cx, cy - s)
        right.lineTo(cx + s * 0.38, cy + s * 0.55)
        right.lineTo(cx, cy + s * 0.25)
        right.close()
        c.drawPath(left, fill(bg, 0.85))
        c.drawPath(right, fill(col))
        c.drawPath(left, stroke(col, 0.9 * u))
        c.drawPath(right, stroke(col, 0.9 * u))
        font = make_font(st["title.font"], s * 0.55, bold=True)
        tw = font.measureText("N")
        c.drawString("N", cx - tw / 2, cy - s * 1.15, font, fill(col))
        c.restore()
        return
    # compass rose
    R = 42 * u
    cx, cy = lay.map_x + lay.map_w - R * 1.45, lay.map_y + R * 1.55
    c.save()
    c.rotate(north, cx, cy)
    c.drawCircle(cx, cy, R * 0.98, fill(bg, 0.55))
    ring = stroke(col, 0.7 * u)
    c.drawCircle(cx, cy, R * 0.98, ring)
    c.drawCircle(cx, cy, R * 0.90, stroke(col, 0.4 * u))
    for i in range(72):  # degree ticks
        a = math.radians(i * 5)
        l = R * (0.08 if i % 2 else 0.05)
        x0, y0 = cx + math.sin(a) * R * 0.90, cy - math.cos(a) * R * 0.90
        x1, y1 = cx + math.sin(a) * (R * 0.90 - l), cy - math.cos(a) * (R * 0.90 - l)
        c.drawLine(x0, y0, x1, y1, stroke(col, 0.4 * u))
    c.drawCircle(cx, cy, R * 0.36, stroke(col, 0.5 * u))

    def point(angle_deg, length, width, dark_first=True):
        """One star point as two triangles, one dark and one light: the engraved 3D look."""
        a = math.radians(angle_deg)
        tipx, tipy = cx + math.sin(a) * length, cy - math.cos(a) * length
        la, ra = a - math.pi / 2, a + math.pi / 2
        lx, lyy = cx + math.sin(la) * width, cy - math.cos(la) * width
        rx, ry = cx + math.sin(ra) * width, cy - math.cos(ra) * width
        h1, h2 = skia.Path(), skia.Path()
        h1.moveTo(cx, cy); h1.lineTo(tipx, tipy); h1.lineTo(lx, lyy); h1.close()  # noqa: E702
        h2.moveTo(cx, cy); h2.lineTo(tipx, tipy); h2.lineTo(rx, ry); h2.close()  # noqa: E702
        c.drawPath(h1, fill(col) if dark_first else fill(bg))
        c.drawPath(h2, fill(bg) if dark_first else fill(col))
        c.drawPath(h1, stroke(col, 0.5 * u))
        c.drawPath(h2, stroke(col, 0.5 * u))

    for ang in (45, 135, 225, 315):
        point(ang, R * 0.55, R * 0.09)
    for ang in (0, 90, 180, 270):
        point(ang, R * 0.86, R * 0.13)
    c.drawCircle(cx, cy, R * 0.04, fill(col))
    font = make_font(st["title.font"], R * 0.24, bold=True)
    for txt, ang in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
        a = math.radians(ang)
        dist = R * 1.17
        tw = font.measureText(txt)
        x, y = cx + math.sin(a) * dist, cy - math.cos(a) * dist
        c.drawString(txt, x - tw / 2, y + R * 0.085, font, fill(col))
    c.restore()


# ----------------------------------------------------------------------------------------------- scale bar
# Scale bar lengths in meters that read naturally.
NICE_M = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000, 20000, 25000, 50000, 100000]


def scale_denominator(r, dpi: float = 300.0) -> float:
    """Map scale 1:N if the image is printed at `dpi` (meters per pixel / meters per printed pixel)."""
    mpp = r.frame.meters_per_px
    return mpp * dpi / 0.0254


def draw_scalebar(r):
    st = r.st
    if not st["scalebar.show"]:
        return
    lay, u, c = r.lay, r.u, r.c
    mpp = r.frame.meters_per_px
    # Aim for ~18 % of the map width, then pick the nearest nice length.
    target = lay.map_w * 0.18 * mpp
    meters = min(NICE_M, key=lambda m: abs(math.log(m / target)))
    px = meters / mpp
    col = st["scalebar.color"]
    x0 = lay.map_x + 14 * u
    y0 = lay.map_y + lay.map_h - 20 * u
    h = 3.2 * u
    seg = px / 4
    font = make_font(st["labels.font"], 7.0 * u)
    label = f"{meters / 1000:g} km" if meters >= 1000 else f"{meters} m"
    bg = skia.Rect.MakeLTRB(x0 - 6 * u, y0 - 13 * u, x0 + px + font.measureText(label) + 10 * u, y0 + h + 5 * u)
    c.drawRoundRect(bg, 2 * u, 2 * u, fill(st["labels.halo"], 0.75))
    for i in range(4):
        rect = skia.Rect.MakeXYWH(x0 + i * seg, y0, seg, h)
        c.drawRect(rect, fill(col) if i % 2 == 0 else fill(st["background"]))
    c.drawRect(skia.Rect.MakeXYWH(x0, y0, px, h), stroke(col, 0.6 * u))
    p = fill(col)
    c.drawString("0", x0 - font.measureText("0") / 2, y0 - 3 * u, font, p)
    half = f"{meters / 2000:g}" if meters >= 1000 else f"{meters / 2:g}"
    c.drawString(half, x0 + px / 2 - font.measureText(half) / 2, y0 - 3 * u, font, p)
    c.drawString(label, x0 + px - font.measureText(label) / 2 + 2 * u, y0 - 3 * u, font, p)


# ----------------------------------------------------------------------------------------------- title
def substitute(text: str, r) -> str:
    """Fill the subtitle placeholders {coords}, {dms}, {date}, {scale}, {width}."""
    reg = r.region
    denom = scale_denominator(r)
    return (text.replace("{coords}", format_coord(reg.center_lat, reg.center_lon))
            .replace("{dms}", format_dms(reg.center_lat, reg.center_lon))
            .replace("{date}", _dt.date.today().strftime("%d %B %Y"))
            .replace("{scale}", f"1:{_round_scale(denom):,}")
            .replace("{width}", f"{reg.width_km:g} km"))


def _round_scale(d: float) -> int:
    """Round a scale denominator to two significant digits (1:12,500 rather than 1:12,483)."""
    if d <= 0:
        return 0
    mag = 10 ** max(0, int(math.log10(d)) - 1)
    return int(round(d / mag) * mag)


def _spaced(c, text, font, cx, y, spacing, paint):
    """Draw text centered at cx with extra letter spacing (one RSXform per glyph); returns its width."""
    glyphs = font.textToGlyphs(text)
    if len(glyphs) == 0:
        return 0.0
    w = np.asarray(font.getWidths(glyphs), np.float64)
    tw = float(w.sum() + spacing * (len(w) - 1))
    xs = cx - tw / 2 + np.concatenate([[0], np.cumsum(w[:-1] + spacing)])
    xf = [skia.RSXform(1, 0, float(x), float(y)) for x in xs]
    c.drawTextBlob(skia.TextBlob.MakeFromRSXform(text, xf, font), 0, 0, paint)
    return tw


def _fit_font(family, size, text, max_w, spacing_em, bold=False, italic=False):
    """Shrink the font in 10 % steps until the (letter-spaced) text fits `max_w`."""
    font = make_font(family, size, bold=bold, italic=italic)
    for _ in range(12):
        glyphs = font.textToGlyphs(text)
        w = float(np.sum(font.getWidths(glyphs))) + size * spacing_em * max(0, len(glyphs) - 1)
        if w <= max_w:
            break
        size *= 0.9
        font = make_font(family, size, bold=bold, italic=italic)
    return font, size


def draw_title(r):
    """Title treatments: band below the map, gradient overlay, cartouche or technical title block."""
    st = r.st
    pos = st["title.position"]
    if pos == "none":
        return
    lay, u, c = r.lay, r.u, r.c
    text = st["title.text"] or r.region.name or ""
    if st["title.uppercase"]:
        text = text.upper()
    sub = substitute(str(st["title.subtitle"]), r)
    col = st["title.color"]
    fam = st["title.font"]
    # The title treatments draw these in the title font (regular, bold, italic): use stand-ins for
    # characters it lacks.
    fonts = [make_font(fam, 12, bold=b, italic=i) for b, i in ((False, False), (True, False), (False, True))]
    text, sub = drawable_text(text, *fonts), drawable_text(sub, *fonts)
    size = float(st["title.size"]) * u
    ls = float(st["title.letter_spacing"])
    tp = fill(col)
    if pos == "band":
        cx = lay.map_x + lay.map_w / 2
        font, size = _fit_font(fam, size, text, lay.map_w * 0.92, ls)
        m = font.getMetrics()
        cap = -m.fAscent * 0.72
        y = lay.band_y + lay.band_h * 0.50
        _spaced(c, text, font, cx, y, size * ls, tp)
        if sub:
            sf = make_font(fam, size * 0.30)
            line_y = y + size * 0.42
            tw = lay.map_w * 0.12
            c.drawLine(cx - tw, line_y, cx + tw, line_y, stroke(col, 0.8 * u, 0.7))
            _spaced(c, sub, sf, cx, line_y + size * 0.48, size * 0.30 * 0.25, fill(col, 0.85))
        _ = cap
    elif pos == "overlay":
        h = lay.map_h * 0.24
        top = lay.map_y + lay.map_h - h
        bc = parse_color(st["title.band_color"])
        # Fade the bottom of the map into the band color so the title sits on a calm background.
        shader = skia.GradientShader.MakeLinear(
            [skia.Point(0, top), skia.Point(0, lay.map_y + lay.map_h)],
            [skia.Color4f(bc[0], bc[1], bc[2], 0).toColor(), skia.Color4f(bc[0], bc[1], bc[2], 0.92).toColor()])
        p = skia.Paint(Shader=shader)
        c.drawRect(skia.Rect.MakeXYWH(lay.map_x, top, lay.map_w, h), p)
        font, size = _fit_font(fam, size, text, lay.map_w * 0.9, ls)
        cx = lay.map_x + lay.map_w / 2
        y = lay.map_y + lay.map_h - size * (1.25 if sub else 0.7) - 8 * u
        _spaced(c, text, font, cx, y, size * ls, tp)
        if sub:
            sf = make_font(fam, size * 0.28)
            _spaced(c, sub, sf, cx, y + size * 0.62, size * 0.28 * 0.25, fill(col, 0.85))
    elif pos == "cartouche":
        _cartouche(r, text, sub, fam, size, ls, col)
    elif pos == "block":
        _title_block(r, text, sub, fam, size, col)


def _cartouche(r, text, sub, fam, size, ls, col):
    """Antique cartouche: double-ruled box with corner ornaments in the bottom-right corner."""
    lay, u, c = r.lay, r.u, r.c
    st = r.st
    max_w = lay.map_w * 0.38
    font, size = _fit_font(fam, size, text, max_w * 0.85, ls, italic=False)
    sf = make_font(fam, size * 0.30, italic=True)
    tw = max(float(np.sum(font.getWidths(font.textToGlyphs(text)))) + size * ls * max(0, len(text) - 1),
             sf.measureText(sub) * 1.15 if sub else 0)
    bw = min(max_w, tw + size * 1.4)
    bh = size * (2.3 if sub else 1.7)
    x1 = lay.map_x + lay.map_w - 16 * u
    y1 = lay.map_y + lay.map_h - 18 * u
    rect = skia.Rect.MakeLTRB(x1 - bw, y1 - bh, x1, y1)
    c.drawRect(rect.makeOutset(3 * u, 3 * u), fill(st["title.band_color"], 0.94))
    c.drawRect(rect.makeOutset(3 * u, 3 * u), stroke(col, 1.6 * u))
    c.drawRect(rect, stroke(col, 0.6 * u))
    # little ornamental corner squares
    k = 4.5 * u
    for x, y in ((rect.left(), rect.top()), (rect.right(), rect.top()), (rect.left(), rect.bottom()),
                 (rect.right(), rect.bottom())):
        q = skia.Rect.MakeXYWH(x - k / 2, y - k / 2, k, k)
        c.drawRect(q, fill(st["title.band_color"]))
        c.drawRect(q, stroke(col, 0.6 * u))
    cx = rect.centerX()
    ty = rect.top() + size * 1.05
    _spaced(c, text, font, cx, ty, size * ls, fill(col))
    if sub:
        ly = ty + size * 0.32
        c.drawLine(cx - bw * 0.3, ly, cx + bw * 0.3, ly, stroke(col, 0.6 * u))
        c.drawCircle(cx, ly, 1.3 * u, fill(col))
        _spaced(c, sub, sf, cx, ly + size * 0.48, 0.5 * u, fill(col))


def _title_block(r, text, sub, fam, size, col):
    """Engineering-drawing title block: name, coordinates, scale at 300 dpi, width and date."""
    lay, u, c = r.lay, r.u, r.c
    st = r.st
    bw = lay.map_w * 0.36
    rows = 3
    rh_big = size * 1.5
    rh = size * 0.62
    bh = rh_big + rh * rows
    x1 = lay.map_x + lay.map_w
    y1 = lay.map_y + lay.map_h
    rect = skia.Rect.MakeLTRB(x1 - bw, y1 - bh, x1, y1)
    c.drawRect(rect, fill(st["title.band_color"], 0.92))
    sp = stroke(col, 0.8 * u)
    c.drawRect(rect, stroke(col, 1.4 * u))
    c.drawLine(rect.left(), rect.top() + rh_big, rect.right(), rect.top() + rh_big, sp)
    for i in range(1, rows):
        y = rect.top() + rh_big + rh * i
        c.drawLine(rect.left(), y, rect.right(), y, sp)
    midx = rect.left() + bw * 0.5
    c.drawLine(midx, rect.top() + rh_big + rh, midx, rect.bottom() - rh, sp)
    font, fsize = _fit_font(fam, size, text, bw * 0.9, 0.15, bold=True)
    _spaced(c, text, font, rect.centerX(), rect.top() + rh_big * 0.5 + fsize * 0.35, fsize * 0.15, fill(col))
    small = make_font(fam, rh * 0.42)
    tiny = make_font(fam, rh * 0.26)
    pc = fill(col)
    pl = fill(col, 0.7)

    def cell(label, value, x, y, w):
        c.drawString(label, x + 2.5 * u, y + rh * 0.30, tiny, pl)
        c.drawString(value, x + 2.5 * u, y + rh * 0.80, small, pc)

    y = rect.top() + rh_big
    cell("COORDINATES", sub or substitute("{coords}", r), rect.left(), y, bw)
    y += rh
    cell("SCALE @300 DPI", substitute("{scale}", r), rect.left(), y, bw / 2)
    cell("WIDTH", substitute("{width}", r), midx, y, bw / 2)
    y += rh
    cell("DATE", substitute("{date}", r), rect.left(), y, bw)


# The ODbL asks for a notice that the data comes from OpenStreetMap *and* is available under the
# ODbL; the copyright page explains both (OSMF attribution guidelines). Prints cannot link, so the
# address is spelled out.
ATTRIBUTION = "© OpenStreetMap contributors · openstreetmap.org/copyright"


def attribution_layout(r):
    """(font, x, baseline y, width) of the attribution. Labels reserve this box (labels.py), so it is
    computed in one place."""
    lay, u = r.lay, r.u
    font = make_font(r.st["labels.font"], 5.5 * u)
    tw = font.measureText(ATTRIBUTION)
    x = lay.map_x + lay.map_w - tw - 4 * u
    y = lay.map_y + lay.map_h - 3.5 * u
    if r.st["title.position"] == "block":
        y = lay.map_y + lay.map_h + (lay.margin * 0.6 if lay.margin > 10 * u else -60 * u)
        if lay.margin <= 10 * u:
            x = lay.map_x + 4 * u
            y = lay.map_y + lay.map_h - 3.5 * u - (30 * u if r.st["scalebar.show"] else 0)
    return font, x, y, tw


def draw_attribution(r):
    """The OpenStreetMap credit required by the ODbL when maps are shared, published or sold."""
    if not r.st["attribution"]:
        return
    font, x, y, _ = attribution_layout(r)
    halo = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.6 * r.u)
    halo.setColor4f(color4(r.st["labels.halo"]))
    r.c.drawString(ATTRIBUTION, x, y, font, halo)
    r.c.drawString(ATTRIBUTION, x, y, font, fill(r.st["labels.color"], 0.8))


def draw_overlays(r):
    """Frame, compass, scale bar, title and attribution (called after the map clip is restored)."""
    draw_frame(r)
    c = r.c
    lay = r.lay
    c.save()
    # Compass and scale bar must stay inside the map, unlike frames and titles.
    c.clipRect(skia.Rect.MakeXYWH(lay.map_x - 1, lay.map_y - 1, lay.map_w + 2, lay.map_h + 2))
    draw_compass(r)
    draw_scalebar(r)
    c.restore()
    draw_title(r)
    draw_attribution(r)
