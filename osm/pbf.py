"""Local .osm.pbf extracts (e.g. from download.geofabrik.de) as an offline alternative to Overpass.

The extractor scans the PBF once for a (generously padded) bbox and writes the same
per-group cache files that the Overpass downloader produces, so everything downstream
(parsing, rendering, projects) is identical. Nearby regions are then served from the cache.

Requires the optional `osmium` package (pyosmium).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable

from .layers import ALL_GROUPS, matches_group
from .overpass import cache_path
from .parse import assemble_rings  # noqa: F401  (kept for API symmetry / tests)

try:
    import osmium  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    osmium = None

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
    margin = 0.03  # degrees: tolerance for the sampled way test
    # Ways are tested against this slightly larger box because only some of their nodes are sampled.
    S, W, N, E = s - margin, w - margin, n + margin, e + margin
    say = progress or (lambda _m: None)
    t0 = time.time()

    def inside(lon, lat):
        return W <= lon <= E and S <= lat <= N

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
    # The key filter applies to nodes only: untagged nodes (the vast majority) never reach Python,
    # while ways stay unfiltered because multipolygon members may have no tags.
    # with_locations() keeps a node-location index (in C++), so every way node comes with coordinates.
    node_filter = osmium.filter.KeyFilter(*TAG_KEYS).enable_for(osmium.osm.NODE)
    fp = osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY).with_locations().with_filter(node_filter)
    count = 0
    last_report = time.time()
    for o in fp:
        count += 1
        # Check for cancellation and report progress only occasionally: per-object overhead matters at
        # millions of objects.
        if count % 200_000 == 0:
            if cancelled and cancelled():
                raise InterruptedError()
            if time.time() - last_report > 0.5:
                say(f"Scanning… {count / 1e6:.1f}M objects, {len(elements):,} kept ({time.time() - t0:.0f}s)")
                last_report = time.time()
        if o.is_node():
            loc = o.location
            if not loc.valid() or not (w <= loc.lon <= e and s <= loc.lat <= n):
                continue
            tags = tags_of(o)
            el = {"type": "node", "id": o.id, "lat": loc.lat, "lon": loc.lon, "tags": tags}
            if any(matches_group(g, el) for g in groups):
                elements.append(el)
            continue
        # way
        is_member = o.id in member_ids
        if len(o.tags) == 0 and not is_member:
            continue
        nodes = o.nodes
        nn = len(nodes)
        if nn < 2:
            continue
        if not is_member:
            # Building the full coordinate list is the expensive part, so it only happens for ways that pass.
            # A long way crossing the box between two samples could be missed; the margin makes that rare.
            # cheap sampled bbox test: ends + every k-th node
            step = max(1, nn // 8)
            hit = False
            for i in list(range(0, nn, step)) + [nn - 1]:
                loc = nodes[i].location
                if loc.valid() and inside(loc.lon, loc.lat):
                    hit = True
                    break
            if not hit:
                continue
            tags = tags_of(o)
            el = {"type": "way", "id": o.id, "tags": tags}
            if not any(matches_group(g, el) for g in groups):
                continue
        try:
            geom = [{"lat": nd.location.lat, "lon": nd.location.lon} for nd in nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            continue
        if is_member:
            # Members are kept wherever they are: whether a relation touches the bbox is only known after
            # all its members have been seen.
            member_geom[o.id] = geom
            if len(o.tags) == 0:
                continue
            tags = tags_of(o)
            el = {"type": "way", "id": o.id, "tags": tags}
            if not any(matches_group(g, el) for g in groups):
                continue
            if not any(inside(p["lon"], p["lat"]) for p in geom[:: max(1, len(geom) // 16)]):
                continue
        el["geometry"] = geom
        elements.append(el)

    # Relations are emitted in Overpass 'out geom' form, so osm/parse.py handles both sources alike.
    # ---- assemble relations whose members touch the bbox
    say("Assembling multipolygons…")
    for rid, tags, mem in rels:
        members = []
        touches = False
        for ref, role in mem:
            g = member_geom.get(ref)
            if not g:
                continue
            if not touches:
                touches = any(inside(p["lon"], p["lat"]) for p in g[:: max(1, len(g) // 16)])
            members.append({"type": "way", "ref": ref, "role": role, "geometry": g})
        if touches and members:
            elements.append({"type": "relation", "id": rid, "tags": tags, "members": members})

    # ---- split into per-group cache files
    say("Writing cache…")
    out: dict[str, Path] = {}
    for g in groups:
        sub = [el for el in elements if matches_group(g, el)]
        # Same file names as Overpass downloads, so overpass.find_cached() serves both sources.
        p = cache_path(g, bbox)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 0.6, "generator": f"RenderOSM pbf extract of {Path(path).name}",
                                   "elements": sub}, separators=(",", ":")))
        os.replace(tmp, p)
        out[g] = p
    say(f"Extracted {len(elements):,} objects in {time.time() - t0:.0f}s")
    return out
