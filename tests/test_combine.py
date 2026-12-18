"""Tests for combining shapes. Each result is compared, pixel by pixel, with what the shapes covered before."""

import io
import itertools
import random

import numpy as np
import pytest
import resvg_py
from PIL import Image

from unlimitedsvg_ui import ops, tools

from test_tools import session  # noqa: F401  (a fixture)

A, B = '<rect id="a" x="20" y="20" width="100" height="100" fill="#cc0000"/>', '<rect id="b" x="80" y="60" width="100" height="100" fill="#0000cc"/>'


def drawing(inside, view="0 0 200 200"):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}">{inside}</svg>'


def covered(svg, only=None):
    """Which pixels are drawn on, as a mask. With `only`, just by that element."""
    document = ops.Document(svg)
    if only:
        wanted = document.find(tools.resolve(document, only))
        keep = {id(node) for node in wanted.iter()}
        for element in list(document.root.iter()):
            if id(element) not in keep and not any(child is wanted for child in element.iter()):
                element.set("display", "none")
    png = bytes(resvg_py.svg_to_bytes(svg_string=document.to_svg(), width=400))
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))[..., 3] > 127


def differing(a, b):
    """Pixels that differ, not counting those on an edge, where rounding decides."""
    def edges(mask):
        edge = np.zeros_like(mask)
        for axis, step in itertools.product((0, 1), (1, -1)):
            edge |= np.roll(mask, step, axis) != mask
        return edge
    return int(((a != b) & ~edges(a) & ~edges(b)).sum())


HOW = {"unite": np.logical_or, "intersect": np.logical_and, "exclude": np.logical_xor, "subtract": lambda a, b: a & ~b}


def run(svg, how, one="a", two="b"):
    document, history = ops.Document(svg), ops.History()
    original = document.to_svg()
    first, second = tools.resolve(document, one), tools.resolve(document, two)
    operation = {"op": "subtract", "uid": first, "cutters": [second]} if how == "subtract" else \
        {"op": "combine", "uids": [second, first], "how": how}
    history.apply(document, [operation], how)
    result = document.to_svg()
    history.undo(document)
    assert document.to_svg() == original
    history.redo(document)
    assert document.to_svg() == result
    return result


PAIRS = {
    "boxes": A + B,
    "box and circle": A + '<circle id="b" cx="120" cy="120" r="50" fill="#0000cc"/>',
    "a hole": A + '<circle id="b" cx="70" cy="70" r="30" fill="#0000cc"/>',
    "turned and scaled groups": f'<g transform="rotate(20 70 70)">{A}</g><g transform="translate(10 -20) scale(1.2 .8)"><g transform="skewX(10)">{B}</g></g>',
    "curves": '<path id="a" d="M20 100C20 0 180 0 180 100S20 200 20 100Z"/><path id="b" d="M100 10C150 60 50 140 100 190L190 100Z" fill="#00c"/>',
    "even-odd ring": '<path id="a" fill-rule="evenodd" d="M20 20H160V160H20ZM50 50H130V130H50Z"/>' + B,
    "ring from its group": '<g fill-rule="evenodd"><path id="a" d="M20 20H160V160H20ZM50 50H130V130H50Z"/></g>' + B,
    "a line": A + '<line id="b" x1="10" y1="10" x2="190" y2="150" stroke="#0000cc" stroke-width="14" stroke-linecap="round"/>',
    "a stroked curve below": '<path id="a" d="M20 100C60 0 140 200 180 100" fill="none" stroke="#c00" stroke-width="20"/>' + B,
    "dashes": '<path id="a" d="M10 100H190" style="fill:none;stroke:#c00;stroke-width:30" stroke-dasharray="20 10"/>' + B,
    "an open, filled path": '<path id="a" d="M20 20H150V150" fill="#c00"/>' + B,
    "a group of two": f'<g id="a"><rect x="10" y="10" width="80" height="80" fill="#c00"/><circle cx="110" cy="110" r="40" fill="#0c0"/></g>{B}',
    "a shared edge": '<rect id="a" x="20" y="20" width="80" height="80"/><path id="b" d="M100 20H180V100H100Z"/>',
}


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("name", PAIRS)
def test_the_result_covers_what_it_should(name, how):
    svg = drawing(PAIRS[name])
    if name == "a shared edge" and how in ("intersect", "subtract"):
        with pytest.raises(ops.OperationError):
            run(svg, how)
        return
    expected = HOW[how](covered(svg, "a"), covered(svg, "b"))
    assert expected.any()
    result = run(svg, how)
    assert differing(covered(result), expected) <= 4
    assert 'id="b"' not in result


def test_small_drawings_are_as_exact_as_large_ones():
    svg = drawing('<circle id="a" cx=".4" cy=".4" r=".3"/><circle id="b" cx=".6" cy=".6" r=".3"/>', "0 0 1 1")
    for how in HOW:
        assert differing(covered(run(svg, how)), HOW[how](covered(svg, "a"), covered(svg, "b"))) <= 4


def test_random_curves_combine_correctly():
    pick = random.Random(5)
    for _ in range(40):
        blob = lambda: "M{} {}".format(*(pick.randint(10, 190) for _ in range(2))) + "".join(
            "C" + " ".join(str(pick.randint(10, 190)) for _ in range(6)) for _ in range(pick.randint(1, 4))) + "Z"
        rule = pick.choice(("evenodd", "nonzero"))
        svg = drawing(f'<path id="a" d="{blob()}" fill-rule="{rule}"/><path id="b" d="{blob()}" transform="rotate({pick.randint(0, 90)} 100 100)"/>')
        for how in HOW:
            expected = HOW[how](covered(svg, "a"), covered(svg, "b"))
            if expected.sum() < 400 or not (covered(svg, "a") & covered(svg, "b")).any():
                continue
            assert differing(covered(run(svg, how)), expected) <= 12, (how, svg)


def test_a_wrong_answer_from_the_library_is_caught():
    """Skia gives a wrong area for these two, without an error, unless they are turned first."""
    svg = drawing('<path id="a" d="M71 190C81 70 102 135 115 61C127 141 183 145 90 21C69 66 148 49 118 41C149 28 116 119 141 107Z"/>'
                  '<path id="b" d="M163 127C61 25 110 63 149 189Z" transform="rotate(27 100 100)"/>')
    for how in HOW:
        assert differing(covered(run(svg, how)), HOW[how](covered(svg, "a"), covered(svg, "b"))) <= 4


def test_the_lowest_shape_gives_place_and_paint():
    svg = drawing(f'<g id="layer" opacity="0.9">{A}</g><text id="t" x="5" y="195">Hi</text>{B}')
    result = run(svg, "unite")
    assert '<path id="a"' in result and "#cc0000" in result and "#0000cc" not in result
    assert result.index('id="layer"') < result.index('id="a"') < result.index('id="t"')


def test_cutting_a_group_keeps_each_shape_and_its_colour():
    svg = drawing('<g id="a"><rect id="one" x="10" y="10" width="80" height="80" fill="#cc0000"/>'
                  '<rect id="two" x="100" y="10" width="80" height="80" fill="#00cc00"/>'
                  '<rect id="far" x="10" y="150" width="20" height="20" fill="#cccc00"/>'
                  '<rect id="gone" x="80" y="40" width="30" height="10" fill="#00cccc"/></g>'
                  '<rect id="b" x="70" y="30" width="60" height="40"/>')
    result = run(svg, "subtract")
    assert '<path id="one"' in result and "#cc0000" in result and '<path id="two"' in result and "#00cc00" in result
    assert '<rect id="far"' in result                  # not touched, so still a rectangle
    assert 'id="gone"' not in result and 'id="b"' not in result


def test_a_stroke_becomes_an_area_of_its_colour():
    result = run(drawing(PAIRS["dashes"]), "subtract")
    document = ops.Document(result)
    element = document.find(tools.resolve(document, "a"))
    assert element.get("fill") == "#c00" and element.get("stroke") == "none" and "stroke:" not in element.get("style", "")


@pytest.mark.parametrize("inside, operation, reason", [
    (A + '<text id="b" x="50" y="50">Hi</text>', "unite", "text"),
    (A + '<g id="b"><text x="50" y="50">Hi</text></g>', "subtract", "text"),
    (A + '<use id="b" href="#a"/>', "unite", "copy"),
    (f'<clipPath id="c"><rect width="50" height="50"/></clipPath>{A}<g id="b" clip-path="url(#c)"><circle r="90"/></g>', "unite", "clip"),
    (A + '<g id="b"/>', "unite", "draws no shape"),
    (A + B.replace("/>", ' display="none"/>'), "unite", "draws no shape"),
    (A + '<rect id="b" x="150" y="150" width="9" height="9"/>', "intersect", "share no area"),
    (A + '<rect id="b" x="150" y="150" width="9" height="9"/>', "subtract", "do not overlap"),
    (A + '<rect id="b" width="200" height="200"/>', "subtract", "whole shape"),
    (A + A.replace('"a"', '"b"'), "exclude", "Nothing"),
    (f'<g id="a">{B}</g>', "unite", "inside another"),
])
def test_what_cannot_be_combined_says_why_and_changes_nothing(inside, operation, reason):
    with pytest.raises(ops.OperationError, match=reason):
        run(drawing(inside), operation)


@pytest.mark.parametrize("operation", [
    {"op": "combine", "uids": ["e2"], "how": "unite"}, {"op": "combine", "uids": ["e2", "e2"], "how": "unite"},
    {"op": "combine", "uids": "e2", "how": "unite"}, {"op": "combine", "uids": ["e2", "e3"], "how": "weld"},
    {"op": "combine", "uids": ["e2", "e99"], "how": "unite"}, {"op": "combine", "uids": ["e1", "e2"], "how": "unite"},
    {"op": "combine", "uids": [["e2"], "e3"], "how": "unite"},
    {"op": "subtract", "uid": "e2", "cutters": ["e2"]}, {"op": "subtract", "uid": "e2", "cutters": []},
])
def test_bad_requests_are_refused(operation):
    document = ops.Document(drawing(A + B))
    original = document.to_svg()
    with pytest.raises(ops.OperationError):
        document.apply([operation])
    assert document.to_svg() == original


def test_the_assistant_can_combine_and_cut(session):  # noqa: F811
    said = tools.call(session, "duplicate", {"element": "blue-circle", "dx": 80, "dy": 0})
    assert "Duplicated" in said
    said = tools.call(session, "cut_out", {"element": "blue-circle", "cutter": "blue-circle-copy"})
    assert said.startswith("Cut blue-circle-copy out of blue-circle") and "width=" in said
    assert "no element" in tools.call(session, "move", {"element": "blue-circle-copy", "dx": 5})
    tools.call(session, "move", {"element": "pair-b", "dx": -40})
    said = tools.call(session, "combine", {"elements": ["pair-b", "pair-a"], "how": "unite"})
    assert "Made one shape of 2: pair-a" in said
    assert tools.call(session, "combine", {"elements": ["title", "pair-a"], "how": "unite"}).startswith("Error:")
    assert tools.call(session, "undo", {}) == "Undid: United 2 shapes."
    offered = [tool.name for tool in tools.TOOLS if not tool.mcp_only]
    assert "combine" in offered and "cut_out" in offered
