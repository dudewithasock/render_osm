"""Parse Overpass JSON into compact numpy-backed layers.

Every layer is a :class:`LayerGeo` holding all coordinates of all features in a
single ``(N, 2)`` lon/lat array, with offset arrays describing parts (rings or
polylines) and features (groups of parts). This makes projection, culling and
skia path building fully vectorized.
"""
from __future__ import annotations

import json
import pickle
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import layers as L

try:  # optional speed-up
    import orjson as _orjson  # type: ignore
except ImportError:  # pragma: no cover
    _orjson = None

PARSE_VERSION = 3

FLAG_BRIDGE = 1
FLAG_TUNNEL = 2
FLAG_MINOR = 4  # e.g. rail sidings / yards


@dataclass
class LayerGeo:
    kind: str                  # 'area' | 'line' | 'point'
    pts: np.ndarray            # (N, 2) float64 lon/lat
    part_off: np.ndarray       # (P+1,) int64 offsets into pts
    feat_part: np.ndarray      # (F+1,) int64 offsets into parts
    cls: np.ndarray            # (F,) str
    z: np.ndarray              # (F,) int16 (OSM layer tag)
    flags: np.ndarray          # (F,) uint8
    names: list = field(default_factory=list)
    num: np.ndarray | None = None  # (F,) float32 (levels, population, ...)

    @property
    def n(self) -> int:
        return len(self.feat_part) - 1

    def parts_of(self, feat_mask: np.ndarray) -> np.ndarray:
        """Indices of all parts belonging to the selected features."""
        idx = np.nonzero(feat_mask)[0]
        if len(idx) == 0:
            return np.zeros(0, np.int64)
        starts, ends = self.feat_part[idx], self.feat_part[idx + 1]
        return _ranges(starts, ends)


def _ranges(starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """Concatenate arange(s, e) for all pairs, vectorized."""
    lens = ends - starts
    total = int(lens.sum())
    if total == 0:
        return np.zeros(0, np.int64)
    rep = np.repeat(starts - np.concatenate([[0], np.cumsum(lens)[:-1]]), lens)
    return rep + np.arange(total)


def empty_layer(kind: str) -> LayerGeo:
    return LayerGeo(kind, np.zeros((0, 2)), np.zeros(1, np.int64), np.zeros(1, np.int64),
                    np.zeros(0, "<U24"), np.zeros(0, np.int16), np.zeros(0, np.uint8), [],
                    np.zeros(0, np.float32))


class _Builder:
    def __init__(self, kind: str):
        self.kind = kind
        self.parts: list[np.ndarray] = []
        self.nparts: list[int] = []
        self.cls: list[str] = []
        self.z: list[int] = []
        self.flags: list[int] = []
        self.names: list = []
        self.num: list[float] = []

    def add(self, parts: list[np.ndarray], cls: str, z: int = 0, flags: int = 0,
            name: str | None = None, num: float = 0.0):
        parts = [p for p in parts if len(p) >= (3 if self.kind == "area" else 1)]
        if not parts:
            return
        self.parts.extend(parts)
        self.nparts.append(len(parts))
        self.cls.append(cls)
        self.z.append(z)
        self.flags.append(flags)
        self.names.append(name)
        self.num.append(num)

    def finish(self) -> LayerGeo:
        if not self.parts:
            return empty_layer(self.kind)
        lens = np.fromiter((len(p) for p in self.parts), np.int64, len(self.parts))
        part_off = np.concatenate([[0], np.cumsum(lens)])
        feat_part = np.concatenate([[0], np.cumsum(np.asarray(self.nparts, np.int64))])
        return LayerGeo(self.kind, np.concatenate(self.parts).astype(np.float64), part_off, feat_part,
                        np.asarray(self.cls, dtype="<U24"), np.asarray(self.z, np.int16),
                        np.asarray(self.flags, np.uint8), self.names, np.asarray(self.num, np.float32))


def _coords(geom) -> np.ndarray:
    if not geom:
        return np.zeros((0, 2))
    out = np.empty((len(geom), 2))
    j = 0
    for g in geom:
        if g:
            out[j, 0] = g["lon"]
            out[j, 1] = g["lat"]
            j += 1
    return out[:j]


def _is_closed(a: np.ndarray) -> bool:
    return len(a) >= 4 and a[0, 0] == a[-1, 0] and a[0, 1] == a[-1, 1]


def _signed_area(a: np.ndarray) -> float:
    x, y = a[:, 0], a[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _orient(a: np.ndarray, ccw: bool) -> np.ndarray:
    sa = _signed_area(a)
    return a if (sa >= 0) == ccw else a[::-1]


def _key(p) -> tuple[int, int]:
    return int(round(p[0] * 1e7)), int(round(p[1] * 1e7))


def assemble_rings(segs: list[np.ndarray]) -> list[np.ndarray]:
    """Join way segments sharing endpoints into rings (multipolygon assembly)."""
    rings, open_ = [], []
    for s in segs:
        if len(s) < 2:
            continue
        (rings if _is_closed(s) else open_).append(s)
    if not open_:
        return rings
    ends: dict[tuple, list[int]] = defaultdict(list)
    for i, s in enumerate(open_):
        ends[_key(s[0])].append(i)
        ends[_key(s[-1])].append(i)
    used = [False] * len(open_)
    for i in range(len(open_)):
        if used[i]:
            continue
        used[i] = True
        chain = [open_[i]]
        start, end = _key(open_[i][0]), _key(open_[i][-1])
        while end != start:
            nxt = next((j for j in ends[end] if not used[j]), None)
            if nxt is None:
                break
            used[nxt] = True
            s = open_[nxt]
            if _key(s[0]) == end:
                chain.append(s[1:])
                end = _key(s[-1])
            else:
                chain.append(s[::-1][1:])
                end = _key(s[0])
        ring = np.concatenate(chain)
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _int(v, default=0) -> int:
    try:
        return int(float(str(v).split(";")[0]))
    except (TypeError, ValueError):
        return default


def _float(v, default=0.0) -> float:
    try:
        return float(str(v).split(";")[0].replace(",", ".").replace("m", "").strip())
    except (TypeError, ValueError):
        return default


def _road_flags(tags: dict) -> int:
    f = 0
    if tags.get("bridge", "no") not in ("no", "false"):
        f |= FLAG_BRIDGE
    if tags.get("tunnel", "no") not in ("no", "false") or tags.get("covered") == "yes":
        f |= FLAG_TUNNEL
    return f


def _multipolygon(el: dict) -> list[np.ndarray] | None:
    if el.get("tags", {}).get("type") not in ("multipolygon", "boundary", None):
        return None
    outer, inner = [], []
    for m in el.get("members", ()):
        if m.get("type") != "way":
            continue
        c = _coords(m.get("geometry"))
        if len(c) < 2:
            continue
        (inner if m.get("role") == "inner" else outer).append(c)
    rings = [_orient(r, True) for r in assemble_rings(outer)]
    rings += [_orient(r, False) for r in assemble_rings(inner)]
    return rings or None


def load_json(path: Path) -> dict:
    data = path.read_bytes()
    if _orjson is not None:
        return _orjson.loads(data)
    return json.loads(data)


def parse_elements(data: dict, group: str) -> dict[str, LayerGeo]:
    builders: dict[str, _Builder] = {}

    def b(layer: str, kind: str) -> _Builder:
        if layer not in builders:
            builders[layer] = _Builder(kind)
        return builders[layer]

    for el in data.get("elements", ()):
        t = el.get("type")
        tags = el.get("tags") or {}
        name = tags.get("name")
        if t == "node":
            c = L.classify_point(group, tags)
            if c is None or "lon" not in el:
                continue
            num = _float(tags.get("population"), 0.0) if group == "places" else 0.0
            b(c[0], "point").add([np.array([[el["lon"], el["lat"]]])], c[1], name=name, num=num)
            continue
        is_rel = t == "relation"
        if is_rel:
            rings = _multipolygon(el)
            if not rings:
                continue
            closed = True
        else:
            c = _coords(el.get("geometry"))
            if len(c) < 2:
                continue
            closed = _is_closed(c)
            rings = [c]

        if group == "water":
            c = L.classify_water(tags, closed, is_rel)
            if c is None:
                continue
            layer, cls = c
            if layer == "water":
                rings = rings if is_rel else [_orient(rings[0], True)]
                b(layer, "area").add(rings, cls, name=name)
            else:
                b(layer, "line").add(rings, cls, name=name)
        elif group == "areas":
            if not closed:
                continue
            c = L.classify_area(tags)
            if c is None:
                continue
            rings = rings if is_rel else [_orient(rings[0], True)]
            b(c[0], "area").add(rings, c[1], name=name)
        elif group == "buildings":
            if not closed or tags.get("building", "no") == "no":
                continue
            levels = _float(tags.get("building:levels"), 0.0)
            if levels <= 0 and "height" in tags:
                levels = _float(tags.get("height"), 0.0) / 3.2
            rings = rings if is_rel else [_orient(rings[0], True)]
            b("buildings", "area").add(rings, tags.get("building", "yes"), z=_int(tags.get("layer")),
                                       name=None, num=levels)
        elif group == "roads":
            c = L.classify_road(tags, closed, is_rel)
            if c is None:
                continue
            layer, cls = c
            if layer == "pedestrian":
                rings = rings if is_rel else [_orient(rings[0], True)]
                b(layer, "area").add(rings, cls, name=name)
                continue
            if tags.get("area") in L.AREA_TRUE:
                continue
            b(layer, "line").add(rings, cls, z=_int(tags.get("layer")), flags=_road_flags(tags), name=name)
        elif group == "rail":
            c = L.classify_rail(tags)
            if c is None or is_rel:
                continue
            fl = _road_flags(tags)
            if tags.get("service") in ("yard", "siding", "spur", "crossover"):
                fl |= FLAG_MINOR
            if c[1] == "subway" and tags.get("tunnel") is None and tags.get("layer", "0").startswith("-"):
                fl |= FLAG_TUNNEL
            b(c[0], "line").add(rings, c[1], z=_int(tags.get("layer")), flags=fl, name=name)
        elif group == "places":
            p = tags.get("place")
            if not p or not name:
                continue
            ring = rings[0]
            ctr = ring[:-1].mean(axis=0) if len(ring) > 1 else ring[0]
            b("place_labels", "point").add([ctr[None, :]], p, name=name)

    return {k: v.finish() for k, v in builders.items()}



def parse_file(path: Path, group: str, use_pickle_cache: bool = True) -> dict[str, LayerGeo]:
    """Parse a cached Overpass JSON file, memoizing the result as a pickle next to it."""
    pkl = path.with_suffix(f".v{PARSE_VERSION}.pkl")
    if use_pickle_cache and pkl.exists() and pkl.stat().st_mtime >= path.stat().st_mtime:
        try:
            with open(pkl, "rb") as f:
                return pickle.load(f)
        except Exception:  # noqa: BLE001 - stale/corrupt cache, just reparse
            pass
    result = parse_elements(load_json(path), group)
    if use_pickle_cache:
        try:
            with open(pkl, "wb") as f:
                pickle.dump(result, f, protocol=pickle.HIGHEST_PROTOCOL)
        except OSError:
            pass
    return result


def merge_layers(dicts: list[dict[str, LayerGeo]]) -> dict[str, LayerGeo]:
    """Merge layer dicts from several groups (same layer key from different groups is concatenated)."""
    out: dict[str, LayerGeo] = {}
    for d in dicts:
        for k, g in d.items():
            if k not in out:
                out[k] = g
                continue
            a = out[k]
            out[k] = LayerGeo(
                a.kind, np.concatenate([a.pts, g.pts]),
                np.concatenate([a.part_off, g.part_off[1:] + a.part_off[-1]]),
                np.concatenate([a.feat_part, g.feat_part[1:] + a.feat_part[-1]]),
                np.concatenate([a.cls, g.cls]), np.concatenate([a.z, g.z]),
                np.concatenate([a.flags, g.flags]), a.names + g.names,
                np.concatenate([a.num, g.num]))
    return out
