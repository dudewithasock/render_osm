"""What is in the OSM data cache: downloaded areas, their sizes, and stale files.

Cache file names encode the layer group and the bbox of the download
(``<group>__<s>_<w>_<n>_<e>.json``, parsed copy ``….v<N>.pkl``), so the cache needs no index:
all files with the same bbox belong to one downloaded *area* (one Overpass request, one PBF
extract or one restored project bundle).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import OVERPASS_CACHE_DIR
from geo import haversine_m

from .parse import PARSE_VERSION

_NUM = r"-?\d+(?:\.\d+)?"
_PIECE = re.compile(rf"^(?P<group>[a-z]+)__(?P<bbox>{_NUM}_{_NUM}_{_NUM}_{_NUM})\.(?:json|v(?P<ver>\d+)\.pkl)$")


@dataclass
class CachedArea:
    bbox: tuple                                  # (s, w, n, e)
    groups: dict = field(default_factory=dict)   # group -> bytes (JSON + current parse cache)
    files: list = field(default_factory=list)
    mtime: float = 0.0                           # newest file (≈ download time)

    @property
    def size(self) -> int:
        return sum(self.groups.values())

    @property
    def center(self) -> tuple[float, float]:
        s, w, n, e = self.bbox
        return (s + n) / 2, (w + e) / 2

    @property
    def width_km(self) -> float:
        s, w, n, e = self.bbox
        lat = (s + n) / 2
        return haversine_m(lat, w, lat, e) / 1000.0

    @property
    def height_km(self) -> float:
        s, w, n, e = self.bbox
        return haversine_m(s, w, n, w) / 1000.0


@dataclass
class CacheSummary:
    areas: list                 # CachedArea, newest first
    total_bytes: int
    n_files: int
    stale: list                 # Paths that can always be deleted
    stale_bytes: int
    scanned_at: float


def scan(folder: Path = OVERPASS_CACHE_DIR) -> CacheSummary:
    """One pass over the cache folder (a directory listing plus stat calls: milliseconds)."""
    areas: dict[str, CachedArea] = {}
    stale: list[Path] = []
    total = stale_bytes = n = 0
    try:
        entries = list(os.scandir(folder))
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_file():
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        n += 1
        total += st.st_size
        m = _PIECE.match(entry.name)
        ver = m.group("ver") if m else None
        # Stale: leftovers of interrupted downloads/imports (.part…, .tmp, .import, combined__…) and
        # parse caches written by an older version of the parser (never read again).
        if m is None or m.group("group") == "combined" or (ver is not None and int(ver) != PARSE_VERSION):
            stale.append(Path(entry.path))
            stale_bytes += st.st_size
            continue
        key = m.group("bbox")
        area = areas.get(key)
        if area is None:
            area = areas[key] = CachedArea(tuple(float(v) for v in key.split("_")))
        g = m.group("group")
        area.groups[g] = area.groups.get(g, 0) + st.st_size
        area.files.append(Path(entry.path))
        area.mtime = max(area.mtime, st.st_mtime)
    out = sorted(areas.values(), key=lambda a: -a.mtime)
    return CacheSummary(out, total, n, stale, stale_bytes, time.time())


def dir_size(folder: Path) -> tuple[int, int]:
    """(bytes, files) of a folder tree, e.g. the tile cache (many small files: run it in a thread)."""
    total = count = 0
    for root, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
                count += 1
            except OSError:
                pass
    return total, count


def delete(paths: list[Path]) -> int:
    """Delete files; returns the bytes freed. Missing files are ignored."""
    freed = 0
    for p in paths:
        try:
            freed += p.stat().st_size
            p.unlink()
        except OSError:
            pass
    return freed
