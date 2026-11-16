"""Geographic helpers: Web Mercator projection and the region -> pixel frame mapping."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

EARTH_R = 6378137.0  # WGS84 semi-major axis, the sphere radius of Web Mercator (EPSG:3857)
MAX_LAT = 85.05112878  # latitude where the Mercator square ends (y = ±πR)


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


@dataclass
class Region:
    """A map region: a center and a ground width. The height follows the output aspect."""
    center_lat: float = 50.0870
    center_lon: float = 14.4180
    width_km: float = 2.5
    name: str = "Prague"
    # The name is the map's default title. Automatic names follow the region (place lookup when it
    # moves); a name the user typed stays fixed. Files without this key load as automatic.
    name_auto: bool = True

    def to_dict(self) -> dict:
        return {"center_lat": self.center_lat, "center_lon": self.center_lon,
                "width_km": self.width_km, "name": self.name, "name_auto": self.name_auto}

    @classmethod
    def from_dict(cls, d: dict) -> "Region":
        r = cls()
        for k in ("center_lat", "center_lon", "width_km", "name", "name_auto"):
            if k in d:
                setattr(r, k, type(getattr(r, k))(d[k]))
        return r

    def bbox(self, aspect_h_over_w: float) -> tuple[float, float, float, float]:
        """(south, west, north, east) for a map with the given aspect ratio."""
        # A virtual 1000 px wide frame: only the aspect ratio matters for the bbox.
        f = MapFrame(self, 1000, max(1, int(round(1000 * aspect_h_over_w))))
        return f.bbox()


class MapFrame:
    """Maps lon/lat onto a pixel rectangle (x0, y0, w, h) inside an image."""
    # Mercator stretches distances by k = 1/cos(lat), so a ground width of W km spans W·k Mercator
    # kilometers at the center latitude. Using the center's factor for the whole map is accurate
    # enough for city-sized regions; only the scale bar depends on it.

    def __init__(self, region: Region, w: float, h: float, x0: float = 0.0, y0: float = 0.0):
        self.region = region
        self.w, self.h, self.ox, self.oy = float(w), float(h), float(x0), float(y0)
        lat = max(-MAX_LAT, min(MAX_LAT, region.center_lat))
        self.k = 1.0 / math.cos(math.radians(lat))  # mercator scale factor at center
        merc_w = max(1e-3, region.width_km) * 1000.0 * self.k
        self.s = self.w / merc_w  # px per mercator meter
        cx, cy = merc(region.center_lon, lat)
        self.mx0 = float(cx) - merc_w / 2
        self.my0 = float(cy) + (self.h / self.s) / 2  # top edge in Mercator y (north up)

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
        out = np.empty((len(lonlat), 2), np.float64)
        out[:, 0] = (x - self.mx0) * self.s + self.ox
        out[:, 1] = (self.my0 - y) * self.s + self.oy
        return out.astype(np.float32)

    def project_one(self, lon: float, lat: float) -> tuple[float, float]:
        p = self.project(np.array([[lon, lat]]))
        return float(p[0, 0]), float(p[0, 1])

    def unproject(self, px: float, py: float) -> tuple[float, float]:
        mx = (px - self.ox) / self.s + self.mx0
        my = self.my0 - (py - self.oy) / self.s
        lon, lat = unmerc(mx, my)
        return float(lon), float(lat)

    def bbox(self) -> tuple[float, float, float, float]:
        lon_w, lat_n = self.unproject(self.ox, self.oy)
        lon_e, lat_s = self.unproject(self.ox + self.w, self.oy + self.h)
        return lat_s, lon_w, lat_n, lon_e


def expand_bbox(bbox, frac: float = 0.08, snap: float = 0.002):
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
