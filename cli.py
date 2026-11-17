"""Headless rendering: ``python main.py render ...``

Examples:
  python main.py render --project "~/Documents/RenderOSM Projects/Koeln" -o koeln.png
  python main.py render --lat 50.9413 --lon 6.9583 --width-km 3 --style Vintage -o koeln.png
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from config import AppSettings, ensure_dirs
from geo import Region, expand_bbox, normalize_deg
from osm import overpass, parse, pbf
from osm.layers import groups_for_layers
from project import Project, load_project
from render import style as S
from render.layout import map_aspect
from render.renderer import Renderer


def _fetch(bbox, groups, settings: AppSettings, core=None) -> dict[str, list[str]]:
    """Cached pieces per group, loading what is missing like the GUI does (local PBF first, then only
    the uncovered rectangles from Overpass; gaps only in the margin around `core` are left out)."""
    missing = {g: rects for g in groups for rects in [overpass.plan(g, bbox, core=core)[1]] if rects}
    if missing:
        src = None
        if settings.data_source != "overpass" and pbf.available():
            src = next((f for f in settings.pbf_files if Path(f).is_file() and pbf.covers(f, bbox)), None)
        if src:
            from osm import duck
            use_index = settings.pbf_index and duck.available()
            how = "the DuckDB index of" if use_index else ""
            print(f"Extracting {len(missing)} group(s) from {how} {src} …", flush=True)
            # A generous area (clipped to the file's coverage) so nearby renders hit the cache; with the
            # index (about a second per area) a smaller one, as in the GUI.
            if use_index:
                big = expand_bbox(bbox, frac=duck.INDEX_AREA_MARGIN, snap=duck.INDEX_AREA_SNAP_DEG)
            else:
                big = expand_bbox(bbox, frac=pbf.SCAN_AREA_MARGIN, snap=pbf.SCAN_AREA_SNAP_DEG)
            cov = pbf.coverage(src)
            if cov:
                big = (max(big[0], cov[0]), max(big[1], cov[1]), min(big[2], cov[2]), min(big[3], cov[3]))
            say = (lambda m: print("  " + m, flush=True))
            try:
                if use_index:
                    duck.extract(src, big, progress=say)
                else:
                    pbf.extract(src, big, progress=say)
            except RuntimeError as ex:
                if not use_index:
                    raise
                print(f"  The DuckDB index failed ({ex}); scanning the file instead", flush=True)
                pbf.extract(src, big, progress=say)
        else:
            by_rect: dict[tuple, list[str]] = {}
            for g, rects in missing.items():
                for r in rects:
                    by_rect.setdefault(tuple(r), []).append(g)
            for rect, gs in by_rect.items():
                print(f"Downloading {', '.join(gs)} for {rect} from Overpass …", flush=True)
                overpass.download_groups(gs, rect, settings.overpass_url, status=lambda m: print("  " + m, flush=True))
    return {g: [str(p) for p in paths] for g in groups for paths in [overpass.plan(g, bbox)[0]] if paths}


def main(argv: list[str] | None = None):
    """Parse arguments, load the data and render in this process (no engine, no GUI)."""
    ap = argparse.ArgumentParser(prog="main.py render", description="Render a map without the GUI")
    ap.add_argument("--project", help="project folder or project.json")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--width-km", type=float, default=3.0)
    ap.add_argument("--name", default="")
    ap.add_argument("--rotation", type=float, default=None,
                    help="turn the region clockwise by this many degrees (the map shows it upright)")
    ap.add_argument("--style", default=None, help="built-in style name: " + ", ".join(p["name"] for p in S.PRESETS))
    ap.add_argument("--size", default=None, help="WIDTHxHEIGHT in pixels, e.g. 3508x4961")
    ap.add_argument("--dpi", type=int, default=None)
    ap.add_argument("-o", "--output", required=True, help="output image (.png, .jpg, .tif)")
    a = ap.parse_args(argv)

    ensure_dirs()
    settings = AppSettings.load()
    settings.discover_pbf()
    if a.project:
        proj, _ = load_project(Path(a.project).expanduser())
    else:
        if a.lat is None or a.lon is None:
            ap.error("either --project or --lat/--lon is required")
        proj = Project()
        proj.region = Region(a.lat, a.lon, a.width_km, a.name)
        proj.name = a.name or "map"
    if a.rotation is not None:
        proj.region.rotation = normalize_deg(a.rotation)
    if a.style:
        if a.style not in S.PRESET_BY_NAME:
            ap.error(f"unknown style {a.style!r}")
        proj.style_name, proj.style = a.style, S.preset_params(a.style)
    if a.size:
        w, h = (int(v) for v in a.size.lower().split("x"))
        proj.output.width, proj.output.height = w, h
    if a.dpi:
        proj.output.dpi = a.dpi

    if not proj.style.get("attribution", True):
        print("Note: the OSM attribution is off in this style. The map data's license (ODbL) requires crediting\n"
              "      '© OpenStreetMap contributors' next to the image when you share, publish or sell it.",
              file=sys.stderr)

    W, H = proj.output.width, proj.output.height
    core = proj.region.bbox(map_aspect(W, H, proj.style))
    bbox = expand_bbox(core)
    files = _fetch(bbox, groups_for_layers(proj.layers), settings, core)
    # The CLI renders in-process: no GUI needs to stay responsive, so no engine process is needed.
    feats = parse.merge_layers([parse.parse_file(Path(p), g) for g, ps in files.items() for p in ps])
    t = time.time()

    def progress(f, msg):
        print(f"\r  {f * 100:5.1f} %  {msg:<30}", end="", flush=True)

    img = Renderer(feats, proj.region, W, H, proj.style, proj.layers, progress).run()
    print()
    from engine import _save_image
    _save_image(img, a.output, proj.output.dpi)
    print(f"Saved {a.output} ({W}×{H} px, style {proj.style_name}) in {time.time() - t:.1f}s")


if __name__ == "__main__":
    main(sys.argv[1:])
