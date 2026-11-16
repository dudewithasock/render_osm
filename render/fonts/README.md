# Bundled fonts

The map styles use these fonts for labels, titles and frames. They are free look-alikes of the
macOS system fonts the styles were first designed with. They render the same on every computer.

All of them are licensed under the **SIL Open Font License 1.1** (each folder contains its
`OFL.txt`). The OFL allows using the fonts for any purpose, including **commercial work such as
selling prints or images made with them**. The font files may be redistributed with their license,
but they may not be sold on their own.

| Font | Replaces (macOS) | Used by | Files | Source |
|---|---|---|---|---|
| Inter | Helvetica Neue | Default labels: Cartographic, Noir Poster, Ivory Poster | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Inter) |
| Jost | Futura | Noir Poster title, default title font | Medium, Bold, Medium Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Jost) |
| JetBrains Mono | Menlo | Blueprint, coordinate frame | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/JetBrains+Mono) |
| Playfair Display | Didot | Ivory Poster title | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Playfair+Display) |
| Pinyon Script | Snell Roundhand | Watercolor | Regular | [Google Fonts](https://fonts.google.com/specimen/Pinyon+Script) |
| Libre Baskerville | Baskerville | Vintage | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Libre+Baskerville) |
| Kalam | Bradley Hand | Pencil Sketch | Regular, Bold | [Google Fonts](https://fonts.google.com/specimen/Kalam) |
| Barlow Condensed | Avenir Next Condensed | Neon Night | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Barlow+Condensed) |
| Nunito Sans | Avenir Next | Pastel Blocks | Regular, Bold, Italic, Bold Italic | [Google Fonts](https://fonts.google.com/specimen/Nunito+Sans) |

The files are the static instances served by [Google Fonts](https://fonts.google.com); the
licenses come from the [google/fonts](https://github.com/google/fonts) repository. Missing
variants are synthesized when drawing: bold by thickening the outlines, and italic by slanting
the glyphs, except for the script and handwriting fonts. The registry with the file names is
[`render/typefaces.py`](../typefaces.py).
