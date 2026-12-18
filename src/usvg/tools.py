"""The editing tools a language model can call.

One list, read by two users: the MCP server (for any MCP client) and the
assistant in the workspace (a local Ollama model). Each tool is a thin layer
over the operations in ops.py, so an edit made by a model is saved, undoable
and shown in the page exactly like one made by hand.

Design, for small local models:
  - many small literal tools rather than one generic "apply operations";
  - elements are named by uid ("e12") or by their name ("title");
  - positions and sizes are in sheet units, whatever groups an element is in;
  - every result and every error is a plain sentence the model can act on.
"""

import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from . import comfy, export, geometry, palette, pathdata, region
from .ops import ORDERS, SHAPES, OperationError, normalise_colour
from .score import GRID
from .store import BUSY

PLACES = ("top-left", "top", "top-right", "left", "centre", "right", "bottom-left", "bottom", "bottom-right")
EDGES = ("left", "centre", "right", "top", "middle", "bottom")
KINDS = {"g": "group", "rect": "rectangle", "path": "shape", "circle": "circle", "ellipse": "ellipse",
         "line": "line", "polyline": "line", "polygon": "shape", "text": "text", "tspan": "text part",
         "defs": "definitions", "use": "copy"}
MAX_BOXES = 80            # elements measured for one outline
CONVERT_WAIT = 300        # seconds convert_image waits before saying it is still running
REDRAW_WAIT = 900         # seconds redraw_area waits; several areas take several minutes


class ToolError(Exception):
    """A tool could not do what was asked. The message is shown to the model."""


@dataclass
class Tool:
    name: str
    description: str
    run: callable
    properties: dict = field(default_factory=dict)
    required: tuple = ()
    edits: bool = False           # changes the document
    needs_document: bool = True
    mcp_only: bool = False        # not offered to the assistant


class Session:
    """Who is using the tools: which workspace, which document, what is selected."""

    def __init__(self, space, job_id=None, selection=(), own_undo_only=False):
        self.space, self.job_id = space, job_id
        self.selection = list(selection)
        self.own_undo_only = own_undo_only     # the assistant may only undo what it did in this run
        self.steps = 0                         # undo steps this session has added
        self.log = []                          # one line per change, for the page

    def document(self):
        return self.space.view(self.job_id)

    def change(self, operations, label):
        described = self.space.edit(self.job_id, lambda document, history: history.apply(document, operations, label))
        self.steps += 1
        self.log.append(label)
        return described


# ---- helpers ----------------------------------------------------------------

def _nodes(outline):
    """Every node of an outline with its depth and parent, in document order."""
    def walk(node, depth, parent):
        yield node, depth, parent
        for child in node.get("children", []):
            yield from walk(child, depth + 1, node)
    return walk(outline, 0, None)


def resolve(document, reference):
    """The uid for a reference, which may be a uid or an element's name."""
    if not isinstance(reference, str) or not reference.strip():
        raise ToolError("Name the element by its uid, such as e12, or by its name.")
    reference = reference.strip().lstrip("#")
    nodes = [node for node, _, _ in _nodes(document.outline())]
    if any(node["uid"] == reference for node in nodes):
        return reference
    named = [node for node in nodes if node["id"] == reference] \
        or [node for node in nodes if (node["id"] or "").lower() == reference.lower()]
    if len(named) == 1:
        return named[0]["uid"]
    if named:
        raise ToolError(f"{len(named)} elements are named '{reference}'. Use a uid: {', '.join(n['uid'] for n in named)}.")
    names = [node["id"] for node in nodes if node["id"]][:30]
    raise ToolError(f"There is no element '{reference}'. Call get_outline to see the elements."
                    + (f" Names in this document: {', '.join(names)}." if names else ""))


def _label(document, uid):
    for node, _, _ in _nodes(document.outline()):
        if node["uid"] == uid:
            return node["id"] or f"{KINDS.get(node['tag'], node['tag'])} {uid}"
    return uid


def _show_number(value):
    return f"{value:.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def _show_box(box):
    if box is None:
        return "draws nothing"
    return f"box x={_show_number(box[0])} y={_show_number(box[1])} width={_show_number(box[2])} height={_show_number(box[3])}"


def _line(node, box=False, indent=0):
    parts = [node["uid"], node["id"] or "(no name)", KINDS.get(node["tag"], node["tag"])]
    if node.get("text"):
        text = node["text"] if len(node["text"]) <= 60 else node["text"][:57] + "..."
        parts.append('"' + text.replace('"', "'").replace("\n", " ") + '"')
    if node.get("children"):
        parts.append(f"({len(node['children'])} inside)")
    for name in ("fill", "stroke"):
        if node.get(name) and node[name] != "none":
            parts.append(f"{name} {node[name]}")
    if node.get("opacity"):
        parts.append(f"opacity {node['opacity']}")
    if node.get("hidden"):
        parts.append("hidden")
    if node.get("transform"):          # say when something is turned, so "make it level" can be worked out
        a, b = geometry.parse_transform(node["transform"])[:2]
        turned = round(math.degrees(math.atan2(b, a)))
        if turned:
            parts.append(f"turned {abs(turned)} degrees {'clockwise' if turned > 0 else 'anticlockwise'}")
    if box is not False:
        parts.append(_show_box(box))
    return "  " * indent + "  ".join(parts)


def _box_of(document, uid):
    box = geometry.box(document, uid)
    if box is None:
        raise ToolError(f"{_label(document, uid)} draws nothing on the sheet (it may be hidden, empty or a definition), "
                        "so it has no position.")
    return box


def _transform(session, reference, on_sheet, verb):
    """Apply a change given in sheet coordinates to one element and report where it ended up."""
    document = session.document()
    uid = resolve(document, reference)
    label = _label(document, uid)
    matrix = geometry.for_element(document, uid, on_sheet(document, uid))
    was = geometry.box(document, uid)
    session.change([{"op": "transform", "uid": uid, "matrix": matrix}], f"{verb} {label}")
    after = session.document()
    now = geometry.box(after, uid)
    return f"{verb} {label}. Now: {_show_box(now)}.{_overhang(after, was, now)}"


def _overhang(document, was, now):
    """A warning if a change pushed an element past the edge of the sheet."""
    x, y, width, height = geometry.sheet(document)
    outside = lambda box: box is not None and (box[0] < x - 1 or box[1] < y - 1 or box[0] + box[2] > x + width + 1
                                               or box[1] + box[3] > y + height + 1)
    if not outside(now) or outside(was):
        return ""
    return (f" Warning: part of it is now outside the sheet, which runs from x={_show_number(x)} to {_show_number(x + width)} "
            f"and y={_show_number(y)} to {_show_number(y + height)}, and will be cut off. Move it back inside.")


def _simple(operation, verb, value_name=None):
    """A tool that is one operation on one element."""
    def run(session, element, **arguments):
        document = session.document()
        uid = resolve(document, element)
        label = _label(document, uid)
        session.change([{"op": operation, "uid": uid, **arguments}], f"{verb} {label}")
        said = f" to {arguments[value_name]}" if value_name else ""
        return f"{verb} {label}{said}."
    return run


# ---- looking ----------------------------------------------------------------

def get_outline(session, element=None):
    document = session.document()
    outline = document.outline()
    x, y, width, height = geometry.sheet(document)
    if element is None:
        top, lines = outline, [f"Sheet: x from {_show_number(x)} to {_show_number(x + width)}, "
                               f"y from {_show_number(y)} to {_show_number(y + height)}. x grows to the right, y grows downward.",
                               "Layers, from the bottom of the stack to the top:"]
    else:
        uid = resolve(document, element)
        top = next(node for node, _, _ in _nodes(outline) if node["uid"] == uid)
        lines = [_line(top, geometry.box(document, uid)), "Inside it, from the bottom of the stack to the top:"]
    children = top.get("children", [])
    if not children:
        return "\n".join(lines[:-1] + ["It has nothing inside it."]) if element else "This document is empty."
    listed = [(child, 0) for child in children]
    if element is None:            # one more level, so small groups are visible without a second call
        listed = [item for child in children
                  for item in [(child, 0)] + [(inner, 1) for inner in child.get("children", [])
                                              if child["tag"] != "defs" and len(child.get("children", [])) <= 6]]
    measured = geometry.boxes(document, [node["uid"] for node, _ in listed[:MAX_BOXES] if node["tag"] != "defs"])
    for node, indent in listed:
        lines.append(_line(node, measured.get(node["uid"], False), indent))
    if len(listed) > MAX_BOXES:
        lines.append(f"Only the first {MAX_BOXES} have a box. Call find or get_outline with an element for the others.")
    if session.selection:
        lines.append(f"The user has selected: {', '.join(session.selection)}.")
    return "\n".join(lines)


def find(session, query):
    if not isinstance(query, str) or not query.strip():
        raise ToolError("Give some text to look for: part of a name, part of some wording, or a colour such as #ff0000.")
    document = session.document()
    wanted, colour = query.strip().lower(), normalise_colour(query)
    matches = []
    for node, _, _ in _nodes(document.outline()):
        own = [normalise_colour(node[name]) for name in ("fill", "stroke") if node.get(name)]
        if node["uid"] == wanted or wanted in (node["id"] or "").lower() or wanted in (node.get("text") or "").lower() \
                or colour in own:
            matches.append(node)
    if not matches:
        return f"Nothing matches '{query}'. Call get_outline to see what is in the document."
    measured = geometry.boxes(document, [node["uid"] for node in matches[:40]])
    lines = [f"{len(matches)} match{'es' if len(matches) != 1 else ''} for '{query}':"]
    lines += [_line(node, measured[node["uid"]]) for node in matches[:40]]
    if len(matches) > 40:
        lines.append("Only the first 40 are listed. Use a more exact query.")
    return "\n".join(lines)


def get_selection(session):
    selection = session.selection or session.space.selection.get(session.job_id, [])
    document = session.document()
    known = {node["uid"]: node for node, _, _ in _nodes(document.outline())}
    selection = [uid for uid in selection if uid in known]
    if not selection:
        return "Nothing is selected."
    measured = geometry.boxes(document, selection)
    return "\n".join(["Selected by the user:"] + [_line(known[uid], measured[uid]) for uid in selection])


# ---- changing ---------------------------------------------------------------

def replace_colour(session, old, new):
    session.change([{"op": "replace_colour", "old": old, "new": new}], f"Changed {old} to {new} everywhere")
    return f"Changed {old} to {new} everywhere it was used."


def merge_similar_colours(session, strength="some"):
    choice = palette.choices(session.document())[strength]
    merging = choice["before"] - choice["after"]
    if not merging:
        return f"No colours are that alike; the document keeps its {choice['before']} colours."
    session.change(choice["ops"], "Merge similar colours")
    return (f"Merged {merging} {'colour' if merging == 1 else 'colours'} into similar ones; {choice['after']} of "
            f"{choice['before']} are left. Colours in gradients were left alone.")


def set_fill(session, element, value):
    said = _simple("set_fill", "Set the fill of", "value")(session, element, value=value)
    document = session.document()
    uid = resolve(document, element)
    node = next(node for node, _, _ in _nodes(document.outline()) if node["uid"] == uid)
    own = [inner["uid"] for inner, depth, _ in _nodes(node) if depth and inner["tag"] != "g"
           and document.find(inner["uid"]).get("fill") not in (None, value)]
    if node["tag"] == "g" and own:
        said += (f" But {len(own)} of its members have a fill of their own, which wins, so they look the same as before. "
                 f"To recolour them, set the fill of each: {', '.join(own[:12])}.")
    return said


def set_opacity(session, element, value):
    said = _simple("set_opacity", "Set the opacity of", "value")(session, element, value=value)
    document = session.document()
    uid = resolve(document, element)
    node, _, _ = next(item for item in _nodes(document.outline()) if item[0]["uid"] == uid)
    inside = [inner for inner, depth, _ in _nodes(node) if depth]
    if inside and value < 1:
        said += " Everything inside it fades with it, so its members need no opacity of their own."
    faded = [inner["uid"] for inner in inside if inner.get("opacity")]
    around = [other["uid"] for other, _, _ in _nodes(document.outline())
              if other.get("opacity") and other is not node and any(inner["uid"] == uid for inner, _, _ in _nodes(other))
              and other["uid"] != uid]
    if value < 1 and (faded or around):
        said += (f" But {', '.join((faded or around)[:12])}, {'inside' if faded else 'around'} it, is faded too, and the two add up. "
                 "Set one of them to 1 unless that is wanted.")
    return said


def rename(session, element, name):
    document = session.document()
    uid = resolve(document, element)
    label = _label(document, uid)
    session.change([{"op": "rename", "uid": uid, "name": name}], f"Renamed {label}")
    return f"Renamed {label} to {name}. From now on call it {name} or {uid}; the old name no longer works."


def move(session, element, dx=0, dy=0):
    dx, dy = _numbers(dx, dy)
    return _transform(session, element, lambda document, uid: geometry.translate(dx, dy), "Moved")


def move_to(session, element, place=None, x=None, y=None):
    if place is None and x is None and y is None:
        raise ToolError(f"Give either a place ({', '.join(PLACES)}) or x and y for the box's top-left corner.")
    # Models often send a place and coordinates together. The place is the clearer wish, so it wins.
    if place is not None and place not in PLACES:
        raise ToolError(f"A place is one of: {', '.join(PLACES)}.")

    def on_sheet(document, uid):
        box = _box_of(document, uid)
        sx, sy, width, height = geometry.sheet(document)
        if place is None:
            target_x, target_y = _numbers(box[0] if x is None else x, box[1] if y is None else y)
        else:
            margin = 0.04 * min(width, height)
            across = "left" if "left" in place else "right" if "right" in place else "centre"
            down = "top" if "top" in place else "bottom" if "bottom" in place else "centre"
            target_x = {"left": sx + margin, "right": sx + width - margin - box[2], "centre": sx + (width - box[2]) / 2}[across]
            target_y = {"top": sy + margin, "bottom": sy + height - margin - box[3], "centre": sy + (height - box[3]) / 2}[down]
        return geometry.translate(target_x - box[0], target_y - box[1])
    return _transform(session, element, on_sheet, "Moved")


def resize(session, element, scale=None, width=None, height=None):
    if sum(value is not None for value in (scale, width, height)) != 1:
        raise ToolError("Give exactly one of: scale (1.5 makes it half as big again), width, or height. "
                        "The proportions are kept.")

    def on_sheet(document, uid):
        box = _box_of(document, uid)
        if scale is not None:
            factor, = _numbers(scale)
        elif width is not None:
            factor = _numbers(width)[0] / (box[2] or 1)
        else:
            factor = _numbers(height)[0] / (box[3] or 1)
        if not 0.01 <= factor <= 100:
            raise ToolError("That size is out of range. A scale runs from 0.01 to 100.")
        return geometry.scale_about(factor, factor, box[0] + box[2] / 2, box[1] + box[3] / 2)
    return _transform(session, element, on_sheet, "Resized")


def rotate(session, element, degrees):
    degrees, = _numbers(degrees)

    def on_sheet(document, uid):
        box = _box_of(document, uid)
        return geometry.rotate_about(degrees, box[0] + box[2] / 2, box[1] + box[3] / 2)
    return _transform(session, element, on_sheet, "Rotated")


def reorder(session, element, to):
    if to not in ORDERS:
        raise ToolError(f"'to' is one of: {', '.join(ORDERS)}.")
    return _simple("reorder", {"front": "Brought to the front", "forward": "Brought forward",
                               "backward": "Sent backward", "back": "Sent to the back"}[to])(session, element, to=to)


def _several(document, elements, least=1):
    if isinstance(elements, str):
        elements = [elements]
    if isinstance(elements, list):         # small models send "e6, e7" or ["e6,e7"] for ["e6", "e7"]
        elements = [part for item in elements for part in (item.replace(",", " ").split() if isinstance(item, str) else [item])]
    if not isinstance(elements, list) or len(elements) < least:
        raise ToolError(f"'elements' is a list of at least {least} uids or names.")
    uids = [resolve(document, reference) for reference in elements]
    if len(set(uids)) != len(uids):
        raise ToolError("Name each element once.")
    return uids


def group(session, elements, name=None):
    document = session.document()
    uids = _several(document, elements)
    described = session.change([{"op": "group", "uids": uids, "name": name}], "Grouped")
    return f"Grouped {len(uids)} elements into {name or 'a new group'}, uid {described['created'][0]}."


def ungroup(session, element):
    document = session.document()
    uid = resolve(document, element)
    label = _label(document, uid)
    described = session.change([{"op": "ungroup", "uid": uid}], f"Ungrouped {label}")
    return f"Ungrouped {label}. Its members are now: {', '.join(described['created'])}."


def duplicate(session, element, dx=20, dy=20):
    dx, dy = _numbers(dx, dy)
    document = session.document()
    uid = resolve(document, element)
    label = _label(document, uid)
    matrix = geometry.for_element(document, uid, geometry.translate(dx, dy))
    # A move on the sheet is still a plain move for the element's parent, so the copy can be placed in one step.
    described = session.change([{"op": "duplicate", "uid": uid, "dx": matrix[4], "dy": matrix[5]}], f"Duplicated {label}")
    twin = described["created"][0]
    after = session.document()
    return (f"Duplicated {label}. The copy is {_label(after, twin)}, uid {twin}, {_show_box(geometry.box(after, twin))}. "
            "Use move_to with the copy's uid to put it somewhere else.")


def align(session, elements, edge):
    if edge not in EDGES:
        raise ToolError(f"'edge' is one of: {', '.join(EDGES)}. left, centre and right line things up across the "
                        "sheet; top, middle and bottom line them up down it.")
    document = session.document()
    uids = _several(document, elements, least=2)
    measured = {uid: _box_of(document, uid) for uid in uids}
    whole = geometry.union(measured.values())
    operations = []
    for uid, box in measured.items():
        dx = {"left": whole[0] - box[0], "right": whole[0] + whole[2] - box[0] - box[2],
              "centre": whole[0] + whole[2] / 2 - box[0] - box[2] / 2}.get(edge, 0)
        dy = {"top": whole[1] - box[1], "bottom": whole[1] + whole[3] - box[1] - box[3],
              "middle": whole[1] + whole[3] / 2 - box[1] - box[3] / 2}.get(edge, 0)
        if abs(dx) > 1e-6 or abs(dy) > 1e-6:
            operations.append({"op": "transform", "uid": uid,
                               "matrix": geometry.for_element(document, uid, geometry.translate(dx, dy))})
    if not operations:
        return "They were already lined up."
    session.change(operations, f"Aligned {edge}")
    return f"Aligned {len(uids)} elements ({edge})."


def add(session, shape, **arguments):
    if shape not in SHAPES:
        raise ToolError(f"'shape' is one of: {', '.join(SHAPES)}.")
    if arguments.get("parent") is not None:
        arguments["parent"] = resolve(session.document(), arguments["parent"])
    arguments = {key: value for key, value in arguments.items() if value is not None}
    described = session.change([{"op": "add", "shape": shape, **arguments}], f"Added a {shape}")
    uid = described["created"][0]
    return f"Added a {shape}, uid {uid}, {_show_box(geometry.box(session.document(), uid))}. It is drawn over everything else."


def combine(session, elements, how):
    document = session.document()
    uids = _several(document, elements, least=2)
    described = session.change([{"op": "combine", "uids": uids, "how": how}],
                               {"unite": "United", "intersect": "Intersected", "exclude": "Excluded"}[how] + f" {len(uids)} shapes")
    uid, after = described["created"][0], session.document()
    return f"Made one shape of {len(uids)}: {_label(after, uid)}, uid {uid}, {_show_box(geometry.box(after, uid))}. The others are gone."


def cut_out(session, element, cutter):
    document = session.document()
    uid = resolve(document, element)
    knives = _several(document, cutter)
    label, names = _label(document, uid), ", ".join(_label(document, knife) for knife in knives)
    session.change([{"op": "subtract", "uid": uid, "cutters": knives}], f"Cut {names} out of {label}")
    return (f"Cut {names} out of {label}, and removed {names}. {label} is now: "
            f"{_show_box(geometry.box(session.document(), uid))}.")


def get_path(session, element):
    document = session.document()
    uid = resolve(document, element)
    points = document.points(uid)
    transform = document.find(uid).get("transform")
    return (f"{_label(document, uid)}, {pathdata.count(points)} points, in its own coordinates"
            + (f" (before its transform, {transform})" if transform else "") + f":\n{pathdata.write(points)}")


def set_path(session, element, d):
    document = session.document()
    uid = resolve(document, element)
    label = _label(document, uid)
    session.change([{"op": "set_path", "uid": uid, "d": d}], f"Reshaped {label}")
    return f"Reshaped {label}. Now: {_show_box(geometry.box(session.document(), uid))}."


def draw_path(session, d, **arguments):
    described = session.change([{"op": "add", "shape": "path", "d": d, **arguments}], "Drew a path")
    uid = described["created"][0]
    return f"Drew a path, uid {uid}, {_show_box(geometry.box(session.document(), uid))}. It is drawn over everything else."


def undo(session):
    if session.own_undo_only and session.steps < 1:
        raise ToolError("You have made no changes in this request, so there is nothing of yours to undo.")
    session.space.edit(session.job_id, lambda document, history: history.undo(document))
    session.steps -= 1
    undone = session.log.pop() if session.log else "the last change"
    return f"Undid: {undone}."


def redo(session):
    session.space.edit(session.job_id, lambda document, history: history.redo(document))
    return "Redid the last undone change."


def _text_report(session, meta):
    issues = meta.get("text_issues")
    if issues is None:
        return ""
    if not issues:
        return " The text matches the image."
    x0, y0, width, height = geometry.sheet(session.document())
    def where(area):
        return f"(x {_show_number(round(x0 + area[0] * width))}, y {_show_number(round(y0 + area[1] * height))})"
    def fix(issue):
        if issue.get("fix"):
            return f" Fix with set_text on {issue['fix']}."
        if issue.get("write"):
            return f" Fix with write_as_text, words “{issue['image']}”."
        return ""
    lines = [f"{issue['sentence']} {where(issue['area'])}{fix(issue)}" for issue in issues[:12]]
    return " Text that differs from the image: " + " ".join(lines)


def write_as_text(session, words):
    meta = session.space.store.meta(session.job_id)
    wanted = " ".join(str(words).split()).casefold()
    issue = next((issue for issue in meta.get("text_issues") or []
                  if issue.get("write") and " ".join(issue["image"].split()).casefold() == wanted), None)
    if issue is None:
        raise ToolError(f"No text “{words}” is waiting to be written; run check_against_image and use the words it gives.")
    removed = len(issue["write"]) - 1
    session.change(issue["write"], "Write text")
    session.space.check(session.job_id)
    return (f"Wrote “{issue['image']}” as text" + (f", in place of {removed} {'shape' if removed == 1 else 'shapes'}" if removed else "")
            + ". It uses a plain sans-serif font, sized and placed over the image's letters.")


def check_against_image(session):
    meta = session.space.check(session.job_id)
    cells = meta["flagged_cells"]
    said = f"Similarity to the original image: {meta['ssim']:.2f} (1.00 is identical)."
    if not cells:
        return said + " No area differs noticeably." + _text_report(session, meta)
    x, y, width, height = geometry.sheet(session.document())
    grid = 8
    areas = "; ".join(f"x {_show_number(round(x + column * width / grid))}-{_show_number(round(x + (column + 1) * width / grid))}, "
                      f"y {_show_number(round(y + row * height / grid))}-{_show_number(round(y + (row + 1) * height / grid))}"
                      for column, row in cells[:12])
    return said + f" {len(cells)} of 64 areas differ: {areas}." + _text_report(session, meta)


# ---- for MCP clients only ---------------------------------------------------

def list_documents(session):
    items = session.space.store.list()
    if not items:
        return "There are no documents yet. Use convert_image to make one."
    lines = ["Documents, newest first:"]
    for meta in items:
        state = meta["state"] if meta["chosen"] is None or meta["state"] in BUSY else \
            f"ready, similarity {meta['ssim']:.2f}" + (", edited" if meta.get("edited") else "")
        lines.append(f"{meta['id']}  {meta['name']}  {state}")
    return "\n".join(lines)


def convert_image(session, path):
    file = Path(str(path)).expanduser()
    if not file.is_file():
        raise ToolError(f"There is no file at {file}.")
    if file.stat().st_size > 25 * 2**20:
        raise ToolError("That file is larger than 25 MB.")
    try:
        with Image.open(file) as opened:
            opened.load()
            image = opened.convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError):
        raise ToolError("That file is not an image this tool can read. Use PNG, JPEG or WebP.")
    from .prepare import flatten_alpha
    meta = session.space.add_image(file.name, flatten_alpha(image))
    deadline = time.monotonic() + CONVERT_WAIT
    while time.monotonic() < deadline:
        meta = session.space.meta(meta["id"])
        if meta["state"] not in BUSY:
            break
        time.sleep(0.5)
    else:
        return f"Document {meta['id']} is still converting. Call list_documents later to see when it is ready."
    if meta["chosen"] is None:
        raise ToolError(f"The conversion failed: {meta.get('message') or meta['state']}.")
    warnings = " ".join(meta.get("warnings") or [])
    return (f"Converted {file.name}. Document id: {meta['id']}. Similarity to the image: {meta['ssim']:.2f}."
            + (f" {warnings}" if warnings else ""))


def draw_image(session, description, flat="yes"):
    from fastapi import HTTPException
    try:
        meta = session.space.add_drawing(description, flat != "no")
    except HTTPException as error:
        raise ToolError(error.detail)
    deadline = time.monotonic() + CONVERT_WAIT + comfy.WAIT
    while time.monotonic() < deadline:
        meta = session.space.meta(meta["id"])
        if meta["state"] not in BUSY:
            break
        time.sleep(0.5)
    else:
        return f"Document {meta['id']} is still being drawn or converted. Call list_documents later to see when it is ready."
    if meta["chosen"] is None:
        raise ToolError(f"Drawing or converting failed: {meta.get('message') or meta['state']}.")
    warnings = " ".join(meta.get("warnings") or [])
    return (f"ComfyUI drew the picture and it was converted. Document id: {meta['id']}. "
            f"Similarity to the drawn picture: {meta['ssim']:.2f}." + (f" {warnings}" if warnings else ""))


def redraw_area(session, x=None, y=None, width=None, height=None, flagged="no"):
    meta = session.space.finished(session.job_id)
    if str(flagged).lower() in ("yes", "true"):
        areas = region.flagged_areas(meta["flagged_cells"], GRID)
        if not areas:
            raise ToolError("No area is flagged as different from the image. Run check_against_image first.")
    else:
        if None in (x, y, width, height):
            raise ToolError("Give x, y, width and height of the area in sheet units, or set flagged to yes.")
        sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(session.document())
        areas = [((x - sheet_x) / sheet_w, (y - sheet_y) / sheet_h, width / sheet_w, height / sheet_h)]
    session.space.queue_redraw(session.job_id, areas)
    deadline = time.monotonic() + REDRAW_WAIT
    while time.monotonic() < deadline:
        meta = session.space.meta(session.job_id)
        if meta["state"] not in BUSY:
            break
        time.sleep(0.5)
    else:
        return "Still redrawing. Call list_documents later to see when the document is ready again."
    return f"{meta.get('message') or 'Done.'} Similarity to the image is now {meta['ssim']:.2f}."


def save_as(session, path, format, transparent="no", icon="no", animation="fade"):
    file = Path(str(path)).expanduser()
    if file.exists():
        raise ToolError(f"{file} already exists. Choose another name.")
    if not file.parent.is_dir():
        raise ToolError(f"There is no folder {file.parent}.")
    meta = session.space.meta(session.job_id)
    try:
        data = export.export(session.space.export_svg(session.job_id), format, meta["name"],
                             transparent=transparent == "yes", icon=24 if icon == "yes" else None,
                             single_colour=icon == "yes", animation=animation)
    except export.ExportError as error:
        raise ToolError(str(error))
    file.write_bytes(data)
    return f"Wrote {export.FORMATS[format][2]} to {file} ({len(data):,} bytes)."


def export_svg(session, path=None):
    svg = session.space.export_svg(session.job_id)
    if path is None:
        return svg
    file = Path(str(path)).expanduser()
    if file.suffix.lower() != ".svg":
        raise ToolError("The file to write must end in .svg.")
    if file.exists():
        raise ToolError(f"{file} already exists. Choose another name.")
    if not file.parent.is_dir():
        raise ToolError(f"The folder {file.parent} does not exist.")
    file.write_text(svg, encoding="utf-8")
    return f"Wrote {file} ({len(svg)} characters)."


# ---- the list ---------------------------------------------------------------

_ELEMENT = {"type": "string", "description": "The element: its uid such as e12, or its name such as title."}
_COLOUR = {"type": "string", "description": "A colour as hex such as #2463d6, a colour name, or none."}
_ELEMENTS = {"type": "array", "items": {"type": "string"}, "description": "uids or names of the elements."}


def _number(description):
    return {"type": "number", "description": description}


TOOLS = [
    Tool("get_outline", "List what is in the document: each layer with its uid, name, kind, colours, wording and "
         "box (position and size on the sheet). Call this first. Give an element to list what is inside it.",
         get_outline, {"element": {**_ELEMENT, "description": "Optional. List what is inside this element."}}),
    Tool("find", "Find elements by part of their name, part of their wording, or a colour.", find,
         {"query": {"type": "string", "description": "Text to look for, or a colour such as #ff0000."}}, ("query",)),
    Tool("get_selection", "The elements the user has selected in the editor, if any. 'This' or 'these' in a request "
         "usually means the selection.", get_selection),
    Tool("set_fill", "Set the fill colour of an element. On a group it applies to members that have no fill of their own.",
         set_fill, {"element": _ELEMENT, "value": _COLOUR}, ("element", "value"), edits=True),
    Tool("set_stroke", "Set the outline colour of an element.", _simple("set_stroke", "Set the stroke of", "value"),
         {"element": _ELEMENT, "value": _COLOUR}, ("element", "value"), edits=True),
    Tool("set_stroke_width", "Set how thick an element's outline is, in sheet units.",
         _simple("set_stroke_width", "Set the stroke width of", "value"),
         {"element": _ELEMENT, "value": _number("Thickness in sheet units; 0 removes the outline.")}, ("element", "value"), edits=True),
    Tool("set_opacity", "Set how solid an element is. Setting it on a group fades everything in the group.", set_opacity,
         {"element": _ELEMENT, "value": _number("From 0 (invisible) to 1 (solid).")}, ("element", "value"), edits=True),
    Tool("replace_colour", "Change one colour to another everywhere it is used in the document.", replace_colour,
         {"old": {"type": "string", "description": "The colour in use now, as the outline shows it."}, "new": _COLOUR},
         ("old", "new"), edits=True),
    Tool("merge_similar_colours", "Merge colours that look the same into one, the most used of each group, "
         "so the palette is short enough to recolour. One undo step.", merge_similar_colours,
         {"strength": {"type": "string", "enum": list(palette.STRENGTHS),
                       "description": "How alike colours must be: slight merges only near-identical ones, strong merges "
                                      "colours that are clearly alike. Default some."}},
         (), edits=True),
    Tool("write_as_text", "Write text that check_against_image found drawn as shapes, or missing, as real text "
         "with the image's words, in place of those shapes.", write_as_text,
         {"words": {"type": "string", "description": "The words, as check_against_image gives them."}},
         ("words",), edits=True),
    Tool("set_text", "Change the wording of a text element.", _simple("set_text", "Reworded"),
         {"element": _ELEMENT, "text": {"type": "string", "description": "The new wording."}}, ("element", "text"), edits=True),
    Tool("rename", "Give an element a new name.", rename,
         {"element": _ELEMENT, "name": {"type": "string", "description": "Letters, digits, '-', '_' or '.', starting with a letter."}},
         ("element", "name"), edits=True),
    Tool("hide", "Hide an element without deleting it.",
         lambda session, element: _simple("set_visible", "Hid")(session, element, visible=False),
         {"element": _ELEMENT}, ("element",), edits=True),
    Tool("show", "Show an element that was hidden.",
         lambda session, element: _simple("set_visible", "Showed")(session, element, visible=True),
         {"element": _ELEMENT}, ("element",), edits=True),
    Tool("delete", "Delete an element and everything inside it.", _simple("remove", "Deleted"),
         {"element": _ELEMENT}, ("element",), edits=True),
    Tool("move", "Move an element by a distance in sheet units.", move,
         {"element": _ELEMENT, "dx": _number("Distance to the right; negative moves left."),
          "dy": _number("Distance downward; negative moves up.")}, ("element",), edits=True),
    Tool("move_to", "Put an element at a named place on the sheet, such as a corner: give only place, and it is kept inside the sheet with a small margin. Or put the top-left corner of its box at x, y: give only x and y.", move_to,
         {"element": _ELEMENT, "place": {"type": "string", "enum": list(PLACES), "description": "Where on the sheet."},
          "x": _number("New x of the box's left edge."), "y": _number("New y of the box's top edge.")}, ("element",), edits=True),
    Tool("resize", "Make an element bigger or smaller about its centre, keeping its proportions. Give one of scale, "
         "width or height.", resize,
         {"element": _ELEMENT, "scale": _number("1.5 is half as big again, 0.5 is half the size."),
          "width": _number("New width of its box in sheet units."), "height": _number("New height of its box in sheet units.")},
         ("element",), edits=True),
    Tool("rotate", "Turn an element about its centre, by this many degrees from how it is now. To level something the "
         "outline says is turned 20 degrees clockwise, rotate it by -20.", rotate,
         {"element": _ELEMENT, "degrees": _number("Clockwise; negative turns anticlockwise.")}, ("element", "degrees"), edits=True),
    Tool("reorder", "Change what an element is drawn over, among the elements in the same layer.", reorder,
         {"element": _ELEMENT, "to": {"type": "string", "enum": list(ORDERS), "description": "front and back go all the way; forward and backward go one step."}},
         ("element", "to"), edits=True),
    Tool("group", "Put elements from the same layer into one new group.", group,
         {"elements": _ELEMENTS, "name": {"type": "string", "description": "Optional name for the group."}}, ("elements",), edits=True),
    Tool("ungroup", "Dissolve a group, leaving its members in its place.", ungroup, {"element": _ELEMENT}, ("element",), edits=True),
    Tool("duplicate", "Copy an element. The copy is placed dx, dy away from the original.", duplicate,
         {"element": _ELEMENT, "dx": _number("Offset to the right, default 20."), "dy": _number("Offset downward, default 20.")},
         ("element",), edits=True),
    Tool("align", "Line elements up with each other.", align,
         {"elements": _ELEMENTS, "edge": {"type": "string", "enum": list(EDGES),
                                          "description": "left, centre, right: across the sheet. top, middle, bottom: down it."}},
         ("elements", "edge"), edits=True),
    Tool("add", "Add a rectangle, ellipse, line or text. A rectangle or ellipse fills the box x, y, width, height. "
         "A line runs from x, y to x2, y2. Text starts at x with its baseline at y.", add,
         {"shape": {"type": "string", "enum": list(SHAPES)}, "x": _number("Left edge, or where a line or text starts."),
          "y": _number("Top edge, where a line starts, or the baseline of text."),
          "width": _number("For a rectangle or ellipse."), "height": _number("For a rectangle or ellipse."),
          "x2": _number("Where a line ends."), "y2": _number("Where a line ends."),
          "text": {"type": "string", "description": "The wording, for text."}, "size": _number("Text height in sheet units, default 32."),
          "fill": _COLOUR, "stroke": _COLOUR, "stroke_width": _number("Outline thickness."),
          "name": {"type": "string", "description": "Optional name for the new element."},
          "parent": {**_ELEMENT, "description": "Optional group to put it in."}}, ("shape", "x", "y"), edits=True),
    Tool("combine", "Make one shape out of several that overlap or touch. The result has the colour of the lowest one. "
         "To cut a hole or a piece out of a shape, use cut_out instead.", combine,
         {"elements": _ELEMENTS, "how": {"type": "string", "enum": ["unite", "intersect", "exclude"],
                                         "description": "unite: everything they cover. intersect: only where they all overlap. "
                                                        "exclude: everything except where they overlap."}},
         ("elements", "how"), edits=True),
    Tool("cut_out", "Cut the form of one or more shapes out of another, leaving a hole or a missing piece. The cutting "
         "shapes are removed.", cut_out,
         {"element": {**_ELEMENT, "description": "The element to cut into: its uid or name."},
          # Text, not a list called "cutters": with that, gemma got stuck writing the call in most runs.
          "cutter": {"type": "string", "description": "uid or name of the shape whose form is cut out; several separated by commas."}},
         ("element", "cutter"), edits=True),
    Tool("undo", "Take back the last change.", undo, edits=True),
    Tool("check_against_image", "Compare the document as it is now with the original image it was converted from.",
         check_against_image),
    Tool("redo", "Redo the change that was last undone.", redo, edits=True, mcp_only=True),
    Tool("get_path", "The form of a shape as SVG path data, in absolute lines and cubic curves. Works for rectangles, "
         "circles and other shapes too.", get_path, {"element": _ELEMENT}, ("element",), mcp_only=True),
    Tool("set_path", "Give a shape a new form, as SVG path data in the coordinates get_path shows. Its colours, name and "
         "place in the stack stay. A rectangle or circle becomes a path.", set_path,
         {"element": _ELEMENT, "d": {"type": "string", "description": "SVG path data, starting with M. Any path command may be used."}},
         ("element", "d"), edits=True, mcp_only=True),
    Tool("draw_path", "Draw a new shape from SVG path data, in sheet units. Give a fill for a shape, or a stroke and "
         "stroke_width for a line.", draw_path,
         {"d": {"type": "string", "description": "SVG path data, starting with M. Any path command may be used."},
          "fill": _COLOUR, "stroke": _COLOUR, "stroke_width": _number("Line thickness in sheet units."),
          "name": {"type": "string", "description": "Optional name for the new element."}}, ("d",), edits=True, mcp_only=True),
    Tool("list_documents", "List the documents in the workspace with their ids.", list_documents,
         needs_document=False, mcp_only=True),
    Tool("convert_image", "Convert an image file on this computer to an SVG document. Takes up to a few minutes.",
         convert_image, {"path": {"type": "string", "description": "Path to a PNG, JPEG or WebP file."}}, ("path",),
         needs_document=False, mcp_only=True),
    Tool("draw_image", "Have the user's ComfyUI draw a picture from a description, then convert it to an SVG "
         "document. Only when the workspace has a ComfyUI workflow set up. Takes a few minutes.", draw_image,
         {"description": {"type": "string", "description": "What to draw, in plain words."},
          "flat": {"type": "string", "enum": ["yes", "no"],
                   "description": "yes (default) asks for a flat illustration, which converts to cleaner shapes."}},
         ("description",), needs_document=False, mcp_only=True),
    Tool("redraw_area", "Have the conversion model draw one area of the document again from a larger crop of the "
         "original image, and keep the result if that area then matches the image better. Use it where text or "
         "detail came out wrong. Give the area in sheet units, or set flagged to yes to redraw every area "
         "check_against_image reported. Takes about a minute an area. Each kept area is one undo step.",
         redraw_area, {"x": _number("Left edge of the area, in sheet units."), "y": _number("Top edge, in sheet units."),
                       "width": _number("Width, in sheet units."), "height": _number("Height, in sheet units."),
                       "flagged": {"type": "string", "enum": ["no", "yes"],
                                   "description": "yes to redraw every area that differs from the image instead."}},
         edits=True, mcp_only=True),
    Tool("export_svg", "The document as SVG text, or written to a new .svg file if a path is given.", export_svg,
         {"path": {"type": "string", "description": "Optional path of a new .svg file to write."}}, mcp_only=True),
    Tool("save_as", "Write the document to a new file in another format: PDF, EPS, PNG, an SVG with light and dark "
         "colours, colour tokens, a React component or an animated SVG. Can leave out the background or frame it "
         "as an icon.", save_as,
         {"path": {"type": "string", "description": "Path of the new file."},
          "format": {"type": "string", "enum": list(export.FORMATS)},
          "transparent": {"type": "string", "enum": ["no", "yes"], "description": "yes leaves out the background."},
          "icon": {"type": "string", "enum": ["no", "yes"],
                   "description": "yes frames it as a square 24-unit icon, in the text colour if it has one colour."},
          "animation": {"type": "string", "enum": list(export.ANIMATIONS),
                        "description": "For animated-svg: fade brings layers in one by one; draw draws lines on."}},
         ("path", "format"), mcp_only=True),
]
BY_NAME = {tool.name: tool for tool in TOOLS}


def schema(tool, with_document=False):
    """The tool's arguments as JSON Schema. MCP clients also say which document."""
    properties, required = dict(tool.properties), list(tool.required)
    if with_document and tool.needs_document:
        properties = {"document": {"type": "string", "description": "The document's id, from list_documents."}, **properties}
        required = ["document"] + required
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _numbers(*values):
    result = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ToolError("Positions, sizes and angles must be numbers.")
        result.append(float(value))
    return result


def _coerce(tool, arguments):
    """Small models often send numbers as text and leave out nothing but add extras. Tidy what can be tidied."""
    if not isinstance(arguments, dict):
        raise ToolError("The arguments must be an object of named values.")
    for name in [name for name in arguments if name.startswith("element") and name not in tool.properties]:
        meant = "elements" if "elements" in tool.properties else "element"      # often written for each other
        if meant in tool.properties and meant not in arguments:
            value = arguments[name]
            if meant == "element" and isinstance(value, list) and len(value) == 1:
                value = value[0]
            if meant == "elements" or isinstance(value, str):
                arguments = {**{key: kept for key, kept in arguments.items() if key != name}, meant: value}
    unknown = [name for name in arguments if name not in tool.properties]
    if unknown:
        raise ToolError(f"{tool.name} has no argument '{unknown[0]}'. Its arguments are: {', '.join(tool.properties) or 'none'}.")
    missing = [name for name in tool.required if arguments.get(name) is None]
    if missing:
        raise ToolError(f"{tool.name} needs '{missing[0]}'.")
    tidy = {}
    for name, value in arguments.items():
        kind = tool.properties[name].get("type")
        if value is None or value == "" and kind != "string":
            continue
        if kind == "number" and isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                raise ToolError(f"'{name}' must be a number, not '{value}'.")
        if kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)):
            raise ToolError(f"'{name}' must be a number.")
        if kind == "string" and not isinstance(value, str):
            value = str(value)
        options = tool.properties[name].get("enum")
        if options and value not in options:
            raise ToolError(f"'{name}' is one of: {', '.join(options)}.")
        tidy[name] = value
    return tidy


def call(session, name, arguments):
    """Run a tool. Always returns text: the result, or 'Error: ...' saying what to do instead."""
    tool = BY_NAME.get(name)
    if tool is None:
        return f"Error: there is no tool '{name}'. The tools are: {', '.join(BY_NAME)}."
    try:
        if tool.needs_document and not session.job_id:
            raise ToolError("Say which document: pass its id as 'document'. list_documents shows the ids.")
        return tool.run(session, **_coerce(tool, arguments or {}))
    except ToolError as error:
        return f"Error: {error}"
    except OperationError as error:
        return f"Error: {error}"
    except HTTPException as error:
        return f"Error: {error.detail}"
