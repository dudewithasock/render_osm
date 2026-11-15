"""Raster effects: procedural noise, paper, watercolor washes, waterlines, patterns, finishing.

All heavy lifting is done with numpy / OpenCV on full-resolution float32 arrays.
Spatial parameters are given in the style's size unit `u` (1/1000 of the short side)
so previews and final renders look alike.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
import skia

from .style import parse_color


# ============================================================================================ noise
def value_noise(h: int, w: int, scale_px: float, rng: np.random.Generator, octaves: int = 4,
                persistence: float = 0.5) -> np.ndarray:
    """Smooth fractal noise in [-1, 1] with feature size ~scale_px (bicubic upsampled lattices)."""
    out = np.zeros((h, w), np.float32)
    amp, total = 1.0, 0.0
    s = max(2.0, scale_px)
    for _ in range(octaves):
        gh, gw = max(2, int(h / s) + 3), max(2, int(w / s) + 3)
        # One octave = a coarse random lattice, enlarged bicubically (smooth, C-speed) and cropped at
        # a random offset. Cheaper than Perlin noise and good enough for paper and pigment textures.
        grid = rng.standard_normal((gh, gw)).astype(np.float32)
        up = cv2.resize(grid, (int(gw * s), int(gh * s)), interpolation=cv2.INTER_CUBIC)
        oy, ox = rng.integers(0, max(1, up.shape[0] - h)), rng.integers(0, max(1, up.shape[1] - w))
        out += amp * up[oy:oy + h, ox:ox + w]
        total += amp
        amp *= persistence  # next octave: half the feature size, `persistence` times the amplitude
        s /= 2.0
        if s < 1.5:
            break
    out /= total
    # Normalized sum is roughly in [-1, 1]; scale slightly and clip the rare outliers.
    return np.clip(out * 0.9, -1.0, 1.0)


def blur(a: np.ndarray, sigma: float) -> np.ndarray:
    if sigma <= 0.05:
        return a
    return cv2.GaussianBlur(a, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)


# ============================================================================================ masks
def render_mask(path: skia.Path | list, W: int, H: int, paint: skia.Paint | None = None) -> np.ndarray:
    """Rasterize path(s) into a float32 coverage mask (H, W) in [0, 1]."""
    info = skia.ImageInfo.Make(W, H, skia.kAlpha_8_ColorType, skia.kPremul_AlphaType)
    # An 8-bit alpha-only surface: anti-aliased coverage at 1/4 of the memory of RGBA.
    surf = skia.Surface.MakeRaster(info)
    c = surf.getCanvas()
    p = paint or skia.Paint(AntiAlias=True, Color=skia.ColorWHITE)
    for pth in (path if isinstance(path, list) else [path]):
        c.drawPath(pth, p)
    arr = surf.makeImageSnapshot().toarray(colorType=skia.kAlpha_8_ColorType)
    return arr.reshape(H, W).astype(np.float32) / 255.0


def premul_image(rgb: tuple, alpha: np.ndarray) -> skia.Image:
    """Solid color with a per-pixel alpha -> skia premultiplied RGBA image."""
    H, W = alpha.shape
    a = np.clip(alpha, 0, 1)
    img = np.empty((H, W, 4), np.uint8)
    for i in range(3):
        # skia images are premultiplied: color channels already scaled by alpha.
        img[..., i] = (a * (rgb[i] * 255.0)).astype(np.uint8)
    img[..., 3] = (a * 255.0).astype(np.uint8)
    return skia.Image.fromarray(img, colorType=skia.kRGBA_8888_ColorType, alphaType=skia.kPremul_AlphaType)


def rgba_image(rgba: np.ndarray) -> skia.Image:
    """float32 (H,W,4) straight-alpha 0..1 -> skia image."""
    a = np.clip(rgba[..., 3:4], 0, 1)
    pm = np.clip(rgba[..., :3], 0, 1) * a
    out = np.concatenate([pm, a], axis=2)
    return skia.Image.fromarray((out * 255 + 0.5).astype(np.uint8), colorType=skia.kRGBA_8888_ColorType,
                                alphaType=skia.kPremul_AlphaType)


# ============================================================================================ watercolor
class WatercolorContext:
    """Shared noise fields so all washes on one sheet use coherent 'paper' behaviour."""

    def __init__(self, W: int, H: int, u: float, seed: int):
        self.W, self.H, self.u = W, H, u
        self.rng = np.random.default_rng(seed)
        # Low-frequency displacement fields (x, y) for wobbly wash edges, a mid-frequency 'blotch'
        # field for uneven pigment, and fine grain. Computed once per render and shared by all washes.
        self.dx = value_noise(H, W, 60 * u, self.rng, octaves=3) * 1.0
        self.dy = value_noise(H, W, 60 * u, self.rng, octaves=3) * 1.0
        self.blotch = value_noise(H, W, 30 * u, self.rng, octaves=4)
        self.fine = value_noise(H, W, 5 * u, self.rng, octaves=2)
        # Identity sampling grid for cv2.remap; displacement is added to it per call.
        xs, ys = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
        self.gx, self.gy = xs, ys

    def displace(self, m: np.ndarray, amp_px: float) -> np.ndarray:
        if amp_px <= 0.1:
            return m
        # remap reads mask(x + dx, y + dy): edges move, interiors stay solid.
        mx = self.gx + self.dx * amp_px
        my = self.gy + self.dy * amp_px
        return cv2.remap(m, mx, my, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def watercolor_wash(wc: WatercolorContext, mask: np.ndarray, color, strength: float, edge: float,
                    bleed: float, layer_seed: int) -> skia.Image | None:
    """Turn a hard coverage mask into a watercolor glaze (to be drawn with kMultiply)."""
    if mask.max() <= 0.01:
        return None
    u = wc.u
    r, g, b, a = parse_color(color)
    if a <= 0.01:
        return None
    rng = np.random.default_rng(layer_seed)
    # shift the shared noise per layer so neighbouring washes do not share the same blotches
    # Shift the shared blotch field per layer, so adjacent washes do not have identical blotches.
    sh = int(rng.integers(0, 997))
    blotch = np.roll(wc.blotch, (sh, sh * 3 % 991), axis=(0, 1))
    # 1) wobble the outline, 2) let it bleed (blur)
    m = wc.displace(mask, bleed * u * 1.2)
    mb = blur(m, max(0.6, bleed * u * 0.6))
    # noisy threshold -> irregular, organic boundary
    # 3) Re-threshold the blurred mask with noise added: where blotch > 0 the wash spreads further,
    # where it is < 0 it recedes. The ×4 contrast keeps a soft but defined edge.
    m2 = np.clip((mb - 0.5 + blotch * 0.18) * 4.0 + 0.5, 0, 1)
    m2 = blur(m2, 0.7 * max(1.0, u))
    # pigment accumulates at the edge of the wet area
    # 4) Edge darkening: pigment collects at the drying edge of a wet wash. m2 minus its blur is
    # positive in a thin band just inside the edge.
    inner = blur(m2, max(1.0, 6 * u))
    rim = np.clip(m2 - inner, 0, 1) * 2.2
    # 5) Pigment density: uneven inside (blotch + fine grain), denser at the rim.
    density = m2 * (0.62 + 0.28 * blotch + 0.10 * wc.fine) + rim * edge * 0.9
    density = np.clip(density * a * strength, 0, 1)
    return premul_image((r, g, b), density)


# ============================================================================================ waterlines
def waterlines(water_mask: np.ndarray, n: int, spacing_px: float, width_px: float, color) -> skia.Image | None:
    """Antique 'waterlining': lines parallel to the shore, fading out towards open water."""
    if n <= 0 or water_mask.max() < 0.5:
        return None
    m = (water_mask > 0.5).astype(np.uint8)
    if m.all():
        return None
    # Distance (px) of every water pixel to the nearest shore pixel; islands and bridge piers
    # produce rings around them automatically.
    d = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
    # Line index k; draw an anti-aliased line wherever the distance is close to a multiple of the
    # spacing, for lines 1..n, fading towards open water.
    k = d / spacing_px
    nearest = np.round(k)
    dist_line = np.abs(k - nearest) * spacing_px
    a = np.clip(width_px * 0.5 + 0.5 - dist_line, 0, 1)
    valid = (nearest >= 1) & (nearest <= n)
    fade = np.clip(1.0 - (nearest - 1) / max(1, n), 0.15, 1.0)
    alpha = a * valid * fade
    r, g, b, aa = parse_color(color)
    return premul_image((r, g, b), alpha * aa)


# ============================================================================================ patterns
# Patterns are small tile images used as repeating shaders: filling a feature with a shader is
# one draw call, instead of drawing and clipping thousands of hatch lines.
def pattern_shader(kind: str, spacing: float, color, width: float, seed: int = 0,
                   angle: float = 45.0) -> list[skia.Shader]:
    """Tileable pattern shaders. Returns a list (crosshatch = two shaders)."""
    spacing = max(1.5, spacing)
    col = skia.Color4f(*parse_color(color)).toColor()
    if kind in ("hatch", "crosshatch"):
        shaders = [_line_tile(spacing, width, col, angle)]
        if kind == "crosshatch":
            shaders.append(_line_tile(spacing * 1.1, width * 0.9, col, -angle))
        return shaders
    if kind == "waves":
        return [_wave_tile(spacing, width, col)]
    if kind == "dots":
        return [_dot_tile(spacing, width, col)]
    if kind == "stipple":
        return [_stipple_tile(spacing, width, col, seed)]
    return []


def _surface(w: int, h: int) -> skia.Surface:
    return skia.Surface.MakeRaster(skia.ImageInfo.MakeN32Premul(max(1, w), max(1, h)))


def _line_tile(spacing, width, col, angle) -> skia.Shader:
    s = max(2, int(round(spacing * 4)))  # supersampled tile, scaled down by the local matrix
    surf = _surface(8, s)
    c = surf.getCanvas()
    p = skia.Paint(AntiAlias=True, Color=col, StrokeWidth=max(0.5, width * 4), Style=skia.Paint.kStroke_Style)
    c.drawLine(-2, s / 2, 10, s / 2, p)
    img = surf.makeImageSnapshot()
    m = skia.Matrix()
    # The tile is drawn at 4× size and scaled down by the shader's local matrix (anti-aliased
    # result); rotating that matrix gives any hatch angle while the tile itself stays seamless.
    m.setScale(0.25, 0.25)
    m.postRotate(angle)
    return img.makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat,
                          skia.SamplingOptions(skia.FilterMode.kLinear), m)


def _wave_tile(spacing, width, col) -> skia.Shader:
    k = 4
    w, h = int(spacing * 3 * k), int(spacing * k)
    surf = _surface(w, h)
    c = surf.getCanvas()
    p = skia.Paint(AntiAlias=True, Color=col, StrokeWidth=max(0.5, width * k), Style=skia.Paint.kStroke_Style)
    path = skia.Path()
    # One sine period per tile width, so tiles join seamlessly.
    amp = h * 0.18
    for i in range(w + 1):
        y = h / 2 + amp * math.sin(i / w * 2 * math.pi)
        (path.moveTo if i == 0 else path.lineTo)(i, y)
    c.drawPath(path, p)
    m = skia.Matrix()
    m.setScale(1 / k, 1 / k)
    return surf.makeImageSnapshot().makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat,
                                               skia.SamplingOptions(skia.FilterMode.kLinear), m)


def _dot_tile(spacing, width, col) -> skia.Shader:
    k = 4
    s = int(spacing * k)
    surf = _surface(s, s)
    c = surf.getCanvas()
    p = skia.Paint(AntiAlias=True, Color=col)
    r = max(0.5, width) * k
    c.drawCircle(s * 0.25, s * 0.25, r, p)
    c.drawCircle(s * 0.75, s * 0.75, r, p)
    m = skia.Matrix()
    m.setScale(1 / k, 1 / k)
    return surf.makeImageSnapshot().makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat,
                                               skia.SamplingOptions(skia.FilterMode.kLinear), m)


def _stipple_tile(spacing, width, col, seed) -> skia.Shader:
    k = 2
    s = int(max(64, spacing * 16) * k)
    surf = _surface(s, s)
    c = surf.getCanvas()
    p = skia.Paint(AntiAlias=True, Color=col)
    rng = np.random.default_rng(seed + 11)
    # Random dots in a large tile: the repeat is hard to spot at this size.
    n = int((s / (spacing * k)) ** 2 * 1.3)
    xy = rng.random((n, 2)) * s
    rr = (0.35 + rng.random(n) * 0.6) * max(0.4, width) * k
    for (x, y), r in zip(xy, rr):
        c.drawCircle(float(x), float(y), float(r), p)
    m = skia.Matrix()
    m.setScale(1 / k, 1 / k)
    return surf.makeImageSnapshot().makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat,
                                               skia.SamplingOptions(skia.FilterMode.kLinear), m)


# ============================================================================================ finishing
def finish(img: np.ndarray, style: dict, u: float, seed: int, bg_rgb) -> np.ndarray:
    """Global post-processing on an RGBA uint8 image (returns a new uint8 array)."""
    paper = float(style.get("fx.paper", 0))
    grain = float(style.get("fx.grain", 0))
    stains = float(style.get("fx.stains", 0))
    vign = float(style.get("fx.vignette", 0))
    sepia = float(style.get("fx.sepia", 0))
    sat = float(style.get("fx.saturation", 1.0))
    # Clean technical styles skip the float conversion entirely.
    if max(paper, grain, stains, vign, sepia) <= 0.001 and abs(sat - 1) < 0.01:
        return img
    H, W = img.shape[:2]
    rng = np.random.default_rng(seed + 101)
    f = img[..., :3].astype(np.float32) / 255.0

    if abs(sat - 1.0) > 0.01:
        # Rec. 601 luma; mixing towards it desaturates, extrapolating away saturates.
        lum = (f @ np.array([0.299, 0.587, 0.114], np.float32))[..., None]
        f = np.clip(lum + (f - lum) * sat, 0, 1)
    if sepia > 0:
        # The classic sepia color matrix.
        m = np.array([[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]], np.float32)
        sep = np.clip(f @ m.T, 0, 1)
        f = f * (1 - sepia) + sep * sepia

    if paper > 0:
        # fine fibrous tooth + mid-scale mottling, applied as a multiply
        # Three scales of paper structure: the 'tooth' (pixel-scale grain), fibers (a few px) and
        # cloudy mottling (~80u). Applied as a multiply so dark ink stays dark.
        tooth = blur(rng.standard_normal((H, W)).astype(np.float32), max(0.5, 0.6 * u))
        tooth /= max(1e-6, float(np.std(tooth)))
        fibers = value_noise(H, W, 3 * u, rng, octaves=2)
        mott = value_noise(H, W, 80 * u, rng, octaves=4)
        shade = 1.0 - paper * (0.035 * np.clip(tooth, -3, 3) + 0.03 * fibers + 0.05 * (mott * 0.5 + 0.5))
        # paper also "lifts" pigment: high frequency brightening on darker pixels
        f = f * shade[..., None]

    if stains > 0:
        n = value_noise(H, W, 140 * u, rng, octaves=4)
        # Stains: the top of a very low-frequency noise field, with a darker rim like dried liquid.
        spots = np.clip((n - 0.35) * 3.0, 0, 1)
        rim = np.clip(spots - blur(spots, 8 * u), 0, 1) * 2.5
        stain_col = np.array([0.55, 0.40, 0.22], np.float32)
        amt = (spots * 0.10 + rim * 0.18) * stains
        f = f * (1 - amt[..., None] * (1 - stain_col))
        # foxing: small brownish dots
        # Foxing: small brown age spots, random positions, softened by a blur.
        cnt = int(W * H / (220 * u) ** 2 * stains * 6)
        if cnt > 0:
            fox = np.zeros((H, W), np.float32)
            ys = rng.integers(0, H, cnt)
            xs = rng.integers(0, W, cnt)
            fox[ys, xs] = rng.random(cnt) * 1.5
            fox = blur(fox, 2.5 * u) * (2.5 * u) ** 2 * 6
            f = f * (1 - np.clip(fox, 0, 0.35)[..., None] * stains * (1 - stain_col))

    if vign > 0:
        yy, xx = np.ogrid[0:H, 0:W]
        nx = (xx - W / 2) / (W / 2)
        ny = (yy - H / 2) / (H / 2)
        r = np.sqrt(nx * nx + ny * ny) / math.sqrt(2)
        # Darkening starts at 45 % of the half-diagonal and grows smoothly towards the corners.
        v = np.clip((r - 0.45) / 0.55, 0, 1) ** 1.6 * vign
        if stains > 0:
            v = v * (0.75 + 0.5 * (value_noise(H, W, 60 * u, rng, octaves=3) * 0.5 + 0.5))
        vc = np.array(parse_color(style.get("fx.vignette_color", "#000000"))[:3], np.float32)
        v = v.astype(np.float32)[..., None]
        f = f * (1 - v) + f * vc * v

    if grain > 0:
        # Film grain: slightly blurred so it reads as grain, not pixel noise.
        g = rng.standard_normal((H, W)).astype(np.float32)
        g = blur(g, max(0.4, 0.5 * u))
        g /= max(1e-6, float(np.std(g)))
        f = f + (g * 0.035 * grain)[..., None]

    out = img.copy()
    out[..., :3] = (np.clip(f, 0, 1) * 255 + 0.5).astype(np.uint8)
    return out
