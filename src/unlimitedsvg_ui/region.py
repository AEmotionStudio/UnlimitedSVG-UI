"""Redraw one area of a result: convert a crop of the image and splice it in.

The model sees the whole image squeezed into one 2048-pixel square, so small
text and fine detail in a busy image come out wrong. Given a crop, it sees that
area far larger. This module crops the image to the area plus some context,
converts the crop as an image of its own, maps the SVG it returns onto the
document's coordinates, clips it to the area and places it on top. Shapes of
the old result that sit entirely inside the area are removed, so the layer and
text lists do not keep the parts that were redrawn.

The splice is kept only if the area then matches the image better than before.
An area is (x, y, width, height) as shares of the sheet, 0 to 1.
"""

import re
from dataclasses import dataclass
from xml.etree import ElementTree

import numpy as np
from PIL import ImageFilter
from skimage.metrics import structural_similarity

from . import geometry, pathdata, textcheck
from .convert import run_attempt
from .ops import UID, Document, _local, _multiply
from .sanitize import SVG_NS, XLINK_NS, sanitize
from .score import BLUR, PIXEL_DIFFERENCE, render

GROW_SHARE = 0.3       # a shape with at least this share of itself inside the area widens the area to take it all
GROW_LARGEST = 0.25    # but not a shape covering more than this share of the sheet, such as a backdrop
GROW_PASSES = 4        # widening is repeated, since a widened area can take in more of a shape's neighbours
GROW_LIMIT = 4.0       # and stops before the area would be more than this many times what was asked
CONTEXT = 0.15          # context added around the area on each side, as a share of the area's size
MIN_CROP = 0.2          # the crop is at least this share of the image's longer side, so the model sees a scene
MIN_AREA = 0.02         # smallest area, as a share of the sheet's width or height
AREA_PIXELS = 384       # the area is rendered at least this many pixels across when it is scored
TEMPERATURES = (0.0, 0.5)
GOOD_ENOUGH = 0.02      # a redraw whose area has at most this share of differing pixels needs no second try
TEXT_TRADE = 0.02       # a redraw that fixes text may leave up to this much more of the area's pixels differing
GROUP_ID = "redrawn"

# Attributes of the crop's <svg> that are not styling and so do not move to the group that replaces it.
_ROOT_ONLY = {"width", "height", "viewBox", "preserveAspectRatio", "version", "x", "y"}
_NOT_DRAWN = {"defs", "stop", "linearGradient", "radialGradient", "clipPath", "mask", "filter", "pattern",
              "symbol", "marker", "title", "desc", "metadata", "style"}
_URL = re.compile(r"url\(\s*(['\"]?)#([^)'\"]+)\1\s*\)")


@dataclass
class AreaScore:
    differs: float      # share of the area's pixels whose blurred colour is clearly off
    ssim: float
    text: int | None = None     # places in the area where the text disagrees with the image's, when it is known

    def key(self):
        """For choosing between redraws: right text first, then the picture."""
        return (self.text or 0, round(self.differs, 3), -self.ssim)

    def good_enough(self):
        return self.differs <= GOOD_ENOUGH and not self.text

    def beats(self, before):
        """Whether a redraw with this score should replace an area that scored `before`.

        Text decides first, because the picture score can rate a garbled title
        better than an intact one. A redraw may not add text problems, and one
        that removes some may cost a little of the picture's likeness.
        """
        if self.text is not None and before.text is not None:
            if self.text > before.text:
                return False
            if self.text < before.text:
                return self.differs <= before.differs + TEXT_TRADE
        return (round(self.differs, 3), -self.ssim) < (round(before.differs, 3), -before.ssim)


TILE = 3                # flagged cells are redrawn in tiles of at most this many cells each way


def flagged_areas(cells, grid):
    """Turn flagged grid cells into a few areas to redraw, top to bottom.

    Touching cells are joined. A cluster larger than TILE x TILE cells is split
    into tiles, since a crop much larger than that would no longer show the
    model its area any bigger than the whole image did.
    """
    left = {tuple(cell) for cell in cells}
    areas = []
    while left:
        stack, cluster = [left.pop()], []
        while stack:
            column, row = stack.pop()
            cluster.append((column, row))
            for step in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                neighbour = (column + step[0], row + step[1])
                if neighbour in left:
                    left.remove(neighbour)
                    stack.append(neighbour)
        columns, rows = [cell[0] for cell in cluster], [cell[1] for cell in cluster]
        for top in range(min(rows), max(rows) + 1, TILE):
            for start in range(min(columns), max(columns) + 1, TILE):
                tile = [cell for cell in cluster if start <= cell[0] < start + TILE and top <= cell[1] < top + TILE]
                if tile:
                    low_c, high_c = min(c for c, _ in tile), max(c for c, _ in tile)
                    low_r, high_r = min(r for _, r in tile), max(r for _, r in tile)
                    areas.append((low_c / grid, low_r / grid, (high_c - low_c + 1) / grid, (high_r - low_r + 1) / grid))
    return sorted(areas, key=lambda area: (area[1], area[0]))


def check_area(area):
    """The area as four floats inside the sheet, or ValueError."""
    try:
        x, y, width, height = (float(value) for value in area)
    except (TypeError, ValueError):
        raise ValueError("An area is four numbers: x, y, width and height, as shares of the sheet.") from None
    if not all(np.isfinite([x, y, width, height])):
        raise ValueError("The area must be made of ordinary numbers.")
    x, y = max(0.0, x), max(0.0, y)
    width, height = min(width, 1.0 - x), min(height, 1.0 - y)
    if width < MIN_AREA or height < MIN_AREA:
        raise ValueError("That area is too small to redraw.")
    return x, y, width, height


def crop_box(image_size, area):
    """The pixel box (left, top, right, bottom) of the crop the model is given: the area plus context."""
    image_w, image_h = image_size
    x, y, width, height = area
    left, top = x * image_w, y * image_h
    right, bottom = (x + width) * image_w, (y + height) * image_h
    pad_x, pad_y = width * image_w * CONTEXT, height * image_h * CONTEXT
    left, top, right, bottom = left - pad_x, top - pad_y, right + pad_x, bottom + pad_y
    least = MIN_CROP * max(image_w, image_h)
    for low, high, limit in ((0, 2, image_w), (1, 3, image_h)):
        box = [left, top, right, bottom]
        short = least - (box[high] - box[low])
        if short > 0:
            box[low] -= short / 2
            box[high] += short / 2
        # Slide back inside the image rather than losing the context to the edge.
        if box[low] < 0:
            box[high] -= box[low]
            box[low] = 0
        if box[high] > limit:
            box[low] -= box[high] - limit
            box[high] = limit
        box[low] = max(0, box[low])
        left, top, right, bottom = box
    return tuple(round(value) for value in (left, top, right, bottom))


def _centre_in(box, area):
    x, y = box[0] + box[2] / 2, box[1] + box[3] / 2
    return area[0] <= x <= area[0] + area[2] and area[1] <= y <= area[1] + area[3]


def text_problems(document, image_lines, area):
    """How many places in the area have text that disagrees with the image's."""
    read = [line for line in image_lines if _centre_in(line.box, area)]
    written = [line for line in textcheck.read_svg(document) if _centre_in(line.box, area)]
    return len(textcheck.compare(read, written))


def score_area(svg_text, image, area, document=None, image_lines=None):
    """How well the area of a rendered SVG matches the same area of the image.
    Given the document and the image's text, its text is counted in too."""
    x, y, width, height = area
    across = int(min(4096, max(512, AREA_PIXELS / width)))
    rendered = render(svg_text, across)
    target = image.convert("RGB").resize(rendered.size)
    box = (round(x * rendered.width), round(y * rendered.height),
           round((x + width) * rendered.width), round((y + height) * rendered.height))
    rendered, target = rendered.crop(box), target.crop(box)
    blur = ImageFilter.GaussianBlur(BLUR)
    gap = np.abs(np.asarray(rendered.filter(blur), dtype=np.float64)
                 - np.asarray(target.filter(blur), dtype=np.float64)).max(axis=2) / 255
    grey = [np.asarray(picture.convert("L"), dtype=np.float64) for picture in (rendered, target)]
    side = min(7, *grey[0].shape)
    side -= 1 - side % 2                                        # SSIM's window must be odd
    ssim = structural_similarity(*grey, data_range=255, win_size=max(3, side))
    text = text_problems(document, image_lines, area) if document is not None and image_lines is not None else None
    return AreaScore(differs=float((gap > PIXEL_DIFFERENCE).mean()), ssim=round(float(ssim), 3), text=text)


def _prefix_ids(root, prefix):
    """Give every id in the crop's SVG a prefix, and point its references at the new names."""
    ids = {element.get("id") for element in root.iter() if element.get("id")}
    if not ids:
        return
    def renamed(match):
        name = match.group(2)
        return f"url(#{prefix}{name})" if name in ids else match.group(0)
    for element in root.iter():
        for name, value in list(element.attrib.items()):
            if name == "id":
                element.set(name, prefix + value)
            elif name in ("href", f"{{{XLINK_NS}}}href") and value.startswith("#") and value[1:] in ids:
                element.set(name, f"#{prefix}{value[1:]}")
            elif "url(" in value:
                element.set(name, _URL.sub(renamed, value))


def _number(value):
    return f"{value:.6g}"


def build_patch(crop_svg, sheet, image_size, crop, area, number):
    """The <g> that places the crop's SVG over the area. crop_svg's viewBox covers exactly the crop."""
    root = ElementTree.fromstring(sanitize(crop_svg)[0])
    view = [float(part) for part in re.split(r"[\s,]+", root.get("viewBox", "").strip())]
    if len(view) != 4 or view[2] <= 0 or view[3] <= 0:
        raise ValueError("The redrawn area's SVG does not say how big it is.")
    sheet_x, sheet_y, sheet_w, sheet_h = sheet
    image_w, image_h = image_size
    to_x, to_y = sheet_w / image_w, sheet_h / image_h               # document units per image pixel
    left, top, right, bottom = crop
    scale_x, scale_y = (right - left) * to_x / view[2], (bottom - top) * to_y / view[3]
    move_x = sheet_x + left * to_x - view[0] * scale_x
    move_y = sheet_y + top * to_y - view[1] * scale_y

    prefix = f"{GROUP_ID}{number}-"
    _prefix_ids(root, prefix)
    x, y, width, height = area
    outer = ElementTree.Element(f"{{{SVG_NS}}}g", {"id": f"{GROUP_ID}-{number}", "clip-path": f"url(#{prefix}area)"})
    clip = ElementTree.SubElement(outer, f"{{{SVG_NS}}}clipPath", {"id": f"{prefix}area"})
    ElementTree.SubElement(clip, f"{{{SVG_NS}}}rect", {
        "x": _number(sheet_x + x * sheet_w), "y": _number(sheet_y + y * sheet_h),
        "width": _number(width * sheet_w), "height": _number(height * sheet_h)})
    inner = ElementTree.SubElement(outer, f"{{{SVG_NS}}}g", {
        "transform": f"matrix({_number(scale_x)} 0 0 {_number(scale_y)} {_number(move_x)} {_number(move_y)})"})
    for name, value in root.attrib.items():
        if name not in _ROOT_ONLY and not name.startswith("{"):
            inner.set(name, value)
    inner.text = root.text
    inner.extend(list(root))
    return outer


def _leaves(document):
    """The shapes that can draw: elements with no children, outside definitions. Returns (leaves, parents)."""
    parents = {child: parent for parent in document.root.iter() for child in parent}

    def hidden_away(element):
        node = element
        while node in parents:
            node = parents[node]
            if _local(node.tag) in _NOT_DRAWN:
                return True
        return False

    leaves = [element for element in document.root.iter()
              if element is not document.root and len(element) == 0 and _local(element.tag) not in _NOT_DRAWN
              and not hidden_away(element)]
    return leaves, parents


def _on_sheet(document, area):
    """The area as (left, top, right, bottom) in document units."""
    sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(document)
    x, y, width, height = area
    left, top = sheet_x + x * sheet_w, sheet_y + y * sheet_h
    return left, top, left + width * sheet_w, top + height * sheet_h


def fit_area(document, area):
    """The area widened to take in whole shapes that are largely inside it.

    An area drawn by hand often cuts through a title or an emblem. Redrawing
    half of a shape leaves the other half of the old one showing beside the new
    one, so shapes with most of themselves inside the area are taken in whole.
    Shapes covering a large part of the sheet, such as a backdrop, are not.
    """
    sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(document)
    asked = _on_sheet(document, area)
    limit = GROW_LIMIT * (asked[2] - asked[0]) * (asked[3] - asked[1])
    leaves, _ = _leaves(document)
    boxes = [box for box in geometry.boxes(document, [element.get(UID) for element in leaves]).values()
             if box and box[2] * box[3] <= GROW_LARGEST * sheet_w * sheet_h]

    def widen(left, top, right, bottom):
        grown = [left, top, right, bottom]
        for box in boxes:
            overlap_w = min(right, box[0] + box[2]) - max(left, box[0])
            overlap_h = min(bottom, box[1] + box[3]) - max(top, box[1])
            if overlap_w > 0 and overlap_h > 0 and overlap_w * overlap_h >= GROW_SHARE * max(box[2] * box[3], 1e-9):
                grown = [min(grown[0], box[0]), min(grown[1], box[1]),
                         max(grown[2], box[0] + box[2]), max(grown[3], box[1] + box[3])]
        return [max(grown[0], sheet_x), max(grown[1], sheet_y),
                min(grown[2], sheet_x + sheet_w), min(grown[3], sheet_y + sheet_h)]

    grown = list(asked)
    for _ in range(GROW_PASSES):
        wider = widen(*grown)
        if wider == grown or (wider[2] - wider[0]) * (wider[3] - wider[1]) > limit:
            break
        grown = wider
    return ((grown[0] - sheet_x) / sheet_w, (grown[1] - sheet_y) / sheet_h,
            (grown[2] - grown[0]) / sheet_w, (grown[3] - grown[1]) / sheet_h)


def _roll_up(document, chosen, blank):
    """Mark groups whose drawn members are all chosen or blank: chosen if any member is, else blank."""
    for group in reversed(list(document.root.iter())):
        if group is document.root or _local(group.tag) in _NOT_DRAWN or len(group) == 0:
            continue
        members = [child for child in group if _local(child.tag) not in _NOT_DRAWN]
        if all(child in chosen or child in blank for child in members):
            (chosen if any(child in chosen for child in members) else blank).add(group)


# With one of these on it or around it, a shape may draw less than its outline: measure it instead.
_MAY_HIDE = ("clip-path", "mask", "filter", "display", "visibility", "fill-opacity", "stroke-opacity", "style")
_SOLID = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_FAINT = 0.1            # more see-through than this, a shape is measured rather than assumed to show


def _reaches_out(document, leaves, parents, bounds):
    """The shapes that plainly draw outside `bounds`, told from their points alone. Measuring a shape means
    rendering it, and a drawing has hundreds, so this settles most of them at a fraction of the cost.
    A shape it cannot be sure about is left out."""
    sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(document)
    margin = 0.01 * max(sheet_w, sheet_h)          # and a point far off the sheet says nothing: nobody measures there
    left, top, right, bottom = bounds[0] - margin, bounds[1] - margin, bounds[2] + margin, bounds[3] + margin
    known = {}
    named = {element.get("id"): element for element in document.root.iter() if element.get("id")}

    def solid(paint):
        """Whether a paint is sure to show: a plain colour, or a gradient with nothing nearly see-through in it."""
        found = _URL.match(paint)
        if not found:
            return bool(_SOLID.match(paint))
        stops = list(named.get(found.group(2), ()))
        return bool(stops) and all(_local(stop.tag) == "stop" and not stop.get("style")
                                   and re.fullmatch(r"1|0?\.[2-9]\d*", stop.get("stop-opacity", "1"))
                                   and _SOLID.match(stop.get("stop-color", "#000000")) for stop in stops)

    def handed_down(element, above):
        """(matrix, opacity, fill, stroke, stroke width) an element hands down, or None if something may hide part of it."""
        try:
            opacity = above and above[1] * float(element.get("opacity", 1))
        except ValueError:
            return None
        if above is None or opacity < _FAINT or any(element.get(name) for name in _MAY_HIDE):
            return None
        matrix = above[0]
        if element in parents and element.get("transform"):
            matrix = _multiply(matrix, geometry.parse_transform(element.get("transform")))
        return (matrix, opacity, *(element.get(name, value)
                                   for name, value in zip(("fill", "stroke", "stroke-width"), above[2:])))

    def around(element):
        if element not in known:
            above = around(parents[element]) if element in parents else (geometry.IDENTITY, 1.0, "#000000", "none", "1")
            known[element] = handed_down(element, above)
        return known[element]

    found = set()
    for element in leaves:
        tag, paint = _local(element.tag), around(element)
        if tag == "use":
            # Without definitions around its target, a copy is measured as nothing and so left alone in any case.
            target = named.get((element.get("href") or element.get(f"{{{XLINK_NS}}}href") or "").lstrip("#"))
            node = target
            while node is not None and _local(node.tag) not in _NOT_DRAWN:
                node = parents.get(node)
            if target is not None and node is None:
                found.add(element)
                continue
            if target is None or paint is None or element.get("x") or element.get("y"):
                continue
            paint, tag = handed_down(target, paint), _local(target.tag)      # the copy, as its target drawn here
        else:
            target = element
        if paint is None or tag not in pathdata.GEOMETRY:
            continue
        (a, b, c, d, e, f), _, fill, stroke, width = paint
        if not (solid(fill) and tag != "line") and not (solid(stroke) and not width.startswith("0")):
            continue
        try:
            subpaths = pathdata.from_shape(tag, target.attrib)
        except pathdata.PathError:
            continue
        for x, y in ((a * p["x"] + c * p["y"] + e, b * p["x"] + d * p["y"] + f) for s in subpaths for p in s["points"]):
            if not (left <= x <= right and top <= y <= bottom) \
                    and abs(x - sheet_x - sheet_w / 2) <= 0.7 * sheet_w and abs(y - sheet_y - sheet_h / 2) <= 0.7 * sheet_h:
                found.add(element)
                break
    return found


def inside(document, area):
    """uids of shapes drawn entirely inside the area, and of groups left with nothing else in them."""
    sheet_w, sheet_h = geometry.sheet(document)[2:]
    left, top, right, bottom = _on_sheet(document, area)
    slack = 0.002 * max(sheet_w, sheet_h)
    leaves, parents = _leaves(document)
    out = _reaches_out(document, leaves, parents, (left, top, right, bottom))
    leaves = [element for element in leaves if element not in out]
    found = geometry.boxes(document, [element.get(UID) for element in leaves])
    chosen, blank = set(), set()
    for element in leaves:
        box = found[element.get(UID)]
        if box is None and _local(element.tag) == "use":
            continue                        # measured without what it points at, so unknown: keep it
        if box is None:
            blank.add(element)              # draws nothing, perhaps clipped away entirely
        elif box[0] >= left - slack and box[1] >= top - slack \
                and box[0] + box[2] <= right + slack and box[1] + box[3] <= bottom + slack:
            chosen.add(element)
    # A group whose drawn content is all going goes too, so no empty groups are left behind.
    # Members that draw nothing do not hold a group back, but a group must have something going.
    _roll_up(document, chosen, blank)
    # Remove the highest of each: a group's members go with it.
    return [element.get(UID) for element in document.root.iter()
            if element in chosen and parents.get(element) not in chosen]


def next_number(document):
    taken = [int(match.group(1)) for element in document.root.iter()
             if (match := re.fullmatch(rf"{GROUP_ID}-(\d+)", element.get("id", "")))]
    return max(taken, default=0) + 1


def _referenced(root):
    """ids that something in the tree points at, by href or url(#...)."""
    found = set()
    for element in root.iter():
        for name, value in element.attrib.items():
            if name in ("href", f"{{{XLINK_NS}}}href") and value.startswith("#"):
                found.add(value[1:])
            found.update(match.group(2) for match in _URL.finditer(value))
    return found


def prune(patch, sheet):
    """Remove what the patch's clip hides entirely: the model draws the whole crop, context included,
    and what lies outside the area would otherwise sit unseen in the layer and text lists.
    Returns (the pruned patch, how many elements went)."""
    view = " ".join(_number(value) for value in sheet)
    holder = Document(f'<svg xmlns="{SVG_NS}" viewBox="{view}">{ElementTree.tostring(patch, encoding="unicode")}</svg>')
    leaves, parents = _leaves(holder)
    found = geometry.boxes(holder, [element.get(UID) for element in leaves])
    keep = _referenced(holder.root)
    # A <use> is measured without what it points at, so a missing box says nothing about it.
    blank = {element for element in leaves if found[element.get(UID)] is None and element.get("id") not in keep
             and _local(element.tag) != "use"}
    chosen = set()
    _roll_up(holder, chosen, blank)
    outer = holder.root[0]
    blank.discard(outer)
    gone = [element for element in holder.root.iter() if element in blank and parents.get(element) not in blank]
    for element in gone:
        parents[element].remove(element)
    for element in outer.iter():
        element.attrib.pop(UID, None)
    return outer, sum(len(list(element.iter())) for element in gone)


def _holds_text(element):
    return any(_local(node.tag) == "text" and "".join(node.itertext()).strip() for node in element.iter())


def keep_text(patch):
    """Strip a patch down to its text: shapes that neither are text nor hold any go, and so do the
    definitions nothing points at any more. Returns False if the patch has no text to keep."""
    inner = next((child for child in patch if _local(child.tag) == "g"), None)
    if inner is None:                   # pruning left nothing that draws
        return False

    def strip(parent):
        for child in list(parent):
            name = _local(child.tag)
            if name == "text" or name in _NOT_DRAWN:
                continue
            if _holds_text(child):
                strip(child)
            else:
                parent.remove(child)

    strip(inner)
    if not _holds_text(inner):
        return False
    while True:                         # a gradient may point at another, so unused ones go in rounds
        used = _referenced(patch)
        unused = [(parent, child) for parent in inner.iter() for child in parent
                  if _local(child.tag) in _NOT_DRAWN and child.get("id") and child.get("id") not in used]
        if not unused:
            break
        for parent, child in unused:
            parent.remove(child)
    for parent in list(inner.iter()):   # definition holders left empty
        for child in list(parent):
            if _local(child.tag) == "defs" and len(child) == 0:
                parent.remove(child)
    return True


def text_inside(document, area):
    """uids of the text drawn entirely inside the area, and of groups holding nothing else."""
    left, top, right, bottom = _on_sheet(document, area)
    sheet_w, sheet_h = geometry.sheet(document)[2:]
    slack = 0.002 * max(sheet_w, sheet_h)
    _, parents = _leaves(document)

    def in_definitions(element):
        while element in parents:
            element = parents[element]
            if _local(element.tag) in _NOT_DRAWN:
                return True
        return False

    texts = [element for element in document.root.iter()
             if _local(element.tag) == "text" and not in_definitions(element)]
    found = geometry.boxes(document, [element.get(UID) for element in texts])
    chosen = set()
    for element in texts:
        box = found[element.get(UID)]
        if box and box[0] >= left - slack and box[1] >= top - slack \
                and box[0] + box[2] <= right + slack and box[1] + box[3] <= bottom + slack:
            chosen.update(element.iter())
    _roll_up(document, chosen, set())
    return [element.get(UID) for element in document.root.iter()
            if element in chosen and parents.get(element) not in chosen]


def splice(document, crop_svg, image_size, crop, area, text_only=False):
    """Put the redrawn area into the document. Returns the operations that undo it.

    With text_only, only the redrawn text goes in, in place of the old text inside the area, and the
    old shapes stay: for when the model reads the crop's words better than it draws its pictures.
    Then None is returned, and nothing changed, if the redraw has no text."""
    number = next_number(document)
    sheet = geometry.sheet(document)
    patch, _ = prune(build_patch(crop_svg, sheet, image_size, crop, area, number), sheet)
    if text_only and not keep_text(patch):
        return None
    for element in patch.iter():
        document._stamp(element)
    xml = ElementTree.tostring(patch, encoding="unicode")
    going = text_inside(document, area) if text_only else inside(document, area)
    undo_removals = document.apply([{"op": "remove", "uid": uid} for uid in going])
    # The patch goes last, on top of everything that is left.
    insert = {"op": "_insert", "parent": document.root.get(UID), "index": len(document.root), "xml": xml}
    return document.apply([insert], internal=True) + undo_removals


def redraw(engine, image, area, temperatures=TEMPERATURES, should_stop=None, on_text=None):
    """Convert the crop around an area. Yields (temperature, crop box, cropped SVG or None, status)."""
    crop = crop_box(image.size, area)
    picture = image.crop(crop)
    for temperature in temperatures:
        attempt = run_attempt(engine, picture, temperature, on_text=on_text, should_stop=should_stop)
        if attempt.status == "cancelled":
            yield temperature, crop, None, "cancelled"
            return
        yield temperature, crop, attempt.svg, attempt.status       # padding already trimmed to the crop
