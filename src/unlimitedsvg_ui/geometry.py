"""Where things are on the sheet.

An editing tool, or a model using one, needs to know where an element is and
how big, in the document's own units. Working that out from path data would
mean reimplementing text layout, strokes, clipping and transforms. Instead the
element is drawn on its own on a transparent sheet with the same renderer that
makes the PNGs, and the box is read off the result. That is exact for anything
the renderer can draw, to within a pixel of a 512-pixel-wide render.

Also here: the small amount of matrix arithmetic needed to turn "move this 40
units right on the sheet" into a transform for an element that sits inside
transformed groups.
"""

import hashlib
import io
import math
import re
from xml.etree import ElementTree

import resvg_py
from PIL import Image

from .ops import UID, OperationError, _local, _multiply

RENDER_WIDTH = 512        # pixels across the sheet itself when measuring
MARGIN = 0.25             # extra room around the sheet, as a share of its size, so overhanging parts are measured too
# Children kept beside the element being measured, because it may refer to them.
_SUPPORT = ("defs", "style", "linearGradient", "radialGradient", "clipPath", "mask", "filter", "pattern",
            "symbol", "marker")
_NOT_DRAWN = _SUPPORT + ("title", "desc", "metadata", "stop")
_TRANSFORM = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")
_cache = {}


def sheet(document):
    """The sheet as (x, y, width, height) in document units."""
    root = document.root
    try:
        parts = [float(part) for part in re.split(r"[\s,]+", root.get("viewBox", "").strip())]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            return tuple(parts)
    except ValueError:
        pass
    try:
        width = float(re.sub(r"[a-z%]+$", "", root.get("width", "")))
        height = float(re.sub(r"[a-z%]+$", "", root.get("height", "")))
        if width > 0 and height > 0:
            return (0.0, 0.0, width, height)
    except ValueError:
        pass
    raise OperationError("This document does not say how big it is.")


def _parents(document):
    return {child: parent for parent in document.root.iter() for child in parent}


def _chain(element, parents):
    """The element's ancestors from the document down, ending with the element."""
    chain = [element]
    while chain[0] in parents:
        chain.insert(0, parents[chain[0]])
    return chain


def boxes(document, uids):
    """{uid: (x, y, width, height)} in document units, or None for an element that draws nothing."""
    x0, y0, width, height = sheet(document)
    parents = _parents(document)
    pixels = round(RENDER_WIDTH * (1 + 2 * MARGIN))
    unit = width * (1 + 2 * MARGIN) / pixels               # document units per pixel
    digits = max(0, math.ceil(-math.log10(unit)))
    view = (x0 - width * MARGIN, y0 - height * MARGIN, width * (1 + 2 * MARGIN), height * (1 + 2 * MARGIN))
    result = {}
    for uid in uids:
        chain = _chain(document.find(uid), parents)
        if len(chain) == 1:                                 # the document itself
            result[uid] = (x0, y0, width, height)
            continue
        if any(_local(element.tag) in _NOT_DRAWN for element in chain[1:]):
            result[uid] = None
            continue
        # A copy of the document holding only this element, its ancestors, and what they may refer to.
        root = ElementTree.Element(chain[0].tag, {key: value for key, value in chain[0].attrib.items()
                                                  if key not in ("width", "height", "preserveAspectRatio")})
        root.set("viewBox", " ".join(f"{value:g}" for value in view))
        holder = root
        for ancestor, following in zip(chain, chain[1:]):
            for child in ancestor:
                if child is not following and _local(child.tag) in _SUPPORT:
                    holder.append(child)
            if following is chain[-1]:
                holder.append(following)
            else:
                shell = ElementTree.SubElement(holder, following.tag, dict(following.attrib))
                holder = shell
        text = ElementTree.tostring(root, encoding="unicode")
        key = hashlib.sha1(text.encode()).hexdigest()
        if key not in _cache:
            if len(_cache) > 4000:
                _cache.clear()
            found = _drawn(root, view, pixels, 8)
            if found is not None:
                # Look again, closer: the first pass is only good to a couple of units.
                pad = 2 * unit
                close = (found[0] - pad, found[1] - pad, found[2] + 2 * pad, found[3] + 2 * pad)
                across = max(16, round(RENDER_WIDTH * close[2] / max(close[2], close[3])))
                found = _drawn(root, close, across, 64) or found
                found = tuple(round(value, digits) for value in found)
            _cache[key] = found
        result[uid] = _cache[key]
    return result


def _drawn(root, view, pixels, threshold):
    """The box of what `root` draws inside `view`, rendered `pixels` wide; None if it draws nothing."""
    root.set("viewBox", " ".join(f"{value:.6g}" for value in view))
    text = ElementTree.tostring(root, encoding="unicode")
    lettering = "<text" in text or ":text" in text          # fonts are slow to load and only text needs them
    image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=text, width=pixels,
                                                              skip_system_fonts=not lettering))))
    found = image.convert("RGBA").getchannel("A").point(lambda alpha: 255 if alpha > threshold else 0).getbbox()
    if found is None:
        return None
    unit = view[2] / image.width
    return (view[0] + found[0] * unit, view[1] + found[1] * unit, (found[2] - found[0]) * unit, (found[3] - found[1]) * unit)


def box(document, uid):
    return boxes(document, [uid])[uid]


def union(found):
    """The box around several boxes, ignoring any that are None; None if there are none."""
    found = [item for item in found if item]
    if not found:
        return None
    left, top = min(item[0] for item in found), min(item[1] for item in found)
    right, bottom = max(item[0] + item[2] for item in found), max(item[1] + item[3] for item in found)
    return (left, top, right - left, bottom - top)


# ---- transforms -------------------------------------------------------------

IDENTITY = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]


def parse_transform(text):
    """An SVG transform attribute as one matrix [a, b, c, d, e, f]."""
    matrix = list(IDENTITY)
    for name, inside in _TRANSFORM.findall(text or ""):
        try:
            n = [float(part) for part in re.split(r"[\s,]+", inside.strip()) if part]
        except ValueError:
            continue
        if name == "matrix" and len(n) == 6:
            step = n
        elif name == "translate" and n:
            step = [1, 0, 0, 1, n[0], n[1] if len(n) > 1 else 0]
        elif name == "scale" and n:
            step = [n[0], 0, 0, n[1] if len(n) > 1 else n[0], 0, 0]
        elif name == "rotate" and n:
            cos, sin = math.cos(math.radians(n[0])), math.sin(math.radians(n[0]))
            cx, cy = (n[1], n[2]) if len(n) == 3 else (0, 0)
            step = [cos, sin, -sin, cos, cx - cos * cx + sin * cy, cy - sin * cx - cos * cy]
        elif name == "skewX" and n:
            step = [1, 0, math.tan(math.radians(n[0])), 1, 0, 0]
        elif name == "skewY" and n:
            step = [1, math.tan(math.radians(n[0])), 0, 1, 0, 0]
        else:
            continue
        matrix = _multiply(matrix, step)
    return matrix


def invert(matrix):
    a, b, c, d, e, f = matrix
    determinant = a * d - b * c
    if abs(determinant) < 1e-12:
        raise OperationError("This element sits inside a group that is flattened to nothing, so it cannot be moved.")
    return [d / determinant, -b / determinant, -c / determinant, a / determinant,
            (c * f - d * e) / determinant, (b * e - a * f) / determinant]


def for_element(document, uid, on_sheet):
    """Turn a change given in sheet coordinates into the matrix for the `transform` operation,
    which works in the coordinates of the element's parent."""
    chain = _chain(document.find(uid), _parents(document))
    outer = list(IDENTITY)
    for ancestor in chain[1:-1]:
        outer = _multiply(outer, parse_transform(ancestor.get("transform")))
    return _multiply(invert(outer), _multiply(on_sheet, outer))


def translate(dx, dy):
    return [1.0, 0.0, 0.0, 1.0, float(dx), float(dy)]


def scale_about(sx, sy, cx, cy):
    return [sx, 0.0, 0.0, sy, cx - sx * cx, cy - sy * cy]


def rotate_about(degrees, cx, cy):
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return [cos, sin, -sin, cos, cx - cos * cx + sin * cy, cy - sin * cx - cos * cy]
