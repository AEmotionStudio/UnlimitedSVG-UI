"""Combining shapes: what two or more of them cover together, share, or leave when one is cut from another.

The areas are worked out by Skia's path operations, which keep curves as curves.
Everything is brought into one space first (the sheet's, enlarged, because Skia
counts in single precision), so shapes in different, turned or scaled groups
combine as they are seen.

A shape's area is what its fill covers. One with no fill, such as a line, counts
as the area its stroke draws.
"""

import io
import math
import re

import numpy as np
import pathops
import resvg_py
from PIL import Image

from . import pathdata
from .geometry import IDENTITY, _chain, _parents, invert, parse_transform
from .ops import TEXT_TAGS, UID, OperationError, _local, _multiply
from .sanitize import SVG_NS

HOWS = {"unite": pathops.PathOp.UNION, "intersect": pathops.PathOp.INTERSECTION, "exclude": pathops.PathOp.XOR}
CUT = pathops.PathOp.DIFFERENCE
SPAN = 4096                 # how large the shapes are made for the calculation
CHECK = 200                 # pixels across the picture a result is checked with
TURNS = (0, 7, 31, 53, 73)  # degrees the shapes are turned by for each try
SLIVER = 0.05               # an area this small, at that size, is a rounding error
MOST = 400                  # shapes in one operation

_EXPECTED = {pathops.PathOp.UNION: np.logical_or, pathops.PathOp.INTERSECTION: np.logical_and,
             pathops.PathOp.XOR: np.logical_xor, pathops.PathOp.DIFFERENCE: lambda a, b: a & ~b}
_SKIP = ("defs", "style", "title", "desc", "linearGradient", "radialGradient", "clipPath", "mask", "filter",
         "pattern", "symbol", "marker")
# What a shape takes from its groups, with what it is if nobody says.
_INHERITED = {"fill": "#000000", "fill-rule": "nonzero", "stroke": "none", "stroke-width": "1", "stroke-linecap": "butt",
              "stroke-linejoin": "miter", "stroke-miterlimit": "4", "stroke-dasharray": "none", "stroke-dashoffset": "0",
              "visibility": "visible"}
_EMPTY = ("none", "transparent")
_CAPS = {"round": pathops.LineCap.ROUND_CAP, "square": pathops.LineCap.SQUARE_CAP}
_JOINS = {"round": pathops.LineJoin.ROUND_JOIN, "bevel": pathops.LineJoin.BEVEL_JOIN}


def styles(element):
    """An element's own style: its attributes, with its style attribute winning."""
    found = dict(element.attrib)
    for part in element.get("style", "").split(";"):
        name, colon, value = part.partition(":")
        if colon:
            found[name.strip()] = value.replace("!important", "").strip()
    return found


class Leaf:
    """One drawn shape: its element, how it is painted, and its path on the sheet."""

    def __init__(self, element, paint, matrix):
        self.element, self.paint, self.matrix = element, paint, matrix
        self.uid = element.get(UID)
        self.filled = paint["fill"] not in _EMPTY and _local(element.tag) != "line"

    def path(self, scale):
        """The area this shape covers, on the sheet enlarged by `scale`."""
        try:
            subpaths = pathdata.from_shape(_local(self.element.tag), self.element.attrib)
        except pathdata.PathError as error:
            raise OperationError(str(error)) from error
        whole = _multiply([scale, 0, 0, scale, 0, 0], self.matrix)
        if self.filled:
            path = _to_skia(subpaths, closed=True)
            if self.paint["fill-rule"] == "evenodd":
                path.fillType = pathops.FillType.EVEN_ODD
            return path.transform(*whole)
        # The stroke is drawn before the transform, as in SVG, but enlarged so its curves come out fine.
        size = scale * math.sqrt(abs(self.matrix[0] * self.matrix[3] - self.matrix[1] * self.matrix[2])) or scale
        path = _to_skia(subpaths).transform(size, 0, 0, size)
        dashes = [value * size for value in _numbers(self.paint["stroke-dasharray"])]
        if not any(dashes):
            dashes = None
        elif len(dashes) % 2:
            dashes *= 2
        path.stroke(_length(self.paint["stroke-width"]) * size, _CAPS.get(self.paint["stroke-linecap"], pathops.LineCap.BUTT_CAP),
                    _JOINS.get(self.paint["stroke-linejoin"], pathops.LineJoin.MITER_JOIN),
                    _length(self.paint["stroke-miterlimit"]), dashes, _length(self.paint["stroke-dashoffset"]) * size)
        return path.transform(*_multiply(whole, [1 / size, 0, 0, 1 / size, 0, 0]))


def _numbers(text):
    return [float(part) for part in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", text or "")]


def _length(text):
    return (_numbers(text) or [0.0])[0]


def _to_skia(subpaths, closed=False):
    path = pathops.Path()
    for subpath in subpaths:
        points = subpath["points"]
        pairs = list(zip(points, points[1:]))
        shut = closed or subpath["closed"]
        if subpath["closed"]:
            pairs.append((points[-1], points[0]))
        path.moveTo(points[0]["x"], points[0]["y"])
        for a, b in pairs:
            if a["out"] is None and b["in"] is None:
                if b is not points[0]:
                    path.lineTo(b["x"], b["y"])
            else:
                path.cubicTo(*(a["out"] or (a["x"], a["y"])), *(b["in"] or (b["x"], b["y"])), b["x"], b["y"])
        if shut:
            path.close()
    return path


def _size(points):
    """The area inside a subpath, near enough, counting handles as corners."""
    corners = [place for point in points for place in (point["in"], (point["x"], point["y"]), point["out"]) if place]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(corners, corners[1:] + corners[:1]))) / 2


_LETTERS = {pathops.PathVerb.MOVE: "M", pathops.PathVerb.LINE: "L", pathops.PathVerb.QUAD: "Q",
            pathops.PathVerb.CUBIC: "C", pathops.PathVerb.CLOSE: "Z"}


def _data(path):
    """A Skia path as path data."""
    path.convertConicsToQuads()
    return "".join(_LETTERS[verb] + " ".join(f"{value:.9g}" for place in places for value in place) for verb, places in path)


def _from_skia(path):
    """The subpaths of a result, without the specks that rounding leaves behind."""
    d = _data(path)
    kept = []
    for subpath in pathdata.parse(d) if d else []:
        points = []
        for point in subpath["points"]:        # two points on top of each other become one
            last = points[-1] if points else None
            if last and math.hypot(point["x"] - last["x"], point["y"] - last["y"]) < 0.01 \
                    and last["out"] is None and point["in"] is None:
                last["out"] = point["out"]
            else:
                points.append(point)
        if len(points) > 1 and _size(points) > SLIVER:
            kept.append({"closed": True, "points": points})
    return kept


def _moved(subpaths, matrix):
    a, b, c, d, e, f = matrix
    place = lambda x, y: [a * x + c * y + e, b * x + d * y + f]
    result = []
    for subpath in subpaths:
        points = []
        for point in subpath["points"]:
            x, y = place(point["x"], point["y"])
            points.append({"x": x, "y": y, "in": point["in"] and place(*point["in"]), "out": point["out"] and place(*point["out"])})
        result.append({"closed": subpath["closed"], "points": points})
    return result


def _mask(path, view):
    """Which pixels of a small picture of `view` a path covers."""
    rule = "evenodd" if path.fillType == pathops.FillType.EVEN_ODD else "nonzero"
    svg = (f'<svg xmlns="{SVG_NS}" viewBox="{view}" width="{CHECK}" height="{CHECK}">'
           f'<path fill-rule="{rule}" d="{_data(path)}"/></svg>')
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True))
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))[..., 3] > 127


def _edge(mask):
    """The pixels beside a change, where rounding decides which side they are on."""
    edge = np.zeros_like(mask)
    for axis in (0, 1):
        change = np.diff(mask, axis=axis)
        before, after = [slice(None)] * 2, [slice(None)] * 2
        before[axis], after[axis] = slice(None, -1), slice(1, None)
        edge[tuple(before)] |= change
        edge[tuple(after)] |= change
    return edge


def operate(one, two, how):
    """One path operation, checked. On tangled curves Skia now and then fails, or returns a wrong area
    without saying so. The result is compared with a small picture of what it should cover, and worked
    out again with the shapes turned a little if it is wrong."""
    boxes = [path.bounds for path in (one, two) if len(list(path))]
    if not boxes:
        return one
    left, top = min(box[0] for box in boxes), min(box[1] for box in boxes)
    side = max(max(box[2] for box in boxes) - left, max(box[3] for box in boxes) - top, 1e-3)
    view = f"{left - side * .02:.9g} {top - side * .02:.9g} {side * 1.04:.9g} {side * 1.04:.9g}"
    a, b = _mask(one, view), _mask(two, view)
    expected = _EXPECTED[how](a, b)
    sure = ~(_edge(a) | _edge(b))
    for degrees in TURNS:
        turn = math.radians(degrees)
        there = (math.cos(turn), math.sin(turn), -math.sin(turn), math.cos(turn), 0, 0)
        back = (math.cos(turn), -math.sin(turn), math.sin(turn), math.cos(turn), 0, 0)
        try:
            result = pathops.op(one.transform(*there) if turn else one, two.transform(*there) if turn else two,
                                how, fix_winding=False, keep_starting_points=False)
        except pathops.PathOpsError:
            continue
        if turn:
            result = result.transform(*back)
        wrong = (_mask(result, view) != expected) & sure
        if wrong.sum() <= 3:
            return result
    raise OperationError("These shapes are too intricate to combine exactly, so nothing was changed. "
                         "Try moving or turning one of them slightly.")


def together(paths):
    """The area that any of several paths covers."""
    whole = paths[0]
    for path in paths[1:]:
        whole = operate(whole, path, pathops.PathOp.UNION)
    return whole


def collect(document, uids):
    """The drawn shapes in each element: [[Leaf, ...], ...]. Raises if one holds something that cannot be combined."""
    parents = _parents(document)
    chains = []
    for uid in uids:
        chain = _chain(document.find(uid), parents)
        if len(chain) == 1:
            raise OperationError("The document itself cannot be combined; name its shapes.")
        chains.append(chain)
    for chain in chains:
        if any(other[-1] in chain[:-1] for other in chains):
            raise OperationError("One of these is inside another. Name shapes that are beside each other.")
    result = []
    for chain in chains:
        name = chain[-1].get("id") or chain[-1].get(UID)
        paint, matrix = dict(_INHERITED), list(IDENTITY)
        hidden = False
        leaves = []

        def enter(element, paint, matrix, outside):
            own = styles(element)
            if not outside and (own.get("clip-path", "none") != "none" or own.get("mask", "none") != "none"):
                raise OperationError(f"{name} is partly hidden by a clip or mask, so it cannot be combined.")
            paint = {**paint, **{key: own[key] for key in _INHERITED if own.get(key, "inherit") != "inherit"}}
            if element is not document.root:
                matrix = _multiply(matrix, parse_transform(element.get("transform")))
            return paint, matrix, own.get("display") == "none"

        def walk(element, paint, matrix):
            tag = _local(element.tag)
            if tag in _SKIP:
                return
            paint, matrix, off = enter(element, paint, matrix, False)
            if off:
                return
            if tag in pathdata.GEOMETRY:
                if paint["visibility"] == "visible" and (paint["fill"] not in _EMPTY and tag != "line" or
                                                         paint["stroke"] not in _EMPTY and _length(paint["stroke-width"]) > 0):
                    leaves.append(Leaf(element, paint, matrix))
            elif tag in TEXT_TAGS:
                raise OperationError(f"{name} {'is' if element is chain[-1] else 'contains'} text, which cannot be combined with shapes.")
            elif tag != "g":
                raise OperationError(f"{name} contains a copy of another element, which cannot be combined.")
            else:
                for child in element:
                    walk(child, paint, matrix)

        for ancestor in chain[:-1]:            # a clip around everything named here does no harm
            paint, matrix, off = enter(ancestor, paint, matrix, all(ancestor in other for other in chains))
            hidden = hidden or off
        if not hidden:
            walk(chain[-1], paint, matrix)
        if not leaves:
            raise OperationError(f"{name} draws no shape, so there is nothing to combine.")
        result.append(leaves)
    if sum(map(len, result)) > MOST:
        raise OperationError(f"That is more than {MOST} shapes. Combine fewer at a time.")
    return result


def scale_for(groups):
    """How much to enlarge the sheet so that these shapes span SPAN."""
    reach = 0.0
    for leaf in (leaf for leaves in groups for leaf in leaves):
        left, top, right, bottom = leaf.path(1).bounds
        reach = max(reach, abs(left), abs(top), abs(right), abs(bottom))
    if not reach:
        raise OperationError("These shapes have no area.")
    return SPAN / reach


def result_for(leaf, path, scale):
    """A result as path data in a shape's own coordinates, with its fill rule; None if nothing is left."""
    subpaths = _from_skia(path)
    if not subpaths:
        return None
    back = _multiply(invert(leaf.matrix), [1 / scale, 0, 0, 1 / scale, 0, 0])
    d = pathdata.write(_moved(subpaths, back))
    return d, "evenodd" if path.fillType == pathops.FillType.EVEN_ODD else "nonzero"
