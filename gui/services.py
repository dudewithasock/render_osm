"""Background services used by the GUI: OSM data loading, place search and map tiles.

Everything here runs in worker threads (network I/O releases the GIL) or, for the CPU
heavy PBF extraction, in a separate process, so the GUI never stalls.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import queue
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import requests

from config import TILE_CACHE_DIR, TILE_SERVERS, USER_AGENT, AppSettings
from geo import bbox_contains, expand_bbox
from osm import overpass, pbf
from osm.layers import ALL_GROUPS, GROUP_LABELS


# ============================================================================================ data
def _pbf_worker(path, bbox, groups, q):  # pragma: no cover - runs in a subprocess
    """Runs in a spawned process: the extraction is Python-heavy and would stall the GUI otherwise."""
    try:
        out = pbf.extract(path, bbox, groups, progress=lambda m: q.put(("msg", m)))
        q.put(("done", {g: str(p) for g, p in out.items()}))
    except Exception as ex:  # noqa: BLE001
        q.put(("error", f"{type(ex).__name__}: {ex}"))


@dataclass
class DataStatus:
    """What the GUI shows about the data loader (written by the worker thread, read each frame)."""
    busy: bool = False
    message: str = "Ready"
    error: str = ""
    source: str = ""
    bytes: int = 0
    started: float = 0.0
    groups: list = field(default_factory=list)


class DataManager:
    """Finds cached data for a bbox and fetches missing groups (Overpass or a local PBF)."""

    def __init__(self, settings: AppSettings, log):
        self.settings = settings
        self.log = log
        self.status = DataStatus()
        self.version = 0  # bumps whenever new data lands in the cache
        # files_for() is called every frame by the panels; listing the cache folder each time is wasteful,
        # so results are memoized for a few seconds (and invalidated by `version`).
        self._memo: dict = {}
        self._want: tuple | None = None
        self._cv = threading.Condition()
        self._cancel = threading.Event()
        self._proc: mp.Process | None = None
        threading.Thread(target=self._loop, name="data-loader", daemon=True).start()

    # ------------------------------------------------------------------ queries (GUI thread)
    def files_for(self, bbox, groups) -> tuple[dict[str, str], list[str]]:
        """Cached files for each group ({group: path}) and the list of missing groups (memoized)."""
        key = (tuple(bbox), tuple(groups), self.version)
        hit = self._memo.get(key)
        if hit is not None and time.time() - hit[0] < 3.0:
            return hit[1]
        res = self._scan(bbox, groups)
        if len(self._memo) > 64:
            self._memo.clear()
        self._memo[key] = (time.time(), res)
        return res

    @staticmethod
    def _scan(bbox, groups) -> tuple[dict[str, str], list[str]]:
        files, missing = {}, []
        for g in groups:
            p = overpass.find_cached(g, bbox)
            if p is None:
                missing.append(g)
            else:
                files[g] = str(p)
        return files, missing

    def pbf_files(self) -> list[str]:
        return [p for p in self.settings.pbf_files if os.path.isfile(p)]

    def pbf_for(self, bbox) -> str | None:
        """First local PBF that covers bbox (unless the data source is 'Overpass only')."""
        if self.settings.data_source == "overpass" or not pbf.available():
            return None
        for p in self.pbf_files():
            if pbf.covers(p, bbox):
                return p
        return None

    def request(self, bbox, groups: list[str]):
        """Ask the worker to load missing groups for bbox; a newer request replaces a pending one."""
        with self._cv:
            if self._want == (bbox, tuple(groups)):
                return
            self._want = (bbox, tuple(groups))
            self._cv.notify()

    def cancel(self):
        self._cancel.set()
        with self._cv:
            self._want = None
        if self._proc is not None and self._proc.is_alive():
            self._proc.terminate()

    # ------------------------------------------------------------------ worker thread
    def _loop(self):
        """Worker thread: waits for a request, loads what is missing, bumps `version` when done."""
        while True:
            with self._cv:
                while self._want is None:
                    self._cv.wait()
                bbox, groups = self._want
                self._want = None
            files, missing = self._scan(bbox, groups)
            if not missing:
                continue
            self._cancel.clear()
            st = self.status
            st.busy, st.error, st.bytes, st.started = True, "", 0, time.time()
            st.groups = missing
            try:
                src = self.pbf_for(bbox)
                if src is not None:
                    self._from_pbf(src, bbox)
                elif self.settings.data_source == "pbf":
                    raise RuntimeError("No local PBF file covers this region (see Data source settings)")
                else:
                    self._from_overpass(bbox, missing)
                self.version += 1
                st.message = f"Data ready ({', '.join(GROUP_LABELS[g] for g in missing)})"
                self.log(st.message)
            except (overpass.FetchCancelled, InterruptedError):
                st.message = "Download cancelled"
            except Exception as ex:  # noqa: BLE001
                st.error = str(ex)
                st.message = "Loading failed"
                hint = ""
                if "busy" in st.error or "504" in st.error or "timed out" in st.error:
                    hint = " - the public Overpass servers are overloaded; retry later or use a local .osm.pbf file"
                self.log(f"Data loading failed: {ex}{hint}", error=True)
                st.error += hint
            finally:
                st.busy = False

    def _from_overpass(self, bbox, missing):
        st = self.status
        st.source = "Overpass API"

        def prog(n):
            st.bytes = n

        def say(m):
            st.message = m
        # Small areas: one combined query (one wait in the server queue). Large areas: one query per group,
        # so each stays within the server's per-query limits and progress is visible group by group.
        big = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > 0.004  # ~ > 30 km^2: one query per group
        if big:
            for g in missing:
                say(f"Requesting {GROUP_LABELS[g]}…")
                overpass.download(g, bbox, self.settings.overpass_url, prog, say, self._cancel)
                self.version += 1
        else:
            say(f"Requesting {len(missing)} layer group(s)…")
            overpass.download_groups(missing, bbox, self.settings.overpass_url, prog, say, self._cancel)

    def _from_pbf(self, path, bbox):
        st = self.status
        st.source = f"Local file {Path(path).name}"
        cov = pbf.coverage(path)
        # The scan costs the same for any bbox, so extract a generous area (clipped to the file's
        # coverage): moving or resizing the region nearby then hits the cache.
        big = expand_bbox(bbox, frac=0.6, snap=0.01)
        if cov:
            big = (max(big[0], cov[0]), max(big[1], cov[1]), min(big[2], cov[2]), min(big[3], cov[3]))
        if not bbox_contains(big, bbox):
            big = bbox
        st.message = f"Extracting from {Path(path).name}…"
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        self._proc = ctx.Process(target=_pbf_worker, args=(path, big, list(ALL_GROUPS), q), daemon=True)
        self._proc.start()
        try:
            while True:
                if self._cancel.is_set():
                    raise InterruptedError()
                try:
                    kind, val = q.get(timeout=0.25)
                except queue.Empty:
                    if not self._proc.is_alive():
                        raise RuntimeError("PBF extraction process stopped unexpectedly")
                    continue
                if kind == "msg":
                    st.message = val
                elif kind == "done":
                    return
                else:
                    raise RuntimeError(val)
        finally:
            if self._proc.is_alive():
                self._proc.terminate()
            self._proc = None


# ============================================================================================ geocoding
@dataclass
class Place:
    name: str
    lat: float
    lon: float
    bbox: tuple | None
    kind: str


class GeoSearch:
    """Place search with Nominatim (forward geocoding), one request at a time in a thread."""
    URL = "https://nominatim.openstreetmap.org/search"

    REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"

    def __init__(self):
        self.results: list[Place] = []
        self.busy = False
        self.error = ""
        self._last = 0.0
        # reverse geocoding (region names): result slot polled by the GUI, cache, busy flag
        self.named: tuple | None = None
        self._names: dict = {}
        self._rev_busy = False
        self._lock = threading.Lock()  # search and reverse share the 1 request/second budget

    def search(self, text: str):
        if self.busy or not text.strip():
            return
        self.busy, self.error = True, ""
        threading.Thread(target=self._run, args=(text.strip(),), daemon=True).start()

    def _throttle(self):
        """Nominatim policy: at most one request per second (shared by search and reverse lookups)."""
        with self._lock:
            wait = 1.1 - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    def _run(self, text):
        try:
            self._throttle()
            r = requests.get(self.URL, params={"q": text, "format": "jsonv2", "limit": 10},
                             headers={"User-Agent": USER_AGENT}, timeout=15)
            r.raise_for_status()
            out = []
            for d in r.json():
                bb = d.get("boundingbox")
                bbox = (float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])) if bb else None  # s, w, n, e
                out.append(Place(d.get("display_name", "?"), float(d["lat"]), float(d["lon"]), bbox,
                                 f"{d.get('category', '')}/{d.get('type', '')}"))
            self.results = out
            if not out:
                self.error = "No results"
        except Exception as ex:  # noqa: BLE001
            self.error = f"Search failed: {ex}"
        finally:
            self.busy = False

    # ------------------------------------------------------------------ reverse geocoding
    def reverse(self, key, lat: float, lon: float, width_km: float) -> bool:
        """Look up a name for a region center in the background; the result lands in `named`.

        Returns False if a lookup is still running (the caller simply tries again later)."""
        if key in self._names:
            self.named = (key, self._names[key])
            return True
        if self._rev_busy:
            return False
        self._rev_busy = True
        threading.Thread(target=self._run_reverse, args=(key, lat, lon, width_km), daemon=True).start()
        return True

    def _run_reverse(self, key, lat, lon, width_km):
        try:
            self._throttle()
            # zoom 16 returns the full address hierarchy (neighbourhood ... city) for the point;
            # no Accept-Language header, so names come in the local language like the map labels
            r = requests.get(self.REVERSE_URL, params={"lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                                                       "format": "jsonv2", "zoom": 16},
                             headers={"User-Agent": USER_AGENT}, timeout=15)
            r.raise_for_status()
            d = r.json()
            name = pick_place_name(d.get("address") or {}, width_km) or d.get("name") or ""
            self._names[key] = name
            self.named = (key, name)
        except Exception:  # noqa: BLE001 - offline or server busy: keep the current name
            self.named = (key, None)  # None = failed (not cached; the GUI may retry), "" = no name found
        finally:
            self._rev_busy = False


def pick_place_name(addr: dict, width_km: float) -> str:
    """A title-worthy name from a Nominatim address: the city or town for normal regions, the
    quarter or district for very small ones (a 1 km map of a city center is about its quarter)."""
    town = ("city", "town", "village", "municipality")
    local = ("quarter", "neighbourhood", "suburb", "city_district", "borough", "hamlet")
    order = local + town if width_km < 1.2 else town + ("suburb", "city_district", "county")
    for k in order:
        if addr.get(k):
            return str(addr[k])
    return ""


# ============================================================================================ tiles
class TileManager:
    """Asynchronous slippy-map tile loader with disk cache (max 2 parallel downloads)."""

    def __init__(self, settings: AppSettings):
        self.settings = settings
        # The OSM tile policy allows at most 2 parallel downloads per client.
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tiles")
        self.ready: queue.Queue = queue.Queue()
        self.pending: set = set()
        self.failed: dict = {}
        self.wanted: set = set()
        self._session = requests.Session()
        self._session.headers["User-Agent"] = USER_AGENT
        self._lock = threading.Lock()

    @property
    def server(self) -> str:
        return self.settings.tile_server if self.settings.tile_server in TILE_SERVERS else "OpenStreetMap"

    def request(self, z: int, x: int, y: int):
        key = (self.server, z, x, y)
        with self._lock:
            if key in self.pending:
                return
            # Do not hammer the server for tiles that just failed.
            if key in self.failed and time.time() - self.failed[key] < 30:
                return
            self.pending.add(key)
        self.pool.submit(self._load, key)

    def _load(self, key):
        server, z, x, y = key
        try:
            # The view may have moved on while this tile waited in the queue: skip invisible tiles.
            if key not in self.wanted:
                return
            path = TILE_CACHE_DIR / server.replace(" ", "_") / str(z) / str(x) / f"{y}.png"
            data = None
            # Disk cache, reused for 30 days (the tile policy asks clients to cache).
            if path.exists() and time.time() - path.stat().st_mtime < 30 * 86400:
                data = path.read_bytes()
            if data is None:
                url = TILE_SERVERS[server].format(z=z, x=x, y=y)
                r = self._session.get(url, timeout=15)
                r.raise_for_status()
                data = r.content
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
            if img is None:
                raise ValueError("bad tile")
            if img.ndim == 2:
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2RGBA)
            elif img.shape[2] == 3:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2RGBA)
            else:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA)
            self.ready.put((key, img))
        except Exception:  # noqa: BLE001
            self.failed[key] = time.time()
        finally:
            with self._lock:
                self.pending.discard(key)


class LRU(OrderedDict):
    """Small LRU cache; `on_evict` releases resources (GL textures) of dropped entries."""
    def __init__(self, cap: int, on_evict=None):
        super().__init__()
        self.cap = cap
        self.on_evict = on_evict

    def get_touch(self, k):
        v = self.get(k)
        if v is not None:
            self.move_to_end(k)
        return v

    def put(self, k, v):
        self[k] = v
        self.move_to_end(k)
        while len(self) > self.cap:
            _, old = self.popitem(last=False)
            if self.on_evict:
                self.on_evict(old)
