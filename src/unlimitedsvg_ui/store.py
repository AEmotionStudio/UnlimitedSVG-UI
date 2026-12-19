"""Conversions kept on disk, so the workspace remembers them between runs.

One folder per conversion under data/history in the checkout (see paths.py):

    input.png        the uploaded image, flattened
    thumb.png        a small copy for lists
    meta.json        name, state, attempts, scores, warnings. States: queued, running,
                     finishing (generation over, result being scored), done, failed, cancelled
    attempt-N.svg    each attempt that produced an SVG, padding trimmed, not cleaned
    attempt-N.json   that attempt cleaned and compared with the image, so choosing it is quick
    result.svg       the chosen attempt after cleanup
    doc.svg          the working document (result.svg plus edits, with element uids)
    history.json     undo and redo steps for doc.svg
"""

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

from .paths import WINDOWS, history_dir

MAX_ITEMS = 100
BUSY = ("queued", "running", "finishing")   # states in which the worker still owns a conversion
_ID = re.compile(r"^[0-9a-f]{32}$")


def _patient(action, *args, **kwargs):
    """Do something to a file, waiting a moment if it is in use. Windows refuses to replace or delete a file that is
    being read, even by this program; elsewhere that is allowed and this never waits."""
    for _ in range(80 if WINDOWS else 0):
        try:
            return action(*args, **kwargs)
        except PermissionError:
            time.sleep(0.025)
    return action(*args, **kwargs)


def default_root():
    return history_dir()


class Store:
    def __init__(self, root=None, max_items=MAX_ITEMS):
        self.root = Path(root) if root else default_root()
        self.max_items = max_items
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()    # the worker and the page both update meta.json

    def folder(self, job_id):
        """The folder of one conversion. Raises KeyError for an id that is malformed or unknown."""
        if not isinstance(job_id, str) or not _ID.match(job_id):
            raise KeyError(job_id)
        folder = self.root / job_id
        if not (folder / "meta.json").exists():
            raise KeyError(job_id)
        return folder

    # ---- items ------------------------------------------------------------

    def create(self, name, image):
        job_id = uuid.uuid4().hex
        folder = self.root / job_id
        folder.mkdir()
        image.save(folder / "input.png")
        thumb = image.copy()
        thumb.thumbnail((256, 256))
        thumb.save(folder / "thumb.png")
        meta = {"id": job_id, "name": Path(name or "image").stem or "image", "created": time.time(),
                "width": image.width, "height": image.height, "state": "queued",
                "attempts": [], "chosen": None, "ssim": None, "flagged_cells": [],
                "warnings": [], "notes": [], "edited": False, "message": None}
        self.save_meta(meta)
        return meta

    def replace_image(self, job_id, image):
        """Put a new source image in place, as when ComfyUI has drawn the picture for text-to-SVG."""
        folder = self.folder(job_id)
        image.save(folder / "input.png")
        thumb = image.copy()
        thumb.thumbnail((256, 256))
        thumb.save(folder / "thumb.png")
        return self.update(job_id, width=image.width, height=image.height)

    def meta(self, job_id):
        return json.loads(_patient((self.folder(job_id) / "meta.json").read_text, encoding="utf-8"))

    def save_meta(self, meta):
        path = self.root / meta["id"] / "meta.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(meta), encoding="utf-8")
        _patient(temporary.replace, path)     # a reader never sees a half-written file

    def update(self, job_id, **changes):
        with self._lock:
            meta = self.meta(job_id)
            meta.update(changes)
            self.save_meta(meta)
            return meta

    def list(self):
        """Every conversion, newest first."""
        items = []
        for folder in self.root.iterdir():
            try:
                items.append(json.loads(_patient((folder / "meta.json").read_text, encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(items, key=lambda meta: meta["created"], reverse=True)

    def delete(self, job_id):
        _patient(shutil.rmtree, self.folder(job_id))

    def prune(self, keep=()):
        """Remove the oldest finished conversions beyond the cap. Returns the ids removed."""
        removed = []
        items = self.list()
        for meta in items[self.max_items:]:
            if meta["id"] in keep or meta["state"] in BUSY:
                continue
            self.delete(meta["id"])
            removed.append(meta["id"])
        return removed

    # ---- files ------------------------------------------------------------

    def image(self, job_id):
        with Image.open(self.folder(job_id) / "input.png") as image:
            return image.convert("RGB")

    def read(self, job_id, filename):
        """Text of a file in the conversion's folder, or None if it does not exist."""
        path = self.folder(job_id) / filename
        return _patient(path.read_text, encoding="utf-8") if path.exists() else None

    def write(self, job_id, filename, text):
        path = self.folder(job_id) / filename
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        _patient(temporary.replace, path)

    def remove(self, job_id, filename):
        _patient((self.folder(job_id) / filename).unlink, missing_ok=True)

    def path(self, job_id, filename):
        return self.folder(job_id) / filename
