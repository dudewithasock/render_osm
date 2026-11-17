"""Geographic helpers: Web Mercator projection and the region -> pixel frame mapping."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

EARTH_R = 6378137.0  # WGS84 semi-major axis, the sphere radius of Web Mercator (EPSG:3857)
MAX_LAT = 85.05112878  # latitude where the Mercator square ends (y = ±πR)
# Kilometers per degree of latitude (and of longitude at the equator, shrinking with cos(lat)).
KM_PER_DEG = 2 * math.pi * EARTH_R / 360_000.0  # 111.32
# Region width limits (km): below, a map shows a few buildings; above, the data gets too large for
# Overpass and for memory.
MIN_WIDTH_KM, MAX_WIDTH_KM = 0.1, 80.0
# The data loaded for a region: its bbox grown by this fraction per side (features crossing the
# map edge stay complete) and snapped outward to this grid in degrees (small pans give the same
# bbox, so cached downloads are reused).
FETCH_MARGIN = 0.08
FETCH_SNAP_DEG = 0.002
# A rotation smaller than this (degrees) counts as upright: no dashed data box, no angle shown.
UPRIGHT_EPS_DEG = 0.05


def merc(lon, lat):
    """lon/lat degrees -> Web Mercator meters (works on scalars and arrays)."""
    lon = np.asarray(lon, dtype=np.float64)
    lat = np.clip(np.asarray(lat, dtype=np.float64), -MAX_LAT, MAX_LAT)
    # Web Mercator: x is linear in longitude, y = R·ln(tan(π/4 + φ/2)) stretches toward the poles.
    # It is conformal (shapes are preserved locally), which suits map art, and matches OSM tiles.
    x = EARTH_R * np.radians(lon)
    y = EARTH_R * np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))
    return x, y


def unmerc(x, y):
    """Inverse of merc(): Web Mercator meters -> lon/lat degrees."""
    lon = np.degrees(np.asarray(x, dtype=np.float64) / EARTH_R)
    lat = np.degrees(2 * np.arctan(np.exp(np.asarray(y, dtype=np.float64) / EARTH_R)) - np.pi / 2)
    return lon, lat


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance in meters; turns a search result's bbox into a map width."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def normalize_deg(a: float) -> float:
    """Angle in degrees wrapped to (-180, 180]."""
    a = (float(a) + 180.0) % 360.0 - 180.0
    return 180.0 if a == -180.0 else a


@dataclass
class Region:
    """A map region: a center, a ground width and a rotation. The height follows the output aspect."""
    center_lat: float = 50.0870
    center_lon: float = 14.4180
    width_km: float = 2.5
    name: str = "Prague"
    # The name is the map's default title. Automatic names follow the region (place lookup when it
    # moves); a name the user typed stays fixed. Files without this key load as automatic.
    name_auto: bool = True
    # Degrees clockwise by which the region rectangle is turned on the north-up map. The image shows
    # the region upright, so its content (and the compass) appears turned the other way.
    rotation: float = 0.0

    def to_dict(self) -> dict:
        return {"center_lat": self.center_lat, "center_lon": self.center_lon,
                "width_km": self.width_km, "name": self.name, "name_auto": self.name_auto,
                "rotation": self.rotation}

    @classmethod
    def from_dict(cls, d: dict) -> "Region":
        r = cls()
        for k in ("center_lat", "center_lon", "width_km", "name", "name_auto", "rotation"):
            if k in d:
                setattr(r, k, type(getattr(r, k))(d[k]))
        return r

    def bbox(self, aspect_h_over_w: float) -> tuple[float, float, float, float]:
        """(south, west, north, east) around the map with the given aspect ratio. For a rotated
        region this is the axis-aligned box around it: the area whose data has to be loaded."""
        # A virtual 1000 px wide frame: only the aspect ratio matters for the bbox.
        f = MapFrame(self, 1000, max(1, int(round(1000 * aspect_h_over_w))))
        return f.bbox()


class MapFrame:
    """Maps lon/lat onto a pixel rectangle (x0, y0, w, h) inside an image."""
    # Mercator stretches distances by k = 1/cos(lat), so a ground width of W km spans W·k Mercator
    # kilometers at the center latitude. Using the center's factor for the whole map is accurate
    # enough for city-sized regions; only the scale bar depends on it.
    #
    # Rotation turns the frame around its center. Web Mercator is conformal, so a rotation in
    # Mercator space is exact: (dx, dy) are north-up pixel offsets from the center and the image
    # offsets are (u, v) = (cos·dx + sin·dy, -sin·dx + cos·dy).

    def __init__(self, region: Region, w: float, h: float, x0: float = 0.0, y0: float = 0.0):
        self.region = region
        self.w, self.h, self.ox, self.oy = float(w), float(h), float(x0), float(y0)
        lat = max(-MAX_LAT, min(MAX_LAT, region.center_lat))
        self.k = 1.0 / math.cos(math.radians(lat))  # mercator scale factor at center
        merc_w = max(1e-3, region.width_km) * 1000.0 * self.k
        self.s = self.w / merc_w  # px per mercator meter
        cx, cy = merc(region.center_lon, lat)
        self.mcx, self.mcy = float(cx), float(cy)
        self.px_cx, self.px_cy = self.ox + self.w / 2, self.oy + self.h / 2
        self.rotation = normalize_deg(getattr(region, "rotation", 0.0) or 0.0)
        a = math.radians(self.rotation)
        self.cos, self.sin = math.cos(a), math.sin(a)

    @property
    def meters_per_px(self) -> float:
        """Ground meters per pixel at the region center."""
        return 1.0 / (self.s * self.k)

    def project(self, lonlat: np.ndarray) -> np.ndarray:
        """(N,2) lon/lat -> (N,2) float32 pixel coordinates."""
        if len(lonlat) == 0:
            return np.zeros((0, 2), np.float32)
        # float64 math because Mercator values reach ~2e7 m; float32 is plenty for pixels and is what
        # skia consumes. Pixel y grows downward, hence (my0 - y).
        x, y = merc(lonlat[:, 0], lonlat[:, 1])
        dx = (x - self.mcx) * self.s
        dy = (self.mcy - y) * self.s
        out = np.empty((len(lonlat), 2), np.float64)
        if self.rotation:
            out[:, 0] = self.px_cx + self.cos * dx + self.sin * dy
            out[:, 1] = self.px_cy - self.sin * dx + self.cos * dy
        else:
            out[:, 0] = self.px_cx + dx
            out[:, 1] = self.px_cy + dy
        return out.astype(np.float32)

    def project_one(self, lon: float, lat: float) -> tuple[float, float]:
        p = self.project(np.array([[lon, lat]]))
        return float(p[0, 0]), float(p[0, 1])

    def unproject(self, px: float, py: float) -> tuple[float, float]:
        u, v = px - self.px_cx, py - self.px_cy
        dx, dy = self.cos * u - self.sin * v, self.sin * u + self.cos * v
        lon, lat = unmerc(self.mcx + dx / self.s, self.mcy - dy / self.s)
        return float(lon), float(lat)

    def corners(self) -> list[tuple[float, float]]:
        """(lon, lat) of the frame's corners: top-left, top-right, bottom-right, bottom-left."""
        x0, y0, x1, y1 = self.ox, self.oy, self.ox + self.w, self.oy + self.h
        return [self.unproject(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]

    def bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) around the frame (axis-aligned around a rotated frame).
        Mercator keeps lines of constant lon/lat straight, so the corners give the exact box."""
        cs = self.corners()
        lons, lats = [c[0] for c in cs], [c[1] for c in cs]
        return min(lats), min(lons), max(lats), max(lons)


def expand_bbox(bbox, frac: float = FETCH_MARGIN, snap: float = FETCH_SNAP_DEG):
    """Grow a (s, w, n, e) bbox by a fraction and snap outward to a grid (improves cache hits)."""
    s, w, n, e = bbox
    # The margin avoids clipped features at the map edge; snapping makes small pans produce the
    # same bbox, so cached downloads are reused.
    dy, dx = (n - s) * frac, (e - w) * frac
    s, w, n, e = s - dy, w - dx, n + dy, e + dx
    return (math.floor(s / snap) * snap, math.floor(w / snap) * snap,
            math.ceil(n / snap) * snap, math.ceil(e / snap) * snap)


def bbox_contains(outer, inner) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def bbox_area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def format_coord(lat: float, lon: float, decimals: int = 4) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.{decimals}f}° {ns}  ·  {abs(lon):.{decimals}f}° {ew}"


def format_dms(lat: float, lon: float) -> str:
    def dms(v):
        v = abs(v)
        d = int(v)
        m = int((v - d) * 60)
        s = (v - d - m / 60) * 3600
        return f"{d}°{m:02d}′{s:04.1f}″"
    return f"{dms(lat)} {'N' if lat >= 0 else 'S'}   {dms(lon)} {'E' if lon >= 0 else 'W'}"
