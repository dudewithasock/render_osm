"""Projects: region + layer filter + style + output settings, saved with the rendered image.

A project is a folder ``<projects_dir>/<slug>/`` containing ``project.json``, the last
rendered image ``render.png`` and a small ``thumb.jpg`` for the gallery.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from geo import Region
from osm.layers import LAYERS, default_layers
from render import style as S

PROJECT_FILE = "project.json"
RENDER_FILE = "render.png"
THUMB_FILE = "thumb.jpg"
FORMAT_VERSION = 2  # written into project.json; 2: bundled fonts (1: 0.2.0 or earlier, macOS fonts)
# Output size limits: below 256 px the furniture (title, compass) no longer fits; above 20 000 px a
# render needs more memory than most machines have (several float images of that size).
MIN_IMAGE_PX, MAX_IMAGE_PX = 256, 20000
MIN_DPI, MAX_DPI = 30, 1200
# Gallery thumbnails: longest side in pixels.
THUMB_PX = 360

# Pixel sizes for common screens and print formats (pixels = inches × dpi).
SIZE_PRESETS: list[tuple[str, int, int, int]] = [
    # label, width px, height px, dpi
    ("Screen 1920 × 1080", 1920, 1080, 96),
    ("Screen 4K 3840 × 2160", 3840, 2160, 144),
    ("Square 2048", 2048, 2048, 150),
    ("Instagram portrait 1080 × 1350", 1080, 1350, 96),
    ("A4 portrait 300 dpi", 2480, 3508, 300),
    ("A4 landscape 300 dpi", 3508, 2480, 300),
    ("A3 portrait 300 dpi", 3508, 4961, 300),
    ("A3 landscape 300 dpi", 4961, 3508, 300),
    ("A2 portrait 200 dpi", 3307, 4677, 200),
    ("Poster 50 × 70 cm 150 dpi", 2953, 4134, 150),
    ("Poster 18 × 24 in 200 dpi", 3600, 4800, 200),
]


@dataclass
class Output:
    """Final image size in pixels plus the DPI written into exported files."""
    width: int = 3000
    height: int = 2250
    dpi: int = 300
    # Off: resizing the region in the picker may change its shape; the image height follows.
    lock_aspect: bool = True

    def to_dict(self):
        return {"width": self.width, "height": self.height, "dpi": self.dpi, "lock_aspect": self.lock_aspect}

    @classmethod
    def from_dict(cls, d):
        o = cls()
        for k in ("width", "height", "dpi"):
            if k in d:
                setattr(o, k, int(d[k]))
        o.lock_aspect = bool(d.get("lock_aspect", True))
        return o


@dataclass
class Project:
    """Everything needed to re-render a map: region, layer filter, style and output size."""
    name: str = "Untitled map"
    region: Region = field(default_factory=Region)
    layers: dict = field(default_factory=default_layers)
    style_name: str = "Cartographic"
    style: dict = field(default_factory=lambda: S.preset_params("Cartographic"))
    output: Output = field(default_factory=Output)
    path: str = ""          # folder on disk ('' = not saved yet)
    created: str = ""

    def to_dict(self) -> dict:
        return {
            "format": FORMAT_VERSION, "app": "RenderOSM", "name": self.name,
            "created": self.created or _now(), "modified": _now(),
            "region": self.region.to_dict(), "layers": dict(self.layers),
            "style_name": self.style_name,
            # store only differences from the schema defaults: compact and forward compatible
            # Only differences from the schema defaults: compact files, and parameters added in later
            # versions get their defaults when old projects are loaded.
            "style": {k: v for k, v in self.style.items() if S.DEFAULTS.get(k) != v},
            "output": self.output.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        p = cls()
        p.name = d.get("name", p.name)
        p.region = Region.from_dict(d.get("region", {}))
        lay = default_layers()
        # Start from defaults so layers added after the project was saved get sensible values.
        lay.update({k: bool(v) for k, v in d.get("layers", {}).items() if k in lay})
        p.layers = lay
        p.style_name = d.get("style_name", "Custom")
        style = d.get("style", {})
        if d.get("format", 1) < 2:  # saved with 0.2.0 or earlier: macOS fonts -> bundled look-alikes
            style = S.migrate_fonts(style)
        p.style = S.resolve(style)
        p.output = Output.from_dict(d.get("output", {}))
        p.created = d.get("created", "")
        return p

    def copy(self) -> "Project":
        """Deep copy via the JSON round trip (the same path as saving and loading)."""
        q = Project.from_dict(json.loads(json.dumps(self.to_dict())))
        q.path = self.path
        return q


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def slugify(name: str) -> str:
    """Folder-safe version of a project name (keeps letters incl. umlauts, digits, - and _)."""
    s = re.sub(r"[^\w\- ]+", "", name, flags=re.UNICODE).strip().replace(" ", "_")
    return s[:60] or "map"


def save_project(project: Project, projects_dir: Path, image: np.ndarray | None = None,
                 folder: Path | None = None) -> Path:
    """Save to `folder` (or a new folder named after the project). Returns the folder."""
    if folder is None:
        base = Path(projects_dir) / slugify(project.name)
        folder = base
        i = 2
        # Never overwrite a different project with the same name: append _2, _3, ...
        while folder.exists() and (folder / PROJECT_FILE).exists() and str(folder) != project.path:
            folder = base.with_name(f"{base.name}_{i}")
            i += 1
    folder.mkdir(parents=True, exist_ok=True)
    d = project.to_dict()
    (folder / PROJECT_FILE).write_text(json.dumps(d, indent=2, ensure_ascii=False))
    if image is not None:
        import cv2
        rgb = cv2.cvtColor(image, cv2.COLOR_RGBA2BGR)
        cv2.imwrite(str(folder / RENDER_FILE), rgb, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        h, w = rgb.shape[:2]
        # The gallery only needs small thumbnails; loading the full render for each card would be slow.
        k = THUMB_PX / max(h, w)
        thumb = cv2.resize(rgb, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(folder / THUMB_FILE), thumb, [cv2.IMWRITE_JPEG_QUALITY, 88])
    project.path = str(folder)
    project.created = d["created"]
    return folder


def load_project(path: Path) -> tuple[Project, Path | None]:
    """Load from a project folder or a project.json path. Returns (project, render image path)."""
    path = Path(path)
    folder = path if path.is_dir() else path.parent
    d = json.loads((folder / PROJECT_FILE).read_text())
    p = Project.from_dict(d)
    p.path = str(folder)
    img = folder / RENDER_FILE
    return p, (img if img.exists() else None)


@dataclass
class ProjectInfo:
    """Gallery entry: read from project.json without loading the render."""
    name: str
    folder: Path
    thumb: Path | None
    modified: str
    style_name: str


def list_projects(projects_dir: Path) -> list[ProjectInfo]:
    """Projects found in `projects_dir`, newest first. Any folder with a project.json counts."""
    out = []
    try:
        entries = list(Path(projects_dir).iterdir())
    except OSError:
        return out
    for f in entries:
        pj = f / PROJECT_FILE
        if not pj.is_file():
            continue
        try:
            d = json.loads(pj.read_text())
        except (OSError, ValueError):
            continue
        th = f / THUMB_FILE
        out.append(ProjectInfo(d.get("name", f.name), f, th if th.exists() else None,
                               d.get("modified", ""), d.get("style_name", "")))
    out.sort(key=lambda p: p.modified, reverse=True)
    return out


def delete_project(folder: Path) -> None:
    """Delete a project folder, but only if it really is a project (contains project.json)."""
    folder = Path(folder)
    if (folder / PROJECT_FILE).is_file():
        shutil.rmtree(folder)


# (label, center lat, center lon, width km). The first entries lie inside the Regierungsbezirk
# Köln extract used during development, so they work offline with that file.
REGION_PRESETS: list[tuple[str, float, float, float]] = [
    ("Köln – Altstadt & Rhein", 50.9413, 6.9583, 3.0),
    ("Bonn – Zentrum", 50.7340, 7.1000, 2.5),
    ("Aachen – Dom & Altstadt", 50.7753, 6.0839, 2.0),
    ("Prague – Old Town", 50.0870, 14.4180, 2.5),
    ("Paris – Île de la Cité", 48.8550, 2.3450, 3.0),
    ("Venice", 45.4375, 12.3358, 3.5),
    ("Amsterdam – Canal Ring", 52.3700, 4.8900, 3.0),
    ("Barcelona – Eixample", 41.3925, 2.1650, 3.5),
    ("London – Westminster", 51.5030, -0.1270, 3.0),
    ("Rome – Centro Storico", 41.8990, 12.4760, 3.0),
    ("Manhattan – Midtown", 40.7560, -73.9850, 3.5),
    ("San Francisco – Downtown", 37.7900, -122.4100, 4.0),
    ("Kyoto – Gion", 35.0036, 135.7750, 3.0),
    ("Istanbul – Golden Horn", 41.0170, 28.9700, 4.0),
    ("Palmanova – star fortress", 45.9055, 13.3097, 2.0),
    ("Naarden – star fort", 52.2960, 5.1620, 2.0),
]

__all__ = ["Project", "Output", "save_project", "load_project", "list_projects", "delete_project",
           "SIZE_PRESETS", "REGION_PRESETS", "LAYERS"]
