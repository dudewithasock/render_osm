"""Background render engine running in a separate process.

skia-python keeps the GIL while drawing, so rendering in a thread would stall the
GUI. The engine process owns all parsed OSM data, renders on request and returns
images through shared memory. Newer preview requests supersede older ones
(coalescing + cooperative cancellation through a shared job id).
"""
from __future__ import annotations

import multiprocessing as mp
import queue
import threading
import time
import traceback
from collections import OrderedDict
from multiprocessing import shared_memory
from pathlib import Path

import numpy as np

# Parsed layer files kept in the engine's memory (least recently used dropped): enough for a few
# regions with all their cache pieces, so moving back and forth needs no re-parsing.
PARSED_FILES_MAX = 40
# Export file settings: JPEG quality (94: no visible artefacts at about half the PNG size) and PNG
# compression level (4: much faster than 9 for poster sizes, ~10 % larger files).
JPEG_QUALITY = 94
PNG_COMPRESS_LEVEL = 4
# The listener thread wakes up this often (s) to notice that the engine process has died.
LISTEN_POLL_S = 0.5


# ============================================================================================= worker side
def _worker_main(cmd_q, res_q, current_preview, export_cancel):  # pragma: no cover - runs in subprocess
    """Engine process main loop. Never returns until a 'quit' command arrives.

    Messages to the GUI (res_q): progress, stats (feature counts), done (image in shared memory),
    cancelled, error."""
    # Heavy imports happen here, in the child process; the GUI process never imports skia at
    # start-up just for the engine.
    from geo import Region
    from osm import parse
    from render.renderer import RenderCancelled, Renderer

    # LRU of parsed group files: a style change re-renders without touching the disk at all.
    parsed: OrderedDict[str, dict] = OrderedDict()

    def load(files: dict[str, str]):
        dicts = []
        for group, paths in files.items():
            # a group may come from several cache pieces; merge_layers drops their duplicates
            for path in ([paths] if isinstance(paths, str) else paths):
                key = f"{group}|{path}"
                if key in parsed:
                    parsed.move_to_end(key)
                else:
                    parsed[key] = parse.parse_file(Path(path), group)
                    while len(parsed) > PARSED_FILES_MAX:
                        parsed.popitem(last=False)
                dicts.append(parsed[key])
        return parse.merge_layers(dicts)

    while True:
        cmd = cmd_q.get()
        # Drain everything queued while the previous job ran. Exports always run, but of several queued
        # previews only the newest matters (e.g. while a slider is being dragged).
        pending = [cmd]
        while True:
            try:
                pending.append(cmd_q.get_nowait())
            except queue.Empty:
                break
        if any(c["type"] == "quit" for c in pending):
            return
        renders = [c for c in pending if c["type"] == "render"]
        others = [c for c in pending if c["type"] != "render"]
        todo = others + renders[-1:]
        for c in todo:
            job = c["job"]
            is_export = c["type"] == "export"
            last = [0.0, ""]

            # Throttled: only report changes of >= 2 % or a new stage, to keep the queue small.
            def progress(frac, msg, job=job):
                if frac - last[0] >= 0.02 or msg != last[1] or frac >= 1.0:
                    last[0], last[1] = frac, msg
                    res_q.put({"type": "progress", "job": job, "frac": frac, "msg": msg})

            if is_export:
                export_cancel.value = 0

                def cancelled():
                    return export_cancel.value == 1
            else:
                # A preview is obsolete as soon as the GUI has requested a newer one.
                def cancelled(job=job):
                    return current_preview.value != job
            try:
                if cancelled():
                    continue
                t0 = time.time()
                progress(0.0, "Loading data")
                feats = load(c["files"])
                counts = {k: int(v.n) for k, v in feats.items()}
                res_q.put({"type": "stats", "job": job, "counts": counts, "parse_time": time.time() - t0})
                region = Region.from_dict(c["region"])
                r = Renderer(feats, region, c["W"], c["H"], c["style"], c["layers"], progress, cancelled)
                img = r.run()
                info = {"timings": r.timings, "render_time": time.time() - t0}
                if is_export and c.get("out_path"):
                    progress(0.97, "Saving file")
                    _save_image(img, c["out_path"], c.get("dpi", 300))
                    info["saved"] = c["out_path"]
                # Hand the image over through shared memory: only its name goes through the queue, so a
                # 27 MB image is not pickled through a pipe. track=False: the GUI side unlinks the segment.
                shm = shared_memory.SharedMemory(create=True, size=img.nbytes, track=False)
                np.ndarray(img.shape, np.uint8, shm.buf)[:] = img
                res_q.put({"type": "done", "job": job, "kind": c["type"], "shm": shm.name,
                           "shape": img.shape, "info": info, "scale": c.get("scale", 1.0)})
                shm.close()
            except RenderCancelled:
                res_q.put({"type": "cancelled", "job": job})
            except Exception as ex:  # noqa: BLE001 - report everything to the GUI
                res_q.put({"type": "error", "job": job, "error": f"{type(ex).__name__}: {ex}",
                           "trace": traceback.format_exc()})


def _save_image(img: np.ndarray, path: str, dpi: int):
    """Write an export with Pillow, which (unlike OpenCV) stores the DPI in the file."""
    from PIL import Image
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    im = Image.fromarray(img[..., :3] if p.suffix.lower() in (".jpg", ".jpeg") else img)
    kw = {"dpi": (dpi, dpi)}
    if p.suffix.lower() in (".jpg", ".jpeg"):
        kw["quality"] = JPEG_QUALITY
    elif p.suffix.lower() == ".png":
        kw["compress_level"] = PNG_COMPRESS_LEVEL
    im.save(p, **kw)


# ============================================================================================= client side
class EngineClient:
    """GUI-side handle of the engine process: sends commands, collects results as events."""
    def __init__(self):
        # spawn (not fork): a clean interpreter without the GUI's OpenGL/GLFW state, which is not
        # fork-safe; it is also the only default on macOS.
        ctx = mp.get_context("spawn")
        self.cmd_q = ctx.Queue()
        self.res_q = ctx.Queue()
        # Shared integers, read by the worker at every progress step (no locking needed for one writer).
        self.current_preview = ctx.Value("q", 0, lock=False)
        self.export_cancel = ctx.Value("i", 0, lock=False)
        self.proc = ctx.Process(target=_worker_main, name="render-engine",
                                args=(self.cmd_q, self.res_q, self.current_preview, self.export_cancel),
                                daemon=True)
        self.proc.start()
        self.events: queue.Queue = queue.Queue()
        self._next = 0
        self._alive = True
        threading.Thread(target=self._listen, name="engine-listener", daemon=True).start()

    def _new_job(self) -> int:
        self._next += 1
        return self._next

    def render(self, files: dict[str, str], region: dict, W: int, H: int, style: dict, layers: dict,
               scale: float = 1.0) -> int:
        job = self._new_job()
        # Setting this first makes a running older preview cancel itself at its next progress step.
        self.current_preview.value = job
        self.cmd_q.put({"type": "render", "job": job, "files": files, "region": region, "W": W, "H": H,
                        "style": style, "layers": layers, "scale": scale})
        return job

    def export(self, files, region, W, H, style, layers, out_path: str, dpi: int = 300) -> int:
        job = self._new_job()
        self.cmd_q.put({"type": "export", "job": job, "files": files, "region": region, "W": W, "H": H,
                        "style": style, "layers": layers, "out_path": out_path, "dpi": dpi, "scale": 1.0})
        return job

    def cancel_preview(self):
        self.current_preview.value = -1

    def cancel_export(self):
        self.export_cancel.value = 1

    def poll(self) -> list[dict]:
        """All events received since the last call (non-blocking, called once per GUI frame)."""
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                return out

    def _listen(self):
        """Listener thread: blocks on the result queue so the GUI thread never waits on a pipe."""
        while self._alive:
            try:
                msg = self.res_q.get(timeout=LISTEN_POLL_S)
            except queue.Empty:
                if not self.proc.is_alive() and self._alive:
                    self.events.put({"type": "error", "job": -1, "error": "Render engine stopped unexpectedly"})
                    return
                continue
            except (EOFError, OSError):
                return
            if msg.get("type") == "done":
                try:
                    shm = shared_memory.SharedMemory(name=msg["shm"], track=False)
                    # Copy out, then unlink: the segment would otherwise outlive both processes.
                    arr = np.ndarray(msg["shape"], np.uint8, shm.buf).copy()
                    shm.close()
                    shm.unlink()
                    msg["image"] = arr
                except FileNotFoundError:
                    msg = {"type": "error", "job": msg["job"], "error": "Lost render result"}
            self.events.put(msg)

    def shutdown(self):
        self._alive = False
        try:
            self.cmd_q.put({"type": "quit"})
            self.proc.join(timeout=2)
        except Exception:  # noqa: BLE001
            pass
        if self.proc.is_alive():
            self.proc.terminate()
