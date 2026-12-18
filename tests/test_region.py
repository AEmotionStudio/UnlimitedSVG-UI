"""Tests for redrawing one area of a result: cropping, splicing, scoring, and the workspace job."""

import re
from pathlib import Path

import pytest
from PIL import Image

from unlimitedsvg_ui import region
from unlimitedsvg_ui.ops import Document, History
from unlimitedsvg_ui.prepare import content_box
from fastapi.testclient import TestClient

from unlimitedsvg_ui.score import compare
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.web import app as web
from test_workspace import ScriptedEngine, _client, _upload, _wait

FIXTURES = Path(__file__).parent / "fixtures"
FLOWCHART = (FIXTURES / "flowchart.svg").read_text()
IMAGE = Image.open(FIXTURES / "flowchart.png").convert("RGB")
AREA = (0.25, 0.22, 0.5, 0.2)        # the "Load image" box of the flowchart
# The flowchart with the "Load image" label wrong, as a model might have drawn it.
DAMAGED = FLOWCHART.replace(">Load image<", ">Lood imoge xx<")
BLANK = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><rect width="1024" height="1024" fill="#808080"/></svg>'


def model_output_for(crop):
    """What the model would write for a crop of the flowchart: the crop centred on its square canvas."""
    left, top, right, bottom = crop
    x, y, width, _ = content_box(right - left, bottom - top)
    scale = width / (right - left)
    body = re.sub(r"^<svg[^>]*>|</svg>\s*$", "", FLOWCHART.strip())
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">'
            f'<g transform="matrix({scale} 0 0 {scale} {x - scale * left} {y - scale * top})">{body}</g></svg>')


def texts(svg):
    return re.findall(r">([^<>]+)</text>", svg)


# --- the parts ---------------------------------------------------------------------

def test_the_crop_holds_the_area_with_context_and_stays_inside_the_image():
    left, top, right, bottom = region.crop_box((1000, 2000), (0.1, 0.1, 0.3, 0.2))
    assert left < 100 and top < 200 and right > 400 and bottom > 600
    # A small area near an edge still gets a crop of a useful size, slid back inside the image.
    left, top, right, bottom = region.crop_box((1000, 1000), (0.97, 0.0, 0.03, 0.03))
    assert right == 1000 and top == 0 and right - left >= 200 and bottom - top >= 200


def test_an_area_cutting_through_a_shape_is_widened_to_take_it_whole():
    document = Document(FLOWCHART)
    # The top half of the "Load image" box, and a strip that only grazes the big background.
    x, y, width, height = region.fit_area(document, (0.36, 0.23, 0.28, 0.045))
    assert x * 1024 == pytest.approx(350, abs=2) and (x + width) * 1024 == pytest.approx(674, abs=2)
    assert y * 1024 < 238 and (y + height) * 1024 == pytest.approx(339, abs=2)
    assert height < 0.2                                 # the background did not take it to the whole sheet


def test_widening_follows_a_shape_that_spreads_but_stops_at_the_limit():
    # A staircase of leaves, each hanging a little below the one before, like an emblem's petals.
    steps = "".join(f'<rect x="{100 + 10 * index}" y="{100 + 10 * index}" width="40" height="40" fill="#123456"/>'
                    for index in range(4))
    document = Document(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">{steps}</svg>')
    x, y, width, height = region.fit_area(document, (0.1, 0.1, 0.04, 0.04))
    assert (y + height) * 1000 == pytest.approx(170, abs=1)          # all four leaves, not only the first two
    # With a lower limit it stops before the area grows past it.
    limited = region.GROW_LIMIT
    try:
        region.GROW_LIMIT = 2.0
        x, y, width, height = region.fit_area(document, (0.1, 0.1, 0.04, 0.04))
        assert (y + height) * 1000 < 170
    finally:
        region.GROW_LIMIT = limited


@pytest.mark.parametrize("area", [(0, 0, 0.001, 0.5), (0.5, 0.5, "a", 0.2), (0, 0, float("nan"), 1), (1, 1, 0.5, 0.5)])
def test_bad_areas_are_refused(area):
    with pytest.raises(ValueError):
        region.check_area(area)


def test_an_area_running_off_the_sheet_is_trimmed():
    assert region.check_area((0.9, -0.1, 0.5, 0.3)) == (0.9, 0.0, pytest.approx(0.1), 0.3)


def test_a_good_redraw_fixes_the_area_and_undoes_exactly():
    document = Document(DAMAGED)
    original = document.to_svg()
    crop = region.crop_box(IMAGE.size, AREA)
    before = region.score_area(document.to_svg(export=True), IMAGE, AREA)

    from unlimitedsvg_ui.convert import run_attempt
    attempt = run_attempt(ScriptedEngine(model_output_for(crop)), IMAGE.crop(crop), 0.0)
    undo = region.splice(document, attempt.svg, IMAGE.size, crop, AREA)
    after = region.score_area(document.to_svg(export=True), IMAGE, AREA)
    assert after.key() < before.key() and after.differs == 0

    exported = document.to_svg(export=True)
    # The wrong label inside the area is gone; the redrawn one is there, labels outside are kept once.
    assert "Lood imoge xx" not in exported and texts(exported).count("Load image") == 1
    # The model drew the whole crop; what the clip hides entirely is not kept, so "Start" is there once.
    assert texts(exported).count("Start") == 1
    assert 'id="redrawn-1"' in exported and "redrawn1-" not in exported.split('id="redrawn-1"')[0]
    assert compare(exported, IMAGE).ssim > 0.95

    document.apply(undo, internal=True)
    assert document.to_svg() == original


def test_ids_in_the_redraw_do_not_clash_with_the_document():
    crop = region.crop_box(IMAGE.size, AREA)
    with_gradient = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><defs><linearGradient id="g">'
                     '<stop stop-color="#f00"/></linearGradient></defs><rect id="r" width="5" height="10" fill="url(#g)"/>'
                     '<use href="#r" x="5"/></svg>')
    lower = (0.25, 0.6, 0.5, 0.2)
    document = Document(FLOWCHART)
    region.splice(document, with_gradient, IMAGE.size, crop, AREA)
    region.splice(document, with_gradient, IMAGE.size, region.crop_box(IMAGE.size, lower), lower)
    svg = document.to_svg(export=True)
    ids = re.findall(r' id="([^"]+)"', svg)
    assert len(ids) == len(set(ids))
    assert 'fill="url(#redrawn1-g)"' in svg and 'fill="url(#redrawn2-g)"' in svg and 'href="#redrawn2-r"' in svg


def test_a_text_only_redraw_swaps_the_words_and_keeps_the_shapes():
    document = Document(DAMAGED)
    original = document.to_svg()
    crop = region.crop_box(IMAGE.size, AREA)
    from unlimitedsvg_ui.convert import run_attempt
    attempt = run_attempt(ScriptedEngine(model_output_for(crop)), IMAGE.crop(crop), 0.0)
    undo = region.splice(document, attempt.svg, IMAGE.size, crop, AREA, text_only=True)

    exported = document.to_svg(export=True)
    old, patch = exported.split('id="redrawn-1"')
    assert "Lood imoge xx" not in exported and texts(patch) == ["Load image"]
    assert "<path" not in patch and "<rect" in patch                # only the clip's rectangle, no shapes
    assert 'id="load-image"' in old and "M370 240H654" in old       # the old box stays, its group with it
    assert compare(exported, IMAGE).ssim > 0.95

    document.apply(undo, internal=True)
    assert document.to_svg() == original


def test_a_text_only_redraw_with_no_text_changes_nothing():
    document = Document(DAMAGED)
    original = document.to_svg()
    crop = region.crop_box(IMAGE.size, AREA)
    assert region.splice(document, BLANK, IMAGE.size, crop, AREA, text_only=True) is None
    # Text only in the crop's margin is pruned away, leaving nothing at all.
    in_the_margin = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">'
                     '<text x="4" y="30" font-size="24">Start</text></svg>')
    assert region.splice(document, in_the_margin, IMAGE.size, crop, AREA, text_only=True) is None
    assert document.to_svg() == original


def test_redrawing_the_same_area_again_replaces_the_earlier_redraw():
    crop = region.crop_box(IMAGE.size, AREA)
    from unlimitedsvg_ui.convert import run_attempt
    document = Document(DAMAGED)
    for _ in range(2):
        attempt = run_attempt(ScriptedEngine(model_output_for(crop)), IMAGE.crop(crop), 0.0)
        region.splice(document, attempt.svg, IMAGE.size, crop, AREA)
    svg = document.to_svg(export=True)
    assert 'id="redrawn-1"' not in svg and 'id="redrawn-2"' in svg


@pytest.mark.parametrize("after, before, kept", [
    (region.AreaScore(0.11, 0.70, text=0), region.AreaScore(0.10, 0.75, text=1), True),    # fixes text, a little worse to the eye
    (region.AreaScore(0.20, 0.50, text=0), region.AreaScore(0.10, 0.75, text=1), False),   # fixes text, much worse to the eye
    (region.AreaScore(0.02, 0.90, text=2), region.AreaScore(0.10, 0.75, text=1), False),   # looks better, garbles text
    (region.AreaScore(0.05, 0.80, text=1), region.AreaScore(0.10, 0.75, text=1), True),    # same text, looks better
    (region.AreaScore(0.05, 0.80), region.AreaScore(0.10, 0.75), True),                    # text unknown: the picture decides
    (region.AreaScore(0.10, 0.75), region.AreaScore(0.10, 0.75), False),                   # no better is not kept
])
def test_text_decides_before_the_picture(after, before, kept):
    assert after.beats(before) is kept


def test_history_keeps_a_redraw_as_one_step():
    document, history = Document(DAMAGED), History()
    crop = region.crop_box(IMAGE.size, AREA)
    from unlimitedsvg_ui.convert import run_attempt
    attempt = run_attempt(ScriptedEngine(model_output_for(crop)), IMAGE.crop(crop), 0.0)
    before = document.to_svg()
    history.undo_stack.append({"label": "Redraw an area",
                               "undo": region.splice(document, attempt.svg, IMAGE.size, crop, AREA)})
    redrawn = document.to_svg()
    assert history.undo(document) == "Redraw an area" and document.to_svg() == before
    assert history.redo(document) == "Redraw an area" and document.to_svg() == redrawn


# --- through the workspace -----------------------------------------------------------

def test_redrawing_an_area_through_the_api(tmp_path):
    crop = region.crop_box(IMAGE.size, AREA)
    engine = ScriptedEngine(DAMAGED, model_output_for(crop))
    client = _client(tmp_path, engine)
    job, = _upload(client, "flow.png")
    _wait(client, job)
    assert "Lood imoge xx" in client.get(f"/api/jobs/{job}/result.svg").text

    queued = client.post(f"/api/jobs/{job}/redraw", json=dict(zip(("x", "y", "width", "height"), AREA)))
    assert queued.status_code == 200, queued.text
    meta = _wait(client, job)
    assert meta["state"] == "done" and meta["redrawing"] is None and meta["edited"] is True
    assert meta["message"].startswith("Redrew the area") and len(meta["attempts"]) == 1
    assert "text that disagreed with the image in 1 place, now 0" in meta["message"]
    assert engine.temperatures == [0.0, 0.0]            # good at once, so no second try

    document = client.get(f"/api/jobs/{job}/document").json()
    assert document["undo"] == "Redraw an area"
    exported = client.get(f"/api/jobs/{job}/result.svg").text
    assert "Lood imoge xx" not in exported and "Load image" in texts(exported)

    undone = client.post(f"/api/jobs/{job}/undo").json()
    assert "Lood imoge xx" in undone["svg"] and undone["redo"] == "Redraw an area"


def test_a_redraw_with_the_right_words_and_wrong_shapes_keeps_only_its_words(tmp_path):
    crop = region.crop_box(IMAGE.size, AREA)
    # The model reads the label right but paints its box red.
    redrawn = model_output_for(crop).replace('fill="#ddf0fd" stroke="#006bac"', 'fill="#e02020" stroke="#006bac"')
    engine = ScriptedEngine(DAMAGED, redrawn, redrawn)
    client = _client(tmp_path, engine)
    job, = _upload(client, "flow.png")
    _wait(client, job)

    client.post(f"/api/jobs/{job}/redraw", json=dict(zip(("x", "y", "width", "height"), AREA)))
    meta = _wait(client, job)
    assert meta["message"].startswith("Redrew the text of the area, keeping its shapes"), meta["message"]
    assert "now 0" in meta["message"]
    assert client.get(f"/api/jobs/{job}/document").json()["undo"] == "Redraw the text of an area"
    exported = client.get(f"/api/jobs/{job}/result.svg").text
    assert "#e02020" not in exported and "Lood imoge xx" not in exported and "Load image" in texts(exported)


def test_a_redraw_that_is_no_better_changes_nothing(tmp_path):
    engine = ScriptedEngine(FLOWCHART, BLANK, BLANK)
    client = _client(tmp_path, engine)
    job, = _upload(client, "flow.png")
    _wait(client, job)
    before = client.get(f"/api/jobs/{job}/document").json()["svg"]

    client.post(f"/api/jobs/{job}/redraw", json={"x": 0.25, "y": 0.22, "width": 0.5, "height": 0.2})
    meta = _wait(client, job)
    assert meta["state"] == "done" and "nothing was changed" in meta["message"] and meta["edited"] is False
    assert engine.temperatures == [0.0, 0.0, 0.5]       # both tries were made
    assert client.get(f"/api/jobs/{job}/document").json()["svg"] == before


def test_redraw_requests_are_checked(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART))
    job, = _upload(client, "flow.png")
    _wait(client, job)
    assert client.post(f"/api/jobs/{job}/redraw", json={"x": 0, "y": 0, "width": 0.001, "height": 0.5}).status_code == 400
    assert client.post(f"/api/jobs/{job}/redraw", json={"x": 0}).status_code == 400
    assert client.post("/api/jobs/nope/redraw", json={"x": 0, "y": 0, "width": 0.5, "height": 0.5}).status_code == 404


# --- several areas, and the MCP tool ---------------------------------------------------

def test_flagged_cells_become_a_few_tiles():
    cells = [(0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (7, 7), (5, 3), (5, 4)]
    areas = region.flagged_areas(cells, 8)
    in_cells = [tuple(round(value * 8) for value in area) for area in areas]
    # The top row's run of four is split into a 3-cell tile and a 1-cell tile; lone cells stay small.
    assert in_cells == [(0, 0, 3, 2), (3, 0, 1, 1), (5, 3, 1, 2), (7, 7, 1, 1)]
    assert region.flagged_areas([], 8) == []


def test_redrawing_every_flagged_area(tmp_path):
    # A result with three boxes painted dark is flagged in several places; a blank redraw improves none.
    wrong = FLOWCHART.replace('fill="#ffe3e3"', 'fill="#202020"').replace('fill="#dbfbed"', 'fill="#202020"')
    engine = ScriptedEngine(wrong, *[BLANK] * 40)
    client = _client(tmp_path, engine)
    job, = _upload(client, "flow.png")
    meta = _wait(client, job)
    areas = region.flagged_areas(meta["flagged_cells"], 8)
    assert len(areas) >= 2

    started = client.post(f"/api/jobs/{job}/redraw", json={"flagged": True}).json()
    assert len(started["areas"]) == len(areas)
    meta = _wait(client, job)
    assert meta["state"] == "done" and meta["redraw_step"] is None
    assert meta["message"] == f"Redrew 0 of {len(areas)} areas; {len(areas)} matched the image no better and were left."
    assert engine.temperatures[-2 * len(areas):] == [0.0, 0.5] * len(areas)    # two tries an area, in turn


def test_nothing_flagged_means_nothing_to_redraw(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART))
    job, = _upload(client, "flow.png")
    assert _wait(client, job)["flagged_cells"] == []
    refused = client.post(f"/api/jobs/{job}/redraw", json={"flagged": True})
    assert refused.status_code == 400 and "No area is flagged" in refused.json()["detail"]


def test_the_mcp_tool_redraws_an_area_given_in_sheet_units(tmp_path):
    from unlimitedsvg_ui import tools
    crop = region.crop_box(IMAGE.size, AREA)
    engine = ScriptedEngine(DAMAGED, model_output_for(crop))
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"), make_engine=lambda: engine)
    client = TestClient(application)
    job, = _upload(client, "flow.png")
    _wait(client, job)
    session = tools.Session(application.state.workspace, job)
    x, y, width, height = (value * 1024 for value in AREA)
    said = tools.call(session, "redraw_area", {"x": x, "y": y, "width": width, "height": height})
    assert said.startswith("Redrew the area") and "Similarity to the image is now" in said
    assert "Lood imoge xx" not in tools.call(session, "export_svg", {})
    assert tools.call(session, "redraw_area", {"x": 1}).startswith("Error: Give x, y, width and height")
    assert "redraw_area" not in [tool.name for tool in tools.TOOLS if not tool.mcp_only]   # the assistant cannot


def test_shapes_settled_without_measuring_are_the_ones_measuring_would_settle():
    """Skipping the render must never change which shapes count as inside the area."""
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><defs>
    <path id="dot" d="M0 0H8V8H0Z"/><clipPath id="clip"><rect x="20" y="20" width="30" height="30"/></clipPath>
    <linearGradient id="fade"><stop stop-color="#ff0000" stop-opacity="0"/><stop offset="1" stop-color="#ff0000"/></linearGradient></defs>
    <rect id="far" x="120" y="120" width="30" height="30" fill="#112233"/>
    <rect id="near" x="25" y="25" width="10" height="10" fill="#112233"/>
    <path id="clipped" clip-path="url(#clip)" d="M0 0H200V200H0Z"/>
    <rect id="faded" x="0" y="30" width="60" height="5" fill="url(#fade)"/>
    <rect id="unseen" x="25" y="25" width="150" height="10" opacity="0"/>
    <g transform="translate(30 30)"><circle id="moved" r="5"/></g>
    <use id="copy" href="#dot" transform="translate(30 40)"/><use id="copy-far" href="#dot" transform="translate(150 40)"/>
    <line id="line" x1="25" y1="45" x2="180" y2="45" stroke="#000000" stroke-width="2"/></svg>"""
    document, area = Document(svg), (0.08, 0.08, 0.2, 0.2)
    quick = region.inside(document, area)
    names = {document.find(uid).get("id") for uid in quick}
    assert {"near", "clipped", "copy"} <= names and not {"far", "copy-far", "line", "faded"} & names
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(region, "_reaches_out", lambda *args: set())
        assert region.inside(document, area) == quick
