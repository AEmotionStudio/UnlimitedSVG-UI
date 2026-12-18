"""Path data as points that can be edited, and back.

An SVG path can be written with ten kinds of command, absolute or relative.
Everything that changes a path's form (the points on the canvas, the pen,
combining shapes) works on one plain form instead:

    [{"closed": True, "points": [{"x": 0, "y": 0, "in": None, "out": [10, 0]}, ...]}, ...]

Each item is a subpath. A point's `in` and `out` are the handles of the curve
arriving at it and leaving it, as absolute positions, or None where that side
has no handle. Two neighbours with no handle between them are joined by a
straight line. Quadratic curves and arcs become cubic curves.
"""

import math
import re

MAX_LENGTH = 2_000_000      # characters of path data
LARGEST = 1e7               # a coordinate beyond this is a mistake
SAME = 1e-4                 # points closer than this are the same point
ROUND = 0.5522847498307936  # handle length, as a share of the radius, that makes a quarter circle

# What each shape is drawn from. These go when the shape becomes a path.
GEOMETRY = {"path": ("d",), "rect": ("x", "y", "width", "height", "rx", "ry"), "circle": ("cx", "cy", "r"),
            "ellipse": ("cx", "cy", "rx", "ry"), "line": ("x1", "y1", "x2", "y2"),
            "polyline": ("points",), "polygon": ("points",)}

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_GAP = re.compile(r"[\s,]*")
_COUNTS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


class PathError(ValueError):
    """The path data or shape cannot be read. The message can be shown as it is."""


def _commands(d):
    """(letter, [numbers]) for each command, with repeated ones written out."""
    at, letter = _GAP.match(d).end(), None
    while at < len(d):
        if d[at].upper() in _COUNTS:
            letter, fresh = d[at], True
            at = _GAP.match(d, at + 1).end()
        elif letter is None or letter in "Zz":
            raise PathError(f"This path data cannot be read at '{d[at:at + 12]}'.")
        else:
            fresh = False
        values = []
        for index in range(_COUNTS[letter.upper()]):
            if letter in "Aa" and index in (3, 4):       # the two flags may be written without a gap: a5 5 0 01 9 9
                if d[at:at + 1] not in ("0", "1"):
                    raise PathError("An arc in this path data has a flag that is not 0 or 1.")
                values.append(float(d[at]))
                at = _GAP.match(d, at + 1).end()
                continue
            found = _NUMBER.match(d, at)
            if not found:
                raise PathError(f"This path data has a '{letter}' with a number missing.")
            value = float(found.group())
            if not abs(value) <= LARGEST:
                raise PathError("This path data has a coordinate that is far too large.")
            values.append(value)
            at = _GAP.match(d, found.end()).end()
        if not fresh and letter in "Mm":                 # more pairs after a move are lines
            letter = "L" if letter == "M" else "l"
        yield letter, values


def _near(a, b):
    return abs(a[0] - b[0]) <= SAME and abs(a[1] - b[1]) <= SAME


def _arc(x1, y1, rx, ry, turn, large, sweep, x2, y2):
    """An elliptical arc as cubic curves: [(c1, c2, end)], each a pair. Follows the SVG specification, F.6."""
    rx, ry = abs(rx), abs(ry)
    if _near((x1, y1), (x2, y2)):
        return []
    if not rx or not ry:
        return [((x1, y1), (x2, y2), (x2, y2))]
    cos, sin = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    px, py = cos * dx + sin * dy, -sin * dx + cos * dy
    stretch = math.sqrt(px * px / (rx * rx) + py * py / (ry * ry))
    if stretch > 1:                                      # too small to reach: grown until it just does
        rx, ry = rx * stretch, ry * stretch
    below = rx * rx * py * py + ry * ry * px * px
    root = math.sqrt(max(0.0, rx * rx * ry * ry / below - 1)) * (1 if large != sweep else -1)
    qx, qy = root * rx * py / ry, -root * ry * px / rx
    cx, cy = cos * qx - sin * qy + (x1 + x2) / 2, sin * qx + cos * qy + (y1 + y2) / 2
    start = math.atan2((py - qy) / ry, (px - qx) / rx)
    span = math.atan2((-py - qy) / ry, (-px - qx) / rx) - start
    if sweep and span < 0:
        span += 2 * math.pi
    elif not sweep and span > 0:
        span -= 2 * math.pi
    pieces = max(1, math.ceil(abs(span) / (math.pi / 2) - 1e-9))
    step = span / pieces
    reach = 4 / 3 * math.tan(step / 4)
    place = lambda u, v: (cx + cos * rx * u - sin * ry * v, cy + sin * rx * u + cos * ry * v)
    curves = []
    for index in range(pieces):
        a, b = start + index * step, start + (index + 1) * step
        curves.append((place(math.cos(a) - reach * math.sin(a), math.sin(a) + reach * math.cos(a)),
                       place(math.cos(b) + reach * math.sin(b), math.sin(b) - reach * math.cos(b)),
                       (x2, y2) if index == pieces - 1 else place(math.cos(b), math.sin(b))))
    return curves


def _point(x, y):
    return {"x": x, "y": y, "in": None, "out": None}


def _at(point):
    return point["x"], point["y"]


def parse(d):
    """Path data as a list of subpaths. Raises PathError if it cannot be read."""
    if not isinstance(d, str) or not d.strip():
        raise PathError("This path has no path data.")
    if len(d) > MAX_LENGTH:
        raise PathError("This path data is too long.")
    subpaths, current = [], None
    x = y = 0.0
    start = (0.0, 0.0)
    cubic = quadratic = None             # the last control point, for the shorthand curves S and T

    def curve(c1, c2, end):
        points = current["points"]
        last = points[-1]
        last["out"] = None if _near(c1, _at(last)) else list(c1)
        fresh = _point(*end)
        fresh["in"] = None if _near(c2, end) else list(c2)
        points.append(fresh)

    for letter, values in _commands(d):
        kind, relative = letter.upper(), letter.islower()
        if subpaths == [] and kind != "M":
            raise PathError("Path data starts with an M, the point to begin from.")
        if kind == "M":
            x, y = (x + values[0], y + values[1]) if relative else values
            start = (x, y)
            current = {"closed": False, "points": [_point(x, y)]}
            subpaths.append(current)
            cubic = quadratic = None
            continue
        if kind == "Z":
            if current is not None:
                current["closed"] = True
            current, (x, y) = None, start
            cubic = quadratic = None
            continue
        if current is None:              # drawing goes on after a Z, from where that subpath began
            current = {"closed": False, "points": [_point(x, y)]}
            subpaths.append(current)
        ox, oy = (x, y) if relative else (0.0, 0.0)
        before = (x, y)
        last_cubic, last_quadratic = cubic, quadratic
        cubic = quadratic = None
        if kind in "LHV":
            if kind == "L":
                x, y = ox + values[0], oy + values[1]
            elif kind == "H":
                x = ox + values[0]
            else:
                y = oy + values[0]
            current["points"].append(_point(x, y))
        elif kind in "CS":
            pairs = [(ox + values[i], oy + values[i + 1]) for i in range(0, len(values), 2)]
            if kind == "S":
                mirrored = last_cubic or before
                pairs.insert(0, (2 * x - mirrored[0], 2 * y - mirrored[1]) if last_cubic else before)
            curve(*pairs)
            cubic, (x, y) = pairs[1], pairs[2]
        elif kind in "QT":
            pairs = [(ox + values[i], oy + values[i + 1]) for i in range(0, len(values), 2)]
            if kind == "T":
                pairs.insert(0, (2 * x - last_quadratic[0], 2 * y - last_quadratic[1]) if last_quadratic else before)
            q, end = pairs
            curve((x + (q[0] - x) * 2 / 3, y + (q[1] - y) * 2 / 3),
                  (end[0] + (q[0] - end[0]) * 2 / 3, end[1] + (q[1] - end[1]) * 2 / 3), end)
            quadratic, (x, y) = q, end
        else:
            rx, ry, turn, large, sweep, ex, ey = values
            for piece in _arc(x, y, rx, ry, turn, large, sweep, ox + ex, oy + ey):
                curve(*piece)
            x, y = ox + ex, oy + ey

    for subpath in subpaths:             # a closed path that also draws back to its start has that point twice
        points = subpath["points"]
        if subpath["closed"] and len(points) > 2 and _near(_at(points[0]), _at(points[-1])):
            points[0]["in"] = points.pop()["in"]
    return [subpath for subpath in subpaths if subpath["closed"] or len(subpath["points"]) > 1]


def number(value):
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def write(subpaths):
    """Subpaths as path data, in absolute M, L, C and Z."""
    parts = []
    pair = lambda place: f"{number(place[0])} {number(place[1])}"

    def segment(a, b, closing=False):
        if a["out"] is None and b["in"] is None:
            if not closing:
                parts.append(f"L{pair(_at(b))}")
        else:
            parts.append(f"C{pair(a['out'] or _at(a))} {pair(b['in'] or _at(b))} {pair(_at(b))}")

    for subpath in subpaths:
        points = subpath["points"]
        parts.append(f"M{pair(_at(points[0]))}")
        for a, b in zip(points, points[1:]):
            segment(a, b)
        if subpath["closed"]:
            segment(points[-1], points[0], closing=True)
            parts.append("Z")
    return "".join(parts)


def count(subpaths):
    return sum(len(subpath["points"]) for subpath in subpaths)


def from_shape(tag, attributes):
    """The points of a path, rect, circle, ellipse, line, polyline or polygon."""
    if tag not in GEOMETRY:
        raise PathError("Only a drawn shape has points: not text, a group or a picture.")
    if tag == "path":
        return parse(attributes.get("d"))

    def size(name, default=0.0):
        value = attributes.get(name)
        if value is None or value.strip() == "auto":
            return default
        try:
            result = float(re.sub(r"px$", "", value.strip()))
        except ValueError:
            result = math.nan
        if not abs(result) <= LARGEST:
            raise PathError(f"This shape's {name} is '{value}', which is not a plain number, so its points cannot be edited.")
        return result

    if tag in ("polyline", "polygon"):
        text = attributes.get("points", "")
        values = [float(part) for part in _NUMBER.findall(text)]
        if re.sub(r"[\s,]", "", _NUMBER.sub("", text)) or len(values) < 4 or max(map(abs, values)) > LARGEST:
            raise PathError("This shape's list of points cannot be read.")
        return [{"closed": tag == "polygon", "points": [_point(a, b) for a, b in zip(values[::2], values[1::2])]}]
    if tag == "line":
        return [{"closed": False, "points": [_point(size("x1"), size("y1")), _point(size("x2"), size("y2"))]}]
    if tag == "rect":
        x, y, width, height = size("x"), size("y"), size("width"), size("height")
        rx, ry = size("rx", None), size("ry", None)
        rx, ry = (ry if rx is None else rx) or 0.0, (rx if ry is None else ry) or 0.0
        rx, ry = min(max(rx, 0.0), width / 2), min(max(ry, 0.0), height / 2)
    else:
        rx, ry = (size("r"), size("r")) if tag == "circle" else (size("rx", None), size("ry", None))
        rx, ry = ry if rx is None else rx, rx if ry is None else ry
        rx, ry = rx or 0.0, ry or 0.0
        x, y, width, height = size("cx") - rx, size("cy") - ry, 2 * rx, 2 * ry
    if width <= 0 or height <= 0:
        raise PathError("This shape has no size, so it has no points.")
    right, bottom = x + width, y + height
    if not rx or not ry:
        return [{"closed": True, "points": [_point(x, y), _point(right, y), _point(right, bottom), _point(x, bottom)]}]
    hx, hy = rx * ROUND, ry * ROUND
    round_trip = [                       # clockwise from the top edge: each corner's two ends
        ((x + rx, y), (x + rx - hx, y), None), ((right - rx, y), None, (right - rx + hx, y)),
        ((right, y + ry), (right, y + ry - hy), None), ((right, bottom - ry), None, (right, bottom - ry + hy)),
        ((right - rx, bottom), (right - rx + hx, bottom), None), ((x + rx, bottom), None, (x + rx - hx, bottom)),
        ((x, bottom - ry), (x, bottom - ry + hy), None), ((x, y + ry), None, (x, y + ry - hy))]
    points = []
    for place, arriving, leaving in round_trip:
        if points and _near(_at(points[-1]), place):     # no straight part between two corners
            points[-1]["out"] = points[-1]["out"] or (list(leaving) if leaving else None)
            points[-1]["in"] = points[-1]["in"] or (list(arriving) if arriving else None)
            continue
        points.append({"x": place[0], "y": place[1], "in": list(arriving) if arriving else None,
                       "out": list(leaving) if leaving else None})
    if _near(_at(points[0]), _at(points[-1])):
        last = points.pop()
        points[0]["out"], points[0]["in"] = points[0]["out"] or last["out"], points[0]["in"] or last["in"]
    return [{"closed": True, "points": points}]
