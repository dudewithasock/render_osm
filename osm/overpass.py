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


def build_query(groups: str | list[str], bbox, timeout: int = 120) -> str:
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
    """Smallest cached file for `group` whose bbox contains `bbox`."""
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


def fetch(query: str, target: Path, endpoint: str | None = None,
          progress: Callable[[int], None] | None = None, status: Callable[[str], None] | None = None,
          cancel: threading.Event | None = None, retries: int = 3) -> Path:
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
                # timeout=(connect, read): the read timeout must exceed the server-side query time.
                with requests.post(ep, data={"data": query}, stream=True, timeout=(15, 300),
                                   headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}) as r:
                    if r.status_code in (429, 502, 503, 504):  # busy: back off and retry
                        wait = min(60, 5 * 2 ** min(attempt - 1, 4))  # exponential backoff
                        if r.status_code == 429:
                            wait = max(30, wait)  # usage policy: pause 30 s after a 429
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
                head = tmp.read_bytes()[:4096] if total < 4096 else b""
                if total < 4096 and b'"elements"' not in head:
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
                _sleep(2, cancel)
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
