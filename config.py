"""Application paths and persistent application settings."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "RenderOSM"
APP_TITLE = "Render OSM"
VERSION = "0.3.1"


# OSM services (Overpass, Nominatim, tile servers) ask clients to identify themselves.
# The string names the app only; it contains no personal data.
USER_AGENT = f"{APP_NAME}/{VERSION} (artistic OpenStreetMap renderer; python-requests)"

# Tried in this order. The first entry is the default; the settings let the user prefer another.
# The mirrors are only used as fallback when the main instance is overloaded.
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

# Background tiles for the region picker only (the rendered map never uses tiles).
# Both providers require visible attribution, which the picker draws.
TILE_SERVERS = {
    "OpenStreetMap": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "CARTO Light": "https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png",
    "CARTO Dark": "https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
}


def _base_dirs() -> tuple[Path, Path, Path]:
    """(config_dir, cache_dir, default_projects_dir). RENDER_OSM_HOME overrides all."""
    # Follow each platform's conventions: caches can be purged by OS tools, settings survive
    # updates, and projects end up where users look for documents.
    home = os.environ.get("RENDER_OSM_HOME")
    if home:
        b = Path(home).expanduser()
        return b / "config", b / "cache", b / "projects"
    user = Path.home()
    if sys.platform == "darwin":
        return (user / "Library/Application Support" / APP_NAME,
                user / "Library/Caches" / APP_NAME,
                user / "Documents" / f"{APP_NAME} Projects")
    if sys.platform.startswith("win"):
        appdata = Path(os.environ.get("APPDATA", user / "AppData/Roaming"))
        local = Path(os.environ.get("LOCALAPPDATA", user / "AppData/Local"))
        return appdata / APP_NAME, local / APP_NAME / "cache", user / "Documents" / f"{APP_NAME} Projects"
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME", user / ".config"))
    xdg_cache = Path(os.environ.get("XDG_CACHE_HOME", user / ".cache"))
    return xdg_cfg / APP_NAME, xdg_cache / APP_NAME, user / f"{APP_NAME} Projects"


# Resolved once at import time. Tests set RENDER_OSM_HOME before importing to isolate all files.
CONFIG_DIR, CACHE_DIR, DEFAULT_PROJECTS_DIR = _base_dirs()
OVERPASS_CACHE_DIR = CACHE_DIR / "overpass"
TILE_CACHE_DIR = CACHE_DIR / "tiles"
PBF_INDEX_DIR = CACHE_DIR / "pbf_index"  # optional DuckDB indexes of local .osm.pbf files (osm/duck.py)
USER_STYLES_DIR = CONFIG_DIR / "styles"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
SESSION_FILE = CONFIG_DIR / "session.json"
PBF_DIR = CONFIG_DIR / "pbf"
_PKG_DIR = Path(__file__).resolve().parent  # repo root
# Folders scanned for .osm.pbf extracts at start-up (see AppSettings.discover_pbf).
PBF_SEARCH_DIRS = [PBF_DIR, _PKG_DIR / "downloads"]


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, CACHE_DIR, OVERPASS_CACHE_DIR, TILE_CACHE_DIR, USER_STYLES_DIR, PBF_DIR):
        d.mkdir(parents=True, exist_ok=True)


@dataclass
class AppSettings:
    """User preferences, persisted as JSON.

    Unknown keys in the file are ignored and missing keys keep their defaults, so the format can
    evolve without migrations."""
    projects_dir: str = str(DEFAULT_PROJECTS_DIR)
    overpass_url: str = OVERPASS_ENDPOINTS[0]
    tile_server: str = "OpenStreetMap"
    # Two-finger scroll / mouse wheel zooms and dragging pans. Off: scrolling pans and Cmd/Ctrl + scroll
    # zooms. (Renamed from `wheel_zooms`, whose old default was off, so existing settings get the new one.)
    scroll_zooms: bool = True
    zoom_speed: float = 1.0
    pan_speed: float = 1.0
    auto_render: bool = True
    auto_fetch: bool = True
    # Save the project's map data (cropped, gzipped) in its folder: projects then open offline.
    store_project_data: bool = True
    # Draw the outlines of cached areas in the Region Picker (Cache panel / picker toolbar toggle).
    show_cached_areas: bool = True
    preview_scale: float = 0.5
    recent_projects: list = field(default_factory=list)
    # "auto": use a local .osm.pbf when one covers the region, otherwise Overpass
    data_source: str = "auto"
    pbf_files: list = field(default_factory=list)
    # Index local .osm.pbf files with DuckDB (osm/duck.py): ~1 s per new area instead of a ~35 s scan,
    # for about twice the file's size on disk. Off by default (Cache panel checkbox).
    pbf_index: bool = False

    @classmethod
    def load(cls) -> "AppSettings":
        s = cls()
        try:
            # A missing or corrupt file simply means defaults.
            data = json.loads(SETTINGS_FILE.read_text())
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        return s

    def save(self) -> None:
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            # Best effort: a read-only config folder must not crash the app on exit.
            SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=2))
        except OSError:
            pass

    def discover_pbf(self) -> None:
        """Add *.osm.pbf files found in the app's download folders and drop files that no longer exist."""
        self.pbf_files = [f for f in self.pbf_files if os.path.isfile(f)]
        for d in PBF_SEARCH_DIRS:
            try:
                for f in sorted(d.glob("*.pbf")):
                    if str(f) not in self.pbf_files:
                        self.pbf_files.append(str(f))
            except OSError:
                continue

    def add_recent(self, path: str) -> None:
        """Most-recently-used project folders, newest first, at most 12."""
        if path in self.recent_projects:
            self.recent_projects.remove(path)
        self.recent_projects.insert(0, path)
        del self.recent_projects[12:]
