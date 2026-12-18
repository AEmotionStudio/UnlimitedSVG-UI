"""Tests for merging colours that look the same."""

from PIL import Image
from fastapi.testclient import TestClient

from unlimitedsvg_ui import palette, tools
from unlimitedsvg_ui.ops import Document
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.web import app as web
from test_workspace import FIXTURES, ScriptedEngine, _upload, _wait

FLOWCHART = (FIXTURES / "flowchart.svg").read_text()


def svg(*shapes, defs=""):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">{defs}{"".join(shapes)}</svg>'


def rect(fill, stroke=None):
    return f'<rect width="10" height="10" fill="{fill}"' + (f' stroke="{stroke}"' if stroke else "") + "/>"


# A yellow the model wrote five ways, a near-black two ways, and a blue nothing is close to.
YELLOWS = svg(rect("#fff0a2"), rect("#fff0a2"), rect("#fff0a3"), rect("#FFF2A3"), rect("#fff5a3"), rect("#ff0"),
              rect("#0d0d0d", stroke="#0d0d0c"), rect("#0d0d0d"), rect("#2736ff"))


def test_distance_follows_what_the_eye_sees():
    assert palette.distance("#fff0a2", "#fff0a3") < 0.005
    assert palette.distance("#000000", "#ffffff") > 0.99
    assert palette.distance("#ff0000", "#00ff00") > palette.STRENGTHS["strong"]


def test_near_identical_colours_join_the_most_used_one():
    groups = palette.groups(Document(YELLOWS), "slight")
    assert groups == [{"into": "#fff0a2", "from": ["#fff0a3", "#fff2a3", "#fff5a3"], "uses": 5},
                      {"into": "#0d0d0d", "from": ["#0d0d0c"], "uses": 3}]
    # A pure yellow is further off: only the strongest setting takes it in, and the blue never joins.
    strong = palette.groups(Document(YELLOWS), "strong")
    assert all("#2736ff" not in [group["into"], *group["from"]] for group in strong)
    assert "#ffff00" not in palette.groups(Document(YELLOWS), "slight")[0]["from"]


def test_merging_is_one_change_that_undoes_exactly():
    document = Document(YELLOWS)
    original = document.to_svg()
    choice = palette.choices(document)["slight"]
    assert (choice["before"], choice["after"]) == (8, 4)
    undo = document.apply(choice["ops"])
    assert [entry["colour"] for entry in document.colours()] == ["#fff0a2", "#0d0d0d", "#2736ff", "#ffff00"]
    document.apply(undo, internal=True)
    assert document.to_svg() == original


def test_gradient_colours_are_left_alone():
    gradient = ('<defs><linearGradient id="g"><stop offset="0" stop-color="#fff0a3"/>'
                '<stop offset="1" stop-color="#fff5a3"/></linearGradient></defs>')
    document = Document(svg(rect("#fff0a2"), rect("#fff0a3"), rect("url(#g)"), defs=gradient))
    assert palette.groups(document, "strong") == []          # #fff0a3 is in a stop, so it stays as it is


def test_the_page_gets_the_choices_and_merges_through_the_ops_route(tmp_path):
    client = TestClient(web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                       make_engine=lambda: ScriptedEngine(YELLOWS, YELLOWS, YELLOWS)))
    job, = _upload(client, "flow.png")
    _wait(client, job)
    merges = client.get(f"/api/jobs/{job}/document").json()["merges"]
    assert set(merges) == set(palette.STRENGTHS) and merges["slight"]["after"] == 4
    merged = client.post(f"/api/jobs/{job}/ops", json={"ops": merges["slight"]["ops"], "label": "Merge similar colours"}).json()
    assert len(merged["colours"]) == 4 and merged["undo"] == "Merge similar colours"
    assert merged["merges"]["slight"]["ops"] == []           # nothing left to merge at that strength


def test_the_tool_merges_colours(tmp_path):
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                 make_engine=lambda: ScriptedEngine(YELLOWS, YELLOWS, YELLOWS))
    client = TestClient(application)
    job, = _upload(client, "flow.png")
    _wait(client, job)
    session = tools.Session(application.state.workspace, job)
    said = tools.call(session, "merge_similar_colours", {"strength": "slight"})
    assert said.startswith("Merged 4 colours into similar ones; 4 of 8 are left"), said
    assert tools.call(session, "merge_similar_colours", {"strength": "slight"}).startswith("No colours are that alike")
    assert "merge_similar_colours" in [tool.name for tool in tools.TOOLS if not tool.mcp_only]   # the assistant can too


def test_the_flowchart_has_nothing_to_merge():
    assert palette.groups(Document(FLOWCHART), "some") == []
