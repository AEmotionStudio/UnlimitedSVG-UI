"""Export a document in other forms.

  pdf, eps        vector files for print and layout tools, drawn by CairoSVG
  themed-svg      the SVG with its colours as CSS variables, light and dark
  tokens-css      those colours as CSS custom properties, with dark values
  tokens-json     the same as design tokens (light and dark groups)
  react-jsx/tsx   a React component that draws the SVG
  animated-svg    the SVG with CSS animation: layers fade in, or lines draw on

Any of them can leave out the background (the full-sheet shape at the back)
and can frame the drawing as an icon: square, on a size-by-size grid, with
its colour as currentColor when it has only one.
"""

import colorsys
import hashlib
import json
import math
import os
import re
import sys
from xml.etree import ElementTree

from . import geometry, palette
from .ops import UID, Document, _local, normalise_colour
from .sanitize import SVG_NS, XLINK_NS
from .score import render_png

FORMATS = {   # name: (media type, file ending, what it is)
    "svg": ("image/svg+xml", ".svg", "SVG"),
    "png": ("image/png", ".png", "PNG"),
    "pdf": ("application/pdf", ".pdf", "PDF"),
    "eps": ("application/postscript", ".eps", "EPS"),
    "themed-svg": ("image/svg+xml", ".themed.svg", "SVG with light and dark colours"),
    "tokens-css": ("text/css", ".tokens.css", "Colour tokens, CSS"),
    "tokens-json": ("application/json", ".tokens.json", "Colour tokens, JSON"),
    "react-jsx": ("text/javascript", ".jsx", "React component, JSX"),
    "react-tsx": ("text/plain", ".tsx", "React component, TSX"),
    "animated-svg": ("image/svg+xml", ".animated.svg", "Animated SVG"),
}
ANIMATIONS = ("fade", "draw")
BACKDROP = 0.97       # a shape covering this share of the sheet, drawn first, is the background
ICON_PAD = 1 / 12     # room around an icon, as a share of its longer side: 2 units on a 24 grid
WHITE = 0.95          # OKLab lightness above which a colour counts as white, for currentColor
_COLOURED = ("fill", "stroke", "stop-color")
_NOT_DRAWN = {"defs", "style", "title", "desc", "metadata", "linearGradient", "radialGradient", "clipPath",
              "mask", "filter", "pattern", "symbol", "marker", "stop"}


class ExportError(RuntimeError):
    """The export could not be made. The message is shown to the user."""


# ---- the background --------------------------------------------------------------

def _painted(element, name, parents):
    node = element
    while node is not None:
        value = node.get(name)
        if value:
            return value.strip()
        node = parents.get(node)
    return "#000000" if name == "fill" else "none"


def background(document):
    """uid of the shape at the back that fills the sheet, or None if there is none."""
    x0, y0, width, height = geometry.sheet(document)
    parents = {child: parent for parent in document.root.iter() for child in parent}

    def hidden(element):
        node = parents.get(element)
        while node is not None:
            if _local(node.tag) in _NOT_DRAWN:
                return True
            node = parents.get(node)
        return False

    leaves = [element for element in document.root.iter() if element is not document.root and len(element) == 0
              and _local(element.tag) not in _NOT_DRAWN and not hidden(element)]
    for element in leaves[:3]:
        box = geometry.box(document, element.get(UID))
        if box is None:
            continue                       # draws nothing; look at the next
        covered = max(0, min(box[0] + box[2], x0 + width) - max(box[0], x0)) * \
            max(0, min(box[1] + box[3], y0 + height) - max(box[1], y0))
        fill = normalise_colour(_painted(element, "fill", parents))
        if covered >= BACKDROP * width * height and fill not in ("none", "transparent") and not fill.startswith("url("):
            return element.get(UID)
        return None                        # the first shape drawn is not a backdrop
    return None


def without_background(document):
    found = background(document)
    if found:
        document.apply([{"op": "remove", "uid": found}])
    return bool(found)


# ---- icons -------------------------------------------------------------------------

def frame_icon(document, size=24):
    """Frame the drawing as an icon: a square viewBox 0 0 size size around what it draws, with room around it."""
    drawn = [child for child in document.root if _local(child.tag) not in _NOT_DRAWN]
    found = geometry.union(geometry.boxes(document, [child.get(UID) for child in drawn]).values())
    if found is None:
        raise ExportError("There is nothing drawn to make an icon of.")
    x, y, width, height = found
    side = max(width, height) * (1 + 2 * ICON_PAD)
    scale = size / side
    move_x = -(x + width / 2 - side / 2) * scale
    move_y = -(y + height / 2 - side / 2) * scale
    root = document.root
    group = ElementTree.Element(f"{{{SVG_NS}}}g", {"transform": f"matrix({_n(scale)} 0 0 {_n(scale)} {_n(move_x)} {_n(move_y)})"})
    for child in list(root):
        root.remove(child)
        group.append(child)
    root.append(group)
    root.set("viewBox", f"0 0 {size} {size}")
    root.set("width", str(size))
    root.set("height", str(size))


def current_colour(document):
    """Draw in currentColor when the drawing has one colour (white aside), so it takes the text colour
    around it. Returns the colour replaced, or None if there is more than one."""
    parents = {child: parent for parent in document.root.iter() for child in parent}
    colours = set()
    for element in document.root.iter():
        if len(element) or _local(element.tag) in _NOT_DRAWN:
            if _local(element.tag) == "stop":
                return None                # a gradient is more than one colour
            continue
        for name in ("fill", "stroke"):
            value = normalise_colour(_painted(element, name, parents))
            if value in ("none", "transparent"):
                continue
            if not palette._HEX.fullmatch(value):
                return None
            if palette.oklab(value)[0] < WHITE:
                colours.add(value)
    if len(colours) != 1:
        return None
    colour, = colours
    for element in document.root.iter():
        for name in ("fill", "stroke"):
            if element.get(name) and normalise_colour(element.get(name)) == colour:
                element.set(name, "currentColor")
    if colour == "#000000" and not document.root.get("fill"):
        document.root.set("fill", "currentColor")       # shapes with no fill of their own are black
    return colour


# ---- colours: tokens and a dark theme ---------------------------------------------------

def _from_oklab(lightness, a, b):
    l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
              -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
              -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)

    def encode(channel):
        channel = min(max(channel, 0.0), 1.0)
        return 12.92 * channel if channel <= 0.0031308 else 1.055 * channel ** (1 / 2.4) - 0.055
    return "#" + "".join(f"{round(encode(channel) * 255):02x}" for channel in linear)


def dark(colour):
    """The colour for a dark theme. Greys and pale tints turn over (white to near black, black to near
    white); stronger colours keep their hue and are lifted, if need be, to stand out on a dark ground."""
    lightness, a, b = palette.oklab(colour)
    chroma = math.hypot(a, b)
    if chroma < 0.03:                                       # greys: white to a soft black, black to near white
        lightness = 0.18 + (1.0 - lightness) * 0.75
    elif lightness > 0.85 and chroma < 0.12:                # pale tints: dark tints, still told apart from the ground
        lightness = 0.3 + (1.0 - lightness) * 0.6
        a, b = a * 1.6, b * 1.6
    else:                                                   # strong colours: lifted to stand out on a dark ground
        lightness = max(lightness, 0.62)
    return _from_oklab(lightness, a, b)


def light(colour):
    """The colour for a light theme, for a design drawn dark: the mirror of dark()."""
    lightness, a, b = palette.oklab(colour)
    chroma = math.hypot(a, b)
    if chroma < 0.03:                                       # greys: near black to near white and back
        lightness = 1.0 - (lightness - 0.1) / 0.9 * 0.9 if lightness > 0.1 else 0.98
        lightness = min(max(lightness, 0.12), 0.98)
    elif lightness < 0.3 and chroma < 0.12:                 # dark tints: pale tints
        lightness = 0.95 - lightness * 0.3
        a, b = a * 0.6, b * 0.6
    else:                                                   # strong colours: deep enough to read on white
        lightness = min(lightness, 0.72)
    return _from_oklab(lightness, a, b)


def drawn_dark(document):
    """Whether the design is drawn dark: its background, or failing that its whole picture, is dark."""
    from .score import render
    found = background(document)
    if found:
        parents = {child: parent for parent in document.root.iter() for child in parent}
        colour = normalise_colour(_painted(document.find(found), "fill", parents))
        if palette._HEX.fullmatch(colour):
            return palette.oklab(colour)[0] < 0.5
    picture = render(document.to_svg(export=True), 64).convert("L")
    return sum(picture.getdata()) / (64 * picture.height * 255) < 0.45


def themes(document):
    """(base scheme, {colour: (light value, dark value)}) for the document's tokens. A design drawn light
    keeps its colours as the light theme and gets a dark one; a design drawn dark the other way round."""
    named = tokens(document)
    if drawn_dark(document):
        return "dark", {colour: (light(colour), colour) for colour in named}
    return "light", {colour: (colour, dark(colour)) for colour in named}


_FAMILIES = ((35, "red"), (75, "orange"), (115, "yellow"), (165, "green"), (215, "teal"), (275, "blue"),
             (315, "purple"), (350, "pink"), (361, "red"))


def _family(colour):
    lightness, a, b = palette.oklab(colour)
    if math.hypot(a, b) < 0.03:
        return "grey"
    hue = math.degrees(math.atan2(b, a)) % 360
    return next(name for limit, name in _FAMILIES if hue < limit)


def tokens(document):
    """{colour: token name} for every plain colour, named by family and numbered lightest first."""
    colours = sorted({normalise_colour(element.get(name)) for element in document.root.iter() for name in _COLOURED
                      if element.get(name) and palette._HEX.fullmatch(normalise_colour(element.get(name)))})
    named, families = {}, {}
    for colour in colours:
        families.setdefault(_family(colour), []).append(colour)
    for family, members in sorted(families.items()):
        for number, colour in enumerate(sorted(members, key=lambda colour: -palette.oklab(colour)[0]), 1):
            named[colour] = f"{family}-{number}"
    return named


def tokens_css(document, name):
    named = tokens(document)
    base, values = themes(document)
    other = "dark" if base == "light" else "light"
    pick = {"light": 0, "dark": 1}
    ordered = sorted(named.items(), key=lambda item: item[1])
    first = "\n".join(f"  --{token}: {values[colour][pick[base]]};" for colour, token in ordered)
    second = "\n".join(f"    --{token}: {values[colour][pick[other]]};" for colour, token in ordered)
    return (f"/* Colour tokens from {name}, made by UnlimitedSVG-UI. It is drawn {base}; the {other} values apply when the "
            f"system is set to {other}. */\n"
            f":root {{\n{first}\n}}\n\n@media (prefers-color-scheme: {other}) {{\n  :root {{\n{second}\n  }}\n}}\n")


def tokens_json(document):
    named = tokens(document)
    _, values = themes(document)
    ordered = sorted(named.items(), key=lambda item: item[1])
    return json.dumps({scheme: {token: {"$type": "color", "$value": values[colour][index]} for colour, token in ordered}
                       for index, scheme in enumerate(("light", "dark"))}, indent=2) + "\n"


def themed(document):
    """The SVG with each colour a CSS variable, set for light and for a dark system theme."""
    named = tokens(document)
    if not named:
        raise ExportError("This SVG has no plain colours to make themes from.")
    base, values = themes(document)
    other = "dark" if base == "light" else "light"
    scope = "unlimitedsvg-ui-" + hashlib.sha1(json.dumps(sorted(named.items())).encode()).hexdigest()[:8]
    for element in document.root.iter():
        styles = []
        for name in _COLOURED:
            value = element.get(name)
            if value and normalise_colour(value) in named:
                del element.attrib[name]
                styles.append(f"{name}:var(--{named[normalise_colour(value)]},{normalise_colour(value)})")
        if styles:
            element.set("style", ";".join(styles + ([element.get("style")] if element.get("style") else [])))
    first = "".join(f"--{token}:{colour};" for colour, token in named.items())
    index = 0 if other == "light" else 1
    second = "".join(f"--{token}:{values[colour][index]};" for colour, token in named.items())
    style = ElementTree.Element(f"{{{SVG_NS}}}style")
    style.text = f".{scope}{{{first}}}@media (prefers-color-scheme:{other}){{.{scope}{{{second}}}}}"
    document.root.insert(0, style)
    document.root.set("class", " ".join(filter(None, [document.root.get("class"), scope])))


# ---- animation ---------------------------------------------------------------------------

_STROKABLE = {"path", "line", "polyline", "polygon", "rect", "circle", "ellipse"}


def animate(document, style="fade", seconds=1.6):
    """Add CSS animation: each layer fades in after the one before, or lines draw on before fills fade in.
    Nothing moves for readers who ask for reduced motion."""
    if style not in ANIMATIONS:
        raise ExportError(f"The animation is one of: {', '.join(ANIMATIONS)}.")
    root = document.root
    layers = [child for child in root if _local(child.tag) not in _NOT_DRAWN]
    if not layers:
        raise ExportError("There is nothing drawn to animate.")
    step = min(0.25, seconds / max(len(layers), 1))
    height = geometry.sheet(document)[3]
    parents = {child: parent for parent in root.iter() for child in parent}
    for index, layer in enumerate(layers):
        wrapper = ElementTree.Element(f"{{{SVG_NS}}}g", {"class": "unlimitedsvg-ui-in", "style": f"animation-delay:{index * step:.2f}s"})
        position = list(root).index(layer)
        root.remove(layer)
        wrapper.append(layer)
        root.insert(position, wrapper)
        if style == "draw":
            for element in layer.iter():
                if _local(element.tag) in _STROKABLE and len(element) == 0 \
                        and normalise_colour(_painted(element, "stroke", parents)) not in ("none", "transparent"):
                    element.set("pathLength", "1")
                    element.set("class", " ".join(filter(None, [element.get("class"), "unlimitedsvg-ui-draw"])))
                    element.set("style", ";".join(filter(None, [element.get("style"), f"animation-delay:{index * step:.2f}s"])))
    rise = _n(height * 0.02)
    css = (f"@keyframes unlimitedsvg-ui-in{{from{{opacity:0;transform:translateY({rise}px)}}to{{opacity:1;transform:none}}}}"
           f".unlimitedsvg-ui-in{{animation:unlimitedsvg-ui-in .6s ease-out both}}")
    if style == "draw":
        css += ("@keyframes unlimitedsvg-ui-draw{from{stroke-dashoffset:1}to{stroke-dashoffset:0}}"
                ".unlimitedsvg-ui-draw{stroke-dasharray:1;animation:unlimitedsvg-ui-draw 1.2s ease-in-out both}")
    css += "@media (prefers-reduced-motion:reduce){.unlimitedsvg-ui-in,.unlimitedsvg-ui-draw{animation:none}}"
    element = ElementTree.Element(f"{{{SVG_NS}}}style")
    element.text = css
    root.insert(0, element)


# ---- React ----------------------------------------------------------------------------------

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _jsx_attribute(name):
    if name == "class":
        return "className"
    if name == _XML_SPACE:
        return "xmlSpace"
    if name == f"{{{XLINK_NS}}}href":
        return "xlinkHref"
    if name.startswith(("data-", "aria-")) or name.startswith("{"):
        return name.rsplit("}", 1)[-1]
    head, *rest = name.split("-")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _jsx_style(text):
    pairs = []
    for declaration in text.split(";"):
        if ":" not in declaration:
            continue
        key, value = (part.strip() for part in declaration.split(":", 1))
        if not key.startswith("--"):
            head, *rest = key.split("-")
            key = head + "".join(part[:1].upper() + part[1:] for part in rest)
        pairs.append(f"{json.dumps(key)}: {json.dumps(value)}")
    return "{{" + ", ".join(pairs) + "}}"


def _jsx(element, depth):
    pad = "  " * depth
    tag = _local(element.tag)
    attributes = []
    for name, value in element.attrib.items():
        if name == "xmlns" or name.startswith("{http://www.w3.org/2000/xmlns"):
            continue
        attributes.append(f"style={_jsx_style(value)}" if name == "style" else f"{_jsx_attribute(name)}={json.dumps(value)}")
    if depth == 2:
        attributes.append("{...props}")                   # the root: whatever the caller passes wins
    opening = f"<{tag}{''.join(' ' + attribute for attribute in attributes)}"
    children = [f"{pad}  {{{json.dumps(element.text)}}}"] if element.text and element.text.strip() else []
    for child in element:
        children.append(_jsx(child, depth + 1))
        if child.tail and child.tail.strip():
            children.append(f"{pad}  {{{json.dumps(child.tail)}}}")
    if not children:
        return f"{pad}{opening} />"
    return f"{pad}{opening}>\n" + "\n".join(children) + f"\n{pad}</{tag}>"


def component_name(name):
    words = re.findall(r"[A-Za-z0-9]+", name) or ["Image"]
    joined = "".join(word[:1].upper() + word[1:] for word in words)
    return joined if joined[0].isalpha() else "Svg" + joined


def react(document, name, typescript=False):
    component = component_name(name)
    root = ElementTree.fromstring(document.to_svg(export=True))
    signature = "props: SVGProps<SVGSVGElement>" if typescript else "props"
    head = 'import type { SVGProps } from "react";\n\n' if typescript else ""
    return (f"// {component}: drawn from {name} by UnlimitedSVG-UI.\n{head}"
            f"export default function {component}({signature}) {{\n  return (\n{_jsx(root, 2)}\n  );\n}}\n")


# ---- PDF and EPS -------------------------------------------------------------------------------

def _cairosvg():
    """CairoSVG, with help finding the Cairo library where it is not in the usual place."""
    if sys.platform == "win32":
        # Windows has no Cairo of its own. pycairo carries one, and has the same functions as cairocffi.
        import cairo
        sys.modules.setdefault("cairocffi", cairo)
    elif sys.platform == "darwin":
        places = [os.environ.get("DYLD_FALLBACK_LIBRARY_PATH"), "/opt/homebrew/lib", "/usr/local/lib", "/usr/lib"]
        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(filter(None, places))      # Homebrew's are not searched
    import cairosvg
    return cairosvg


def _cairo(kind, svg_text):
    try:
        cairosvg = _cairosvg()
    except (OSError, ImportError) as error:            # the Cairo library is not there
        how = ("Install it with Homebrew (brew install cairo)" if sys.platform == "darwin" else "Run install.bat again"
               if sys.platform == "win32" else "Install it with the system's package manager (for example: sudo apt install libcairo2)")
        raise ExportError(f"PDF and EPS need the Cairo library, which this system does not have. {how}, then try again.") from error
    convert = cairosvg.svg2pdf if kind == "pdf" else cairosvg.svg2eps
    return convert(bytestring=svg_text.encode("utf-8"), unsafe=False)


# ---- putting it together -------------------------------------------------------------------------

def export(svg_text, fmt="svg", name="image", transparent=False, icon=None, single_colour=False,
           animation="fade", width=2048):
    """The document in the given format, as bytes. icon is a grid size such as 24, or None."""
    if fmt not in FORMATS:
        raise ExportError(f"The format is one of: {', '.join(FORMATS)}.")
    document = Document(svg_text)
    if transparent or icon:
        without_background(document)
    if icon:
        frame_icon(document, int(icon))
    if single_colour:
        current_colour(document)
    if fmt == "themed-svg":
        themed(document)
    elif fmt == "animated-svg":
        animate(document, animation)
    if fmt == "tokens-css":
        return tokens_css(document, name).encode()
    if fmt == "tokens-json":
        return tokens_json(document).encode()
    if fmt in ("react-jsx", "react-tsx"):
        return react(document, name, typescript=fmt == "react-tsx").encode()
    text = document.to_svg(export=True)
    if fmt == "png":
        return render_png(text, max(16, min(int(width), 8192)))
    if fmt in ("pdf", "eps"):
        return _cairo(fmt, text)
    return text.encode()


def _n(value):
    return f"{value:.6g}"
