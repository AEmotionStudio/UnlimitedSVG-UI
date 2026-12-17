"""Check the SVG's text against the text in the image.

The picture check compares pixels, so a number drawn with the right weight in
the right place passes even when its digits are wrong: "2,447" written as
"2,941" looks almost the same to it. This reads the image's text with an OCR
model (RapidOCR, on the CPU) and compares it with the SVG's <text> elements.

Text is paired by position, not by order: each SVG text and each OCR line is
placed on the sheet, and those that overlap are grouped, since OCR can split
one line in two and the model can split one line over several elements. Each
group's words are compared with spaces and case ignored. A group is then
  different  the SVG has text there, but it says something else;
  missing    the image has text there that is not text in the SVG (it may be
             drawn as shapes, which is right for a logo);
  extra      the SVG has text there that the image does not.
"""

import difflib
import re
import unicodedata
from dataclasses import asdict, dataclass

import numpy as np

from . import geometry
from .ops import UID, _local

OVERLAP = 0.3            # boxes are paired when they share this much of the smaller one's area
SAME = 0.85              # strings this similar (0 to 1) count as the same text
MIN_CONFIDENCE = 0.6     # OCR lines read with less confidence than this are ignored
MIN_HEIGHT = 0.006       # SVG text smaller than this share of the sheet's height is not checked as "extra"

_engine = None


@dataclass
class Line:
    """A piece of text and where it is, as (x, y, width, height) shares of the sheet."""
    text: str
    box: tuple
    uid: str | None = None          # the SVG element, for SVG text


@dataclass
class Issue:
    kind: str                       # different, missing or extra
    image: str | None               # what the image says there
    svg: str | None                 # what the SVG says there
    area: tuple                     # (x, y, width, height) shares of the sheet
    uids: tuple = ()                # the SVG text elements involved

    def summary(self):
        data = asdict(self)
        data["area"], data["uids"] = list(self.area), list(self.uids)
        return data

    def sentence(self):
        if self.kind == "different":
            return f"The image says “{self.image}” where the SVG says “{self.svg}”."
        if self.kind == "missing":
            return f"“{self.image}” is not text in the SVG; it is missing or drawn as shapes."
        return f"The SVG has “{self.svg}”, which the image does not."


def _ocr():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR    # imported here: it takes a moment and most commands never need it
        _engine = RapidOCR()
    return _engine


def read_image(image):
    """The text in an image: a list of Lines, boxes as shares of the image."""
    width, height = image.size
    result, _ = _ocr()(np.asarray(image.convert("RGB"))[:, :, ::-1])     # RapidOCR wants BGR, as OpenCV does
    lines = []
    for corners, text, confidence in result or []:
        if float(confidence) < MIN_CONFIDENCE or not text.strip():
            continue
        xs, ys = [point[0] for point in corners], [point[1] for point in corners]
        lines.append(Line(text.strip(), (min(xs) / width, min(ys) / height,
                                         (max(xs) - min(xs)) / width, (max(ys) - min(ys)) / height)))
    return lines


def read_svg(document):
    """The SVG's text: one Line per <text> element that draws, boxes as shares of the sheet."""
    sheet_x, sheet_y, sheet_w, sheet_h = geometry.sheet(document)
    parents = {child: parent for parent in document.root.iter() for child in parent}

    def inside_definitions(element):
        while element in parents:
            element = parents[element]
            if _local(element.tag) in ("defs", "clipPath", "mask", "pattern", "symbol", "marker"):
                return True
        return False

    texts = [element for element in document.root.iter()
             if _local(element.tag) == "text" and not inside_definitions(element)
             and "".join(element.itertext()).strip()]
    found = geometry.boxes(document, [element.get(UID) for element in texts])
    lines = []
    for element in texts:
        box = found[element.get(UID)]
        if box:
            lines.append(Line(" ".join("".join(element.itertext()).split()),
                              ((box[0] - sheet_x) / sheet_w, (box[1] - sheet_y) / sheet_h,
                               box[2] / sheet_w, box[3] / sheet_h), element.get(UID)))
    return lines


def _overlap(a, b):
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return False
    return width * height >= OVERLAP * max(1e-12, min(a[2] * a[3], b[2] * b[3]))


def _normal(text):
    """Text as compared: compatible forms folded, case and spaces ignored, quotes and dashes unified."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate(str.maketrans("‘’“”–—−", "''\"\"---"))
    return re.sub(r"\s+", "", text)


def same(a, b):
    a, b = _normal(a), _normal(b)
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= SAME


def _join(lines):
    """Lines in reading order, top to bottom then left to right, as one string."""
    rows = sorted(lines, key=lambda line: (round((line.box[1] + line.box[3] / 2) * 40), line.box[0]))
    return " ".join(line.text for line in rows)


def _union(lines):
    left = min(line.box[0] for line in lines)
    top = min(line.box[1] for line in lines)
    right = max(line.box[0] + line.box[2] for line in lines)
    bottom = max(line.box[1] + line.box[3] for line in lines)
    return (left, top, right - left, bottom - top)


def compare(image_lines, svg_lines):
    """The places where the SVG's text and the image's text disagree, top to bottom."""
    nodes = [("image", line) for line in image_lines] + [("svg", line) for line in svg_lines]
    seen, issues = set(), []
    for start in range(len(nodes)):
        if start in seen:
            continue
        group, stack = [], [start]
        seen.add(start)
        while stack:
            index = stack.pop()
            group.append(nodes[index])
            for other in range(len(nodes)):
                if other not in seen and nodes[other][0] != nodes[index][0] and _overlap(nodes[index][1].box, nodes[other][1].box):
                    seen.add(other)
                    stack.append(other)
        read = [line for side, line in group if side == "image"]
        written = [line for side, line in group if side == "svg"]
        area = _union(read + written)
        uids = tuple(line.uid for line in written)
        if read and written:
            if not same(_join(read), _join(written)):
                issues.append(Issue("different", _join(read), _join(written), area, uids))
        elif read:
            issues.append(Issue("missing", _join(read), None, area))
        elif max(line.box[3] for line in written) >= MIN_HEIGHT:
            issues.append(Issue("extra", None, _join(written), area, uids))
    return sorted(issues, key=lambda issue: (issue.area[1], issue.area[0]))


def check(document, image_lines):
    """Issues for a document, given the image's text (from read_image, which is worth keeping)."""
    return compare(image_lines, read_svg(document))
