"""Page layout shared by the GUI and the renderer (no skia dependency).

The region always maps onto the *content rect*, i.e. the image minus margins and an
optional title band. The GUI uses the same function to know which bbox to download.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PageLayout:
    W: int
    H: int
    u: float            # size unit: 1/1000 of the short side, in px
    margin: float
    map_x: float
    map_y: float
    map_w: float
    map_h: float
    band_y: float       # top of the title band (== map bottom if no band)
    band_h: float

    @property
    def aspect(self) -> float:
        return self.map_h / max(1.0, self.map_w)


def page_layout(W: int, H: int, style: dict) -> PageLayout:
    short = max(1, min(W, H))
    u = short / 1000.0
    margin = float(style.get("frame.margin", 0.0)) * short
    band_h = 0.0
    if style.get("title.position") == "band":
        band_h = float(style.get("title.size", 50.0)) * u * 2.4
    mw = max(16.0, W - 2 * margin)
    mh = max(16.0, H - 2 * margin - band_h)
    return PageLayout(W, H, u, margin, margin, margin, mw, mh, margin + mh, band_h)


def map_aspect(W: int, H: int, style: dict) -> float:
    return page_layout(W, H, style).aspect
