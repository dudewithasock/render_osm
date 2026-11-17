"""Project data bundles: a project's OSM data stored in its own folder.

Saving a project writes ``<project>/osm/<group>__<s>_<w>_<n>_<e>.json.gz``: every cached piece of
every layer group the project uses, cropped to its overlap with the project's region (named after
that overlap, like the cache files) and gzip-compressed (same Overpass JSON format as the cache).
Opening a project copies these files back into the cache wherever the cache does not already cover
them, so a project renders offline, after a cache cleanup and on another machine, without asking
Overpass again.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
from pathlib import Path

from config import OVERPASS_CACHE_DIR

from .overpass import OSM_JSON_VERSION, cache_path, plan
from .parse import load_json

BUNDLE_DIR = "osm"
# gzip level of the bundle files: about 6x smaller than the JSON at a fraction of level 9's time.
GZIP_LEVEL = 6
# A bundle's bbox is the project's fetch bbox, i.e. the region plus geo.FETCH_MARGIN (8 %) per side.
# Shrinking it by this fraction per side gives (a little less than) the region itself: only gaps
# there are worth importing.
CORE_SHRINK = 0.06


def _bounds(el: dict) -> tuple | None:
    """(s, w, n, e) of an Overpass element (node position, way or relation member geometry)."""
    if el.get("type") == "node":
        if "lat" not in el:
            return None
        return el["lat"], el["lon"], el["lat"], el["lon"]
    pts = el.get("geometry") or [p for m in el.get("members", ()) for p in (m.get("geometry") or ())]
    lats = [p["lat"] for p in pts if p]
    lons = [p["lon"] for p in pts if p]
    if not lats:
        return None
    return min(lats), min(lons), max(lats), max(lons)


def _piece_bbox(path) -> tuple | None:
    """(s, w, n, e) encoded in a cache file name: '<group>__<s>_<w>_<n>_<e>.json'."""
    rest = Path(path).name.split("__", 1)[-1].removesuffix(".gz").removesuffix(".json")
    try:
        vals = tuple(float(v) for v in rest.split("_"))
    except ValueError:
        return None
    return vals if len(vals) == 4 else None


def _overlap(a, b) -> tuple | None:
    s, w, n, e = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (s, w, n, e) if n > s and e > w else None


def write_bundle(folder: str | Path, files: dict[str, list[str]], bbox) -> int:
    """Store the region's map data with the project; returns the bundle's size in bytes.

    Every cached piece the region uses ({group: [paths]}) is cropped to its overlap with the
    region's `bbox` and stored under the name of that overlap. A file name states the area its data
    covers (as in the cache), so each file covers exactly the area it claims, also when the cache
    held only part of the region at saving time: after a restore the app still knows what is
    missing and loads it. (One file per group named after the whole bbox would claim data it does
    not have, and a restore would then make the cache look complete.)"""
    out = Path(folder) / BUNDLE_DIR
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json.gz"):  # the bundle always reflects the latest save
        old.unlink()
    total = 0
    for group, paths in files.items():
        for p in paths:  # newest first (overpass.plan): a later piece with the same overlap is skipped
            pb = _piece_bbox(p)
            rect = _overlap(pb, bbox) if pb else None
            if rect is None:
                continue
            name = cache_path(group, rect).name + ".gz"
            if (out / name).exists():
                continue
            s, w, n, e = rect
            elements = []
            for el in load_json(Path(p)).get("elements", ()):
                b = _bounds(el)
                # crop: cache pieces (e.g. padded PBF extracts) can be much larger than the region
                if b is None or b[2] < s or b[0] > n or b[3] < w or b[1] > e:
                    continue
                elements.append(el)
            tmp = out / (name + ".tmp")
            with gzip.open(tmp, "wt", compresslevel=GZIP_LEVEL, encoding="utf-8") as f:
                json.dump({"version": OSM_JSON_VERSION, "generator": "RenderOSM project data",
                           "elements": elements}, f, separators=(",", ":"))
            os.replace(tmp, out / name)
            total += (out / name).stat().st_size
    return total


def bundle_files(folder: str | Path) -> list[Path]:
    return sorted((Path(folder) / BUNDLE_DIR).glob("*.json.gz"))


def import_bundle(folder: str | Path) -> list[str]:
    """Copy a project's bundle into the cache where the cache does not cover it; returns imported groups."""
    imported = []
    for f in bundle_files(folder):
        name = f.name[:-3]  # "<group>__<s>_<w>_<n>_<e>.json"
        group, _, rest = name.partition("__")
        try:
            bbox = tuple(float(v) for v in rest[:-5].split("_"))
        except ValueError:
            continue
        if len(bbox) != 4:
            continue
        # The bundle's bbox includes the load margin (geo.expand_bbox: 8 % per side); only gaps in the
        # region inside it are worth importing (copying tens of MB to fill a margin strip is not).
        dy, dx = (bbox[2] - bbox[0]) * CORE_SHRINK, (bbox[3] - bbox[1]) * CORE_SHRINK
        core = (bbox[0] + dy, bbox[1] + dx, bbox[2] - dy, bbox[3] - dx)
        _, missing = plan(group, bbox, core=core)
        if not missing:
            continue  # the cache already has this area
        OVERPASS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        target = OVERPASS_CACHE_DIR / name
        tmp = target.with_suffix(".import")
        with gzip.open(f, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, target)
        if group not in imported:
            imported.append(group)
    return imported
