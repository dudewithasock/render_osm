"""Optional DuckDB index for local .osm.pbf files: built once per file, then any area in about a second.

A PBF file has no spatial index, so the pyosmium scan (osm/pbf.py) reads the whole file for every
new area (~35 s for the 225 MB Köln district). With the setting *DuckDB index* (Cache panel), the
file is instead imported once into a DuckDB database: DuckDB's spatial extension reads PBF on all
cores (~6 s for that file) and the database takes about twice the file's size. Each area is then a
few SQL queries (~1 s), and the result is written as the same per-group cache files as the scan,
so everything downstream is identical.

Requires the optional `duckdb` package. Its spatial extension is downloaded once (~80 MB, into the
app's cache folder, not ~/.duckdb), so the first index needs internet; queries afterwards do not.
"""
from __future__ import annotations

import importlib.util
import os
import time
from collections.abc import Callable
from pathlib import Path

from config import PBF_INDEX_DIR

from .layers import ALL_GROUPS, matches_group
from .pbf import TAG_KEYS, write_cache

INDEX_VERSION = 1  # bump when the tables change: old index files are then rebuilt
# Area extracted around the bbox a region needs (fraction per side, outward snap in degrees). An area
# takes about a second with the index, so a modest margin is enough and the cache stays small.
INDEX_AREA_MARGIN, INDEX_AREA_SNAP_DEG = 0.25, 0.005
EXT_DIR = PBF_INDEX_DIR / "extensions"


def available() -> bool:
    """True if the duckdb package is installed (checked without importing it: the GUI and every
    worker process ask, but only the worker that uses the index needs the module)."""
    return importlib.util.find_spec("duckdb") is not None


def index_path(pbf_path: str | Path) -> Path:
    """Index file for a PBF. Its size and modification time are part of the name, so a replaced or
    updated file gets a new index."""
    st = os.stat(pbf_path)
    stem = Path(pbf_path).name.removesuffix(".osm.pbf").removesuffix(".pbf")
    return PBF_INDEX_DIR / f"{stem}-{st.st_size}-{int(st.st_mtime)}.v{INDEX_VERSION}.duckdb"


def index_files() -> list[Path]:
    try:
        return sorted(PBF_INDEX_DIR.glob("*.duckdb"))
    except OSError:
        return []


def _connect(db: Path, read_only: bool = False):
    import duckdb
    con = duckdb.connect(str(db), read_only=read_only)
    con.execute(f"SET extension_directory = '{EXT_DIR.as_posix()}'")
    return con


def ensure_index(pbf_path: str | Path, say: Callable[[str], None] = lambda _m: None) -> Path:
    """Build the index of a PBF file unless it exists. Returns its path."""
    db = index_path(pbf_path)
    if db.exists():
        return db
    PBF_INDEX_DIR.mkdir(parents=True, exist_ok=True)
    stem = db.name.split("-")[0]
    for old in list(PBF_INDEX_DIR.glob(f"{stem}-*")):  # older index of the same file, interrupted builds
        if old != db:
            old.unlink(missing_ok=True)
    tmp = db.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    t0 = time.time()
    con = _connect(tmp)
    try:
        say("Preparing DuckDB (its spatial extension is downloaded once)…")
        try:
            con.execute("INSTALL spatial")
            con.execute("LOAD spatial")
        except Exception as ex:
            raise RuntimeError(f"DuckDB's spatial extension is not available (downloaded once, needs "
                               f"internet): {ex}") from ex
        src = Path(pbf_path).as_posix().replace("'", "''")
        read = f"ST_ReadOSM('{src}')"
        say("Building the DuckDB index (once per file): nodes…")
        # All node coordinates (for way geometry) and, separately, the few tagged nodes (POIs, trees…).
        con.execute(f"CREATE TABLE nodes AS SELECT id, lat, lon FROM {read} WHERE kind = 'node'")
        con.execute(f"CREATE TABLE tagged_nodes AS SELECT id, lat, lon, tags FROM {read} "
                    "WHERE kind = 'node' AND cardinality(tags) > 0")
        say("Building the DuckDB index (once per file): ways and relations…")
        con.execute(f"CREATE TABLE ways AS SELECT id, tags, refs FROM {read} WHERE kind = 'way'")
        con.execute(f"CREATE TABLE rels AS SELECT id, tags, refs, ref_types, ref_roles FROM {read} "
                    "WHERE kind = 'relation' AND tags['type'] = 'multipolygon'")
        say("Building the DuckDB index (once per file): way extents…")
        # The extent of every way, so an area query is a plain range filter (no geometry needed).
        con.execute("CREATE TABLE way_bbox AS SELECT u.id, min(n.lat) AS s, min(n.lon) AS w, "
                    "max(n.lat) AS n, max(n.lon) AS e FROM (SELECT id, unnest(refs) AS ref FROM ways) u "
                    "JOIN nodes n ON n.id = u.ref GROUP BY u.id")
        con.execute("CREATE TABLE meta AS SELECT ? AS source, ? AS version, now() AS built",
                    [str(pbf_path), INDEX_VERSION])
        con.execute("CHECKPOINT")
    finally:
        con.close()
    os.replace(tmp, db)
    for wal in PBF_INDEX_DIR.glob(tmp.name + ".wal"):
        wal.unlink(missing_ok=True)
    say(f"DuckDB index built in {time.time() - t0:.0f}s ({db.stat().st_size / 1e6:.0f} MB)")
    return db


def extract(pbf_path: str | Path, bbox, groups=None, progress: Callable[[str], None] | None = None,
            cancelled: Callable[[], bool] | None = None) -> dict[str, Path]:
    """Like pbf.extract(), but answered from the DuckDB index (built first if needed)."""
    if not available():
        raise RuntimeError("duckdb is not installed (pip install duckdb)")
    say = progress or (lambda _m: None)
    groups = list(groups or ALL_GROUPS)
    db = ensure_index(pbf_path, say)
    t0 = time.time()
    s, w, n, e = bbox
    con = _connect(db, read_only=True)
    try:
        say("Querying the DuckDB index…")
        # Rows come back in parallel, in no particular order. Everything is sorted by id, the order of
        # the file (and of the pyosmium scan): the draw order of overlapping features and the seeds
        # of hand-drawn effects then match, and renders are reproducible.
        elements: list[dict] = []
        for nid, lat, lon, tags in con.execute(
                "SELECT id, lat, lon, tags FROM tagged_nodes "
                "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? ORDER BY id", [s, n, w, e]).fetchall():
            el = {"type": "node", "id": nid, "lat": lat, "lon": lon, "tags": tags}
            if any(matches_group(g, el) for g in groups):
                elements.append(el)
        if cancelled and cancelled():
            raise InterruptedError()
        # Ways whose extent touches the area and that carry a relevant key.
        ways = []
        for wid, tags in con.execute(
                "SELECT w.id, w.tags FROM ways w JOIN way_bbox b USING (id) "
                "WHERE b.n >= ? AND b.s <= ? AND b.e >= ? AND b.w <= ? "
                "AND list_has_any(map_keys(w.tags), ?) ORDER BY w.id", [s, n, w, e, TAG_KEYS]).fetchall():
            el = {"type": "way", "id": wid, "tags": tags}
            if any(matches_group(g, el) for g in groups):
                ways.append(el)
        # Multipolygons with a member way touching the area; all their members are needed to
        # assemble the rings, wherever they are.
        rels = []
        for rid, tags, refs, types, roles in con.execute(
                "SELECT r.id, r.tags, r.refs, r.ref_types, r.ref_roles FROM rels r WHERE r.id IN ("
                "  SELECT m.id FROM (SELECT id, unnest(refs) AS ref, unnest(ref_types) AS t FROM rels) m "
                "  JOIN way_bbox b ON b.id = m.ref "
                "  WHERE m.t = 'way' AND b.n >= ? AND b.s <= ? AND b.e >= ? AND b.w <= ?) ORDER BY r.id",
                [s, n, w, e]).fetchall():
            el = {"type": "relation", "tags": tags}
            if any(matches_group(g, el) for g in groups):
                mem = [(ref, role) for ref, t, role in zip(refs, types, roles, strict=False) if t == "way"]
                rels.append((rid, tags, mem))
        if cancelled and cancelled():
            raise InterruptedError()
        # Coordinates of every needed way in one join (nodes missing from the file are left out).
        need = {el["id"] for el in ways} | {ref for _r, _t, mem in rels for ref, _role in mem}
        say(f"Reading the geometry of {len(need):,} ways…")
        geom: dict[int, list] = {}
        if need:
            for wid, pts in con.execute(
                    "SELECT u.id, list(struct_pack(lat := nd.lat, lon := nd.lon) ORDER BY u.pos) "
                    "FROM (SELECT id, unnest(refs) AS ref, generate_subscripts(refs, 1) AS pos FROM ways "
                    "      WHERE id IN (SELECT unnest(?::BIGINT[]))) u "
                    "JOIN nodes nd ON nd.id = u.ref GROUP BY u.id", [sorted(need)]).fetchall():
                geom[wid] = pts
    finally:
        con.close()
    for el in ways:
        g = geom.get(el["id"])
        if g and len(g) >= 2:
            el["geometry"] = g
            elements.append(el)
    # Relations in Overpass 'out geom' form, as the scan writes them (osm/parse.py reads both alike).
    for rid, tags, mem in rels:
        members = [{"type": "way", "ref": ref, "role": role or "", "geometry": geom[ref]}
                   for ref, role in mem if geom.get(ref)]
        if members:
            elements.append({"type": "relation", "id": rid, "tags": tags, "members": members})
    say("Writing cache…")
    out = write_cache(elements, groups, bbox, f"RenderOSM DuckDB index of {Path(pbf_path).name}")
    say(f"Read {len(elements):,} objects from the DuckDB index in {time.time() - t0:.1f}s")
    return out
