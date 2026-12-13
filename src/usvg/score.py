"""Render an SVG and measure how far it is from the image it was made from.

The model can drop or invent elements and still return a valid file, so every
conversion is compared with its input. The score is SSIM (0 to 1); the map
shows where the two differ.
"""

import io
from dataclasses import dataclass, field

import numpy as np
import resvg_py
from PIL import Image, ImageFilter
from skimage.metrics import structural_similarity

COMPARE_WIDTH = 512
GRID = 8                 # the image is divided into GRID x GRID cells for flagging
BLUR = 4                 # px; hides small shifts in edges and text so only real differences remain
PIXEL_DIFFERENCE = 0.25  # a pixel differs when a blurred colour channel is this far off (0 to 1)
CELL_SHARE = 0.10        # a cell is flagged when this share of its pixels differ


@dataclass
class Score:
    ssim: float
    flagged: list = field(default_factory=list)   # (column, row) of grid cells where the pictures differ
    rendered: Image.Image | None = None
    difference: Image.Image | None = None         # the render with differing areas tinted red


def render(svg_text, width=COMPARE_WIDTH):
    """Render an SVG to an RGB image of the given width on a white background."""
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg_text, width=width, background="#ffffff"))
    return Image.open(io.BytesIO(png)).convert("RGB")


def render_png(svg_text, width):
    """PNG bytes of an SVG at the given width, keeping transparency."""
    return bytes(resvg_py.svg_to_bytes(svg_string=svg_text, width=width))


def compare(svg_text, reference, width=COMPARE_WIDTH):
    """Compare a rendered SVG with the reference image it should depict.

    SSIM gives the overall score. Flagging uses a blurred colour difference
    instead, because on the benchmark it separated missing or invented elements
    from harmless small shifts far better than SSIM did. Thin lines, such as a
    missing arrow, can still go unflagged.
    """
    rendered = render(svg_text, width)
    target = reference.convert("RGB").resize(rendered.size, Image.Resampling.BICUBIC)
    ssim = structural_similarity(np.asarray(rendered.convert("L"), dtype=np.float64),
                                 np.asarray(target.convert("L"), dtype=np.float64), data_range=255)

    blur = ImageFilter.GaussianBlur(BLUR)
    gap = np.abs(np.asarray(rendered.filter(blur), dtype=np.float64)
                 - np.asarray(target.filter(blur), dtype=np.float64)).max(axis=2) / 255
    differs = gap > PIXEL_DIFFERENCE
    height, width_px = differs.shape
    flagged = []
    for row in range(GRID):
        for column in range(GRID):
            cell = differs[row * height // GRID:(row + 1) * height // GRID,
                           column * width_px // GRID:(column + 1) * width_px // GRID]
            if cell.size and cell.mean() > CELL_SHARE:
                flagged.append((column, row))

    weight = np.clip(gap / 0.5, 0.0, 1.0)[..., None] * 0.8
    red = np.array([220.0, 38.0, 38.0])
    tinted = np.asarray(rendered, dtype=np.float64) * (1 - weight) + red * weight
    return Score(ssim=round(float(ssim), 3), flagged=flagged, rendered=rendered,
                 difference=Image.fromarray(tinted.astype(np.uint8)))


def same_picture(svg_a, svg_b, threshold=0.995):
    """True if two SVGs render almost identically. Used to check that cleanup changed nothing visible."""
    a = np.asarray(render(svg_a).convert("L"), dtype=np.float64)
    b_image = render(svg_b)
    if b_image.size != (a.shape[1], a.shape[0]):
        return False
    b = np.asarray(b_image.convert("L"), dtype=np.float64)
    return structural_similarity(a, b, data_range=255) >= threshold
