"""Editing operations on an SVG document.

One definition of each edit, used by the web page now and by the canvas tools
and the agent later. Every operation returns the operations that undo it, so
undo and redo need no snapshots.

Elements are addressed by a `data-uid` attribute this module assigns when a
document is first opened. It stays put through edits and is removed on export.
An operation is a plain dict, `{"op": "set_fill", "uid": "e7", "value": "#ff0000"}`,
so it can travel as JSON.
"""

import re
from xml.etree import ElementTree

from .sanitize import SVG_NS, XLINK_NS, sanitize

UID = "data-uid"
COLOUR_ATTRIBUTES = ("fill", "stroke", "stop-color")
TEXT_TAGS = ("text", "tspan")

_COLOUR = re.compile(r"^(#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}|[a-zA-Z]{3,24}"
                     r"|rgba?\([\d\s.,%/]+\)|hsla?\([\d\s.,%/a-z]+\)|url\(#[\w.:-]+\))$")
_NAME = re.compile(r"^[A-Za-z_][\w.-]{0,63}$")
_NOT_COLOURS = {"none", "transparent", "currentcolor", "inherit"}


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


class Document:
    def __init__(self, svg_text):
        """Open an SVG. It is sanitised first; elements without a uid get one."""
        safe, _ = sanitize(svg_text)
        self.root = ElementTree.fromstring(safe)
        numbers = [int(element.get(UID)[1:]) for element in self.root.iter()
                   if re.fullmatch(r"e\d+", element.get(UID, ""))]
        self._next = max(numbers, default=0) + 1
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
                    "hidden": element.get("display") == "none"}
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

    # ---- applying ---------------------------------------------------------

    PUBLIC = ("set_fill", "set_stroke", "replace_colour", "set_text", "rename", "set_visible", "remove")

    def apply(self, operations, internal=False):
        """Apply operations in order, all or nothing. Returns the operations that undo them."""
        undo = []
        try:
            for operation in operations:
                if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
                    raise OperationError("An operation is an object with an 'op' name.")
                name = operation["op"]
                if name not in self.PUBLIC and not (internal and name in ("_set_attribute", "_insert")):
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
