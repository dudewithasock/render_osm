"""Style parameters: a flat schema (used by the renderer and the GUI editor) plus built-in presets.

A style is a flat dict ``{"water.fill": "#aad3df", "fx.paper": 0.4, ...}``. Missing keys
fall back to the schema defaults, so saved styles stay loadable when new parameters
are added. Sizes are in per-mille of the image's short side (so a preview render looks
like the full-resolution one).
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Param:
    """One style parameter. The GUI editor is generated from these: `kind` picks the widget, `lo`/`hi`
    are the slider range, `log` makes the slider logarithmic, `fmt` is the printf format."""
    key: str
    kind: str          # color | float | int | bool | choice | font | text
    label: str
    default: object
    group: str
    lo: float = 0.0
    hi: float = 1.0
    choices: tuple = ()
    help: str = ""
    fmt: str = "%.2f"
    log: bool = False


SCHEMA: list[Param] = []
# Declarative schema: each P(...) call appends a parameter to the current group (set with _g).
# The order of the calls is the order in the style editor.
_GROUP = "General"


def _g(name):
    global _GROUP
    _GROUP = name


def P(key, kind, label, default, lo=0.0, hi=1.0, choices=(), help="", fmt="%.2f", log=False):
    SCHEMA.append(Param(key, kind, label, default, _GROUP, lo, hi, tuple(choices), help, fmt, log))


PATTERNS = ("none", "hatch", "crosshatch", "dots", "waves", "stipple")
FRAME_STYLES = ("none", "line", "double", "ticks", "blueprint")
TITLE_POSITIONS = ("none", "band", "overlay", "cartouche", "block")
COMPASS = ("none", "arrow", "rose")

# --------------------------------------------------------------------------------------------- general
_g("General")
P("background", "color", "Paper / margin color", "#f2efe9")
P("land", "color", "Land color", "#f2efe9")
P("line_scale", "float", "Line weight", 1.0, 0.2, 4.0, log=True, help="Global multiplier for all line widths")
P("auto_scale", "bool", "Scale lines with map extent", True,
  help="Thin lines automatically for large regions and thicken them for small ones")
P("seed", "int", "Random seed", 7, 0, 999, help="Seed for all random effects (wobble, textures, ...)")

# --------------------------------------------------------------------------------------------- water
_g("Water")
P("water.fill", "color", "Water fill", "#aad3df")
P("water.stroke", "color", "Shore line", "#00000000")
P("water.stroke_width", "float", "Shore line width", 0.6, 0.0, 6.0)
P("water.pattern", "choice", "Water pattern", "none", choices=PATTERNS)
P("water.pattern_color", "color", "Pattern color", "#5b8fa880")
P("water.pattern_spacing", "float", "Pattern spacing", 6.0, 1.5, 30.0)
P("water.waterlines", "int", "Shore waterlines", 0, 0, 14,
  help="Antique-style lines following the shore (needs water areas)")
P("water.waterline_spacing", "float", "Waterline spacing", 3.0, 1.0, 12.0)
P("water.waterline_color", "color", "Waterline color", "#4a6f8a90")
P("waterways.color", "color", "Rivers & streams", "#aad3df")
P("waterways.width", "float", "River line width", 2.2, 0.0, 12.0)

# --------------------------------------------------------------------------------------------- nature
_g("Nature & land use")
P("areas.parks", "color", "Parks & gardens", "#c8facc")
P("areas.forest", "color", "Forest", "#add19e")
P("areas.grass", "color", "Grass & meadows", "#cdebb0")
P("areas.farmland", "color", "Farmland", "#eef0d5")
P("areas.wetland", "color", "Wetland & scrub", "#c8d7ab")
P("areas.sand", "color", "Beach & sand", "#f5e9c6")
P("areas.residential", "color", "Residential", "#e0dfdf")
P("areas.commercial", "color", "Commercial", "#f2dad9")
P("areas.industrial", "color", "Industrial", "#ebdbe8")
P("areas.cemetery", "color", "Cemetery", "#aacbaf")
P("areas.sports", "color", "Sports & play", "#aae0cb")
P("areas.parking", "color", "Parking", "#eeeeee")
P("areas.pier", "color", "Piers", "#f2efe9")
P("areas.pedestrian", "color", "Pedestrian squares", "#dddde8")
P("areas.stroke", "color", "Area outline", "#00000000")
P("areas.stroke_width", "float", "Outline width", 0.5, 0.0, 5.0)
P("areas.green_pattern", "choice", "Forest pattern", "none", choices=PATTERNS + ("trees",))
P("areas.pattern_color", "color", "Pattern color", "#6d8f5c90")
P("areas.pattern_spacing", "float", "Pattern spacing", 8.0, 2.0, 40.0)

# --------------------------------------------------------------------------------------------- buildings
_g("Buildings")
P("buildings.fill", "color", "Fill", "#d9d0c9")
P("buildings.stroke", "color", "Outline", "#c4b6ab")
P("buildings.stroke_width", "float", "Outline width", 0.5, 0.0, 5.0)
P("buildings.palette", "text", "Random palette", "",
  help="Comma separated colors, e.g. '#e63946,#f1faee,#a8dadc'. Each building gets one at random.")
P("buildings.palette_mix", "float", "Palette amount", 0.0, 0.0, 1.0)
P("buildings.shadow", "float", "Shadow strength", 0.0, 0.0, 1.0)
P("buildings.shadow_color", "color", "Shadow color", "#00000060")
P("buildings.shadow_length", "float", "Shadow length", 1.5, 0.0, 10.0, help="Per building level")
P("buildings.shadow_angle", "float", "Shadow angle", 135.0, 0.0, 360.0, fmt="%.0f°")
P("buildings.pattern", "choice", "Pattern", "none", choices=PATTERNS)
P("buildings.pattern_color", "color", "Pattern color", "#00000040")
P("buildings.pattern_spacing", "float", "Pattern spacing", 3.0, 1.0, 20.0)

# --------------------------------------------------------------------------------------------- roads
_g("Roads")
P("roads.major", "color", "Major roads", "#fcd6a4")
P("roads.medium", "color", "Secondary roads", "#f7fabf")
P("roads.minor", "color", "Minor streets", "#ffffff")
P("roads.service", "color", "Service roads", "#ffffff")
P("roads.path", "color", "Paths", "#fa8072")
P("roads.track", "color", "Tracks", "#996600")
P("roads.width_major", "float", "Major width", 7.0, 0.0, 30.0)
P("roads.width_medium", "float", "Secondary width", 5.5, 0.0, 30.0)
P("roads.width_minor", "float", "Minor width", 3.8, 0.0, 30.0)
P("roads.width_service", "float", "Service width", 2.2, 0.0, 20.0)
P("roads.width_path", "float", "Path width", 0.9, 0.0, 10.0)
P("roads.casing", "bool", "Draw casings", True)
P("roads.casing_color", "color", "Casing color", "#b9a99a")
P("roads.casing_width", "float", "Casing width", 0.8, 0.0, 6.0)
P("roads.path_dash", "bool", "Dashed paths", True)
P("roads.tunnel_alpha", "float", "Tunnel opacity", 0.35, 0.0, 1.0)
P("roads.glow", "float", "Glow", 0.0, 0.0, 1.0, help="Neon glow around roads and rails")
P("roads.glow_radius", "float", "Glow radius", 6.0, 0.5, 40.0)

# --------------------------------------------------------------------------------------------- rail
_g("Rail")
P("rail.color", "color", "Railway color", "#707070")
P("rail.width", "float", "Railway width", 2.0, 0.0, 12.0)
P("rail.style", "choice", "Railway style", "dashed", choices=("solid", "dashed", "ties"))
P("rail.dash_color", "color", "Dash color", "#ffffff")
P("rail.tram_color", "color", "Tram color", "#6e6e6e")
P("rail.tram_width", "float", "Tram width", 1.0, 0.0, 8.0)

# --------------------------------------------------------------------------------------------- points
_g("Points")
P("points.tree", "color", "Trees", "#7bad6ecc")
P("points.tree_size", "float", "Tree size", 3.0, 0.5, 15.0)
P("points.traffic", "color", "Traffic features", "#d1495b")
P("points.transit", "color", "Transit stops", "#3366cc")
P("points.poi", "color", "Points of interest", "#8a5a44")
P("points.size", "float", "Symbol size", 2.2, 0.5, 12.0)

# --------------------------------------------------------------------------------------------- labels
_g("Labels")
P("labels.font", "font", "Font", "Inter", help="The fonts listed first are included with the app and free for "
  "commercial use (SIL Open Font License); check the license of other installed fonts before selling prints")
P("labels.color", "color", "Text color", "#333333")
P("labels.halo", "color", "Halo color", "#ffffffcc")
P("labels.halo_width", "float", "Halo width", 2.5, 0.0, 10.0)
P("labels.size", "float", "Text size", 10.0, 3.0, 40.0)
P("labels.place_scale", "float", "Place name scale", 1.6, 0.5, 4.0)
P("labels.uppercase_places", "bool", "Uppercase place names", True)
P("labels.letter_spacing", "float", "Place letter spacing", 0.15, 0.0, 1.0)
P("labels.water_color", "color", "Water labels", "#3b6e8f")
P("labels.water_italic", "bool", "Italic water labels", True)
P("labels.density", "float", "Label density", 0.6, 0.05, 1.0)

# --------------------------------------------------------------------------------------------- effects
_g("Artistic effects")
P("fx.wobble", "float", "Hand-drawn wobble", 0.0, 0.0, 3.0, help="Jitter applied to all outlines")
P("fx.sketch_passes", "int", "Sketch passes", 1, 1, 4, help="Draw lines several times with varied jitter")
P("fx.watercolor", "float", "Watercolor washes", 0.0, 0.0, 1.0, help="Render areas as watercolor washes")
P("fx.watercolor_edge", "float", "Pigment edge darkening", 0.5, 0.0, 1.0)
P("fx.watercolor_bleed", "float", "Wash bleed", 4.0, 0.0, 20.0)
P("fx.paper", "float", "Paper texture", 0.0, 0.0, 1.0)
P("fx.grain", "float", "Film grain", 0.0, 0.0, 1.0)
P("fx.stains", "float", "Age stains", 0.0, 0.0, 1.0)
P("fx.vignette", "float", "Vignette", 0.0, 0.0, 1.0)
P("fx.vignette_color", "color", "Vignette color", "#3b2a1a")
P("fx.sepia", "float", "Sepia toning", 0.0, 0.0, 1.0)
P("fx.saturation", "float", "Saturation", 1.0, 0.0, 2.0)

# --------------------------------------------------------------------------------------------- frame
_g("Frame & title")
P("frame.style", "choice", "Frame", "line", choices=FRAME_STYLES)
P("frame.color", "color", "Frame color", "#555555")
P("frame.width", "float", "Frame width", 1.0, 0.0, 10.0)
P("frame.margin", "float", "Margin", 0.0, 0.0, 0.2, help="Fraction of the short side")
P("title.position", "choice", "Title", "none", choices=TITLE_POSITIONS)
P("title.text", "text", "Title text", "", help="Empty = region name")
P("title.subtitle", "text", "Subtitle", "{coords}", help="{coords}, {dms}, {date}, {scale}, {width} are replaced")
P("title.font", "font", "Title font", "Jost")
P("title.color", "color", "Title color", "#222222")
P("title.size", "float", "Title size", 55.0, 10.0, 160.0)
P("title.letter_spacing", "float", "Title letter spacing", 0.35, 0.0, 1.5)
P("title.uppercase", "bool", "Uppercase title", True)
P("title.band_color", "color", "Band / box color", "#f2efe9")
P("grid.show", "bool", "Coordinate grid", False)
P("grid.color", "color", "Grid color", "#00000030")
P("grid.labels", "bool", "Grid labels", False)
P("compass.style", "choice", "Compass", "none", choices=COMPASS)
P("compass.color", "color", "Compass color", "#333333")
P("scalebar.show", "bool", "Scale bar", False)
P("scalebar.color", "color", "Scale bar color", "#333333")
P("attribution", "bool", "OSM attribution", True,
  help="'© OpenStreetMap contributors · openstreetmap.org/copyright'. The map data's license (ODbL)\n"
       "requires crediting OpenStreetMap wherever the map is shared, published or sold.\n"
       "Without it on the image, put the credit next to it (e.g. on the back of a print).")

# The defaults are the Cartographic look; presets only list what differs.
DEFAULTS = {p.key: p.default for p in SCHEMA}
PARAM_BY_KEY = {p.key: p for p in SCHEMA}
GROUPS: list[str] = []
for _p in SCHEMA:
    if _p.group not in GROUPS:
        GROUPS.append(_p.group)


# =============================================================================================== presets
def _preset(name, description, **overrides) -> dict:
    """Build a preset from keyword overrides; '__' stands for '.' (water__fill -> water.fill).

    Unknown keys fail at import time, so typos in presets cannot slip through."""
    s = {k.replace("__", "."): v for k, v in overrides.items()}
    unknown = [k for k in s if k not in DEFAULTS]
    assert not unknown, unknown
    return {"name": name, "description": description, "params": s}


PRESETS: list[dict] = [
    _preset(
        "Cartographic", "Clean technical map inspired by the standard OpenStreetMap style",
        frame__style="line", scalebar__show=True, compass__style="arrow",
    ),
    _preset(
        # Fully transparent fills (alpha 00) switch area classes off without disabling their data;
        # thin white outlines plus hatch/dot patterns carry the drafting look.
        "Blueprint", "Technical drawing on cyanotype paper with a coordinate frame and title block",
        background="#1c4f86", land="#1f5590", line_scale=0.8,
        water__fill="#17426f", water__stroke="#d8e8ffb0", water__stroke_width=0.8, water__pattern="hatch",
        water__pattern_color="#cfe2ff38", water__pattern_spacing=4.0, waterways__color="#cfe2ff90",
        waterways__width=1.2,
        **{f"areas__{k}": "#00000000" for k in ("residential", "commercial", "industrial", "parking",
                                                   "farmland", "sand", "pier", "pedestrian")},
        areas__parks="#ffffff12", areas__forest="#ffffff18", areas__grass="#ffffff0d", areas__wetland="#ffffff10",
        areas__cemetery="#ffffff10", areas__sports="#ffffff10", areas__stroke="#d8e8ff70", areas__stroke_width=0.5,
        areas__green_pattern="dots", areas__pattern_color="#d8e8ff40", areas__pattern_spacing=7.0,
        buildings__fill="#ffffff14", buildings__stroke="#e8f1ffd0", buildings__stroke_width=0.6,
        roads__major="#ffffff", roads__medium="#f0f6ff", roads__minor="#dfeaff", roads__service="#c9daf5",
        roads__path="#c9daf5a0", roads__track="#c9daf5a0", roads__casing=False,
        roads__width_major=3.4, roads__width_medium=2.6, roads__width_minor=1.7, roads__width_service=0.9,
        roads__width_path=0.5, roads__tunnel_alpha=0.3,
        rail__color="#ffffffc0", rail__style="ties", rail__width=1.0, rail__tram_color="#ffffff90",
        rail__tram_width=0.6,
        labels__font="JetBrains Mono", labels__color="#ffffff", labels__halo="#1f5590d0", labels__halo_width=2.0,
        labels__size=8.0, labels__water_color="#d8e8ff",
        fx__paper=0.35, fx__grain=0.15, fx__vignette=0.25, fx__vignette_color="#06203f",
        frame__style="blueprint", frame__color="#e8f1ff", frame__width=1.2, frame__margin=0.05,
        title__position="block", title__font="JetBrains Mono", title__color="#ffffff", title__size=26.0,
        title__letter_spacing=0.2, title__band_color="#1c4f86",
        grid__show=True, grid__color="#ffffff22", grid__labels=False,
        compass__style="arrow", compass__color="#ffffff", scalebar__show=True, scalebar__color="#ffffff",
    ),
    _preset(
        # Only streets and water: transparent land use and parks make the street network the motif.
        "Noir Poster", "Minimal black poster with white streets and a letter-spaced title",
        background="#0e0e10", land="#0e0e10", line_scale=1.0,
        water__fill="#1b2430", waterways__color="#1b2430", waterways__width=2.5,
        **{f"areas__{k}": "#00000000" for k in ("parks", "forest", "grass", "farmland", "wetland", "sand",
                                                   "residential", "commercial", "industrial", "cemetery", "sports",
                                                   "parking", "pedestrian")},
        areas__pier="#0e0e10",
        buildings__fill="#1d1d21", buildings__stroke="#00000000",
        roads__major="#ffffff", roads__medium="#f2f2f2", roads__minor="#d9d9d9", roads__service="#9a9a9a",
        roads__path="#6e6e6e", roads__track="#5a5a5a", roads__casing=False, roads__path_dash=False,
        roads__width_major=5.0, roads__width_medium=3.8, roads__width_minor=2.4, roads__width_service=1.2,
        roads__width_path=0.6, rail__color="#8a8a8a", rail__style="solid", rail__width=1.0,
        rail__tram_color="#5e5e5e",
        labels__color="#d0d0d0", labels__halo="#0e0e10c0",
        frame__style="none", frame__margin=0.06,
        title__position="band", title__font="Jost", title__color="#f4f4f4", title__size=62.0,
        title__band_color="#0e0e10", title__letter_spacing=0.55,
    ),
    _preset(
        "Ivory Poster", "Light minimal poster: ink streets on warm ivory paper",
        background="#f4efe4", land="#f4efe4",
        water__fill="#cfd8d6", waterways__color="#cfd8d6", waterways__width=2.5,
        **{f"areas__{k}": "#00000000" for k in ("farmland", "wetland", "sand", "residential", "commercial",
                                                   "industrial", "sports", "parking", "pedestrian")},
        areas__parks="#e3e4d2", areas__forest="#dcdec8", areas__grass="#e6e6d6", areas__cemetery="#e1e2d0",
        areas__pier="#f4efe4",
        buildings__fill="#e7e0d2", buildings__stroke="#00000000",
        roads__major="#1f1f1f", roads__medium="#2c2c2c", roads__minor="#3a3a3a", roads__service="#6f6a62",
        roads__path="#8f897f", roads__track="#a19b90", roads__casing=False, roads__path_dash=False,
        roads__width_major=4.6, roads__width_medium=3.4, roads__width_minor=2.0, roads__width_service=1.0,
        roads__width_path=0.5, rail__color="#5a5a5a", rail__style="solid", rail__width=0.9,
        labels__color="#3a3a3a", labels__halo="#f4efe4d0", fx__paper=0.25,
        frame__style="line", frame__color="#2a2a2a", frame__width=0.8, frame__margin=0.07,
        title__position="band", title__font="Playfair Display", title__color="#1f1f1f", title__size=62.0,
        title__band_color="#f4efe4", title__letter_spacing=0.5, title__uppercase=True,
    ),
    _preset(
        # Fill colors are pigments that are multiplied onto the paper (see fx.watercolor_wash), so the
        # result looks lighter and more granular than the hex values suggest. Roads in near-paper white
        # imitate masking fluid.
        "Watercolor", "Soft watercolor washes on cold-press paper with a light ink linework",
        background="#f7f2e6", land="#f3ead6", line_scale=0.9,
        water__fill="#6fa8c9", waterways__color="#7fb3cf", waterways__width=2.6,
        areas__parks="#9cc27a", areas__forest="#6f9e5c", areas__grass="#b3cf8c", areas__farmland="#e4d69a",
        areas__wetland="#9ab886", areas__sand="#ead39a", areas__residential="#e8c9a8", areas__commercial="#e7b5a0",
        areas__industrial="#cbb8c8", areas__cemetery="#93b38a", areas__sports="#a9cf8f", areas__parking="#00000000",
        areas__pier="#e8dcc0", areas__pedestrian="#e9d2b6",
        buildings__fill="#d9a184", buildings__stroke="#00000000",
        buildings__palette="#d9a184,#e2b48f,#cf8f78,#e6c29a,#c98d7a", buildings__palette_mix=1.0,
        roads__major="#fbf8f0", roads__medium="#fbf8f0", roads__minor="#faf5ea", roads__service="#f6efe0",
        roads__path="#8e7f6aa0", roads__track="#8e7f6a80", roads__casing=True, roads__casing_color="#6b5a4a70",
        roads__casing_width=0.5, roads__path_dash=False,
        roads__width_major=4.4, roads__width_medium=3.4, roads__width_minor=2.4, roads__width_service=1.3,
        roads__width_path=0.5, rail__color="#6b5a4a90", rail__style="ties", rail__width=1.0,
        labels__font="Pinyon Script", labels__color="#4a3b2e", labels__halo="#f7f2e6a0", labels__size=12.0,
        labels__water_color="#2f5f7f", labels__uppercase_places=False,
        fx__wobble=0.6, fx__watercolor=1.0, fx__watercolor_edge=0.6, fx__watercolor_bleed=5.0,
        fx__paper=0.8, fx__grain=0.05, fx__vignette=0.15, fx__vignette_color="#8a6a40",
        frame__style="none", frame__margin=0.04,
        title__position="overlay", title__font="Pinyon Script", title__color="#4a3b2e", title__size=70.0,
        title__letter_spacing=0.05, title__uppercase=False, title__band_color="#f7f2e6",
    ),
    _preset(
        # Engraving recipe: muted fills, ink outlines, hatched buildings, tree symbols, waterlines,
        # then aging in the finishing pass (paper, stains, vignette, sepia).
        "Vintage", "Antique engraved map: sepia paper, waterlines, hatched blocks, cartouche and compass rose",
        background="#efe2c4", land="#efe0bd", line_scale=0.9,
        water__fill="#cfd6c0", water__stroke="#5b4a3a", water__stroke_width=0.9,
        water__waterlines=8, water__waterline_spacing=4.0, water__waterline_color="#4a5a55c8",
        waterways__color="#b8c4ad", waterways__width=2.0,
        areas__parks="#d8d6a8", areas__forest="#c9c895", areas__grass="#dedcb0", areas__farmland="#e9dcb4",
        areas__wetland="#cfcf9e", areas__sand="#ecd9a8", areas__residential="#00000000",
        areas__commercial="#00000000", areas__industrial="#00000000", areas__cemetery="#cfcca0",
        areas__sports="#dcd8aa", areas__parking="#00000000", areas__pier="#e6d6b0", areas__pedestrian="#e8d7b2",
        areas__stroke="#6b5a4a90", areas__stroke_width=0.5, areas__green_pattern="trees",
        areas__pattern_color="#5d6b3fb0", areas__pattern_spacing=9.0,
        buildings__fill="#c99c7a", buildings__stroke="#4a3626", buildings__stroke_width=0.6,
        buildings__pattern="hatch", buildings__pattern_color="#4a362670", buildings__pattern_spacing=2.6,
        roads__major="#f2e3c2", roads__medium="#f2e3c2", roads__minor="#f2e3c2", roads__service="#efdfbd",
        roads__path="#5b4a3a90", roads__track="#5b4a3a70", roads__casing=True, roads__casing_color="#3e2f22",
        roads__casing_width=0.7, roads__path_dash=True,
        roads__width_major=5.2, roads__width_medium=4.2, roads__width_minor=3.0, roads__width_service=1.6,
        roads__width_path=0.5, rail__color="#3e2f22", rail__style="dashed", rail__dash_color="#efe0bd",
        rail__width=1.8, rail__tram_color="#3e2f22a0",
        labels__font="Libre Baskerville", labels__color="#3a2a1c", labels__halo="#efe0bdc0", labels__size=8.4,
        labels__water_color="#3e5050", labels__letter_spacing=0.25,
        fx__wobble=0.35, fx__paper=0.9, fx__grain=0.12, fx__stains=0.55, fx__vignette=0.55,
        fx__vignette_color="#5a3a1a", fx__sepia=0.35, fx__saturation=0.85,
        frame__style="ticks", frame__color="#3a2a1c", frame__width=1.4, frame__margin=0.05,
        title__position="cartouche", title__font="Libre Baskerville", title__color="#3a2a1c", title__size=36.8,
        title__letter_spacing=0.18, title__band_color="#efe2c4", title__subtitle="{dms}",
        grid__show=False, compass__style="rose", compass__color="#3a2a1c", scalebar__show=True,
        scalebar__color="#3a2a1c",
    ),
    _preset(
        # Low-alpha strokes drawn three times with different jitter build up like pencil lines.
        "Pencil Sketch", "Graphite drawing with jittery multi-pass strokes and cross-hatching",
        background="#fbfaf6", land="#fbfaf6", line_scale=0.9,
        water__fill="#e6eaec", water__stroke="#55555580", water__stroke_width=0.6, water__pattern="hatch",
        water__pattern_color="#60666b60", water__pattern_spacing=3.5, waterways__color="#60666b90",
        waterways__width=1.4,
        **{f"areas__{k}": "#00000000" for k in ("residential", "commercial", "industrial", "parking",
                                                   "farmland", "sand", "pier", "pedestrian", "sports")},
        areas__parks="#eef0ea", areas__forest="#e6e9e1", areas__grass="#f0f2ec", areas__wetland="#eceee6",
        areas__cemetery="#eceee6", areas__stroke="#55555570", areas__stroke_width=0.5,
        areas__green_pattern="stipple", areas__pattern_color="#3a3a3a70", areas__pattern_spacing=5.0,
        buildings__fill="#f4f3ef", buildings__stroke="#2b2b2bb0", buildings__stroke_width=0.55,
        buildings__pattern="crosshatch", buildings__pattern_color="#2b2b2b50", buildings__pattern_spacing=2.4,
        roads__major="#2b2b2bd0", roads__medium="#2b2b2bc0", roads__minor="#2b2b2bb0",
        roads__service="#2b2b2b90", roads__path="#2b2b2b70", roads__track="#2b2b2b60", roads__casing=False,
        roads__path_dash=True, roads__width_major=1.6, roads__width_medium=1.3, roads__width_minor=1.0,
        roads__width_service=0.7, roads__width_path=0.45, rail__color="#2b2b2bb0", rail__style="ties",
        rail__width=0.9, rail__tram_color="#2b2b2b90", rail__tram_width=0.6,
        labels__font="Kalam", labels__color="#2b2b2b", labels__halo="#fbfaf6c0", labels__size=11.0,
        labels__water_color="#3b4a55", labels__uppercase_places=False,
        fx__wobble=0.9, fx__sketch_passes=3, fx__paper=0.55, fx__grain=0.18, fx__vignette=0.12,
        fx__vignette_color="#555555", fx__saturation=0.2,
        frame__style="line", frame__color="#2b2b2bb0", frame__width=0.9, frame__margin=0.04,
        title__position="band", title__font="Kalam", title__color="#2b2b2b", title__size=52.0,
        title__letter_spacing=0.08, title__uppercase=False, title__band_color="#fbfaf6",
    ),
    _preset(
        # The glow blends additively (kPlus), which needs a dark background to read as light.
        "Neon Night", "Synthwave city: glowing magenta and cyan streets on a deep night background",
        background="#07050f", land="#0b0918", line_scale=0.9,
        water__fill="#120f33", water__stroke="#3cf2ff60", water__stroke_width=0.6, waterways__color="#1b1a4a",
        waterways__width=2.0,
        **{f"areas__{k}": "#00000000" for k in ("residential", "commercial", "industrial", "parking",
                                                   "farmland", "sand", "pier", "pedestrian", "sports", "cemetery")},
        areas__parks="#0d1f1d", areas__forest="#0c1c1a", areas__grass="#0e1f1c", areas__wetland="#0d1c1a",
        buildings__fill="#15112a", buildings__stroke="#5b3fd680", buildings__stroke_width=0.4,
        roads__major="#ff3cac", roads__medium="#ff7ad9", roads__minor="#3cf2ff", roads__service="#2aa7c9",
        roads__path="#4b57a8", roads__track="#3a4580", roads__casing=False, roads__path_dash=False,
        roads__width_major=3.4, roads__width_medium=2.6, roads__width_minor=1.6, roads__width_service=0.9,
        roads__width_path=0.5, roads__glow=0.9, roads__glow_radius=7.0,
        rail__color="#ffb347a0", rail__style="solid", rail__width=0.7, rail__tram_color="#ffb34790",
        points__tree="#2bd9a0a0",
        labels__font="Barlow Condensed", labels__color="#e9e3ff", labels__halo="#07050fd0",
        labels__water_color="#7c8cff",
        fx__grain=0.12, fx__vignette=0.5, fx__vignette_color="#000000", fx__saturation=1.15,
        frame__style="none", frame__margin=0.0,
        title__position="overlay", title__font="Barlow Condensed", title__color="#ff7ad9", title__size=64.0,
        title__letter_spacing=0.6, title__band_color="#07050f",
    ),
    _preset(
        "Pastel Blocks", "Playful flat illustration: candy-colored building blocks and soft parks",
        background="#fff8f0", land="#fdf3e7",
        water__fill="#a7d8e8", waterways__color="#a7d8e8", waterways__width=2.6,
        areas__parks="#bfe3b4", areas__forest="#a6d49f", areas__grass="#cdeac0", areas__cemetery="#c3e1b9",
        areas__sports="#d4ecc7", areas__residential="#00000000", areas__commercial="#00000000",
        areas__industrial="#00000000", areas__parking="#00000000", areas__pedestrian="#f7e6d6",
        areas__sand="#f9e3b5", areas__pier="#fdf3e7",
        buildings__fill="#f6c6c6", buildings__stroke="#00000000",
        buildings__palette="#f6c6c6,#ffd6a5,#fdffb6,#caffbf,#9bf6ff,#a0c4ff,#bdb2ff,#ffc6ff",
        buildings__palette_mix=1.0, buildings__shadow=0.5, buildings__shadow_color="#5a3d5c40",
        buildings__shadow_length=1.0,
        roads__major="#ffffff", roads__medium="#ffffff", roads__minor="#ffffff", roads__service="#ffffff",
        roads__path="#e9b8a5", roads__casing=True, roads__casing_color="#ecd9cc", roads__casing_width=0.8,
        roads__width_major=6.0, roads__width_medium=4.8, roads__width_minor=3.4, roads__width_service=1.8,
        rail__color="#b9a3c9", rail__style="solid", rail__width=1.4,
        labels__font="Nunito Sans", labels__color="#6d5a72", labels__halo="#ffffffd0",
        labels__water_color="#3c7d99",
        frame__style="none", frame__margin=0.05,
        title__position="band", title__font="Nunito Sans", title__color="#6d5a72", title__size=54.0,
        title__letter_spacing=0.4, title__band_color="#fff8f0",
    ),
]

PRESET_BY_NAME = {p["name"]: p for p in PRESETS}


def resolve(params: dict | None) -> dict:
    """Full parameter dict: schema defaults overlaid with `params`."""
    # Unknown keys (e.g. written by a newer version) are ignored, missing keys get defaults.
    s = dict(DEFAULTS)
    if params:
        for k, v in params.items():
            if k in s:
                s[k] = v
    return s


# Styles saved with 0.2.0 or earlier name macOS fonts. When such a project or user style is loaded,
# its fonts become the bundled look-alikes (render/typefaces.py), with a size factor where the
# look-alike runs larger (Libre Baskerville is about 28 % wider than Baskerville). Fonts picked
# later stay as chosen.
LEGACY_FONTS: dict[str, tuple[str, float]] = {
    "Helvetica Neue": ("Inter", 1.0), "Futura": ("Jost", 1.0), "Menlo": ("JetBrains Mono", 1.0),
    "Didot": ("Playfair Display", 1.0), "Snell Roundhand": ("Pinyon Script", 1.0),
    "Baskerville": ("Libre Baskerville", 0.8), "Bradley Hand": ("Kalam", 1.0),
    "Avenir Next Condensed": ("Barlow Condensed", 1.0), "Avenir Next": ("Nunito Sans", 1.0),
}
STYLE_FORMAT = 2  # user style files: 2 = bundled fonts (1 or missing: 0.2.0 or earlier)


def migrate_fonts(params: dict) -> dict:
    """Replace the macOS fonts of a style saved with 0.2.0 or earlier (a diff or a full parameter dict)."""
    out = dict(params)
    for font_key, size_key in (("labels.font", "labels.size"), ("title.font", "title.size")):
        new = LEGACY_FONTS.get(out.get(font_key))
        if new:
            out[font_key], factor = new
            if factor != 1.0:
                out[size_key] = round(float(out.get(size_key, DEFAULTS[size_key])) * factor, 1)
    return out


def preset_params(name: str) -> dict:
    """Full parameter dict of a built-in preset (falls back to the first preset)."""
    p = PRESET_BY_NAME.get(name) or PRESETS[0]
    return resolve(p["params"])


# =============================================================================================== user styles
def load_user_styles(folder: Path) -> list[dict]:
    """User styles saved with 'Save style as…'; unreadable files are skipped."""
    out = []
    try:
        files = sorted(folder.glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            d = json.loads(f.read_text())
            if "params" in d and "name" in d:
                if d.get("format", 1) < STYLE_FORMAT:
                    d["params"] = migrate_fonts(d["params"])
                d["path"] = str(f)
                out.append(d)
        except (OSError, ValueError):
            continue
    return out


def save_user_style(folder: Path, name: str, params: dict, description: str = "") -> Path:
    """Save only the differences from the defaults (forward compatible, like projects)."""
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip() or "style"
    path = folder / f"{safe}.json"
    diff = {k: v for k, v in params.items() if k in DEFAULTS and DEFAULTS[k] != v}
    path.write_text(json.dumps({"format": STYLE_FORMAT, "name": name, "description": description,
                                "params": diff}, indent=2))
    return path


# =============================================================================================== colors
def parse_color(c) -> tuple[float, float, float, float]:
    """'#rgb', '#rrggbb' or '#rrggbbaa' -> floats 0..1 (r, g, b, a)."""
    if isinstance(c, (tuple, list)):
        t = tuple(float(x) for x in c) + (1.0,) * (4 - len(c))
        return t[:4]  # type: ignore[return-value]
    s = str(c).strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) == 6:
        s += "ff"
    try:
        v = int(s, 16)
    except ValueError:
        return (1.0, 0.0, 1.0, 1.0)
    return ((v >> 24) & 255) / 255, ((v >> 16) & 255) / 255, ((v >> 8) & 255) / 255, (v & 255) / 255


def to_hex(rgba) -> str:
    """Inverse of parse_color(); the alpha byte is omitted when opaque."""
    r, g, b, a = (max(0, min(255, int(round(x * 255)))) for x in rgba)
    return f"#{r:02x}{g:02x}{b:02x}" + ("" if a == 255 else f"{a:02x}")


def deepcopy_style(s: dict) -> dict:
    return copy.deepcopy(s)
