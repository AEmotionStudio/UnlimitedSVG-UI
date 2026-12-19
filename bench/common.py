"""Helpers shared by the benchmark scripts.

The image preparation, loop detection and repair code lives in src/unlimitedsvg_ui and is
imported from there, so the benchmark measures what the tool ships. Those
modules need only the standard library and Pillow, so this file imports
cleanly in every environment (model and scoring).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from unlimitedsvg_ui.loops import drifting_numbers, looping, tail_period, trim_loop  # noqa: E402,F401
from unlimitedsvg_ui.prepare import LLAMA_PROMPT, MODEL_SIZE, PAD_GRAY, PROMPT, flatten_alpha, prepare  # noqa: E402,F401
from unlimitedsvg_ui.repair import SVG_HEADER, extract_svg, repair_svg  # noqa: E402,F401

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def list_images(root):
    """Return (category, path) for every image under root/<category>/."""
    root = Path(root)
    found = []
    for path in sorted(root.glob("*/*")):
        if path.suffix.lower() in IMAGE_EXTS:
            found.append((path.parent.name, path))
    return found


def classify(raw, tokens, max_tokens, looped):
    """Outcome of one generation: ok, looped, truncated or invalid."""
    if looped:
        return "looped"
    if tokens >= max_tokens:
        return "truncated"
    return "ok" if extract_svg(raw) else "invalid"


class Results:
    """metrics.json for one run: a list of per-image records, saved after every image."""

    def __init__(self, out_dir, meta):
        self.path = Path(out_dir) / "metrics.json"
        self.data = {"meta": meta, "images": []}
        if self.path.exists():
            self.data["images"] = json.loads(self.path.read_text())["images"]

    def done(self, key):
        return any(record["image"] == key for record in self.data["images"])

    def add(self, record):
        self.data["images"].append(record)
        self.path.write_text(json.dumps(self.data, indent=1))


def save_output(out_dir, category, stem, raw):
    """Write the raw text, and the SVG when one can be extracted. Returns the stem path."""
    target = Path(out_dir) / category
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{stem}.txt").write_text(raw, encoding="utf-8")
    svg = extract_svg(raw)
    if svg:
        (target / f"{stem}.svg").write_text(svg, encoding="utf-8")
    return target / stem
