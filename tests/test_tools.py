"""Tests for the model-facing tools, the measuring of boxes, adding shapes and merged undo."""

import base64
import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from unlimitedsvg_ui import geometry, ops, score, tools
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.web import app as web

from test_workspace import ScriptedEngine, _wait

SHAPES = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
<rect id="background" width="1024" height="1024" fill="#f4f6fb"/>
<g id="red-square"><rect x="100" y="120" width="200" height="200" fill="#d6453d"/></g>
<g id="blue-circle"><circle cx="560" cy="300" r="110" fill="#2f6fde"/></g>
<g id="green-bar" transform="rotate(20 500 700)"><rect id="bar" x="380" y="640" width="280" height="90" fill="#2e9e62" stroke="#14532d" stroke-width="6"/></g>
<g id="pair"><rect id="pair-a" x="760" y="560" width="90" height="90" fill="#e0a021"/><rect id="pair-b" x="870" y="600" width="90" height="90" fill="#7a3fd0"/></g>
<text id="title" x="100" y="930" font-family="sans-serif" font-size="64" fill="#1b2a4a">Hello shapes</text>
</svg>"""


def near(box, expected, slack=1.5):
    return box is not None and all(abs(a - b) <= slack for a, b in zip(box, expected))


# ---- boxes --------------------------------------------------------------------

def test_boxes_match_known_shapes():
    document = ops.Document(SHAPES)
    uid = lambda name: tools.resolve(document, name)
    assert near(geometry.box(document, uid("red-square")), (100, 120, 200, 200))
    assert near(geometry.box(document, uid("blue-circle")), (450, 190, 220, 220))
    assert near(geometry.box(document, uid("pair")), (760, 560, 200, 130))
    assert near(geometry.box(document, uid("pair-b")), (870, 600, 90, 90))
    rotated = geometry.box(document, uid("green-bar"))          # 286 x 96 with its stroke, turned 20 degrees
    assert near(rotated, (372, 598, 304, 190), slack=4)
    title = geometry.box(document, uid("title"))
    assert title[0] > 95 and 870 < title[1] < 900 and title[2] > 250 and 40 < title[3] < 80
    assert geometry.box(document, document.root.get(ops.UID)) == (0, 0, 1024, 1024)


def test_hidden_and_overhanging_elements():
    document = ops.Document(SHAPES)
    square = tools.resolve(document, "red-square")
    document.apply([{"op": "set_visible", "uid": square, "visible": False}])
    assert geometry.box(document, square) is None
    document.apply([{"op": "set_visible", "uid": square, "visible": True}, {"op": "move", "uid": square, "dx": -200, "dy": 0}])
    assert near(geometry.box(document, square), (-100, 120, 200, 200))      # half off the sheet, still measured whole


@pytest.mark.parametrize("text, point, expected", [
    ("translate(10 20)", (1, 1), (11, 21)),
    ("scale(2) translate(10, 0)", (1, 1), (22, 2)),
    ("rotate(90)", (1, 0), (0, 1)),
    ("rotate(90 10 10)", (10, 0), (20, 10)),
    ("matrix(1 0 0 1 5 6) scale(2 3)", (1, 1), (7, 9)),
    ("", (4, 5), (4, 5)),
])
def test_transform_attributes_are_read_like_svg(text, point, expected):
    a, b, c, d, e, f = geometry.parse_transform(text)
    x, y = point
    assert (a * x + c * y + e, b * x + d * y + f) == pytest.approx(expected)


def test_a_move_on_the_sheet_is_right_inside_a_turned_group():
    document = ops.Document(SHAPES)
    bar = tools.resolve(document, "bar")
    before = geometry.box(document, bar)
    document.apply([{"op": "transform", "uid": bar, "matrix": geometry.for_element(document, bar, geometry.translate(100, -40))}])
    after = geometry.box(document, bar)
    assert near(after, (before[0] + 100, before[1] - 40, before[2], before[3]))


# ---- adding and merged undo ---------------------------------------------------

def test_added_shapes_land_where_asked_and_undo_exactly():
    document, history = ops.Document(SHAPES), ops.History()
    original = document.to_svg()
    history.apply(document, [{"op": "add", "shape": "rectangle", "x": 10, "y": 20, "width": 50, "height": 30, "fill": "#ff0000", "name": "box"}], "one")
    box = document.created[0]
    history.apply(document, [{"op": "add", "shape": "ellipse", "x": 600, "y": 600, "width": 100, "height": 60},
                             {"op": "add", "shape": "line", "x": 0, "y": 0, "x2": 100, "y2": 0, "stroke": "#00ff00", "stroke_width": 8},
                             {"op": "add", "shape": "text", "x": 50, "y": 500, "text": "A <b> & c", "size": 40}], "three")
    ellipse, line, text = document.created
    assert near(geometry.box(document, box), (10, 20, 50, 30))
    assert near(geometry.box(document, ellipse), (600, 600, 100, 60))
    assert near(geometry.box(document, line), (0, -4, 100, 8))
    assert document.find(text).text == "A <b> & c" and "&lt;b&gt;" in document.to_svg()
    assert ops.Document(document.to_svg()).to_svg() == document.to_svg()            # survives the sanitiser unchanged
    history.merge(2, "both")
    assert [step["label"] for step in history.undo_stack] == ["both"]
    history.undo(document)
    assert document.to_svg() == original
    history.redo(document)
    assert near(geometry.box(document, ellipse), (600, 600, 100, 60))
    history.undo(document)
    assert document.to_svg() == original


@pytest.mark.parametrize("operation", [
    {"op": "add", "shape": "star", "x": 0, "y": 0},
    {"op": "add", "shape": "rectangle", "x": 0, "y": 0},
    {"op": "add", "shape": "rectangle", "x": 0, "y": 0, "width": -5, "height": 5},
    {"op": "add", "shape": "rectangle", "x": 0, "y": 0, "width": 5, "height": 5, "fill": "url(http://x/)"},
    {"op": "add", "shape": "rectangle", "x": 0, "y": 0, "width": 5, "height": 5, "name": "background"},
    {"op": "add", "shape": "line", "x": 0, "y": 0},
    {"op": "add", "shape": "text", "x": 0, "y": 0, "text": "  "},
    {"op": "add", "shape": "text", "x": "0", "y": 0, "text": "a"},
    {"op": "add", "shape": "rectangle", "x": 0, "y": 0, "width": 5, "height": 5, "parent": "e3x"},
])
def test_bad_additions_are_refused(operation):
    document = ops.Document(SHAPES)
    original = document.to_svg()
    with pytest.raises(ops.OperationError):
        document.apply([operation])
    assert document.to_svg() == original


# ---- the tools ------------------------------------------------------------------

@pytest.fixture
def session(tmp_path):
    """A workspace holding one finished conversion of the shapes drawing."""
    application = web.create_app("http://unused", store=Store(tmp_path), make_engine=lambda: ScriptedEngine(SHAPES, SHAPES, SHAPES))
    client = TestClient(application)
    buffer = io.BytesIO()
    score.render(SHAPES, 256).save(buffer, "PNG")
    added = client.post("/api/jobs", files=[("files", ("shapes.png", buffer.getvalue(), "image/png"))]).json()["added"]
    _wait(client, added[0]["id"])
    made = tools.Session(application.state.workspace, added[0]["id"])
    made.client = client
    return made


def box_of(session, name):
    document = session.document()
    return geometry.box(document, tools.resolve(document, name))


def test_the_outline_tells_a_model_what_it_needs(session):
    outline = tools.call(session, "get_outline", {})
    assert "x from 0 to 1024" in outline and "y grows downward" in outline
    for wanted in ("red-square", "blue-circle", "title", '"Hello shapes"', "fill #2f6fde", "box x=100 y=120 width=200 height=200"):
        assert wanted in outline, wanted
    assert "pair-a" in outline                                  # small groups are opened one level
    inside = tools.call(session, "get_outline", {"element": "pair"})
    assert "pair-a" in inside and "pair-b" in inside and "red-square" not in inside
    assert "1 match" in tools.call(session, "find", {"query": "hello"})
    assert "blue-circle" in tools.call(session, "find", {"query": "#2F6FDE"}) or "circle" in tools.call(session, "find", {"query": "#2F6FDE"})
    assert tools.call(session, "find", {"query": "zebra"}).startswith("Nothing matches")
    assert tools.call(session, "get_selection", {}) == "Nothing is selected."
    session.selection = [tools.resolve(session.document(), "title")]
    assert "title" in tools.call(session, "get_selection", {})


def test_tools_change_the_document_and_every_change_undoes(session):
    original = session.document().to_svg()
    steps = [
        ("set_fill", {"element": "bar", "value": "#ff00ff"}), ("set_stroke", {"element": "bar", "value": "navy"}),
        ("set_stroke_width", {"element": "bar", "value": "12"}), ("set_opacity", {"element": "pair", "value": 0.5}),
        ("replace_colour", {"old": "#d6453d", "new": "#000000"}), ("set_text", {"element": "title", "text": "Goodbye"}),
        ("rename", {"element": "title", "name": "heading"}), ("hide", {"element": "blue-circle"}),
        ("show", {"element": "blue-circle"}), ("move", {"element": "red-square", "dx": 50, "dy": -20}),
        ("move_to", {"element": "red-square", "place": "bottom-right"}), ("move_to", {"element": "pair-a", "x": 10, "y": 10}),
        ("resize", {"element": "blue-circle", "scale": 0.5}), ("resize", {"element": "bar", "width": 100}),
        ("rotate", {"element": "pair", "degrees": 90}), ("reorder", {"element": "red-square", "to": "front"}),
        ("group", {"elements": ["red-square", "blue-circle"], "name": "both"}), ("ungroup", {"element": "both"}),
        ("duplicate", {"element": "bar"}), ("align", {"elements": ["red-square", "blue-circle", "heading"], "edge": "left"}),
        ("add", {"shape": "text", "x": 300, "y": 80, "text": "New", "size": 48, "fill": "#333333", "name": "note"}),
        ("delete", {"element": "pair"}),
    ]
    for name, arguments in steps:
        result = tools.call(session, name, arguments)
        assert not result.startswith("Error"), (name, result)
    assert session.steps == len(steps)
    final = session.document().to_svg()
    assert "Goodbye" in final and 'id="heading"' in final and 'id="note"' in final and 'id="pair"' not in final
    for _ in steps:
        assert tools.call(session, "undo", {}).startswith("Undid")
    assert session.document().to_svg() == original
    assert tools.call(session, "undo", {}).startswith("Error")


def test_placing_and_sizing_use_sheet_coordinates(session):
    tools.call(session, "move_to", {"element": "red-square", "place": "top-right"})
    assert near(box_of(session, "red-square"), (1024 - 41 - 200, 41, 200, 200))
    tools.call(session, "move_to", {"element": "bar", "x": 0, "y": 0})          # inside a turned group
    assert near(box_of(session, "bar")[:2], (0, 0))
    before = box_of(session, "blue-circle")
    said = tools.call(session, "resize", {"element": "blue-circle", "width": 110})
    after = box_of(session, "blue-circle")
    assert near(after, (before[0] + 55, before[1] + 55, 110, 110)) and "width=110" in said
    tools.call(session, "move_to", {"element": "title", "place": "centre"})
    title = box_of(session, "title")
    assert abs(title[0] + title[2] / 2 - 512) <= 3 and abs(title[1] + title[3] / 2 - 512) <= 3
    tools.call(session, "align", {"elements": ["red-square", "blue-circle", "title"], "edge": "bottom"})
    bottoms = [sum(box_of(session, name)[1::2]) for name in ("red-square", "blue-circle", "title")]
    assert max(bottoms) - min(bottoms) <= 3
    copy = tools.call(session, "duplicate", {"element": "bar", "dx": 100, "dy": 0})
    assert "bar-copy" in copy and near(box_of(session, "bar-copy")[:2], (100, 0))


@pytest.mark.parametrize("name, arguments, expected", [
    ("set_fill", {"element": "nothing-here", "value": "#fff"}, "There is no element 'nothing-here'"),
    ("set_fill", {"element": "bar", "value": "url(http://evil/)"}, "is not a colour"),
    ("set_fill", {"element": "bar"}, "needs 'value'"),
    ("set_fill", {"element": "bar", "value": "#fff", "extra": 1}, "has no argument 'extra'"),
    ("move", {"element": "bar", "dx": "far"}, "must be a number"),
    ("move_to", {"element": "bar"}, "Give either a place"),
    ("move_to", {"element": "bar", "place": "upstairs"}, "is one of"),
    ("resize", {"element": "bar", "scale": 2, "width": 10}, "exactly one"),
    ("resize", {"element": "bar", "scale": 0}, "out of range"),
    ("set_text", {"element": "bar", "text": "x"}, "Only text"),
    ("ungroup", {"element": "bar"}, "Only a group"),
    ("align", {"elements": ["bar"], "edge": "left"}, "at least 2"),
    ("group", {"elements": ["bar", "title"]}, "same layer"),
    ("rename", {"element": "bar", "name": "title"}, "already named"),
    ("launch_missiles", {}, "there is no tool"),
    ("set_opacity", {"element": "bar", "value": 7}, "Opacity runs"),
])
def test_mistakes_get_a_sentence_and_change_nothing(session, name, arguments, expected):
    original = session.document().to_svg()
    result = tools.call(session, name, arguments)
    assert result.startswith("Error: ") and expected in result, result
    assert session.document().to_svg() == original and session.steps == 0


def test_the_assistant_can_only_undo_its_own_changes(session):
    tools.call(session, "set_fill", {"element": "bar", "value": "#ffffff"})         # someone else's edit
    mine = tools.Session(session.space, session.job_id, own_undo_only=True)
    assert "nothing of yours" in tools.call(mine, "undo", {})
    tools.call(mine, "hide", {"element": "title"})
    assert tools.call(mine, "undo", {}) == "Undid: Hid title."
    assert "nothing of yours" in tools.call(mine, "undo", {})
    assert "#ffffff" in session.document().to_svg()


def test_documents_can_be_listed_checked_and_exported(session, tmp_path):
    nowhere = tools.Session(session.space)
    listed = tools.call(nowhere, "list_documents", {})
    assert session.job_id in listed and "shapes" in listed and "ready" in listed
    assert "Say which document" in tools.call(nowhere, "get_outline", {})
    assert tools.call(tools.Session(session.space, "0" * 32), "get_outline", {}).startswith("Error: This conversion no longer exists")
    assert "No area differs" in tools.call(session, "check_against_image", {})
    tools.call(session, "delete", {"element": "blue-circle"})
    checked = tools.call(session, "check_against_image", {})
    assert "areas differ" in checked and "x " in checked
    svg = tools.call(session, "export_svg", {})
    assert svg.startswith("<svg") and "data-uid" not in svg
    target = tmp_path / "out.svg"
    assert "Wrote" in tools.call(session, "export_svg", {"path": str(target)}) and target.read_text() == svg
    assert "already exists" in tools.call(session, "export_svg", {"path": str(target)})
    assert "must end in .svg" in tools.call(session, "export_svg", {"path": str(tmp_path / "out.txt")})


def test_an_image_file_can_be_converted(session, tmp_path):
    picture = tmp_path / "picture.png"
    Image.new("RGB", (64, 64), "#336699").save(picture)
    nowhere = tools.Session(session.space)
    said = tools.call(nowhere, "convert_image", {"path": str(picture)})
    assert said.startswith("Converted picture.png. Document id: "), said
    assert len(session.space.store.list()) == 2
    assert "There is no file" in tools.call(nowhere, "convert_image", {"path": str(tmp_path / "missing.png")})
    (tmp_path / "notes.png").write_text("not an image")
    assert "not an image" in tools.call(nowhere, "convert_image", {"path": str(tmp_path / "notes.png")})


def test_every_tool_has_a_complete_description():
    names = [tool.name for tool in tools.TOOLS]
    assert len(names) == len(set(names))
    for tool in tools.TOOLS:
        assert tool.description and set(tool.required) <= set(tool.properties), tool.name
        made = tools.schema(tool, with_document=True)
        assert ("document" in made["required"]) == tool.needs_document
        for name, described in tool.properties.items():
            assert described.get("type") in ("string", "number", "array") and described.get("description") or described.get("enum"), (tool.name, name)


# ---- MCP ------------------------------------------------------------------------

def test_an_mcp_client_can_list_and_use_the_tools(session):
    import anyio
    from mcp import Client

    async def scenario():
        async with Client(session.client.app.state.mcp) as client:
            listed = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(listed) == {tool.name for tool in tools.TOOLS} | {"render"}
            assert listed["set_fill"].input_schema["required"] == ["document", "element", "value"]
            assert "document" not in listed["list_documents"].input_schema["properties"]
            documents = await client.call_tool("list_documents", {})
            assert session.job_id in documents.content[0].text
            outline = await client.call_tool("get_outline", {"document": session.job_id})
            assert "red-square" in outline.content[0].text and not outline.is_error
            changed = await client.call_tool("set_fill", {"document": session.job_id, "element": "bar", "value": "#123456"})
            assert changed.content[0].text == "Set the fill of bar to #123456."
            wrong = await client.call_tool("set_fill", {"document": session.job_id, "element": "nope", "value": "#123456"})
            assert wrong.is_error and "There is no element 'nope'" in wrong.content[0].text
            missing = await client.call_tool("get_outline", {})
            assert missing.is_error
            picture = await client.call_tool("render", {"document": session.job_id, "width": 200})
            assert picture.content[0].type == "image" and picture.content[0].mime_type == "image/png"
            image = Image.open(io.BytesIO(__import__("base64").b64decode(picture.content[0].data)))
            assert image.width == 200

    anyio.run(scenario)
    assert "#123456" in session.document().to_svg()
    assert session.client.get(f"/api/jobs/{session.job_id}/document").json()["undo"] == "Set the fill of bar"


def test_mcp_over_http_is_local_only(tmp_path):
    """The real transport: a server on a port, the package's own client, and a request from elsewhere."""
    import socket
    import threading

    import anyio
    import httpx
    import uvicorn
    from mcp import Client

    application = web.create_app("http://unused", store=Store(tmp_path), make_engine=lambda: ScriptedEngine(SHAPES, SHAPES, SHAPES))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        picture = tmp_path / "shapes.png"
        score.render(SHAPES, 256).save(picture)

        async def scenario():
            async with Client(f"{base}/mcp") as client:
                assert len((await client.list_tools()).tools) == len(tools.TOOLS) + 1
                made = await client.call_tool("convert_image", {"path": str(picture)})
                assert "Document id: " in made.content[0].text, made.content[0].text
                document = made.content[0].text.split("Document id: ")[1].split(".")[0]
                moved = await client.call_tool("move_to", {"document": document, "element": "title", "place": "top-left"})
                assert moved.content[0].text.startswith("Moved title. Now: box x=4")
        anyio.run(scenario)

        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        assert httpx.post(f"{base}/mcp", json=body, headers={**headers, "Origin": "https://evil.example"}).status_code == 403
        assert httpx.post(f"{base}/mcp", json=body, headers={**headers, "Host": "evil.example"}).status_code in (403, 421)
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ---- the assistant ------------------------------------------------------------

class ScriptedModel:
    """Stands in for Ollama: gives the replies it was handed, in order, and records what it was sent."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, model, messages, tool_list, think=False, should_stop=lambda: False, on_text=None):
        self.seen.append([dict(message) for message in messages])
        self.tool_names = [tool["function"]["name"] for tool in tool_list]
        reply = self.replies.pop(0) if self.replies else {"content": "", "tool_calls": []}
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return reply


def calls(*pairs):
    return {"content": "", "tool_calls": [{"name": name, "arguments": arguments} for name, arguments in pairs]}


def words(text):
    return {"content": text, "tool_calls": []}


def test_the_assistant_edits_and_one_undo_takes_it_all_back(session):
    from unlimitedsvg_ui import agent
    original = session.document().to_svg()
    model = ScriptedModel(calls(("set_fill", {"element": "bar", "value": "#ff0000"})),
                          calls(("move_to", {"element": "title", "place": "top-right"}), ("hide", {"element": "pair"})),
                          words("<think>done?</think>The bar is red, the title is top right and the pair is hidden."))
    events = []
    outcome = agent.run(session, "Make the bar red, move the title and hide the pair", "any", model, on_event=events.append)
    assert outcome["answer"] == "The bar is red, the title is top right and the pair is hidden."
    assert outcome["changes"] == 3 and not outcome["error"] and not outcome["stopped"]
    assert [event["tool"] for event in events] == ["set_fill", "move_to", "hide"] and not any(event["failed"] for event in events)
    first = model.seen[0]
    assert first[0]["role"] == "system" and "red-square" in first[-1]["content"] and "Make the bar red" in first[-1]["content"]
    assert model.seen[1][-1] == {"role": "tool", "tool_name": "set_fill", "content": "Set the fill of bar to #ff0000."}
    assert "convert_image" not in model.tool_names and "redo" not in model.tool_names and "move_to" in model.tool_names
    described = session.client.get(f"/api/jobs/{session.job_id}/document").json()
    assert described["undo"] == "Assistant: Make the bar red, move the title and hide the pair"
    session.client.post(f"/api/jobs/{session.job_id}/undo")
    assert session.document().to_svg() == original


def test_a_picture_of_the_document_goes_with_the_request_only_when_asked(session):
    from unlimitedsvg_ui import agent
    plain, seeing = ScriptedModel(words("Nothing to do.")), ScriptedModel(words("Nothing to do."))
    agent.run(session, "Look", "any", plain)
    agent.run(session, "Look", "any", seeing, picture=True)
    assert "images" not in plain.seen[0][-1]
    picture = Image.open(io.BytesIO(base64.b64decode(seeing.seen[0][-1]["images"][0])))
    assert picture.size == (512, 512)


def test_the_assistant_recovers_from_mistakes_and_gives_up_when_stuck(session):
    from unlimitedsvg_ui import agent
    model = ScriptedModel(calls(("set_fill", {"element": "the-bar", "value": "#ff0000"})),
                          calls(("paint", {"element": "bar"})),
                          calls(("set_fill", '{"element": "bar", "value": "#ff0000"}')),      # arguments as text
                          words("Done."))
    outcome = agent.run(tools.Session(session.space, session.job_id), "red bar", "any", model)
    assert [step["failed"] for step in outcome["steps"]] == [True, True, False] and outcome["changes"] == 1
    assert "There is no element 'the-bar'" in model.seen[1][-1]["content"]
    assert "there is no tool 'paint'" in model.seen[2][-1]["content"]

    stuck = ScriptedModel(*[calls(("set_fill", {"element": "ghost", "value": "#ff0000"}))] * 10)
    outcome = agent.run(tools.Session(session.space, session.job_id), "red ghost", "any", stuck)
    assert outcome["error"].startswith("I could not find a tool call that worked") and len(outcome["steps"]) == agent.MAX_FAILURES
    assert outcome["changes"] == 0


def test_the_assistant_stops_at_the_step_limit_on_request_and_when_ollama_fails(session):
    from unlimitedsvg_ui import agent
    before = session.document().to_svg()
    endless = ScriptedModel(*[calls(("move", {"element": "bar", "dx": 1}))] * 50)
    outcome = agent.run(tools.Session(session.space, session.job_id), "nudge forever", "any", endless, max_steps=5)
    assert outcome["error"] == "I stopped after 5 steps without finishing." and outcome["changes"] == 5
    session.client.post(f"/api/jobs/{session.job_id}/undo")                    # still one undo step
    assert session.document().to_svg() == before

    asked = {"stop": False}
    def second():
        asked["stop"] = True
        return calls(("hide", {"element": "title"}))
    halted = ScriptedModel(calls(("hide", {"element": "pair"})), second, calls(("hide", {"element": "bar"})))
    outcome = agent.run(tools.Session(session.space, session.job_id), "hide things", "any", halted, should_stop=lambda: asked["stop"])
    assert outcome["stopped"] and outcome["changes"] == 2 and len(halted.replies) == 1

    broken = ScriptedModel(agent.OllamaError("Ollama is not answering at http://127.0.0.1:11434. Start it with: ollama serve"))
    outcome = agent.run(tools.Session(session.space, session.job_id), "anything", "any", broken)
    assert "Ollama is not answering" in outcome["error"] and outcome["changes"] == 0

    silent = ScriptedModel(words(""), words(""))
    outcome = agent.run(tools.Session(session.space, session.job_id), "anything", "any", silent)
    assert outcome["answer"] == "" and len(silent.seen) == 2 and "Call a tool to carry on" in silent.seen[1][-1]["content"]


def test_the_assistant_cannot_undo_what_it_did_not_do(session):
    from unlimitedsvg_ui import agent
    tools.call(session, "set_fill", {"element": "bar", "value": "#abcdef"})            # the user's own edit
    model = ScriptedModel(calls(("undo", {})), words("I have nothing to undo."))
    outcome = agent.run(tools.Session(session.space, session.job_id), "undo that", "any", model)
    assert outcome["steps"][0]["failed"] and "#abcdef" in session.document().to_svg()


# ---- sharing the graphics card ------------------------------------------------

class FakeEngineProcess:
    def __init__(self, state, dies=False):
        self.state, self.alive = state, not dies
        state["up"] = not dies
        state["launched"] = state.get("launched", 0) + 1

    def poll(self):
        return None if self.alive else 1

    def stop(self):
        self.alive = self.state["up"] = False
        self.state["stopped"] = self.state.get("stopped", 0) + 1


def make_card(state, **options):
    from unlimitedsvg_ui import gpu
    said, unloaded = [], []
    card = gpu.Card(lambda: state.get("up", False), launch=options.pop("launch", lambda: FakeEngineProcess(state)),
                    unload=unloaded.append, free=options.pop("free", lambda: 11000), who=lambda: ["blender (7000 MiB)"],
                    poll=0.01, **options)
    return card, said, unloaded


def test_the_card_is_handed_back_and_forth():
    state = {}
    card, said, unloaded = make_card(state)
    assert card.status()["holder"] == "nothing" and card.can_convert()
    with card.conversion(said.append):
        assert state["up"] and card.status()["holder"] == "conversion"
    assert said == ["Loading the conversion model. This takes about a minute."]
    with card.conversion(said.append):                       # already loaded: nothing to do, nothing said
        pass
    assert state["launched"] == 1 and len(said) == 1
    with card.assistant("small-model", said.append):
        assert not state["up"] and state["stopped"] == 1
        assert card.status() == {"holder": "assistant", "model": "small-model", "managed": True, "busy": None, "note": None}
    assert "Unloading the conversion model" in said[1]
    with card.assistant("other-model"):                      # changing model drops the first
        pass
    assert unloaded == ["small-model"]
    with card.conversion(said.append):
        assert state["up"] and state["launched"] == 2
    assert unloaded == ["small-model", "other-model"] and card.status()["model"] is None
    with card.assistant("last-model"):
        pass
    card.shutdown()                                          # stops the model server and frees the assistant's model
    assert not state["up"] and state["stopped"] == 2 and unloaded[-1] == "last-model"


def test_the_card_never_stops_what_it_did_not_start():
    from unlimitedsvg_ui import gpu
    by_hand = gpu.Card(lambda: True)                                         # a model server someone started themselves
    with pytest.raises(gpu.CardError, match="started outside UnlimitedSVG-UI"):
        with by_hand.assistant("small-model"):
            pass
    with by_hand.conversion():
        pass
    absent = gpu.Card(lambda: False)
    assert not absent.can_convert()
    with pytest.raises(gpu.CardError, match="unlimitedsvg-ui engine"):
        with absent.conversion():
            pass
    with absent.assistant("small-model"):                                    # nothing in the way: go ahead
        pass


def test_the_card_explains_when_it_cannot_load():
    from unlimitedsvg_ui import gpu
    state = {}
    crowded, _, _ = make_card(state, free=lambda: 2000)
    with pytest.raises(gpu.CardError, match=r"Only 2000 MiB .* blender \(7000 MiB\)"):
        with crowded.conversion():
            pass
    assert "launched" not in state and "Only 2000 MiB" in crowded.status()["note"]
    crowded.loaded = lambda: ["some-model"]
    with pytest.raises(gpu.CardError, match="'ollama stop some-model' frees it"):
        with crowded.conversion():
            pass
    dying, _, _ = make_card(state, launch=lambda: FakeEngineProcess(state, dies=True))
    with pytest.raises(gpu.CardError, match="stopped while starting"):
        with dying.conversion():
            pass


# ---- the assistant through the web API ----------------------------------------

class FakeOllama(ScriptedModel):
    def models(self):
        return [{"name": "big-model", "size": 16 * 2**30}, {"name": "small-model", "size": 6 * 2**30}]

    def unload(self, name):
        pass

    def loaded(self):
        return []


def assistant_client(tmp_path, model):
    application = web.create_app("http://unused", store=Store(tmp_path), ollama=model,
                                 make_engine=lambda: ScriptedEngine(SHAPES, SHAPES, SHAPES))
    client = TestClient(application)
    buffer = io.BytesIO()
    score.render(SHAPES, 256).save(buffer, "PNG")
    job = client.post("/api/jobs", files=[("files", ("shapes.png", buffer.getvalue(), "image/png"))]).json()["added"][0]["id"]
    _wait(client, job)
    application.state.workspace.card = __import__("unlimitedsvg_ui.gpu", fromlist=["Card"]).Card(lambda: False)   # no conversion model in the way
    return client, job


def finished_turns(client, job, count=1, seconds=10):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = client.get(f"/api/jobs/{job}/assistant").json()
        if len(state["turns"]) >= count and not state["running"]:
            return state["turns"]
        time.sleep(0.02)
    raise AssertionError("the assistant did not finish")


def test_the_assistant_runs_from_the_page(tmp_path):
    model = FakeOllama(calls(("set_fill", {"element": "bar", "value": "#ff0000"})), words("The bar is red."),
                       calls(("get_selection", {})), words("You selected the title."))
    client, job = assistant_client(tmp_path, model)
    listed = client.get("/api/assistant").json()
    assert [entry["name"] for entry in listed["models"]] == ["big-model", "small-model"] or listed["models"][0]["size"] <= listed["models"][1]["size"]
    assert listed["running"] is None and listed["default"] in ("small-model", "big-model")
    for bad in ({}, {"request": "  ", "model": "m"}, {"request": "x", "model": ""}, {"request": "x" * 2001, "model": "m"},
                {"request": "x", "model": "m", "selection": "e1"}):
        assert client.post(f"/api/jobs/{job}/assistant", json=bad).status_code == 400, bad
    assert client.post(f"/api/jobs/{'0' * 32}/assistant", json={"request": "x", "model": "m"}).status_code == 404

    assert client.post(f"/api/jobs/{job}/assistant", json={"request": "Make the bar red", "model": "small-model"}).status_code == 200
    turn = finished_turns(client, job)[0]
    assert turn["answer"] == "The bar is red." and turn["changes"] == 1 and turn["model"] == "small-model" and not turn["error"]
    assert turn["steps"][0]["tool"] == "set_fill" and turn["steps"][0]["result"] == "Set the fill of bar to #ff0000."
    document = client.get(f"/api/jobs/{job}/document").json()
    assert document["undo"] == "Assistant: Make the bar red" and "#ff0000" in document["svg"]

    title = tools.resolve(client.app.state.workspace.view(job), "title")
    client.post(f"/api/jobs/{job}/assistant", json={"request": "What is this?", "model": "small-model", "selection": [title, "e999"]})
    turns = finished_turns(client, job, 2)
    assert "title" in turns[1]["steps"][0]["result"] and "e999" not in turns[1]["steps"][0]["result"]
    assert model.seen[2][1]["content"] == "Make the bar red" and model.seen[2][2]["content"] == "The bar is red."   # it remembers
    assert client.delete(f"/api/jobs/{job}/assistant").status_code == 200
    assert client.get(f"/api/jobs/{job}/assistant").json()["turns"] == []
    assert client.post(f"/api/jobs/{job}/selection", json={"uids": [title]}).json() == {"selected": 1}
    assert "title" in tools.call(tools.Session(client.app.state.workspace, job), "get_selection", {})


def test_the_page_cannot_edit_while_the_assistant_works_and_stop_ends_it(tmp_path):
    import threading
    gate = threading.Event()

    def slow():
        gate.wait(5)
        return calls(("hide", {"element": "title"}))
    model = FakeOllama(calls(("hide", {"element": "pair"})), slow, calls(("hide", {"element": "bar"})), words("never said"))
    client, job = assistant_client(tmp_path, model)
    client.post(f"/api/jobs/{job}/assistant", json={"request": "hide everything", "model": "small-model"})
    deadline = time.time() + 5
    while len(model.seen) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert client.get("/api/assistant").json()["running"] == job
    assert client.get(f"/api/jobs/{job}/assistant").json()["running"] == "hide everything"
    refused = client.post(f"/api/jobs/{job}/ops", json={"ops": [{"op": "set_visible", "uid": "e3", "visible": False}]})
    assert refused.status_code == 409 and "assistant is working" in refused.json()["detail"]
    assert client.post(f"/api/jobs/{job}/undo").status_code == 409
    assert client.post(f"/api/jobs/{job}/assistant", json={"request": "again", "model": "small-model"}).status_code == 409
    assert client.post("/api/assistant/stop").status_code == 200
    gate.set()
    turn = finished_turns(client, job)[0]
    assert turn["stopped"] and turn["changes"] == 2 and len(model.replies) == 2
    assert client.post("/api/assistant/stop").status_code == 409
    assert client.post(f"/api/jobs/{job}/undo").status_code == 200           # one step takes back both


def test_the_assistant_says_why_it_cannot_start(tmp_path):
    from unlimitedsvg_ui import agent
    model = FakeOllama(agent.OllamaError("Ollama is not answering at http://127.0.0.1:11434. Start it with: ollama serve"))
    client, job = assistant_client(tmp_path, model)
    client.post(f"/api/jobs/{job}/assistant", json={"request": "anything", "model": "small-model"})
    assert "Ollama is not answering" in finished_turns(client, job)[0]["error"]
    client.app.state.workspace.card = __import__("unlimitedsvg_ui.gpu", fromlist=["Card"]).Card(lambda: True)      # a model server started by hand
    client.post(f"/api/jobs/{job}/assistant", json={"request": "anything", "model": "small-model"})
    assert "started outside UnlimitedSVG-UI" in finished_turns(client, job, 2)[1]["error"]


def test_a_change_that_pushes_something_off_the_sheet_says_so(session):
    assert "Warning" not in tools.call(session, "resize", {"element": "red-square", "scale": 1.2})
    said = tools.call(session, "resize", {"element": "title", "scale": 4})
    assert "Warning: part of it is now outside the sheet" in said and "x=0 to 1024" in said
    assert "Warning" not in tools.call(session, "move", {"element": "title", "dx": 5})      # it was already outside
    assert "members have a fill of their own" in tools.call(session, "set_fill", {"element": "pair", "value": "#00ff00"})
    assert "of their own" not in tools.call(session, "set_fill", {"element": "pair-a", "value": "#00ff00"})
    assert "call it heading or e" in tools.call(session, "rename", {"element": "title", "name": "heading"})


def test_fading_a_group_says_that_its_members_fade_too(session):
    said = tools.call(session, "set_opacity", {"element": "pair", "value": 0.5})
    assert "need no opacity of their own" in said and "add up" not in said
    assert "around it" in tools.call(session, "set_opacity", {"element": "pair-a", "value": 0.5})
    assert "inside it" in tools.call(session, "set_opacity", {"element": "pair", "value": 0.4})
    assert tools.call(session, "set_opacity", {"element": "title", "value": 0.5}) == "Set the opacity of title to 0.5."


@pytest.mark.parametrize("arguments", [{"elements": ["pair-a,pair-b"]}, {"elements": "pair-a, pair-b"}, {"element": ["pair-a", "pair-b"]},
                                       {"element_list": ["pair-a", "pair-b"]}])
def test_lists_of_elements_are_read_however_they_are_sent(session, arguments):
    assert tools.call(session, "group", arguments).startswith("Grouped 2 elements")


def test_one_element_may_be_sent_as_a_list(session):
    assert tools.call(session, "hide", {"elements": ["title"]}) == "Hid title."
    assert tools.call(session, "hide", {"elements": ["title", "pair"]}).startswith("Error:")
