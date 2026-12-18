"""Write text the model drew as shapes as real text.

The model sometimes draws a large or stylised number as outlines: "2,447" as
a handful of paths that look nearly right but cannot be reworded, and often
say the wrong digits. The text check reports such places as missing text.
This puts a <text> element with the image's words in their place, fitted to
the ink in the image: its colour, whether it is bold, and the box the letters
fill. Shapes lying entirely inside that box, the old outlines, are removed.

The font is the reader's sans-serif, so a display face comes out plainer than
in the image; the words, size and place are right and can be edited.
"""

import numpy as np

from . import geometry, palette, region
from .ops import UID, Document, _local, normalise_colour

INK = 0.25           # a pixel this far from the background (0 to 1, per channel) is ink
BOLD = 0.3           # ink covering more than this share of its own box reads as bold
PAD = 0.15           # shapes inside the box widened by this share of its height are the old letters
FITS = 3             # rounds of measuring the new text and moving it onto the ink
SAME_INK = 0.12      # a shape this close in colour (OKLab) to the ink can be one of the old letters


def ink(image, area):
    """(colour, bold, ink box as sheet shares) of the text in an area of the image, or None if none is found."""
    width, height = image.size
    x, y, w, h = area
    left, top = max(0, int(x * width)), max(0, int(y * height))
    right, bottom = min(width, int(np.ceil((x + w) * width))), min(height, int(np.ceil((y + h) * height)))
    if right - left < 3 or bottom - top < 3:
        return None
    pixels = np.asarray(image.convert("RGB").crop((left, top, right, bottom)), dtype=np.float64) / 255
    frame = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    background = np.median(frame, axis=0)
    gap = np.abs(pixels - background).max(axis=2)
    mask = gap > INK
    if mask.sum() < 4:
        return None
    rows, columns = np.where(mask)
    strong = pixels[mask & (gap >= np.quantile(gap[mask], 0.5))]        # the solid middle of strokes, not their edges
    colour = "#" + "".join(f"{round(channel * 255):02x}" for channel in np.median(strong, axis=0))
    top_row, bottom_row, first, last = rows.min(), rows.max() + 1, columns.min(), columns.max() + 1
    cover = mask[top_row:bottom_row, first:last].mean()
    box = ((left + first) / width, (top + top_row) / height, (last - first) / width, (bottom_row - top_row) / height)
    return colour, bool(cover > BOLD), box


def write_ops(document, image, words, area):
    """Operations that write `words` as text over the area, in place of shapes drawing them; None when the
    area does not look like one line of text."""
    found = ink(image, area)
    if found is None or not words.strip():
        return None
    colour, bold, (ix, iy, iw, ih) = found
    sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(document)
    left, top, width, height = sheet_x + ix * sheet_w, sheet_y + iy * sheet_h, iw * sheet_w, ih * sheet_h
    if height > 1.2 * width and len(words.strip()) > 1:
        return None                                        # taller than wide: not one line of text
    add = {"op": "add", "shape": "text", "x": left, "y": top + height, "text": words.strip(), "size": height * 1.3,
           "fill": colour, "length": width, "weight": "bold" if bold else "normal"}
    for _ in range(FITS):
        trial = Document(document.to_svg())
        trial.apply([add])
        uid = trial.created[-1]
        box = geometry.boxes(trial, [uid])[uid]
        if not box or box[2] <= 0 or box[3] <= 0:
            return None
        # Scale to the ink's height, stretch to its width, then move onto it.
        add["size"] *= height / box[3]
        add["length"] *= width / box[2]
        add["x"] += left - box[0]
        add["y"] += (top + height) - (box[1] + box[3])
    pad = PAD * ih
    widened = (area[0] - pad, area[1] - pad, area[2] + 2 * pad, area[3] + 2 * pad)
    old = [uid for uid in region.inside(document, region.check_area(widened)) if _letters(document, uid, colour)]
    rounded = {key: round(float(value), 2) if isinstance(value, (float, np.floating)) else value
               for key, value in add.items()}
    return [rounded] + [{"op": "remove", "uid": uid} for uid in old]


def _letters(document, uid, colour):
    """Whether everything the element draws is in the ink's colour, as the old letters' outlines are.
    A picture that happens to lie inside the box, such as part of an emblem, is in other colours."""
    parents = {child: parent for parent in document.root.iter() for child in parent}

    def painted(element, name):
        node = element
        while node is not None:
            value = node.get(name)
            if value:
                return value
            node = parents.get(node)
        return "#000000" if name == "fill" else "none"

    seen = False
    for element in document.find(uid).iter():
        if len(element) or _local(element.tag) in ("defs", "clipPath", "mask", "title", "desc"):
            continue
        for name in ("fill", "stroke"):
            value = normalise_colour(painted(element, name))
            if value in ("none", "transparent"):
                continue
            if not palette._HEX.fullmatch(value) or palette.distance(value, colour) > SAME_INK:
                return False
            seen = True
    return seen
