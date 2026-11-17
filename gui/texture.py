"""OpenGL textures for imgui (numpy RGBA -> GL texture, with mipmaps for smooth zoom-out)."""
from __future__ import annotations

import cv2
import numpy as np
from imgui_bundle import imgui
from OpenGL import GL

# GL objects may only be deleted in the thread that owns the GL context (the GUI thread) and not
# while a frame still references them, so deletions are deferred to the start of the next frame.
_trash: list[int] = []
_max_size: int | None = None
# Texture size limit assumed when OpenGL cannot be asked (every OpenGL 3 driver supports at least 8192).
FALLBACK_MAX_TEXTURE = 8192


def max_texture_size() -> int:
    global _max_size
    if _max_size is None:
        try:
            _max_size = int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE))
        except Exception:  # noqa: BLE001
            _max_size = FALLBACK_MAX_TEXTURE
    return _max_size


class Texture:
    def __init__(self, img: np.ndarray, mipmaps: bool = True):
        h, w = img.shape[:2]
        lim = max_texture_size()
        # GL_MAX_TEXTURE_SIZE (16384 on Apple Silicon) is a hard limit; the export keeps full size.
        if max(w, h) > lim:  # very large posters: display a downscaled copy
            k = lim / max(w, h)
            img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        if img.shape[2] == 3:
            img = np.dstack([img, np.full((h, w), 255, np.uint8)])
        img = np.ascontiguousarray(img)
        self.w, self.h = w, h
        self.mipmaps = mipmaps
        self.id = int(GL.glGenTextures(1))
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)  # rows are tightly packed (any width)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, img)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        if mipmaps:
            # Mipmaps make zoomed-out views smooth instead of aliased/sparkly (trilinear filtering).
            GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
        else:
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        self._nearest = False
        # Dear ImGui 1.92 refers to textures through ImTextureRef; a raw GL id works for user textures.
        self.ref = imgui.ImTextureRef(self.id)

    def set_nearest(self, nearest: bool):
        """Crisp pixels when zoomed in a lot."""
        if nearest == self._nearest or self.id == 0:
            return
        self._nearest = nearest
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_NEAREST if nearest else GL.GL_LINEAR)

    def release(self):
        """Schedule deletion (performed at the start of the next frame, in the GL thread)."""
        if self.id:
            _trash.append(self.id)
            self.id = 0


def collect_garbage():
    if _trash:
        GL.glDeleteTextures(len(_trash), list(_trash))
        _trash.clear()
