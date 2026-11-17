"""Local .osm.pbf extracts (e.g. from download.geofabrik.de) as an offline alternative to Overpass.

The extractor scans the PBF once for a (generously padded) bbox and writes the same
per-group cache files that the Overpass downloader produces, so everything downstream
(parsing, rendering, projects) is identical. Nearby regions are then served from the cache.

Requires the optional `osmium` package (pyosmium).
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Callable

from geo import KM_PER_DEG, MAX_LAT

from .layers import ALL_GROUPS, matches_group
from .overpass import OSM_JSON_VERSION, cache_path
from .parse import assemble_rings  # noqa: F401  (kept for API symmetry / tests)

try:
    import osmium  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    osmium = None

# Extraction area around the bbox a region needs: grown by this fraction of its size per side and
# snapped outward to this grid (degrees). A scan reads the whole file whatever the area, so it takes
# a generous one: nearby regions and other layers are then served from the cache.
SCAN_AREA_MARGIN, SCAN_AREA_SNAP_DEG = 0.6, 0.01
# Integer coordinates of pyosmium (NodeRef.x/.y) are degrees × 10^7.
COORD_SCALE = 10_000_000
# Way area test, as ground distances (converted to degrees per area, see extract()):
# tolerance for a curved way that bends into the area between two sampled nodes ...
WAY_TOLERANCE_KM = 0.5
# ... and the quick reject: a way of up to SHORT_WAY_NODES nodes (three quarters of all ways) with
# both ends this far beyond the same side of the area cannot reach it. In the Köln district file
# 99.99 % of these ways are under 1.2 km long and the longest is 11.7 km.
SHORT_WAY_NODES = 8
SHORT_WAY_REJECT_KM = 10.0
# Longer ways: at least every this-many-th node is sampled (few ways are long: 63 k of 3.6 M have
# more than 32 nodes, so dense sampling costs little).
LONG_WAY_SAMPLE_STEP = 4
# Cancellation and progress are checked every this many ways (per-way overhead matters at millions);
# progress messages at most every this many seconds.
CHECK_EVERY_WAYS = 200_000
PROGRESS_INTERVAL_S = 0.5

# Every key used by a group selector. pyosmium's KeyFilter uses them to drop irrelevant objects
# in C++ before they reach Python, which is what makes scanning a large file feasible.
TAG_KEYS = ["natural", "waterway", "landuse", "leisure", "amenity", "man_made", "building", "highway",
            "railway", "place", "shop", "tourism", "historic", "traffic_sign", "water"]


def available() -> bool:
    """True if pyosmium is installed (the PBF data source is optional)."""
    return osmium is not None


def coverage(path: str | Path) -> tuple[float, float, float, float] | None:
    """(south, west, north, east) from the PBF header, or None."""
    if osmium is None:
        return None
    try:
        # Reading only the header is instant; Geofabrik extracts declare their bbox there.
        r = osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING)
        b = r.header().box()
        r.close()
        if not b.valid():
            return None
        return (b.bottom_left.lat, b.bottom_left.lon, b.top_right.lat, b.top_right.lon)
    except Exception:  # noqa: BLE001
        return None


def covers(path: str | Path, bbox) -> bool:
    """True if the file's header bbox contains `bbox` completely."""
    c = coverage(path)
    return c is not None and c[0] <= bbox[0] and c[1] <= bbox[1] and c[2] >= bbox[2] and c[3] >= bbox[3]


def extract(path: str | Path, bbox, groups: list[str] | None = None,
            progress: Callable[[str], None] | None = None,
            cancelled: Callable[[], bool] | None = None) -> dict[str, Path]:
    """Extract `bbox` (s, w, n, e) from a PBF into per-group cache files. Returns {group: path}."""
    if osmium is None:
        raise RuntimeError("pyosmium is not installed (pip install osmium)")
    groups = list(groups or ALL_GROUPS)
    s, w, n, e = bbox
    say = progress or (lambda _m: None)
    t0 = time.time()

    # Margins are ground distances, converted to degrees for this area: a degree of longitude
    # shrinks with cos(latitude) (51°: 70 km, 70°: 38 km), so fixed degree margins would shrink
    # toward the poles. The pole-ward edge has the fewest km per degree, so the margins are at least
    # as wide as stated everywhere in the area.
    km_lat = KM_PER_DEG
    km_lon = max(1e-3, KM_PER_DEG * math.cos(math.radians(min(MAX_LAT, max(abs(s), abs(n))))))

    def grown(km: float) -> tuple[int, int, int, int]:
        """The area grown by `km`, as integer coordinates (degrees × COORD_SCALE): x0, y0, x1, y1."""
        dx, dy = km / km_lon, km / km_lat
        return (round((w - dx) * COORD_SCALE), round((s - dy) * COORD_SCALE),
                round((e + dx) * COORD_SCALE), round((n + dy) * COORD_SCALE))

    def tags_of(o) -> dict:
        return {t.k: t.v for t in o.tags}

    # Relations are stored after ways in a PBF, but pass 2 must already know which (often untagged)
    # ways are members, so relations are read first in a cheap relations-only pass.
    # ---- pass 1: multipolygon relations we care about -> their member way ids
    say("Scanning relations…")
    rels = []
    member_ids: set[int] = set()
    for r in osmium.FileProcessor(str(path), osmium.osm.RELATION).with_filter(osmium.filter.KeyFilter(*TAG_KEYS)):
        tags = tags_of(r)
        if tags.get("type") != "multipolygon":
            continue
        el = {"type": "relation", "tags": tags}
        if not any(matches_group(g, el) for g in groups):
            continue
        mem = [(m.ref, m.role) for m in r.members if m.type == "w"]
        if not mem:
            continue
        rels.append((r.id, tags, mem))
        member_ids.update(ref for ref, _ in mem)
    if cancelled and cancelled():
        raise InterruptedError()

    # ---- pass 2: nodes (tag-filtered in C++) and all ways, with node locations
    say("Scanning nodes and ways…")
    elements: list[dict] = []
    member_geom: dict[int, list] = {}
    # Every way of the file passes through Python here (millions), so the per-way work decides the
    # scan time (measured on a 225 MB file: ~11 s for the bare iteration, ~25 s for the old sampled
    # point test). The area test therefore works on integer coordinates (1e-7 degrees):
    # NodeRef.x/.y avoid creating Location objects, and an invalid location (2^31 - 1) lies outside
    # every box, so no valid() call is needed.
    bx0, by0, bx1, by1 = grown(WAY_TOLERANCE_KM)
    # Quick reject: a long straight way that crosses the area has its ends on opposite sides and is
    # never rejected.
    fx0, fy0, fx1, fy1 = grown(SHORT_WAY_REJECT_KM)
    # Multipolygon members: their exact extent (from the full geometry) against the area.
    mx0, my0, mx1, my1 = (v / COORD_SCALE for v in (bx0, by0, bx1, by1))

    def geometry(nodes) -> list:
        out = []
        for nd in nodes:
            loc = nd.location
            if loc.valid():
                out.append({"lat": loc.lat, "lon": loc.lon})
        return out

    def touches(geom) -> bool:
        """Exact extent of a geometry against the area (plus tolerance)."""
        lats = [p["lat"] for p in geom]
        lons = [p["lon"] for p in geom]
        return bool(geom) and max(lons) >= mx0 and min(lons) <= mx1 and max(lats) >= my0 and min(lats) <= my1

    class Pass2(osmium.SimpleHandler):
        """Callbacks instead of a generator loop: pyosmium dispatches nodes and ways in C++."""

        def __init__(self):
            super().__init__()
            self.count = 0
            self.last_report = time.time()

        def node(self, o):  # only nodes with a relevant key get here (KeyFilter below)
            loc = o.location
            if not loc.valid() or not (w <= loc.lon <= e and s <= loc.lat <= n):
                return
            el = {"type": "node", "id": o.id, "lat": loc.lat, "lon": loc.lon, "tags": tags_of(o)}
            if any(matches_group(g, el) for g in groups):
                elements.append(el)

        def way(self, o):
            self.count += 1
            # Cancellation and progress only now and then: per-way overhead matters at millions.
            if self.count % CHECK_EVERY_WAYS == 0:
                if cancelled and cancelled():
                    raise InterruptedError()
                if time.time() - self.last_report > PROGRESS_INTERVAL_S:
                    say(f"Scanning… {self.count / 1e6:.1f}M ways, {len(elements):,} objects kept "
                        f"({time.time() - t0:.0f}s)")
                    self.last_report = time.time()
            nodes = o.nodes
            nn = len(nodes)
            if nn < 2:
                return
            wid = o.id
            if wid in member_ids:
                # Members are kept wherever they are: whether a relation touches the bbox is only
                # known after all its members have been seen.
                geom = geometry(nodes)
                member_geom[wid] = geom
                if len(o.tags) == 0:
                    return
                el = {"type": "way", "id": wid, "tags": tags_of(o)}
                if any(matches_group(g, el) for g in groups) and touches(geom):
                    el["geometry"] = geom
                    elements.append(el)
                return
            nd = nodes[0]
            x0 = x1 = nd.x
            y0 = y1 = nd.y
            if nn <= SHORT_WAY_NODES:
                nd = nodes[nn - 1]
                xl, yl = nd.x, nd.y
                if (x0 < fx0 and xl < fx0) or (x0 > fx1 and xl > fx1) or \
                        (y0 < fy0 and yl < fy0) or (y0 > fy1 and yl > fy1):
                    return
                idx = (nn >> 1, nn - 1)
            else:
                idx = (*range(LONG_WAY_SAMPLE_STEP, nn, LONG_WAY_SAMPLE_STEP), nn - 1)
            # Bounding box of the sampled nodes against the area (plus tolerance). Comparing boxes
            # instead of looking for a sampled point inside also keeps ways that cross the area
            # between two samples or surround it.
            for i in idx:
                nd = nodes[i]
                x = nd.x
                y = nd.y
                if x < x0:
                    x0 = x
                elif x > x1:
                    x1 = x
                if y < y0:
                    y0 = y
                elif y > y1:
                    y1 = y
            if x1 < bx0 or x0 > bx1 or y1 < by0 or y0 > by1:
                return
            el = {"type": "way", "id": wid, "tags": tags_of(o)}
            if not any(matches_group(g, el) for g in groups):
                return
            el["geometry"] = geometry(nodes)
            elements.append(el)

    # The key filter applies to nodes only: untagged nodes (the vast majority) never reach Python,
    # while ways stay unfiltered because multipolygon members may have no tags. locations=True keeps
    # a node-location index (in C++), so every way node comes with coordinates.
    node_filter = osmium.filter.KeyFilter(*TAG_KEYS).enable_for(osmium.osm.NODE)
    Pass2().apply_file(str(path), locations=True, filters=[node_filter])

    # Relations are emitted in Overpass 'out geom' form, so osm/parse.py handles both sources alike.
    # ---- assemble relations whose members touch the bbox
    say("Assembling multipolygons…")
    for rid, tags, mem in rels:
        members = []
        near = False
        for ref, role in mem:
            g = member_geom.get(ref)
            if not g:
                continue
            near = near or touches(g)
            members.append({"type": "way", "ref": ref, "role": role, "geometry": g})
        if near and members:
            elements.append({"type": "relation", "id": rid, "tags": tags, "members": members})

    say("Writing cache…")
    out = write_cache(elements, groups, bbox, f"RenderOSM pbf extract of {Path(path).name}")
    say(f"Extracted {len(elements):,} objects in {time.time() - t0:.0f}s")
    return out


def write_cache(elements: list[dict], groups, bbox, generator: str) -> dict[str, Path]:
    """Split Overpass-style elements into per-group cache files (also used by osm/duck.py).
    Same file names as Overpass downloads, so the cache planning serves all sources alike."""
    out: dict[str, Path] = {}
    for g in groups:
        sub = [el for el in elements if matches_group(g, el)]
        p = cache_path(g, bbox)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": OSM_JSON_VERSION, "generator": generator, "elements": sub},
                                  separators=(",", ":")))
        os.replace(tmp, p)
        out[g] = p
    return out
