"""Merge colours that look the same.

The model picks each shape's colour on its own, so one yellow comes out as
#fff0a0, #fff0a2, #fff2a3 and #fff5a3, and a palette of a dozen colours
becomes one of seventy. This finds colours close enough to pass for one
another and merges each group into its most used member, which leaves a
palette that can be changed one swatch at a time.

Closeness is measured in OKLab, where equal distances look about equally
different; 0.02 is about the smallest difference most people notice side by
side. Colours used in gradient stops are left alone: merging them can turn
a soft gradient flat.
"""

import re

from .ops import COLOUR_ATTRIBUTES, normalise_colour

# How far apart, in OKLab, two colours may be and still be merged.
STRENGTHS = {"slight": 0.02, "some": 0.04, "strong": 0.08}
_HEX = re.compile(r"#[0-9a-f]{6}")


def _linear(channel):
    channel /= 255
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def oklab(colour):
    """(L, a, b) of a #rrggbb colour."""
    r, g, b = (_linear(int(colour[index:index + 2], 16)) for index in (1, 3, 5))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def distance(one, other):
    return sum((x - y) ** 2 for x, y in zip(oklab(one), oklab(other))) ** 0.5


def usage(document):
    """How often each plain #rrggbb colour is used, leaving out any used in a gradient stop."""
    counts, in_stops = {}, set()
    for element in document.root.iter():
        for name in COLOUR_ATTRIBUTES:
            value = element.get(name)
            if not value:
                continue
            colour = normalise_colour(value)
            if not _HEX.fullmatch(colour):
                continue
            if name == "stop-color":
                in_stops.add(colour)
            else:
                counts[colour] = counts.get(colour, 0) + 1
    return {colour: count for colour, count in counts.items() if colour not in in_stops}


def groups(document, strength="some"):
    """Colours to merge: [{into, from: [colours], uses}], the largest group first.

    The most used colours lead; each other colour joins the closest leader
    within reach, or leads a group of its own."""
    reach = STRENGTHS[strength]
    counts = usage(document)
    leaders = {}
    for colour in sorted(counts, key=lambda colour: (-counts[colour], colour)):
        near = [(distance(colour, leader), leader) for leader in leaders]
        near = [item for item in near if item[0] <= reach]
        if near:
            leaders[min(near)[1]].append(colour)
        else:
            leaders[colour] = []
    found = [{"into": leader, "from": members, "uses": counts[leader] + sum(counts[member] for member in members)}
             for leader, members in leaders.items() if members]
    return sorted(found, key=lambda group: (-len(group["from"]), group["into"]))


def operations(found):
    """The replace_colour operations that merge the groups."""
    return [{"op": "replace_colour", "old": colour, "new": group["into"]}
            for group in found for colour in group["from"]]


def choices(document):
    """For each strength, how many colours the document has, how many would be left, and the operations
    that merge them: {strength: {before, after, ops}}."""
    before = len(document.colours())
    found = {strength: groups(document, strength) for strength in STRENGTHS}
    return {strength: {"before": before, "after": before - sum(len(group["from"]) for group in merged),
                       "ops": operations(merged)}
            for strength, merged in found.items()}
