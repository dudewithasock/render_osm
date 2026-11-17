"""Overpass API access with a per-group disk cache.

Downloads are streamed to disk (so progress can be shown) and cached as
``<group>__<s>_<w>_<n>_<e>.json``. A cached file is reused whenever its bbox
contains the requested bbox, so panning inside an already loaded area is free.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable

import requests

from config import OVERPASS_CACHE_DIR, OVERPASS_ENDPOINTS, USER_AGENT
from geo import bbox_area, bbox_contains

from .layers import group_selectors


class FetchCancelled(Exception):
    """Raised when the user cancels; partial files are removed."""
    pass


class FetchError(Exception):
    """All endpoints and retries failed; the message is shown in the GUI."""
    pass


# Version field of OSM/Overpass JSON; the extractors write it into their cache files as well.
OSM_JSON_VERSION = 0.6
# Server-side query timeout (s), declared in the query. Below the server default of 180 s: the server
# admits a query only if its declared limits fit into half of its free resources.
QUERY_TIMEOUT_S = 120
# HTTP timeouts (s): connecting, and waiting for data (must exceed the server-side query time).
CONNECT_TIMEOUT_S, READ_TIMEOUT_S = 15, 300
# Attempts per endpoint, and the backoff for busy servers: 5, 10, 20, 40, 60 s.
RETRIES = 3
BACKOFF_FIRST_S, BACKOFF_MAX_S = 5, 60
# Overpass usage policy: pause at least this long after HTTP 429 (too many requests).
RATE_LIMIT_PAUSE_S = 30
# Pause after a network error (timeout, connection reset) before the next attempt.
NETWORK_ERROR_PAUSE_S = 2
# Responses smaller than this are checked for being an HTML error page sent with HTTP 200.
SNIFF_BYTES = 4096
# plan(): cached pieces more than this many times larger than the request are not used (parsing
# them costs more than a small download).
MAX_PIECE_AREA_RATIO = 40.0


def build_query(groups: str | list[str], bbox, timeout: int = QUERY_TIMEOUT_S) -> str:
    """Overpass QL for one or more groups.

    No [maxsize] is declared (server default 512 MiB) and the timeout is below the 180 s default:
    the server only admits a query if its declared limits fit into half of the remaining
    resources, so modest limits are accepted much more often on a busy server.
    """
    if isinstance(groups, str):
        groups = [groups]
    s, w, n, e = bbox
    b = f"({s:.6f},{w:.6f},{n:.6f},{e:.6f})"
    sels = []
    for g in groups:
        sels += [f"{x}{b};" for x in group_selectors(g)]
    sel = "\n  ".join(sels)
    # One union of all selectors stored in set .a, then printed per element type:
    # nodes with tags, ways as tags + inline geometry (no node id lists: smaller response), and
    # relations with full member geometry (needed to assemble multipolygons). `qt` = quadtile order,
    # which is the fastest output order for the server.
    return (f"[out:json][timeout:{timeout}];\n(\n  {sel}\n)->.a;\n"
            "node.a; out qt;\nway.a; out tags geom qt;\nrel.a; out geom qt;\n")


def _fmt(v: float) -> str:
    """4 decimals (~11 m) are enough to make cache file names unique for snapped bboxes."""
    return f"{v:.4f}"


def cache_path(group: str, bbox) -> Path:
    return OVERPASS_CACHE_DIR / f"{group}__{'_'.join(_fmt(v) for v in bbox)}.json"


def find_cached(group: str, bbox, max_area_ratio: float = 40.0) -> Path | None:
    """Smallest single cached file for `group` whose bbox contains `bbox` (see plan() for pieces)."""
    best, best_area = None, None
    want = bbox_area(bbox)
    try:
        entries = os.listdir(OVERPASS_CACHE_DIR)
    except OSError:
        return None
    prefix = group + "__"
    for name in entries:
        if not (name.startswith(prefix) and name.endswith(".json")):
            continue
        try:
            vals = tuple(float(v) for v in name[len(prefix):-5].split("_"))
        except ValueError:
            continue
        # The bbox is encoded in the file name, so lookups need no index file.
        if len(vals) != 4 or not bbox_contains(vals, bbox):
            continue
        a = bbox_area(vals)
        # Skip much larger files: parsing them for a tiny region would cost more than it saves.
        if want > 0 and a / want > max_area_ratio:
            continue
        if best_area is None or a < best_area:
            best, best_area = OVERPASS_CACHE_DIR / name, a
    return best


# --------------------------------------------------------------------------------------------- coverage
# A region does not need one cached file that contains it: several cached pieces may cover it
# together, and only the uncovered rest is downloaded. Moving a region therefore fetches just the
# newly exposed strips. Features crossing piece borders are returned by both queries; the parser
# de-duplicates them by OSM element id (parse.merge_layers).

def cached_pieces(group: str) -> list[tuple[tuple, Path, float]]:
    """All cache files of a group as (bbox, path, mtime), newest first."""
    try:
        entries = os.listdir(OVERPASS_CACHE_DIR)
    except OSError:
        return []
    prefix = group + "__"
    out = []
    for name in entries:
        if not (name.startswith(prefix) and name.endswith(".json")):
            continue
        try:
            vals = tuple(float(v) for v in name[len(prefix):-5].split("_"))
        except ValueError:
            continue
        if len(vals) == 4:
            path = OVERPASS_CACHE_DIR / name
            try:
                out.append((vals, path, path.stat().st_mtime))
            except OSError:
                continue
    out.sort(key=lambda t: -t[2])
    return out


def _intersect(a, b):
    s, w, n, e = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (s, w, n, e) if n > s and e > w else None


def uncovered(bbox, covers: list[tuple]) -> list[tuple]:
    """Parts of `bbox` not covered by any of the `covers` rectangles, as a few (s, w, n, e) rects.

    The edges of all rectangles split the bbox into a grid of cells; uncovered cells are merged
    into horizontal runs per row, and identical runs of adjacent rows into one rectangle."""
    s, w, n, e = bbox
    ys = sorted({s, n} | {v for c in covers for v in (c[0], c[2]) if s < v < n})
    xs = sorted({w, e} | {v for c in covers for v in (c[1], c[3]) if w < v < e})
    rects, active, prev_y = [], {}, s
    for y0, y1 in zip(ys, ys[1:]):
        cy = (y0 + y1) / 2
        runs, start = [], None
        for x0, x1 in zip(xs, xs[1:]):
            cx = (x0 + x1) / 2
            covered = any(c[0] <= cy <= c[2] and c[1] <= cx <= c[3] for c in covers)
            if not covered:
                start = x0 if start is None else start
                end = x1
            elif start is not None:
                runs.append((start, end))
                start = None
        if start is not None:
            runs.append((start, end))
        for run in list(active):
            if run not in runs:  # run ends: emit the merged rectangle
                rects.append((active.pop(run), run[0], prev_y, run[1]))
        for run in runs:
            active.setdefault(run, y0)
        prev_y = y1
    rects += [(y0, run[0], prev_y, run[1]) for run, y0 in active.items()]
    return [r for r in rects if r[2] - r[0] > 1e-7 and r[3] - r[1] > 1e-7]


# Gaps narrower than this (degrees, ~20 m) inside the region are rounding at piece borders.
_MIN_GAP = 2e-4


def _needed(rect, core) -> bool:
    """Whether a missing rectangle overlaps the region itself, not only the margin around it."""
    i = _intersect(rect, core)
    return i is not None and i[2] - i[0] > _MIN_GAP and i[3] - i[1] > _MIN_GAP


def plan(group: str, bbox, max_area_ratio: float = MAX_PIECE_AREA_RATIO,
         core=None) -> tuple[list[Path], list[tuple]]:
    """Cached files that together cover `bbox` (newest first) and the rectangles still missing.

    Greedy set cover: repeatedly take the cached piece that covers most of the still-missing
    area. Pieces much larger than the request are skipped (parsing them would cost more than a
    small download).

    `core` is the region inside the padded `bbox`. With it, gaps that lie only in the margin do
    not count as missing: the region renders completely without them, and downloading a thin
    strip of margin (e.g. after the map's aspect ratio changed slightly) is not worth a request."""
    want = bbox_area(bbox)
    cands = [(b, p, t) for b, p, t in cached_pieces(group)
             if _intersect(b, bbox) and (want <= 0 or bbox_area(b) / want <= max_area_ratio)]
    chosen: list[tuple] = []
    missing = [tuple(bbox)]

    def gain(c):
        return sum(bbox_area(_intersect(c[0], m) or (0, 0, 0, 0)) for m in missing)

    while missing and cands:
        best = max(cands, key=gain)
        if gain(best) <= want * 1e-6:  # nothing left that a piece covers noticeably
            break
        cands.remove(best)
        chosen.append(best)
        missing = uncovered(bbox, [c[0] for c in chosen])
    chosen.sort(key=lambda c: -c[2])  # newest first: de-duplication keeps the newest version
    if core is not None:
        missing = [m for m in missing if _needed(m, core)]
    return [c[1] for c in chosen], missing


def fetch(query: str, target: Path, endpoint: str | None = None,
          progress: Callable[[int], None] | None = None, status: Callable[[str], None] | None = None,
          cancel: threading.Event | None = None, retries: int = RETRIES) -> Path:
    """POST an Overpass query and stream the response to `target`. Tries fallback endpoints."""
    target.parent.mkdir(parents=True, exist_ok=True)
    endpoints = [endpoint] if endpoint else []
    endpoints += [e for e in OVERPASS_ENDPOINTS if e not in endpoints]
    last_err = "unknown error"
    attempt = 0
    say = status or (lambda _m: None)
    for ep in endpoints:
        host = ep.split("/")[2]
        for _ in range(retries):
            attempt += 1
            if cancel is not None and cancel.is_set():
                raise FetchCancelled()
            # Stream into a temporary file and rename at the end, so a cache file is never half-written.
            tmp = target.with_suffix(f".part{threading.get_ident()}")
            try:
                say(f"Waiting for {host}…")
                with requests.post(ep, data={"data": query}, stream=True,
                                   timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S),
                                   headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}) as r:
                    if r.status_code in (429, 502, 503, 504):  # busy: back off and retry
                        wait = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** min(attempt - 1, 4))
                        if r.status_code == 429:
                            wait = max(RATE_LIMIT_PAUSE_S, wait)
                        last_err = f"{host}: server busy (HTTP {r.status_code})"
                        say(f"{host} busy (HTTP {r.status_code}), retrying in {wait}s")
                        _sleep(wait, cancel)
                        continue
                    if r.status_code != 200:
                        last_err = f"{host}: HTTP {r.status_code} {r.text[:200]}"
                        say(last_err)
                        break  # try next endpoint
                    total = 0
                    say(f"Downloading from {host}")
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1 << 16):
                            if cancel is not None and cancel.is_set():
                                raise FetchCancelled()
                            f.write(chunk)
                            total += len(chunk)
                            if progress:
                                progress(total)
                # Tiny responses are usually HTML error pages served with HTTP 200.
                head = tmp.read_bytes()[:SNIFF_BYTES] if total < SNIFF_BYTES else b""
                if total < SNIFF_BYTES and b'"elements"' not in head:
                    last_err = f"{host}: unexpected response"
                    tmp.unlink(missing_ok=True)
                    break
                if _has_remark_error(tmp):
                    last_err = f"{host}: query failed on the server (area too large or server overloaded)"
                    say(last_err)
                    tmp.unlink(missing_ok=True)
                    break
                os.replace(tmp, target)
                return target
            except FetchCancelled:
                tmp.unlink(missing_ok=True)
                raise
            except requests.RequestException as ex:
                last_err = f"{host}: {type(ex).__name__}"
                say(f"{last_err}, retrying")
                tmp.unlink(missing_ok=True)
                _sleep(NETWORK_ERROR_PAUSE_S, cancel)
    raise FetchError(last_err)


def download(group: str, bbox, endpoint: str | None = None, progress=None, status=None, cancel=None) -> Path:
    """Download a single group into the cache."""
    return fetch(build_query(group, bbox), cache_path(group, bbox), endpoint, progress, status, cancel)


def download_groups(groups: list[str], bbox, endpoint: str | None = None, progress=None, status=None,
                    cancel=None) -> dict[str, Path]:
    """Download several groups with ONE Overpass request and split the result into per-group cache files."""
    if len(groups) == 1:
        return {groups[0]: download(groups[0], bbox, endpoint, progress, status, cancel)}
    # One request means one wait in the server queue instead of one per group.
    combined = OVERPASS_CACHE_DIR / f"combined__{'_'.join(_fmt(v) for v in bbox)}.json"
    fetch(build_query(groups, bbox), combined, endpoint, progress, status, cancel)
    if status:
        status("Splitting download into layers")
    # Imported lazily to keep module import light (parse pulls in numpy).
    from .layers import matches_group
    from .parse import load_json
    data = load_json(combined)
    els = data.get("elements", [])
    out = {}
    for g in groups:
        sub = [el for el in els if matches_group(g, el)]
        path = cache_path(g, bbox)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": data.get("version"), "osm3s": data.get("osm3s"), "elements": sub},
                                  separators=(",", ":")))
        os.replace(tmp, path)
        out[g] = path
    combined.unlink(missing_ok=True)
    return out


def _has_remark_error(path: Path) -> bool:
    """Overpass reports runtime errors in a 'remark' field at the end of the JSON."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, path.stat().st_size - 2048))
            tail = f.read()
        return b'"remark"' in tail and (b"runtime error" in tail or b"Timeout" in tail)
    except OSError:
        return False


def _sleep(sec: float, cancel: threading.Event | None):
    """Sleep in small steps so a cancel takes effect quickly."""
    end = time.time() + sec
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise FetchCancelled()
        time.sleep(0.1)
