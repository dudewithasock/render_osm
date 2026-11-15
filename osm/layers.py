"""Selectable map layers, the Overpass groups that fetch them, and OSM tag classification.

Each *layer* is something the user can toggle (e.g. "Buildings", "Street names").
Each *group* is one Overpass query; several layers can share a group. Only groups
needed by enabled layers are downloaded, and every group is cached separately.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LayerDef:
    """One toggleable layer. `groups` are the fetch groups it needs (labels may need several)."""
    key: str
    label: str
    category: str
    groups: tuple[str, ...]
    geom: str  # area | line | point | label
    default: bool = True
    help: str = ""


CATEGORIES = ["Water", "Nature", "Land use", "Buildings", "Roads", "Rail", "Points", "Labels"]

# Defaults favour a clean city map: low-value or very dense layers (farmland, land use, POIs,
# trees) start disabled because they add download volume and visual noise.
LAYERS: list[LayerDef] = [
    LayerDef("sea", "Sea & ocean", "Water", ("water",), "area", True, "Filled from natural=coastline"),
    LayerDef("water", "Lakes, rivers & ponds", "Water", ("water",), "area"),
    LayerDef("waterways", "Rivers, canals & streams", "Water", ("water",), "line"),
    LayerDef("parks", "Parks & gardens", "Nature", ("areas",), "area"),
    LayerDef("forest", "Forest & woods", "Nature", ("areas",), "area"),
    LayerDef("grass", "Grass & meadows", "Nature", ("areas",), "area"),
    LayerDef("farmland", "Farmland, orchards & vineyards", "Nature", ("areas",), "area", False),
    LayerDef("wetland", "Wetland & scrub", "Nature", ("areas",), "area", True),
    LayerDef("sand", "Beaches & sand", "Nature", ("areas",), "area"),
    LayerDef("residential", "Residential areas", "Land use", ("areas",), "area", False),
    LayerDef("commercial", "Commercial & retail", "Land use", ("areas",), "area", False),
    LayerDef("industrial", "Industrial & railway land", "Land use", ("areas",), "area", False),
    LayerDef("cemetery", "Cemeteries", "Land use", ("areas",), "area"),
    LayerDef("sports", "Sports pitches & playgrounds", "Land use", ("areas",), "area"),
    LayerDef("parking", "Parking lots", "Land use", ("areas",), "area", False),
    LayerDef("pier", "Piers & breakwaters", "Land use", ("areas",), "area"),
    LayerDef("buildings", "Buildings", "Buildings", ("buildings",), "area"),
    LayerDef("roads_major", "Motorways, trunk & primary", "Roads", ("roads",), "line"),
    LayerDef("roads_medium", "Secondary & tertiary", "Roads", ("roads",), "line"),
    LayerDef("roads_minor", "Residential & minor streets", "Roads", ("roads",), "line"),
    LayerDef("roads_service", "Service roads & alleys", "Roads", ("roads",), "line"),
    LayerDef("paths", "Footways, cycleways & steps", "Roads", ("roads",), "line"),
    LayerDef("tracks", "Tracks", "Roads", ("roads",), "line", False),
    LayerDef("pedestrian", "Pedestrian squares", "Roads", ("roads",), "area"),
    LayerDef("railways", "Railways & subways", "Rail", ("rail",), "line"),
    LayerDef("tram", "Tram & light rail", "Rail", ("rail",), "line"),
    LayerDef("trees", "Trees", "Points", ("trees",), "point", False),
    LayerDef("traffic", "Traffic signals, signs & crossings", "Points", ("traffic",), "point", False),
    LayerDef("transit", "Bus & tram stops, stations", "Points", ("transit",), "point", False),
    LayerDef("pois", "Amenities, shops & sights", "Points", ("pois",), "point", False),
    LayerDef("place_labels", "Place & district names", "Labels", ("places",), "label"),
    LayerDef("street_labels", "Street names", "Labels", ("roads",), "label"),
    LayerDef("area_labels", "Park & water names", "Labels", ("areas", "water"), "label"),
    LayerDef("poi_labels", "Point of interest names", "Labels", ("pois",), "label", False),
]

LAYER_BY_KEY = {l.key: l for l in LAYERS}

GROUP_LABELS = {
    "water": "Water", "areas": "Nature & land use", "buildings": "Buildings", "roads": "Roads & paths",
    "rail": "Railways", "trees": "Trees", "traffic": "Traffic features", "transit": "Transit stops",
    "pois": "Points of interest", "places": "Place names",
}

# Overpass regex for an exact match of any value: ^(a|b|c)$
_RE = lambda vals: "^(" + "|".join(vals) + ")$"  # noqa: E731

# OSM highway=* value -> road layer. *_link ramps join their parent class (classify_road strips
# the suffix) so they get the same color and width. Pedestrian streets count as paths.
HIGHWAY_CLASS = {
    "motorway": "roads_major", "trunk": "roads_major", "primary": "roads_major",
    "motorway_link": "roads_major", "trunk_link": "roads_major", "primary_link": "roads_major",
    "secondary": "roads_medium", "tertiary": "roads_medium",
    "secondary_link": "roads_medium", "tertiary_link": "roads_medium",
    "residential": "roads_minor", "unclassified": "roads_minor", "living_street": "roads_minor",
    "road": "roads_minor", "busway": "roads_minor",
    "service": "roads_service", "pedestrian": "paths",
    "footway": "paths", "cycleway": "paths", "path": "paths", "steps": "paths", "bridleway": "paths",
    "track": "tracks",
}

AREA_RULES: list[tuple[str, str, set[str] | None, str]] = [
    # (tag, layer, accepted values or None for any, class override or "" for the tag value)
    ("leisure", "parks", {"park", "garden", "nature_reserve", "common", "recreation_ground", "dog_park"}, ""),
    ("leisure", "sports", {"pitch", "track", "playground", "golf_course", "sports_centre", "stadium"}, ""),
    ("landuse", "forest", {"forest"}, ""),
    ("natural", "forest", {"wood"}, ""),
    ("landuse", "grass", {"grass", "meadow", "village_green", "recreation_ground", "flowerbed", "greenfield"}, ""),
    ("natural", "grass", {"grassland", "heath"}, ""),
    ("landuse", "farmland", {"farmland", "farmyard", "orchard", "vineyard", "allotments", "plant_nursery"}, ""),
    ("natural", "wetland", {"wetland", "scrub"}, ""),
    ("natural", "sand", {"beach", "sand", "scree", "bare_rock"}, ""),
    ("landuse", "cemetery", {"cemetery"}, ""),
    ("amenity", "cemetery", {"grave_yard"}, ""),
    ("landuse", "residential", {"residential"}, ""),
    ("landuse", "commercial", {"commercial", "retail"}, ""),
    ("landuse", "industrial", {"industrial", "railway", "construction", "brownfield", "garages"}, ""),
    ("amenity", "parking", {"parking"}, ""),
    ("man_made", "pier", {"pier", "breakwater", "groyne"}, ""),
]

# Old (waterway=riverbank) and current (natural=water + water=river) tagging both appear in the
# data, so both are accepted.
WATER_AREA_RULES = [
    ("natural", {"water"}), ("waterway", {"riverbank", "dock", "basin"}), ("landuse", {"reservoir", "basin"}),
]
WATERWAY_LINES = {"river", "canal", "stream", "ditch", "drain", "tidal_channel"}

RAIL_CLASS = {
    "rail": "railways", "subway": "railways", "narrow_gauge": "railways", "preserved": "railways",
    "monorail": "railways", "funicular": "railways", "miniature": "railways",
    "tram": "tram", "light_rail": "tram",
}

PLACE_VALUES = ["city", "town", "village", "suburb", "quarter", "neighbourhood", "hamlet",
                "locality", "island", "islet", "square"]


def group_selectors(group: str) -> list[str]:
    """Overpass selectors (without bbox) for a fetch group."""
    if group == "water":
        return ['wr["natural"="water"]',
                'wr["waterway"~"^(riverbank|dock|basin)$"]',
                'wr["landuse"~"^(reservoir|basin)$"]',
                f'way["waterway"~"{_RE(sorted(WATERWAY_LINES))}"]',
                'way["natural"="coastline"]']
    if group == "areas":
        sels = []
        # One regex selector per tag (instead of one per value) keeps the query short.
        by_tag: dict[str, set[str]] = {}
        for tag, _layer, vals, _c in AREA_RULES:
            by_tag.setdefault(tag, set()).update(vals or ())
        for tag, vals in by_tag.items():
            sels.append(f'wr["{tag}"~"{_RE(sorted(vals))}"]')
        return sels
    if group == "buildings":
        # "wr" = ways and relations; building multipolygons (courtyards) are relations.
        return ['wr["building"]']
    if group == "roads":
        return [f'way["highway"~"{_RE(sorted(HIGHWAY_CLASS))}"]',
                'relation["highway"="pedestrian"]']
    if group == "rail":
        return [f'way["railway"~"{_RE(sorted(RAIL_CLASS))}"]']
    if group == "trees":
        return ['node["natural"="tree"]']
    if group == "traffic":
        return ['node["highway"~"^(traffic_signals|stop|give_way|crossing|mini_roundabout)$"]',
                'node["traffic_sign"]']
    if group == "transit":
        return ['node["highway"="bus_stop"]', 'node["railway"~"^(tram_stop|station|halt)$"]']
    if group == "pois":
        return ['node["amenity"]["name"]', 'node["shop"]["name"]', 'node["tourism"]', 'node["historic"]']
    if group == "places":
        return [f'node["place"~"{_RE(PLACE_VALUES)}"]', 'wr["place"~"^(island|islet|square)$"]']
    raise KeyError(group)


ALL_GROUPS = list(GROUP_LABELS)


def groups_for_layers(enabled: dict[str, bool]) -> list[str]:
    """Fetch groups needed by the enabled layers, in download order (cheap groups first)."""
    out: list[str] = []
    for l in LAYERS:
        if enabled.get(l.key, l.default):
            for g in l.groups:
                if g not in out:
                    out.append(g)
    # keep a stable, sensible download order
    return [g for g in ALL_GROUPS if g in out]


def default_layers() -> dict[str, bool]:
    return {l.key: l.default for l in LAYERS}


# --------------------------------------------------------------------------------------
# Classification: tags -> (layer, class). Called per fetch group by the parser.
# --------------------------------------------------------------------------------------
AREA_TRUE = {"yes", "true", "1"}


def classify_area(tags: dict) -> tuple[str, str] | None:
    """First matching AREA_RULES entry wins, so rule order resolves elements with several tags."""
    for tag, layer, vals, cls in AREA_RULES:
        v = tags.get(tag)
        if v is not None and (vals is None or v in vals):
            return layer, cls or v
    return None


def classify_water(tags: dict, closed: bool, is_rel: bool) -> tuple[str, str] | None:
    """Coastlines, water areas (closed ways or relations) and waterway lines.

    Unclosed natural=water ways are fragments of relations and are skipped."""
    if tags.get("natural") == "coastline":
        return "coastline", "coastline"
    if closed or is_rel:
        for tag, vals in WATER_AREA_RULES:
            v = tags.get(tag)
            if v in vals:
                return "water", tags.get("water", v)
    ww = tags.get("waterway")
    if ww in WATERWAY_LINES and not is_rel:
        return "waterways", ww
    return None


def classify_road(tags: dict, closed: bool, is_rel: bool) -> tuple[str, str] | None:
    """Road layer and class. Closed highway=pedestrian ways with area=yes are squares (areas)."""
    hw = tags.get("highway")
    if hw is None:
        return None
    if hw == "pedestrian" and (is_rel or (closed and tags.get("area") in AREA_TRUE)):
        return "pedestrian", hw
    if is_rel:
        return None
    layer = HIGHWAY_CLASS.get(hw)
    if layer is None:
        return None
    return layer, hw.replace("_link", "")


def classify_rail(tags: dict) -> tuple[str, str] | None:
    r = tags.get("railway")
    layer = RAIL_CLASS.get(r)
    return (layer, r) if layer else None


def classify_point(group: str, tags: dict) -> tuple[str, str] | None:
    """Classify a node of a point group; the group's Overpass selector already filtered the tags."""
    if group == "trees":
        return "trees", "tree"
    if group == "traffic":
        hw = tags.get("highway")
        if hw:
            return "traffic", hw
        return "traffic", "sign"
    if group == "transit":
        if tags.get("highway") == "bus_stop":
            return "transit", "bus_stop"
        return "transit", tags.get("railway", "station")
    if group == "pois":
        for t in ("tourism", "historic", "amenity", "shop"):
            if t in tags:
                return "pois", t
        return None
    if group == "places":
        p = tags.get("place")
        return ("place_labels", p) if p else None
    return None


# --------------------------------------------------------------------------------------
# Group membership (mirrors group_selectors) - used to split one combined download into
# per-group cache files.
# --------------------------------------------------------------------------------------
_AREA_TAG_VALUES: dict[str, set[str]] = {}
for _tag, _layer, _vals, _c in AREA_RULES:
    _AREA_TAG_VALUES.setdefault(_tag, set()).update(_vals or ())
_TRAFFIC = {"traffic_signals", "stop", "give_way", "crossing", "mini_roundabout"}


def matches_group(group: str, el: dict) -> bool:
    """True if `el` would have been returned by the group's Overpass selectors.

    Used to split one combined download (and PBF extracts) into per-group cache files. Must be
    kept in sync with group_selectors(); a mismatch would only drop elements the parser ignores."""
    t = el.get("type")
    tags = el.get("tags") or {}
    if group in ("trees", "traffic", "transit", "pois"):
        if t != "node":
            return False
        if group == "trees":
            return tags.get("natural") == "tree"
        if group == "traffic":
            return tags.get("highway") in _TRAFFIC or "traffic_sign" in tags
        if group == "transit":
            return tags.get("highway") == "bus_stop" or tags.get("railway") in ("tram_stop", "station", "halt")
        return (("amenity" in tags or "shop" in tags) and "name" in tags) or "tourism" in tags or "historic" in tags
    if group == "places":
        p = tags.get("place")
        if t == "node":
            return p in PLACE_VALUES
        return p in ("island", "islet", "square")
    if t == "node":
        return False
    if group == "water":
        return (tags.get("natural") in ("water", "coastline") or
                tags.get("waterway") in ({"riverbank", "dock", "basin"} | WATERWAY_LINES) or
                tags.get("landuse") in ("reservoir", "basin"))
    if group == "areas":
        return any(tags.get(k) in v for k, v in _AREA_TAG_VALUES.items())
    if group == "buildings":
        return "building" in tags
    if group == "roads":
        hw = tags.get("highway")
        return hw in HIGHWAY_CLASS if t == "way" else hw == "pedestrian"
    if group == "rail":
        return t == "way" and tags.get("railway") in RAIL_CLASS
    return False
