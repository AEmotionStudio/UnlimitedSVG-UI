"""Pull an SVG out of raw model text, repairing it when it is damaged. Standard library only."""

import re
from xml.etree import ElementTree

from .loops import trim_loop

SVG_HEADER = '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">'

_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL)
_TAG_RE = re.compile(r"<(/?)([A-Za-z][\w:.-]*)((?:\"[^\"]*\"|'[^']*'|[^>\"'])*)>")
_ATTR_RE = re.compile(r"""([^\s=/"'<>]+)\s*=\s*("[^"]*"|'[^']*')""")


def parses(text):
    try:
        ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return False
    return True


def extract_svg(raw):
    """Return the first complete, well-formed <svg>...</svg> in raw, or None."""
    match = _SVG_RE.search(raw)
    if match is None or not parses(match.group()):
        return None
    return match.group()


def _drop_duplicate_attributes(match):
    """Rewrite one opening tag so no attribute appears twice (the first one wins)."""
    closing, name, rest = match.groups()
    if closing:
        return match.group()
    seen, kept = set(), []
    for attribute, value in _ATTR_RE.findall(rest):
        if attribute not in seen:
            seen.add(attribute)
            kept.append(f" {attribute}={value}")
    return f"<{name}{''.join(kept)}{'/' if rest.rstrip().endswith('/') else ''}>"


def repair_svg(raw):
    """Make a damaged SVG parseable.

    Handles the failures seen from the model: output cut off part-way, output
    that ends in a repeating loop, a tag with the same attribute twice, and a
    missing opening <svg> tag. Returns None if nothing usable can be recovered.
    """
    start = raw.find("<svg")
    if start >= 0:
        text = raw[start:]
    elif "</svg>" in raw and "<" in raw:
        # The opening tag never arrived. Every output seen uses the same one, so
        # supply it and start from the first complete tag.
        text = SVG_HEADER + raw[raw.find("<"):]
    else:
        return None
    text = trim_loop(text)
    if text.rfind("<") > text.rfind(">"):
        text = text[: text.rfind("<")]
    text = _TAG_RE.sub(_drop_duplicate_attributes, text)
    stack = []
    for closing, name, rest in _TAG_RE.findall(text):
        if closing:
            if stack and stack[-1] == name:
                stack.pop()
        elif not rest.rstrip().endswith("/"):
            stack.append(name)
    text += "".join(f"</{name}>" for name in reversed(stack))
    return text if parses(text) else None


def recover(raw):
    """Best SVG obtainable from raw text: (svg or None, whether it needed repair)."""
    svg = extract_svg(raw)
    if svg is not None:
        return svg, False
    return repair_svg(raw), True
