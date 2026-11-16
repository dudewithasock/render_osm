"""Fonts bundled with the app (render/fonts/), all under the SIL Open Font License 1.1.

The styles were designed with macOS system fonts. Those fonts are licensed for use on a Mac, they
are missing on Windows and Linux, and their licenses say little about selling what you make with
them. The bundled look-alikes render identically everywhere, and the OFL explicitly allows any use
of images made with them, including selling prints. The only restriction concerns the font files
themselves: they may be redistributed (with their OFL.txt) but not sold on their own.

Plain Python (no skia import), so the GUI can list the families cheaply.
"""
from __future__ import annotations

from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent / "fonts"

# family -> files per variant (regular, bold, italic, bold italic). A missing variant is synthesized
# from the nearest one by make_font(): fake bold (emboldened outlines) and, unless the family is
# already slanted (scripts, handwriting), fake italic (skewed glyphs).
BUNDLED: dict[str, dict] = {
    "Inter": {
        "files": ("Inter-Regular.ttf", "Inter-Bold.ttf", "Inter-Italic.ttf", "Inter-BoldItalic.ttf"),
        "replaces": "Helvetica Neue"},
    # Jost Medium: macOS "Futura" is Futura Medium, Jost Regular would look too light.
    "Jost": {
        "files": ("Jost-Medium.ttf", "Jost-Bold.ttf", "Jost-MediumItalic.ttf", "Jost-BoldItalic.ttf"),
        "replaces": "Futura"},
    "JetBrains Mono": {
        "files": ("JetBrainsMono-Regular.ttf", "JetBrainsMono-Bold.ttf", "JetBrainsMono-Italic.ttf",
                  "JetBrainsMono-BoldItalic.ttf"),
        "replaces": "Menlo"},
    "Playfair Display": {
        "files": ("PlayfairDisplay-Regular.ttf", "PlayfairDisplay-Bold.ttf", "PlayfairDisplay-Italic.ttf",
                  "PlayfairDisplay-BoldItalic.ttf"),
        "replaces": "Didot"},
    "Pinyon Script": {
        "files": ("PinyonScript-Regular.ttf", None, None, None),
        "replaces": "Snell Roundhand", "slanted": True},
    "Libre Baskerville": {
        "files": ("LibreBaskerville-Regular.ttf", "LibreBaskerville-Bold.ttf", "LibreBaskerville-Italic.ttf",
                  "LibreBaskerville-BoldItalic.ttf"),
        "replaces": "Baskerville"},
    "Kalam": {
        "files": ("Kalam-Regular.ttf", "Kalam-Bold.ttf", None, None),
        "replaces": "Bradley Hand", "slanted": True},
    "Barlow Condensed": {
        "files": ("BarlowCondensed-Regular.ttf", "BarlowCondensed-Bold.ttf", "BarlowCondensed-Italic.ttf",
                  "BarlowCondensed-BoldItalic.ttf"),
        "replaces": "Avenir Next Condensed"},
    "Nunito Sans": {
        "files": ("NunitoSans-Regular.ttf", "NunitoSans-Bold.ttf", "NunitoSans-Italic.ttf",
                  "NunitoSans-BoldItalic.ttf"),
        "replaces": "Avenir Next"},
}


def bundled_families() -> list[str]:
    return sorted(BUNDLED)


def font_file(family: str, bold: bool = False, italic: bool = False) -> tuple[Path, bool, bool] | None:
    """(file, synthesize bold, synthesize italic) of a bundled family, or None if it is not bundled."""
    spec = BUNDLED.get(family)
    if spec is None:
        return None
    regular, bold_f, italic_f, both_f = spec["files"]
    # Best available file, then what still has to be synthesized on top of it.
    if bold and italic and both_f:
        return FONT_DIR / family / both_f, False, False
    if italic and italic_f:
        return FONT_DIR / family / italic_f, bold, False
    if bold and bold_f:
        return FONT_DIR / family / bold_f, False, italic and not spec.get("slanted", False)
    return FONT_DIR / family / regular, bold, italic and not spec.get("slanted", False)
