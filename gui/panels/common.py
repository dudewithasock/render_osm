"""Shared widgets and helpers for the dockable panels."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from imgui_bundle import ImVec4, hello_imgui, imgui

RED = ImVec4(1.0, 0.45, 0.4, 1.0)
GREEN = ImVec4(0.45, 0.85, 0.5, 1.0)
DIM = ImVec4(0.6, 0.6, 0.62, 1.0)
ACCENT = ImVec4(0.98, 0.6, 0.25, 1.0)

# A render at this fraction of the output size or more counts as the full render (not a preview).
FULL_SCALE = 0.999


def help_marker(text: str):
    """Dear ImGui's '(?)' idiom: a dimmed marker with a wrapped tooltip."""
    imgui.same_line()
    imgui.text_disabled("(?)")
    if imgui.begin_item_tooltip():
        imgui.push_text_wrap_pos(imgui.get_font_size() * 32)
        imgui.text_unformatted(text)
        imgui.pop_text_wrap_pos()
        imgui.end_tooltip()


def right_align(width: float):
    """Continue on the same line, right-aligned for an item of `width`."""
    imgui.same_line()
    avail = imgui.get_content_region_avail().x
    imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + max(0.0, avail - width))


def em(n: float) -> float:
    """Size in multiples of the font size: scales with DPI and font settings, unlike raw pixels."""
    return hello_imgui.em_size(n)


def fmt_bytes(n: int) -> str:
    """Human-readable byte counts (downloads, cache sizes)."""
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} kB"
    if n < 1024 ** 3:
        return f"{n / 1024 / 1024:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


def short_path(path: str, max_len: int = 42) -> str:
    """Path for display: home as ~, long paths shortened to their last two parts."""
    home = str(Path.home())
    p = "~" + path[len(home):] if path.startswith(home) else path
    if len(p) > max_len:
        parts = Path(p).parts
        p = "…/" + "/".join(parts[-2:])
    return p


def reveal(path: str):
    """Open a folder in Finder / Explorer / the desktop's file manager."""
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        elif sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
    except OSError:
        pass
