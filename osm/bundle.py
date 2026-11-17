"""Project data bundles: a project's OSM data stored in its own folder.

Saving a project writes ``<project>/osm/<group>__<s>_<w>_<n>_<e>.json.gz``: the cached data of every
layer group the project uses, cropped to the project's region and gzip-compressed (same Overpass
JSON format as the cache). Opening a project copies these files back into the cache wherever the
cache does not already cover them, so a project renders offline, after a cache cleanup and on
another machine, without asking Overpass again.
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


def write_bundle(folder: str | Path, files: dict[str, list[str]], bbox) -> int:
    """Write the bundle for `bbox` from the cached `files` ({group: [paths]}); returns its size in bytes."""
    out = Path(folder) / BUNDLE_DIR
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json.gz"):  # the bundle always reflects the latest save
        old.unlink()
    s, w, n, e = bbox
    total = 0
    for group, paths in files.items():
        seen: set = set()
        elements = []
        for p in paths:
            for el in load_json(Path(p)).get("elements", ()):
                key = (el.get("type"), el.get("id"))
                if key in seen:  # pieces overlap at their borders
                    continue
                b = _bounds(el)
                # crop: cache pieces (e.g. padded PBF extracts) can be much larger than the region
                if b is None or b[2] < s or b[0] > n or b[3] < w or b[1] > e:
                    continue
                seen.add(key)
                elements.append(el)
        name = cache_path(group, bbox).name + ".gz"
        tmp = out / (name + ".tmp")
        with gzip.open(tmp, "wt", compresslevel=GZIP_LEVEL, encoding="utf-8") as f:
            json.dump({"version": OSM_JSON_VERSION, "generator": "RenderOSM project data", "elements": elements}, f,
                      separators=(",", ":"))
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
        imported.append(group)
    return imported
