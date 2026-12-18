"""Tidy a model SVG without changing how it looks or flattening its structure.

Named groups and real text are what make these files worth having, so nothing
here merges groups or renames ids. Steps that should be invisible (rectangles,
attribute removal) are checked by rendering before and after; if the picture
changes, the step is dropped.
"""

import re
from statistics import median
from xml.etree import ElementTree

from .prepare import content_box
from .score import same_picture

SVG_NS = "http://www.w3.org/2000/svg"
ElementTree.register_namespace("", SVG_NS)
ElementTree.register_namespace("xlink", "http://www.w3.org/1999/xlink")

MODEL_ATTRIBUTES = ("data-ocr",)   # the model's own copy of each text string
CORNER_TOLERANCE = 4               # px by which the four corner radii of one shape may differ

_TOKEN_RE = re.compile(r"[A-Za-z]|-?(?:\d+\.?\d*|\.\d+)")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _number(value):
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _tokens(d):
    """Split path data into command letters and floats; None if anything else is in there."""
    if re.sub(r"[\s,]", "", _TOKEN_RE.sub("", d)):
        return None
    return [token if token.isalpha() else float(token) for token in _TOKEN_RE.findall(d)]


def _shape(tokens):
    """The command letters of a path and the number of values after each, e.g. 'M2H1V1H1Z0'."""
    out, count = [], 0
    for token in tokens:
        if isinstance(token, str):
            if out:
                out.append(str(count))
            out.append(token)
            count = 0
        else:
            count += 1
    return "".join(out) + str(count) if out else ""


def rect_from_path(d):
    """Rectangle attributes for path data that draws an axis-aligned rectangle, else None.

    Recognises the two forms the model writes: a plain box (M H V H Z or M V H V Z)
    and a rounded box with one curve per corner.
    """
    tokens = _tokens(d)
    if not tokens:
        return None
    shape = _shape(tokens)
    values = [token for token in tokens if not isinstance(token, str)]

    if shape == "M2H1V1H1Z0":
        x1, y1, x2, y2, x3 = values
        if x3 != x1:
            return None
        return _box(x1, y1, x2, y2)
    if shape == "M2V1H1V1Z0":
        x1, y1, y2, x2, y3 = values
        if y3 != y1:
            return None
        return _box(x1, y1, x2, y2)

    if shape == "M2H1C6V1C6H1C6V1C6Z0":
        x1, top, x2, y2, x1b, y1b = values[0], values[1], values[2], values[9], values[16], values[23]
        c1, c2, c3, c4 = values[3:9], values[10:16], values[17:23], values[24:30]
        right, y1 = c1[4], c1[5]
        x2b, bottom = c2[4], c2[5]
        left, y2b = c3[4], c3[5]
        if (c4[4], c4[5]) != (x1, top) or not (left < x1 <= x2 < right and top < y1 <= y2 < bottom):
            return None
        rx = [right - x2, right - x2b, x1b - left, x1 - left]
        ry = [y1 - top, bottom - y2, bottom - y2b, y1b - top]
        if min(rx + ry) <= 0 or max(rx) - min(rx) > CORNER_TOLERANCE or max(ry) - min(ry) > CORNER_TOLERANCE:
            return None
        box = _box(left, top, right, bottom)
        box["rx"] = _number(median(rx))
        if abs(median(ry) - median(rx)) > 0.5:
            box["ry"] = _number(median(ry))
        return box
    return None


def _box(x1, y1, x2, y2):
    if x1 == x2 or y1 == y2:
        return None
    return {"x": _number(min(x1, x2)), "y": _number(min(y1, y2)),
            "width": _number(abs(x2 - x1)), "height": _number(abs(y2 - y1))}


def _serialise(root):
    return ElementTree.tostring(root, encoding="unicode")


def paths_to_rects(svg_text):
    """Rewrite rectangle-shaped paths as <rect>. Returns (svg, number converted)."""
    root = ElementTree.fromstring(svg_text)
    converted = 0
    for element in root.iter():
        if _local(element.tag) != "path":
            continue
        box = rect_from_path(element.get("d", ""))
        if box is None:
            continue
        del element.attrib["d"]
        element.attrib.pop("fill-rule", None)
        element.tag = element.tag[: -len("path")] + "rect"
        element.attrib = {**box, **element.attrib}
        converted += 1
    return (_serialise(root), converted) if converted else (svg_text, 0)


def strip_model_attributes(svg_text):
    """Remove attributes the model adds for its own use. Returns (svg, number removed)."""
    root = ElementTree.fromstring(svg_text)
    removed = 0
    for element in root.iter():
        for name in MODEL_ATTRIBUTES:
            if name in element.attrib:
                del element.attrib[name]
                removed += 1
    return (_serialise(root), removed) if removed else (svg_text, 0)


def crop_to_content(svg_text, width, height):
    """Trim the padding the model draws around a non-square image.

    The model works on a square canvas with the image centred in it. This sets
    the viewBox to the part the image occupies. Returns (svg, whether it changed).
    """
    if width == height:
        return svg_text, False
    root = ElementTree.fromstring(svg_text)
    try:
        min_x, min_y, canvas_w, canvas_h = (float(part) for part in re.split(r"[\s,]+", root.get("viewBox").strip()))
    except (AttributeError, ValueError):
        return svg_text, False
    if canvas_w != canvas_h:
        return svg_text, False
    x, y, box_w, box_h = content_box(width, height, canvas_w)
    root.set("viewBox", " ".join(_number(value) for value in (min_x + x, min_y + y, box_w, box_h)))
    root.set("width", _number(box_w))
    root.set("height", _number(box_h))
    return _serialise(root), True


def clean(svg_text, image_size=None):
    """Apply every cleanup step. Returns (svg, list of notes on what was done).

    image_size is the (width, height) of the source image, used to trim padding.
    """
    notes = []
    if image_size:
        svg_text, cropped = crop_to_content(svg_text, *image_size)
        if cropped:
            notes.append("trimmed the padding around a non-square image")

    for step, describe in (
        (strip_model_attributes, "removed {} model-only attributes"),
        (paths_to_rects, "rewrote {} rectangle paths as <rect>"),
    ):
        candidate, count = step(svg_text)
        if count and same_picture(svg_text, candidate):
            svg_text = candidate
            notes.append(describe.format(count))
        elif count:
            notes.append(f"skipped a cleanup step that changed the picture ({step.__name__})")
    return svg_text, notes
