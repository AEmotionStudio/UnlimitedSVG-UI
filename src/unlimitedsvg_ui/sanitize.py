"""Make an SVG safe to place inside a web page.

The workspace shows the SVG as live elements, not through <img>, so anything
in it that could run code or fetch from elsewhere has to go first. The model's
output comes from an image the user supplied, and an image can contain text
that steers the model, so the SVG is treated as untrusted.

This is an allow-list: only known drawing elements and attributes survive.
Filters are allowed (the model uses blur for soft shadows) except feImage,
which can load from elsewhere.
"""

import re
from xml.etree import ElementTree

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"
ElementTree.register_namespace("", SVG_NS)
ElementTree.register_namespace("xlink", XLINK_NS)

ELEMENTS = frozenset("""
    svg g path rect circle ellipse line polyline polygon text tspan defs
    linearGradient radialGradient stop clipPath mask use title desc marker symbol pattern
    filter feGaussianBlur feOffset feBlend feColorMatrix feComposite feFlood feMerge feMergeNode
    feDropShadow feComponentTransfer feFuncR feFuncG feFuncB feFuncA feMorphology
""".split())

ATTRIBUTES = frozenset("""
    id class x y x1 y1 x2 y2 cx cy r rx ry width height d points transform viewBox preserveAspectRatio
    fill fill-opacity fill-rule stroke stroke-width stroke-linecap stroke-linejoin stroke-dasharray
    stroke-dashoffset stroke-opacity stroke-miterlimit opacity color display visibility paint-order
    vector-effect shape-rendering text-rendering mix-blend-mode
    font-family font-size font-weight font-style font-variant font-stretch text-anchor dominant-baseline
    alignment-baseline baseline-shift letter-spacing word-spacing text-decoration dx dy rotate
    textLength lengthAdjust writing-mode
    offset stop-color stop-opacity gradientUnits gradientTransform spreadMethod fx fy fr
    clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits
    marker-start marker-mid marker-end markerWidth markerHeight markerUnits refX refY orient
    patternUnits patternContentUnits patternTransform
    filter filterUnits primitiveUnits color-interpolation-filters stdDeviation in in2 result mode type
    values operator k1 k2 k3 k4 flood-color flood-opacity radius tableValues slope intercept amplitude exponent
    role aria-label aria-hidden
    href style version
""".split())

_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
_BAD_STYLE = re.compile(r"expression|@import|javascript:|behavior|-moz-binding|\\", re.IGNORECASE)


def _split(name):
    """('namespace', 'local') for an ElementTree tag or attribute name."""
    if name.startswith("{"):
        namespace, _, local = name[1:].partition("}")
        return namespace, local
    return "", name


def _local_urls_only(value):
    """True if every url(...) in a value points inside the document."""
    return all(match.group(2).startswith("#") for match in _URL.finditer(value))


def _attribute_ok(name, value):
    namespace, local = _split(name)
    if namespace == XML_NS:
        return local in ("space", "lang")
    if namespace == XLINK_NS:
        return local == "href" and value.strip().startswith("#")
    if namespace:
        return False
    if local.startswith("data-"):
        return True
    if local not in ATTRIBUTES:
        return False            # includes every on* event attribute
    if local == "href":
        return value.strip().startswith("#")
    if local == "style":
        return not _BAD_STYLE.search(value) and _local_urls_only(value)
    return "javascript:" not in value.lower() and _local_urls_only(value)


def sanitize(svg_text):
    """Returns (safe SVG text, number of elements and attributes removed).

    Raises ValueError if the text is not an SVG document.
    """
    try:
        root = ElementTree.fromstring(svg_text)
    except ElementTree.ParseError as error:
        raise ValueError(f"not well-formed: {error}") from error
    if _split(root.tag) != (SVG_NS, "svg"):
        raise ValueError("the document's root is not <svg>")

    removed = 0

    def walk(element):
        nonlocal removed
        for name in list(element.attrib):
            if not _attribute_ok(name, element.attrib[name]):
                del element.attrib[name]
                removed += 1
        for child in list(element):
            namespace, local = _split(child.tag) if isinstance(child.tag, str) else ("", "")
            if namespace != SVG_NS or local not in ELEMENTS:
                # Comments and processing instructions land here too. Keep the text that follows.
                index = list(element).index(child)
                tail = child.tail or ""
                element.remove(child)
                if tail.strip():
                    if index:
                        element[index - 1].tail = (element[index - 1].tail or "") + tail
                    else:
                        element.text = (element.text or "") + tail
                removed += 1
            else:
                walk(child)

    walk(root)
    return ElementTree.tostring(root, encoding="unicode"), removed
