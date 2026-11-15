"""Layers panel: feature filter with per-layer counts."""
from __future__ import annotations

from imgui_bundle import imgui

from osm.layers import CATEGORIES, GROUP_LABELS, LAYERS, default_layers

from .common import help_marker, right_align


class LayersPanel:
    """Feature filter: per-category tri-state checkboxes and per-layer checkboxes with counts."""
    def __init__(self, app):
        self.app = app

    def gui(self):
        app = self.app
        lay = app.project.layers
        counts = app.counts
        if imgui.button("All"):
            for l in LAYERS:
                lay[l.key] = True
            app.on_layers_changed()
        imgui.same_line()
        if imgui.button("None"):
            for l in LAYERS:
                lay[l.key] = False
            app.on_layers_changed()
        imgui.same_line()
        if imgui.button("Defaults"):
            lay.update(default_layers())
            app.on_layers_changed()
        help_marker("Only enabled layers are downloaded and drawn. Counts show the features found in "
                    "the loaded data (after the next render).")
        imgui.separator()
        for cat in CATEGORIES:
            items = [l for l in LAYERS if l.category == cat]
            n_on = sum(1 for l in items if lay.get(l.key))
            # Tri-state category checkbox: Dear ImGui draws a dash when the mixed_value item flag is set.
            mixed = 0 < n_on < len(items)
            if mixed:
                imgui.push_item_flag(imgui.ItemFlags_.mixed_value, True)
            c, v = imgui.checkbox(f"##cat_{cat}", n_on == len(items))
            if mixed:
                imgui.pop_item_flag()
            if c:
                for l in items:
                    lay[l.key] = v
                app.on_layers_changed()
            imgui.same_line()
            # Open on first display only; afterwards ImGui remembers the user's choice.
            imgui.set_next_item_open(True, imgui.Cond_.once)
            if imgui.tree_node(cat):
                for l in items:
                    c, v = imgui.checkbox(l.label, bool(lay.get(l.key)))
                    if c:
                        lay[l.key] = v
                        app.on_layers_changed()
                    if imgui.is_item_hovered():
                        groups = ", ".join(GROUP_LABELS[g] for g in l.groups)
                        imgui.set_tooltip(f"{l.help + chr(10) if l.help else ''}Data group: {groups}")
                    key = "coastline" if l.key == "sea" else l.key
                    if key in counts:
                        txt = f"{counts[key]:,}"
                        right_align(imgui.calc_text_size(txt).x)
                        imgui.text_disabled(txt)
                imgui.tree_pop()
