"""Small color/paint helpers shared by the renderer, frames and overlays."""
from __future__ import annotations

import skia

from .style import parse_color


def color4(c, alpha_mul: float = 1.0) -> skia.Color4f:
    """Style color ('#rrggbb[aa]' or tuple) -> skia.Color4f, with an extra alpha factor."""
    r, g, b, a = parse_color(c)
    return skia.Color4f(r, g, b, a * alpha_mul)


def visible(c) -> bool:
    return parse_color(c)[3] > 0.003


def fill(c, a: float = 1.0) -> skia.Paint:
    """Anti-aliased fill paint in a style color."""
    p = skia.Paint(AntiAlias=True)
    p.setColor4f(color4(c, a))
    return p


def stroke(c, w: float, a: float = 1.0) -> skia.Paint:
    """Anti-aliased stroke paint; widths below 0.25 px are raised so thin lines never vanish."""
    p = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=max(0.25, w))
    p.setColor4f(color4(c, a))
    return p
