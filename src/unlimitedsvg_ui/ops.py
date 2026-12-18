"""Editing operations on an SVG document.

One definition of each edit, used by the web page now and by the canvas tools
and the agent later. Every operation returns the operations that undo it, so
undo and redo need no snapshots.

Elements are addressed by a `data-uid` attribute this module assigns when a
document is first opened. It stays put through edits and is removed on export.
An operation is a plain dict, `{"op": "set_fill", "uid": "e7", "value": "#ff0000"}`,
so it can travel as JSON.
"""

import copy
import math
import re
from xml.etree import ElementTree

from . import pathdata
from .sanitize import SVG_NS, XLINK_NS, sanitize

UID = "data-uid"
COLOUR_ATTRIBUTES = ("fill", "stroke", "stop-color")
TEXT_TAGS = ("text", "tspan")

_COLOUR = re.compile(r"^(#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}|[a-zA-Z]{3,24}"
                     r"|rgba?\([\d\s.,%/]+\)|hsla?\([\d\s.,%/a-z]+\)|url\(#[\w.:-]+\))$")
_NAME = re.compile(r"^[A-Za-z_][\w.-]{0,63}$")
_NOT_COLOURS = {"none", "transparent", "currentcolor", "inherit"}
_MATRIX = re.compile(r"^\s*matrix\(\s*((?:[-+0-9.eE]+[\s,]*){6})\)\s*$")
_TRANSLATE = re.compile(r"^\s*translate\(\s*([-+0-9.eE]+)(?:[\s,]+([-+0-9.eE]+))?\s*\)\s*$")
# A group carrying one of these cannot be dissolved without changing the picture.
_GROUP_ONLY = ("clip-path", "mask", "filter", "opacity")
ORDERS = ("front", "forward", "backward", "back")
SHAPES = ("rectangle", "ellipse", "line", "text")


def _number(value):
    """A number as short text: 12, 0.5, -3.25."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _multiply(m, n):
    """The matrix that applies n first, then m. Each is [a, b, c, d, e, f] as in SVG's matrix()."""
    a1, b1, c1, d1, e1, f1 = m
    a2, b2, c2, d2, e2, f2 = n
    return [a1 * a2 + c1 * b2, b1 * a2 + d1 * b2, a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1]


def _apply_matrix(matrix, existing):
    """The transform attribute for `existing` followed by `matrix`."""
    if existing:
        simple = _MATRIX.match(existing)
        shift = _TRANSLATE.match(existing)
        if simple:
            matrix = _multiply(matrix, [float(part) for part in re.split(r"[\s,]+", simple.group(1).strip())])
        elif shift:
            matrix = _multiply(matrix, [1, 0, 0, 1, float(shift.group(1)), float(shift.group(2) or 0)])
        else:
            return f"matrix({' '.join(_number(value) for value in matrix)}) {existing.strip()}"
    if all(abs(value - unit) < 1e-9 for value, unit in zip(matrix, (1, 0, 0, 1, 0, 0))):
        return None
    if all(abs(value - unit) < 1e-9 for value, unit in zip(matrix[:4], (1, 0, 0, 1))):
        return f"translate({_number(matrix[4])} {_number(matrix[5])})"
    return f"matrix({' '.join(_number(value) for value in matrix)})"


def _finite(*values):
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise OperationError("Positions, sizes and angles must be numbers.")
    return [float(value) for value in values]


class OperationError(ValueError):
    """An operation could not be applied: unknown element, bad value, unknown operation."""


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def normalise_colour(value):
    """Lower-case, with #abc written as #aabbcc, so equal colours compare equal."""
    value = value.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3,4}", value):
        value = "#" + "".join(character * 2 for character in value[1:])
    return value


def _check_colour(value):
    if not isinstance(value, str) or not _COLOUR.match(value.strip()):
        raise OperationError(f"'{value}' is not a colour. Use a hex value such as #2463d6, a colour name, or none.")
    return value.strip()


def _check_path(d):
    try:
        if pathdata.count(pathdata.parse(d)) < 2:
            raise OperationError("A path needs at least two points.")
    except pathdata.PathError as error:
        raise OperationError(str(error)) from error
    return d.strip()


class Document:
    def __init__(self, svg_text):
        """Open an SVG. It is sanitised first; elements without a uid get one."""
        safe, _ = sanitize(svg_text)
        self.root = ElementTree.fromstring(safe)
        numbers = [int(element.get(UID)[1:]) for element in self.root.iter()
                   if re.fullmatch(r"e\d+", element.get(UID, ""))]
        self._next = max(numbers, default=0) + 1
        self.created = []         # uids of elements made by the operations applied last
        for element in self.root.iter():
            if not re.fullmatch(r"e\d+", element.get(UID, "")):
                self._stamp(element)

    def _stamp(self, element):
        element.set(UID, f"e{self._next}")
        self._next += 1

    # ---- reading ----------------------------------------------------------

    def to_svg(self, export=False):
        """The document as text. With export, uids are left out."""
        if not export:
            return ElementTree.tostring(self.root, encoding="unicode")
        copy = ElementTree.fromstring(ElementTree.tostring(self.root, encoding="unicode"))
        for element in copy.iter():
            element.attrib.pop(UID, None)
        return ElementTree.tostring(copy, encoding="unicode")

    def find(self, uid):
        for element in self.root.iter():
            if element.get(UID) == uid:
                return element
        raise OperationError(f"There is no element {uid} in this document.")

    def _parent_of(self, target):
        for parent in self.root.iter():
            for index, child in enumerate(parent):
                if child is target:
                    return parent, index
        raise OperationError("The document itself cannot be removed.")

    def outline(self):
        """The document as a tree of plain data: what a layer list, or an agent, needs to see."""
        def describe(element, inherited):
            tag = _local(element.tag)
            paint = {name: element.get(name, inherited[name]) for name in ("fill", "stroke")}
            node = {"uid": element.get(UID), "tag": tag, "id": element.get("id"),
                    "fill": paint["fill"], "stroke": paint["stroke"],
                    "hidden": element.get("display") == "none",
                    "stroke_width": element.get("stroke-width"), "opacity": element.get("opacity"),
                    "transform": element.get("transform")}
            if tag in TEXT_TAGS:
                node["text"] = "".join(element.itertext()).strip()
                node["editable"] = len(element) == 0
            children = [describe(child, paint) for child in element]
            if children:
                node["children"] = children
            return node

        return describe(self.root, {"fill": None, "stroke": None})

    def colours(self):
        """Each distinct colour in use: [{colour, count, fill, stroke}] with the most used first."""
        found = {}
        for element in self.root.iter():
            for name in COLOUR_ATTRIBUTES:
                value = element.get(name)
                if not value or value.strip().lower() in _NOT_COLOURS or value.strip().startswith("url("):
                    continue
                entry = found.setdefault(normalise_colour(value), {"count": 0, "fill": 0, "stroke": 0})
                entry["count"] += 1
                entry["stroke" if name == "stroke" else "fill"] += 1
        return [{"colour": colour, **entry}
                for colour, entry in sorted(found.items(), key=lambda item: (-item[1]["count"], item[0]))]

    def texts(self):
        """Each piece of text that can be edited: [{uid, text, layer}]."""
        result = []

        def walk(element, layer):
            layer = element.get("id") or layer
            if _local(element.tag) in TEXT_TAGS and len(element) == 0 and (element.text or "").strip():
                result.append({"uid": element.get(UID), "text": element.text, "layer": layer})
            for child in element:
                walk(child, layer)

        walk(self.root, None)
        return result

    def points(self, uid):
        """The points of a shape, in its own coordinates, as pathdata describes them."""
        element = self.find(uid)
        try:
            return pathdata.from_shape(_local(element.tag), element.attrib)
        except pathdata.PathError as error:
            raise OperationError(str(error)) from error

    # ---- operations -------------------------------------------------------
    # Each returns a list of operations that undo it.

    def _set_attribute(self, uid, name, value):
        element = self.find(uid)
        previous = element.get(name)
        if value is None:
            element.attrib.pop(name, None)
        else:
            element.set(name, value)
        return [{"op": "_set_attribute", "uid": uid, "name": name, "value": previous}]

    def op__set_attribute(self, uid, name, value):
        return self._set_attribute(uid, name, value)

    def op_set_fill(self, uid, value):
        return self._set_attribute(uid, "fill", _check_colour(value))

    def op_set_stroke(self, uid, value):
        return self._set_attribute(uid, "stroke", _check_colour(value))

    def op_replace_colour(self, old, new):
        """Change one colour everywhere it is used as a fill, stroke or gradient stop."""
        new, target = _check_colour(new), normalise_colour(old)
        undo = []
        for element in self.root.iter():
            for name in COLOUR_ATTRIBUTES:
                value = element.get(name)
                if value and normalise_colour(value) == target:
                    undo += self._set_attribute(element.get(UID), name, new)
        if not undo:
            raise OperationError(f"The colour {old} is not used in this document.")
        return undo

    def op_set_text(self, uid, text):
        element = self.find(uid)
        if _local(element.tag) not in TEXT_TAGS:
            raise OperationError("Only text can be given new wording.")
        if len(element):
            raise OperationError("This text is made of several parts. Edit one part at a time.")
        if not isinstance(text, str):
            raise OperationError("The new wording must be text.")
        previous = element.text or ""
        element.text = text
        return [{"op": "set_text", "uid": uid, "text": previous}]

    def op_rename(self, uid, name):
        """Give an element a new id. References to the old id follow it."""
        element = self.find(uid)
        if name is not None and not (isinstance(name, str) and _NAME.match(name)):
            raise OperationError("A name starts with a letter and uses letters, digits, '-', '_' or '.'.")
        if name is not None and any(other.get("id") == name and other is not element for other in self.root.iter()):
            raise OperationError(f"Another element is already named {name}.")
        previous = element.get("id")
        if name is None:
            element.attrib.pop("id", None)
        else:
            element.set("id", name)
        if previous and name:
            for other in self.root.iter():
                for key, value in list(other.attrib.items()):
                    if key in ("href", f"{{{XLINK_NS}}}href") and value == f"#{previous}":
                        other.set(key, f"#{name}")
                    elif f"url(#{previous})" in value:
                        other.set(key, value.replace(f"url(#{previous})", f"url(#{name})"))
        return [{"op": "rename", "uid": uid, "name": previous}]

    def op_set_visible(self, uid, visible):
        element = self.find(uid)
        if visible:
            previous = element.get("display")
            return self._set_attribute(uid, "display", None if previous == "none" else previous)
        return self._set_attribute(uid, "display", "none")

    def op_remove(self, uid):
        element = self.find(uid)
        parent, index = self._parent_of(element)
        tail, element.tail = element.tail, None     # the text after it stays in the undo step, not the XML
        xml = ElementTree.tostring(element, encoding="unicode")
        parent.remove(element)
        if tail and tail.strip():                   # real text after the element stays in the document
            if index:
                parent[index - 1].tail = (parent[index - 1].tail or "") + tail
            else:
                parent.text = (parent.text or "") + tail
            tail = None
        return [{"op": "_insert", "parent": parent.get(UID), "index": index, "xml": xml, "tail": tail}]

    def op__insert(self, parent, index, xml, tail=None):
        """Put an element back where it was. Its uids are kept, so later undo steps still find it."""
        container = self.find(parent)
        element = ElementTree.fromstring(xml)
        if not element.tag.startswith("{"):
            for node in element.iter():
                node.tag = f"{{{SVG_NS}}}{node.tag}"
        element.tail = tail
        container.insert(index, element)
        return [{"op": "remove", "uid": element.get(UID)}]

    def op_set_stroke_width(self, uid, value):
        value, = _finite(value)
        if value < 0:
            raise OperationError("A stroke width cannot be negative.")
        return self._set_attribute(uid, "stroke-width", _number(value))

    def op_set_opacity(self, uid, value):
        value, = _finite(value)
        if not 0 <= value <= 1:
            raise OperationError("Opacity runs from 0 (invisible) to 1 (solid).")
        return self._set_attribute(uid, "opacity", None if value == 1 else _number(value))

    # ---- geometry ---------------------------------------------------------
    # All in the coordinates of the element's parent, which for model output are the document's own.

    def _movable(self, uid):
        element = self.find(uid)
        if element is self.root:
            raise OperationError("The document itself cannot be moved; move its layers.")
        return element

    def op_transform(self, uid, matrix):
        """Apply a matrix [a, b, c, d, e, f] on top of whatever transform the element has."""
        if not isinstance(matrix, (list, tuple)) or len(matrix) != 6:
            raise OperationError("A matrix is six numbers: a, b, c, d, e, f.")
        matrix = _finite(*matrix)
        if abs(matrix[0] * matrix[3] - matrix[1] * matrix[2]) < 1e-9:
            raise OperationError("That would flatten the element to nothing.")
        element = self._movable(uid)
        return self._set_attribute(uid, "transform", _apply_matrix(matrix, element.get("transform")))

    def op_move(self, uid, dx, dy):
        dx, dy = _finite(dx, dy)
        return self.op_transform(uid, [1, 0, 0, 1, dx, dy])

    def op_scale(self, uid, sx, sy=None, cx=0, cy=0):
        """Scale by sx and sy (sy defaults to sx) keeping the point (cx, cy) where it is."""
        sx, sy, cx, cy = _finite(sx, sx if sy is None else sy, cx, cy)
        return self.op_transform(uid, [sx, 0, 0, sy, cx - sx * cx, cy - sy * cy])

    def op_rotate(self, uid, degrees, cx=0, cy=0):
        """Turn clockwise by `degrees` around the point (cx, cy)."""
        degrees, cx, cy = _finite(degrees, cx, cy)
        cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        return self.op_transform(uid, [cos, sin, -sin, cos, cx - cos * cx + sin * cy, cy - sin * cx - cos * cy])

    # ---- form -------------------------------------------------------------

    def op_set_path(self, uid, d):
        """Give a shape new path data, in its own coordinates. A rectangle, circle or other shape becomes a path."""
        element = self.find(uid)
        tag = _local(element.tag)
        if tag not in pathdata.GEOMETRY:
            raise OperationError("Only a drawn shape can be given a new form: not text, a group or a picture.")
        d = _check_path(d)
        if tag == "path":
            return self._set_attribute(uid, "d", d)
        undo = self._saved(element)
        for name in pathdata.GEOMETRY[tag]:
            element.attrib.pop(name, None)
        element.tag = f"{{{SVG_NS}}}path"
        element.set("d", d)
        return undo

    def _restyle(self, uid, **values):
        """Set paint attributes, also where a style attribute says otherwise."""
        element, undo = self.find(uid), []
        values = {name.replace("_", "-"): value for name, value in values.items()}
        style = element.get("style")
        if style:
            kept = [part for part in style.split(";") if part.strip() and part.partition(":")[0].strip() not in values]
            if len(kept) < len([part for part in style.split(";") if part.strip()]):
                undo = self._set_attribute(uid, "style", ";".join(kept) or None) + undo
        for name, value in values.items():
            if element.get(name) != value:
                undo = self._set_attribute(uid, name, value) + undo
        return undo

    def _take_result(self, leaf, result):
        """Give a shape the outcome of combining. One drawn only by its stroke is now an area of that colour."""
        d, rule = result
        undo = self.op_set_path(leaf.uid, d)
        if not leaf.filled:
            undo = self._restyle(leaf.uid, fill=leaf.paint["stroke"], stroke="none") + undo
        if rule != leaf.paint["fill-rule"]:
            undo = self._restyle(leaf.uid, fill_rule=rule) + undo
        return undo

    def _several(self, uids, least):
        if not isinstance(uids, list) or len(uids) < least or not all(isinstance(uid, str) for uid in uids) \
                or len(set(uids)) != len(uids):
            raise OperationError(f"Name at least {least} element{'s' if least > 1 else ''}, each once.")
        order = {element.get(UID): index for index, element in enumerate(self.root.iter())}
        for uid in uids:
            self._movable(uid)
        return sorted(uids, key=order.get)

    def op_combine(self, uids, how):
        """Make one shape of several: unite (all they cover), intersect (what they share) or exclude
        (what only one of them covers). It takes the place and the paint of the lowest shape."""
        from . import combine
        if how not in combine.HOWS:
            raise OperationError(f"Shapes are combined by one of: {', '.join(combine.HOWS)}.")
        uids = self._several(uids, 2)
        groups = combine.collect(self, uids)
        scale = combine.scale_for(groups)
        areas = [combine.together([leaf.path(scale) for leaf in leaves]) for leaves in groups]
        whole = areas[0]
        for area in areas[1:]:
            whole = combine.operate(whole, area, combine.HOWS[how])
        target = groups[0][0]
        result = combine.result_for(target, whole, scale)
        if result is None:
            raise OperationError("These shapes share no area, so nothing would be left." if how == "intersect"
                                 else "Nothing would be left of these shapes.")
        undo = self._take_result(target, result)
        for uid in [leaf.uid for leaf in groups[0][1:]] + uids[1:]:
            undo = self.op_remove(uid) + undo
        self.created.append(target.uid)
        return undo

    def op_subtract(self, uid, cutters):
        """Cut the cutters' area out of an element and remove them. In a group, each shape is cut and keeps its paint."""
        from . import combine
        self._movable(uid)
        cutters = self._several(cutters, 1)
        if uid in cutters:
            raise OperationError("An element cannot be cut out of itself.")
        groups = combine.collect(self, [uid] + cutters)
        scale = combine.scale_for(groups)
        knife = combine.together([leaf.path(scale) for leaves in groups[1:] for leaf in leaves])
        results = []
        for leaf in groups[0]:
            area = leaf.path(scale)
            shared = combine.operate(area, knife, combine.HOWS["intersect"])
            if combine.result_for(leaf, shared, scale):
                results.append((leaf, combine.result_for(leaf, combine.operate(area, knife, combine.CUT), scale)))
        if not results:
            raise OperationError("These shapes do not overlap, so there is nothing to cut.")
        if len(results) == len(groups[0]) and not any(result for _, result in results):
            raise OperationError("That would cut the whole shape away. Delete it instead.")
        undo = []
        for leaf, result in results:
            undo = (self._take_result(leaf, result) if result else self.op_remove(leaf.uid)) + undo
        for cutter in cutters:
            undo = self.op_remove(cutter) + undo
        self.created.append(uid)
        return undo

    # ---- structure --------------------------------------------------------
    # These undo by putting back a saved copy of the parent, uids included.

    def _saved(self, element):
        tail, element.tail = element.tail, None
        xml = ElementTree.tostring(element, encoding="unicode")
        element.tail = tail
        return [{"op": "_replace", "uid": element.get(UID), "xml": xml}]

    def op__replace(self, uid, xml):
        target = self.find(uid)
        undo = self._saved(target)
        fresh = ElementTree.fromstring(xml)
        if target is self.root:
            self.root = fresh
        else:
            parent, index = self._parent_of(target)
            fresh.tail = target.tail
            parent[index] = fresh
        return undo

    def _floor(self, parent):
        """Lowest position a layer may take: above definitions and above a layer named background."""
        floor = 0
        for child in parent:
            if _local(child.tag) == "defs" or (child.get("id") or "").lower() == "background":
                floor += 1
            else:
                break
        return floor

    def op_reorder(self, uid, to):
        """Change what an element is drawn over: front, forward, backward or back, among its siblings."""
        if to not in ORDERS:
            raise OperationError(f"Order is one of: {', '.join(ORDERS)}.")
        element = self._movable(uid)
        parent, index = self._parent_of(element)
        floor, top = min(self._floor(parent), index), len(parent) - 1
        target = {"front": top, "forward": min(index + 1, top), "backward": max(index - 1, floor), "back": floor}[to]
        if target == index:
            return []
        undo = self._saved(parent)
        parent.remove(element)
        tail_holder = parent[target - 1] if target and len(parent) >= target else None
        parent.insert(target, element)
        # Keep the indentation tidy: the element takes the whitespace of the slot it moves into.
        element.tail = tail_holder.tail if tail_holder is not None else parent.text
        return undo

    def op_group(self, uids, name=None):
        """Put elements that share a parent into a new group, where the lowest of them was."""
        if not isinstance(uids, list) or not uids or len(set(uids)) != len(uids):
            raise OperationError("Name the elements to group, each once.")
        elements = [self._movable(uid) for uid in uids]
        places = [self._parent_of(element) for element in elements]
        parent = places[0][0]
        if any(place[0] is not parent for place in places):
            raise OperationError("Only elements in the same layer can be grouped.")
        if name is not None:
            if not (isinstance(name, str) and _NAME.match(name)):
                raise OperationError("A name starts with a letter and uses letters, digits, '-', '_' or '.'.")
            if any(other.get("id") == name for other in self.root.iter()):
                raise OperationError(f"Another element is already named {name}.")
        undo = self._saved(parent)
        ordered = sorted(zip((place[1] for place in places), elements), key=lambda pair: pair[0])
        group = ElementTree.Element(f"{{{SVG_NS}}}g")
        if name:
            group.set("id", name)
        self._stamp(group)
        group.tail = ordered[-1][1].tail
        for _, element in ordered:
            parent.remove(element)
            group.append(element)
        parent.insert(ordered[0][0], group)
        self.created.append(group.get(UID))
        return undo

    def op_ungroup(self, uid):
        """Dissolve a group. Its members take over its position, transform and inherited styling."""
        group = self._movable(uid)
        if _local(group.tag) != "g":
            raise OperationError("Only a group can be ungrouped.")
        if not len(group):
            raise OperationError("This group is empty; delete it instead.")
        blocking = [name for name in _GROUP_ONLY if group.get(name)]
        if blocking:
            raise OperationError(f"This group has a {blocking[0]} that applies to it as a whole, so it cannot be ungrouped.")
        parent, index = self._parent_of(group)
        undo = self._saved(parent)
        handed_down = {key: value for key, value in group.attrib.items() if key not in ("id", "transform", UID)}
        members = list(group)
        parent.remove(group)
        for offset, member in enumerate(members):
            for key, value in handed_down.items():
                member.attrib.setdefault(key, value)
            if group.get("transform"):
                member.set("transform", f"{group.get('transform')} {member.get('transform', '')}".strip())
            parent.insert(index + offset, member)
            self.created.append(member.get(UID))
        members[-1].tail = group.tail
        return undo

    def op_duplicate(self, uid, dx=0, dy=0):
        """Copy an element, placing the copy just above it, moved by (dx, dy)."""
        dx, dy = _finite(dx, dy)
        element = self._movable(uid)
        parent, index = self._parent_of(element)
        undo = self._saved(parent)
        twin = copy.deepcopy(element)
        taken = {other.get("id") for other in self.root.iter() if other.get("id")}
        renamed = {}
        for node in twin.iter():
            self._stamp(node)
            old = node.get("id")
            if old:
                number, new = 2, f"{old}-copy"
                while new in taken:
                    new, number = f"{old}-copy{number}", number + 1
                taken.add(new)
                renamed[old] = new
                node.set("id", new)
        for node in twin.iter():          # links inside the copy follow the copy's new names
            for key, value in list(node.attrib.items()):
                for old, new in renamed.items():
                    if key in ("href", f"{{{XLINK_NS}}}href") and value == f"#{old}":
                        node.set(key, f"#{new}")
                    elif f"url(#{old})" in value:
                        node.set(key, value.replace(f"url(#{old})", f"url(#{new})"))
        if dx or dy:
            twin.set("transform", _apply_matrix([1, 0, 0, 1, dx, dy], twin.get("transform")) or "")
            if not twin.get("transform"):
                del twin.attrib["transform"]
        parent.insert(index + 1, twin)
        self.created.append(twin.get(UID))
        return undo

    def op_add(self, shape, x=0, y=0, width=None, height=None, x2=None, y2=None, text=None, size=None,
               fill=None, stroke=None, stroke_width=None, name=None, parent=None, length=None, weight=None,
               d=None):
        """Add a rectangle, ellipse, line, piece of text or path, drawn over what is already there.

        A rectangle or ellipse fills the box (x, y, width, height). A line runs from (x, y) to
        (x2, y2). Text starts at x with its baseline at y, `size` units tall; given a length, it is
        stretched or squeezed to exactly that width, and weight is normal or bold. A path takes
        its form from path data in d.
        """
        if shape not in SHAPES + ("path",):
            raise OperationError(f"A shape to add is one of: {', '.join(SHAPES)}, path.")
        container = self.root if parent is None else self.find(parent)
        if container is not self.root and _local(container.tag) != "g":
            raise OperationError("New shapes go in the document or in a group.")
        if name is not None:
            if not (isinstance(name, str) and _NAME.match(name)):
                raise OperationError("A name starts with a letter and uses letters, digits, '-', '_' or '.'.")
            if any(other.get("id") == name for other in self.root.iter()):
                raise OperationError(f"Another element is already named {name}.")
        x, y = _finite(x, y)
        attributes = {}
        if shape in ("rectangle", "ellipse"):
            if width is None or height is None:
                raise OperationError(f"A {shape} needs a width and a height.")
            width, height = _finite(width, height)
            if width <= 0 or height <= 0:
                raise OperationError("Width and height must be more than 0.")
            if shape == "rectangle":
                tag, attributes = "rect", {"x": x, "y": y, "width": width, "height": height}
            else:
                tag, attributes = "ellipse", {"cx": x + width / 2, "cy": y + height / 2, "rx": width / 2, "ry": height / 2}
            attributes["fill"] = _check_colour(fill if fill is not None else "#000000")
        elif shape == "line":
            if x2 is None or y2 is None:
                raise OperationError("A line needs x2 and y2, the point where it ends.")
            x2, y2 = _finite(x2, y2)
            tag, attributes = "line", {"x1": x, "y1": y, "x2": x2, "y2": y2}
            stroke = stroke if stroke is not None else "#000000"
            stroke_width = stroke_width if stroke_width is not None else 2
        elif shape == "path":
            fill = fill if fill is not None else "#000000" if stroke is None else "none"
            tag, attributes = "path", {"d": _check_path(d), "fill": _check_colour(fill)}
        else:
            if not isinstance(text, str) or not text.strip():
                raise OperationError("Text to add needs its wording in 'text'.")
            size, = _finite(32 if size is None else size)
            if size <= 0:
                raise OperationError("The text size must be more than 0.")
            tag, attributes = "text", {"x": x, "y": y, "font-size": size, "font-family": "sans-serif"}
            if length is not None:
                length, = _finite(length)
                if length <= 0:
                    raise OperationError("A text length must be more than 0.")
                attributes.update({"textLength": length, "lengthAdjust": "spacingAndGlyphs"})
            if weight is not None:
                if weight not in ("normal", "bold"):
                    raise OperationError("A text weight is normal or bold.")
                attributes["font-weight"] = weight
            attributes["fill"] = _check_colour(fill if fill is not None else "#000000")
        if stroke is not None:
            attributes["stroke"] = _check_colour(stroke)
        if stroke_width is not None:
            stroke_width, = _finite(stroke_width)
            if stroke_width < 0:
                raise OperationError("A stroke width cannot be negative.")
            attributes["stroke-width"] = stroke_width
        element = ElementTree.Element(f"{{{SVG_NS}}}{tag}",
                                      {key: value if isinstance(value, str) else _number(value)
                                       for key, value in attributes.items()})
        if name:
            element.set("id", name)
        if shape == "text":
            element.text = text
        self._stamp(element)
        container.append(element)
        self.created.append(element.get(UID))
        return [{"op": "remove", "uid": element.get(UID)}]

    # ---- applying ---------------------------------------------------------

    PUBLIC = ("set_fill", "set_stroke", "set_stroke_width", "set_opacity", "replace_colour", "set_text",
              "rename", "set_visible", "remove", "transform", "move", "scale", "rotate", "set_path", "combine", "subtract",
              "reorder", "group", "ungroup", "duplicate", "add")
    INTERNAL = ("_set_attribute", "_insert", "_replace")

    def apply(self, operations, internal=False):
        """Apply operations in order, all or nothing. Returns the operations that undo them."""
        undo = []
        self.created = []
        try:
            for operation in operations:
                if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
                    raise OperationError("An operation is an object with an 'op' name.")
                name = operation["op"]
                if name not in self.PUBLIC and not (internal and name in self.INTERNAL):
                    raise OperationError(f"Unknown operation '{name}'.")
                arguments = {key: value for key, value in operation.items() if key != "op"}
                try:
                    undo = getattr(self, f"op_{name}")(**arguments) + undo
                except TypeError as error:
                    raise OperationError(f"Wrong arguments for '{name}': {error}") from error
        except OperationError:
            for operation in undo:          # roll back what was already done
                getattr(self, f"op_{operation['op']}")(**{k: v for k, v in operation.items() if k != "op"})
            raise
        return undo


class History:
    """Undo and redo stacks for one document. Plain data, so it can be saved as JSON."""

    def __init__(self, data=None):
        data = data or {}
        self.undo_stack = list(data.get("undo", []))   # each entry: {"label": str, "undo": [operations]}
        self.redo_stack = list(data.get("redo", []))

    def data(self):
        return {"undo": self.undo_stack, "redo": self.redo_stack}

    def apply(self, document, operations, label=""):
        self.undo_stack.append({"label": label, "undo": document.apply(operations)})
        self.redo_stack.clear()

    def merge(self, count, label):
        """Make the last `count` steps one step, so a single undo takes them all back."""
        count = min(count, len(self.undo_stack))
        if count < 1:
            return
        steps = self.undo_stack[-count:]
        del self.undo_stack[-count:]
        self.undo_stack.append({"label": label, "undo": [operation for step in reversed(steps) for operation in step["undo"]]})

    def undo(self, document):
        if not self.undo_stack:
            raise OperationError("There is nothing to undo.")
        entry = self.undo_stack.pop()
        self.redo_stack.append({"label": entry["label"], "undo": document.apply(entry["undo"], internal=True)})
        return entry["label"]

    def redo(self, document):
        if not self.redo_stack:
            raise OperationError("There is nothing to redo.")
        entry = self.redo_stack.pop()
        self.undo_stack.append({"label": entry["label"], "undo": document.apply(entry["undo"], internal=True)})
        return entry["label"]
