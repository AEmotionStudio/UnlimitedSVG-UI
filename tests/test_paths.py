"""Tests for reading and writing path data, and for changing a shape's form."""

import re

import pytest

from unlimitedsvg_ui import ops, pathdata, score, tools

from test_tools import SHAPES, session  # noqa: F401  (session is a fixture)
from test_workspace import BAR_CHART, FLOWCHART


def drawing(inside):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">{inside}</svg>'


def as_path(d):
    return drawing(f'<path d="{d}" fill="#335577" fill-rule="evenodd" stroke="#000" stroke-width="3"/>')


@pytest.mark.parametrize("d", [
    "M20 20H180V180H20Z",
    "m20 20h160v160h-160z m40 40v80h80v-80z",                        # relative, with a hole
    "M20 20 180 20 100 180z",                                        # pairs after a move are lines
    "M20,100C20,10 180,10 180,100S20,190 20,100Z",
    "M20 100c0-90 160-90 160 0s-80 40-160 0",
    "M20 100Q60 10 100 100T180 100t-40 60",
    "M20 100S60 10 100 100",                                         # shorthand with nothing to mirror
    "M20 100T100 100",
    "M50 100A50 30 30 1 1 150 100",
    "M50 100a50 30 30 0 0 100 0",
    "M50 100a50,30 30 0150 40",                                      # flags run together
    "M50 100A10 10 0 0 1 150 100Z",                                  # radii too small to reach
    "M50 100A0 10 0 0 1 150 100L100 20",
    "M20 20H80V80ZL120 150L60 180Z",                                 # goes on after a Z
    "M1e1 2.e1L.5e2.5E2-1-1",
])
def test_every_command_draws_the_same_as_points(d):
    written = pathdata.write(pathdata.parse(d))
    assert set(re.findall("[A-Za-z]", written)) <= set("MLCZ")
    assert score.same_picture(as_path(d), as_path(written), 0.9995)
    assert pathdata.write(pathdata.parse(written)) == written        # reading it back changes nothing more


@pytest.mark.parametrize("shape", [
    '<rect x="20" y="30" width="150" height="90"/>',
    '<rect x="20" y="30" width="150" height="90" rx="20"/>',
    '<rect x="20" y="30" width="150" height="90" rx="30" ry="12"/>',
    '<rect x="20" y="30" width="150" height="90" rx="500"/>',
    '<rect x="20" y="30" width="150" height="90" ry="45"/>',
    '<circle cx="100" cy="90" r="60"/>',
    '<ellipse cx="100" cy="90" rx="80" ry="30"/>',
    '<line x1="20" y1="30" x2="170" y2="150"/>',
    '<polyline points="20,30 170,50 90 150" fill="none"/>',
    '<polygon points="20 30 170 50 90 150"/>',
])
def test_a_shape_becomes_a_path_that_looks_the_same_and_undoes(shape):
    shape = shape.replace("/>", ' id="it" opacity="0.8" transform="rotate(10 100 100)" stroke="#a00" stroke-width="5"/>')
    if "fill=" not in shape:
        shape = shape.replace("/>", ' fill="#357"/>')
    document, history = ops.Document(drawing(shape)), ops.History()
    original, uid = document.to_svg(), document.outline()["children"][0]["uid"]
    history.apply(document, [{"op": "set_path", "uid": uid, "d": pathdata.write(document.points(uid))}], "Move point")
    changed = document.find(uid)
    assert ops._local(changed.tag) == "path" and changed.get("id") == "it" and changed.get("transform")
    assert not {"x", "rx", "cx", "x1", "points", "width"} & set(changed.attrib)
    assert score.same_picture(original, document.to_svg(), 0.9995)
    history.undo(document)
    assert document.to_svg() == original
    history.redo(document)
    assert ops._local(document.find(uid).tag) == "path"


def test_shapes_have_the_points_one_expects():
    count = lambda shape: pathdata.count(ops.Document(drawing(shape)).points("e2"))
    assert count('<rect width="10" height="10"/>') == 4
    assert count('<rect width="10" height="10" rx="2"/>') == 8
    assert count('<rect width="10" height="20" rx="5"/>') == 6       # a pill: the short sides have no straight part
    assert count('<circle r="5"/>') == 4
    closed, = pathdata.parse("M0 0H10V10H0V0Z")                     # the end is the start, not a fifth point
    assert len(closed["points"]) == 4 and closed["closed"]


@pytest.mark.parametrize("svg", [FLOWCHART, BAR_CHART])
def test_model_output_survives_as_points(svg):
    document = ops.Document(svg)
    shapes = [element.get(ops.UID) for element in document.root.iter() if ops._local(element.tag) in pathdata.GEOMETRY]
    assert len(shapes) > 5
    document.apply([{"op": "set_path", "uid": uid, "d": pathdata.write(document.points(uid))} for uid in shapes])
    assert score.same_picture(svg, document.to_svg(), 0.999)


@pytest.mark.parametrize("d", ["", "   ", "L10 10", "M10", "M0 0L5", "M0 0X9 9", "M0 0L1e99 0", "M0 0", "M0 0Z9", None, 5,
                               "M0 0L10 10<script>", "M0 0A5 5 0 2 1 9 9", "M0 0LNaN 5"])
def test_bad_path_data_is_refused(d):
    document = ops.Document(drawing('<path d="M0 0H10V10Z"/><rect width="5" height="5"/>'))
    original = document.to_svg()
    for uid in ("e2", "e3"):
        with pytest.raises(ops.OperationError):
            document.apply([{"op": "set_path", "uid": uid, "d": d}])
    assert document.to_svg() == original


def test_what_has_no_points_says_so():
    document = ops.Document(drawing('<text>Hi</text><g><path d="M0 0H9"/></g><rect width="50%" height="5"/><rect width="0" height="5"/>'))
    for uid in ("e1", "e2", "e3", "e5", "e6"):
        with pytest.raises(ops.OperationError):
            document.points(uid)
    for uid in ("e1", "e2", "e3"):
        with pytest.raises(ops.OperationError):
            document.apply([{"op": "set_path", "uid": uid, "d": "M0 0H9"}])


def test_points_through_the_api(session):  # noqa: F811
    client, job = session.client, session.job_id
    uid = tools.resolve(session.document(), "bar")
    found = client.get(f"/api/jobs/{job}/points/{uid}").json()
    assert found["uid"] == uid and len(found["subpaths"][0]["points"]) == 4
    assert found["subpaths"][0]["points"][0] == {"x": 380, "y": 640, "in": None, "out": None}
    title = tools.resolve(session.document(), "title")
    refused = client.get(f"/api/jobs/{job}/points/{title}")
    assert refused.status_code == 400 and "points" in refused.json()["detail"]
    assert client.get(f"/api/jobs/{job}/points/e999").status_code == 400
    edited = client.post(f"/api/jobs/{job}/ops", json={"label": "Move point", "ops": [
        {"op": "set_path", "uid": uid, "d": "M380 640H660V730Z"}]}).json()
    assert edited["undo"] == "Move point" and "M380 640H660V730Z" in edited["svg"]


def test_an_mcp_client_can_read_and_change_a_form(session):  # noqa: F811
    said = tools.call(session, "get_path", {"element": "pair-a"})
    assert "4 points" in said and said.endswith("M760 560L850 560L850 650L760 650Z")
    said = tools.call(session, "set_path", {"element": "pair-a", "d": "M760 560H850L805 650Z"})
    assert said.startswith("Reshaped pair-a") and "width=90" in said
    assert tools.call(session, "set_path", {"element": "pair-a", "d": "nonsense"}).startswith("Error:")
    assert tools.call(session, "get_path", {"element": "title"}).startswith("Error:")
    offered = [tool.name for tool in tools.TOOLS if not tool.mcp_only]
    assert "set_path" not in offered and "get_path" not in offered   # local models do not write path data reliably


def test_a_path_can_be_added_and_undone():
    document, history = ops.Document(SHAPES), ops.History()
    original = document.to_svg()
    history.apply(document, [{"op": "add", "shape": "path", "d": "M100 500C100 400 300 400 300 500Z", "fill": "#ff0000"},
                             {"op": "add", "shape": "path", "d": "M10 10L90 90", "stroke": "#00ff00", "stroke_width": 4}], "Draw")
    line = document.find(document.created[1])
    assert line.get("fill") == "none" and line.get("stroke-width") == "4"      # a line is not filled unless asked
    for bad in ({}, {"d": "M1 1"}, {"d": "M0 0H9", "fill": "url(http://x)"}):
        with pytest.raises(ops.OperationError):
            document.apply([{"op": "add", "shape": "path", **bad}])
    history.undo(document)
    assert document.to_svg() == original


def test_an_mcp_client_can_draw_a_path(session):  # noqa: F811
    said = tools.call(session, "draw_path", {"d": "M100 500H300V600Z", "fill": "#ff0000", "name": "flag"})
    assert said.startswith("Drew a path") and "box x=100 y=500" in said
    assert tools.call(session, "draw_path", {"d": "M1"}).startswith("Error:")
    assert tools.BY_NAME["draw_path"].mcp_only
    assert "path" not in tools.BY_NAME["add"].properties["shape"]["enum"]
