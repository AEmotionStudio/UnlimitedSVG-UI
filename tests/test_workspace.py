"""Tests for the workspace: sanitiser, editing operations, the store, and the web API."""

import io
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from unlimitedsvg_ui import ops, repair, sanitize, score
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.web import app as web

FIXTURES = Path(__file__).parent / "fixtures"
FLOWCHART = (FIXTURES / "flowchart.svg").read_text()
BAR_CHART = (FIXTURES / "bar_chart.svg").read_text()
LOOPED = (FIXTURES / "loop_exact.txt").read_text()


# --- sanitiser ---------------------------------------------------------------

HOSTILE = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     viewBox="0 0 10 10" onload="alert(1)">
  <script>alert(2)</script>
  <rect width="4" height="4" fill="#123456" onclick="alert(3)" style="fill:url(https://evil.example/x)"/>
  <foreignObject width="10" height="10"><body xmlns="http://www.w3.org/1999/xhtml"><img src="x" onerror="alert(4)"/></body></foreignObject>
  <a href="javascript:alert(5)"><circle r="2" fill="red"/></a>
  <image href="https://evil.example/pixel.png" width="1" height="1"/>
  <use xlink:href="https://evil.example/sprite.svg#a"/>
  <use href="#ok"/>
  <animate attributeName="href" to="javascript:alert(6)"/>
  <filter id="f"><feImage href="https://evil.example/f.png"/><feGaussianBlur stdDeviation="2"/></filter>
  <circle id="ok" r="1" fill="url(#grad)" filter="url(#f)"/>
  <path d="M0 0H1" stroke="url(javascript:alert(7))"/>
  <!-- a comment -->
</svg>"""


def test_sanitiser_removes_everything_that_can_run_or_fetch():
    safe, removed = sanitize.sanitize(HOSTILE)
    assert removed
    lowered = safe.lower()
    for needle in ("script", "alert", "onload", "onclick", "onerror", "foreignobject", "javascript",
                   "evil.example", "<a ", "image", "animate", "comment"):
        assert needle not in lowered, needle
    root = ElementTree.fromstring(safe)
    tags = [element.tag.rsplit("}", 1)[-1] for element in root.iter()]
    # The <use> that pointed elsewhere stays, with its link removed, so it draws nothing.
    assert tags == ["svg", "rect", "use", "use", "filter", "feGaussianBlur", "circle", "path"]
    assert [use.attrib for use in root.iter("{http://www.w3.org/2000/svg}use")] == [{}, {"href": "#ok"}]
    kept = root.find(".//{http://www.w3.org/2000/svg}circle")
    assert kept.get("fill") == "url(#grad)" and kept.get("filter") == "url(#f)"


@pytest.mark.parametrize("text", ["not xml at all", "<html><body/></html>", '<svg viewBox="0 0 1 1"/>'])
def test_sanitiser_rejects_what_is_not_svg(text):
    with pytest.raises(ValueError):
        sanitize.sanitize(text)


@pytest.mark.parametrize("svg", [FLOWCHART, BAR_CHART])
def test_sanitiser_leaves_model_output_alone(svg):
    safe, removed = sanitize.sanitize(svg)
    assert removed == 0
    assert score.same_picture(svg, safe)


# --- operations --------------------------------------------------------------

def _group(document, number=1):
    return [node for node in document.outline()["children"] if node["tag"] == "g"][number]


def test_every_operation_undoes_exactly():
    document, history = ops.Document(FLOWCHART), ops.History()
    original = document.to_svg()
    group = _group(document)
    text = document.texts()[0]
    colour = document.colours()[0]["colour"]

    history.apply(document, [{"op": "replace_colour", "old": colour, "new": "#ff0000"}], "Change colour")
    history.apply(document, [{"op": "set_text", "uid": text["uid"], "text": "Begin"}], "Edit text")
    history.apply(document, [{"op": "set_fill", "uid": group["uid"], "value": "#00ff00"},
                             {"op": "set_stroke", "uid": group["uid"], "value": "none"}], "Restyle")
    history.apply(document, [{"op": "rename", "uid": group["uid"], "name": "arrows"}], "Rename")
    history.apply(document, [{"op": "set_visible", "uid": group["uid"], "visible": False}], "Hide")
    history.apply(document, [{"op": "remove", "uid": group["uid"]}], "Delete")
    edited = document.to_svg()
    assert edited != original and "Begin" in edited and "#ff0000" in edited and "arrows" not in edited

    while history.undo_stack:
        history.undo(document)
    assert document.to_svg() == original
    while history.redo_stack:
        history.redo(document)
    assert document.to_svg() == edited


def test_history_survives_saving_and_reopening():
    document, history = ops.Document(FLOWCHART), ops.History()
    original = document.to_svg()
    history.apply(document, [{"op": "remove", "uid": _group(document)["uid"]}], "Delete")
    reopened, restored = ops.Document(document.to_svg()), ops.History(history.data())
    assert restored.undo(reopened) == "Delete"
    assert reopened.to_svg() == original


def test_a_failed_batch_changes_nothing():
    document = ops.Document(FLOWCHART)
    original = document.to_svg()
    group = _group(document)
    with pytest.raises(ops.OperationError):
        document.apply([{"op": "set_fill", "uid": group["uid"], "value": "#ff0000"},
                        {"op": "set_fill", "uid": "e99999", "value": "#ff0000"}])
    assert document.to_svg() == original


@pytest.mark.parametrize("operation", [
    {"op": "set_fill", "uid": "e2", "value": "javascript:alert(1)"},
    {"op": "set_fill", "uid": "e2", "value": "url(https://evil.example/x)"},
    {"op": "rename", "uid": "e2", "name": "has space"},
    {"op": "_set_attribute", "uid": "e2", "name": "onload", "value": "alert(1)"},
    {"op": "_insert", "parent": "e1", "index": 0, "xml": "<script/>"},
    {"op": "no_such_operation"},
    {"op": "set_fill", "uid": "e2"},
    {"op": "remove", "uid": "e1"},
    "not an operation",
])
def test_bad_operations_are_refused(operation):
    document = ops.Document(FLOWCHART)
    original = document.to_svg()
    with pytest.raises(ops.OperationError):
        document.apply([operation])
    assert document.to_svg() == original


def test_export_has_no_uids_and_renders_like_the_original():
    document = ops.Document(FLOWCHART)
    exported = document.to_svg(export=True)
    assert ops.UID in document.to_svg() and ops.UID not in exported
    assert score.same_picture(FLOWCHART, exported)


def test_rename_carries_references_along():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 4"><defs><linearGradient id="g">'
           '<stop offset="0" stop-color="#fff"/></linearGradient></defs><rect width="4" height="4" fill="url(#g)"/></svg>')
    document = ops.Document(svg)
    gradient = document.outline()["children"][0]["children"][0]
    undo = document.apply([{"op": "rename", "uid": gradient["uid"], "name": "sky"}])
    assert 'fill="url(#sky)"' in document.to_svg()
    document.apply(undo, internal=True)
    assert 'fill="url(#g)"' in document.to_svg()


def test_colours_and_texts_are_listed():
    document = ops.Document(FLOWCHART)
    colours = document.colours()
    assert colours and all(entry["colour"] == entry["colour"].lower() for entry in colours)
    assert colours == sorted(colours, key=lambda entry: (-entry["count"], entry["colour"]))
    assert "Start" in [entry["text"] for entry in document.texts()]


# --- store -------------------------------------------------------------------

def _picture(colour="#336699"):
    return Image.new("RGB", (64, 48), colour)


def test_store_keeps_removes_and_caps(tmp_path):
    store = Store(tmp_path / "history", max_items=3)
    made = []
    for number in range(5):
        meta = store.create(f"picture {number}.png", _picture())
        store.update(meta["id"], state="done", created=1000 + number)
        made.append(meta["id"])
    assert [meta["name"] for meta in store.list()][0] == "picture 4"
    removed = store.prune()
    assert sorted(removed) == sorted(made[:2]) and len(store.list()) == 3
    store.write(made[4], "doc.svg", "<svg/>")
    assert store.read(made[4], "doc.svg") == "<svg/>" and store.read(made[4], "nothing.svg") is None
    assert store.image(made[4]).size == (64, 48)
    store.delete(made[4])
    assert made[4] not in [meta["id"] for meta in store.list()]


@pytest.mark.parametrize("bad", ["../../etc", "", "x" * 32, "ABCDEF" * 6, None])
def test_store_refuses_ids_that_are_not_its_own(tmp_path, bad):
    with pytest.raises(KeyError):
        Store(tmp_path).folder(bad)


# --- web API -----------------------------------------------------------------

class ScriptedEngine:
    """Replays one scripted output per attempt. With delay, slowly enough to cancel."""

    def __init__(self, *outputs, delay=0.0):
        self.outputs, self.delay, self.last_tokens, self.up = list(outputs), delay, None, True
        self.temperatures = []

    def healthy(self):
        return self.up

    def stream(self, image, temperature=0.0, max_tokens=30000):
        self.temperatures.append(temperature)
        text = self.outputs.pop(0)
        for start in range(0, len(text), 16):
            if self.delay:
                time.sleep(self.delay)
            yield text[start:start + 16]


def _client(tmp_path, engine):
    return TestClient(web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                     make_engine=lambda: engine))


def _upload(client, *names):
    picture = (FIXTURES / "flowchart.png").read_bytes()
    response = client.post("/api/jobs", files=[("files", (name, picture, "image/png")) for name in names])
    assert response.status_code == 200, response.text
    return [meta["id"] for meta in response.json()["added"]]


def _wait(client, job_id, states=("done", "failed", "cancelled"), seconds=30):
    deadline = time.time() + seconds
    while time.time() < deadline:
        meta = client.get(f"/api/jobs/{job_id}").json()["meta"]
        if meta["state"] in states:
            return meta
        time.sleep(0.05)
    raise AssertionError(f"still {meta['state']} after {seconds} s")


def test_convert_edit_undo_and_export(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART))
    job, = _upload(client, "flow chart.png")
    meta = _wait(client, job)
    assert meta["state"] == "done" and meta["chosen"] == 0 and meta["ssim"] > 0.95 and not meta["edited"]
    assert [attempt["status"] for attempt in meta["attempts"]] == ["ok"]

    document = client.get(f"/api/jobs/{job}/document").json()
    assert ops.UID in document["svg"] and document["undo"] is None
    colour = document["colours"][0]["colour"]
    start = next(entry for entry in document["texts"] if entry["text"] == "Start")

    edited = client.post(f"/api/jobs/{job}/ops", json={"label": "Recolour", "ops": [
        {"op": "replace_colour", "old": colour, "new": "#ff00aa"},
        {"op": "set_text", "uid": start["uid"], "text": "Begin"}]}).json()
    assert edited["undo"] == "Recolour" and "#ff00aa" in [entry["colour"] for entry in edited["colours"]]
    assert client.get(f"/api/jobs/{job}").json()["meta"]["edited"] is True

    exported = client.get(f"/api/jobs/{job}/result.svg?download_file=true")
    assert exported.headers["content-disposition"] == 'attachment; filename="flow chart.svg"'
    assert "Begin" in exported.text and "#ff00aa" in exported.text and ops.UID not in exported.text
    assert client.get(f"/api/jobs/{job}/result.png?width=200").content[:4] == b"\x89PNG"
    assert client.get(f"/api/jobs/{job}/diff.png").content[:4] == b"\x89PNG"

    undone = client.post(f"/api/jobs/{job}/undo").json()
    assert undone["undo"] is None and undone["redo"] == "Recolour" and undone["svg"] == document["svg"]
    assert client.post(f"/api/jobs/{job}/undo").status_code == 400
    assert client.post(f"/api/jobs/{job}/redo").json()["undo"] == "Recolour"

    refused = client.post(f"/api/jobs/{job}/ops", json={"ops": [{"op": "set_fill", "uid": "e2", "value": "url(http://x)"}]})
    assert refused.status_code == 400 and "not a colour" in refused.json()["detail"]

    checked = client.post(f"/api/jobs/{job}/check").json()
    assert checked["ssim"] is not None

    page = client.get("/")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]


def test_retry_choose_and_zip(tmp_path):
    engine = ScriptedEngine(LOOPED, FLOWCHART, BAR_CHART)
    client = _client(tmp_path, engine)
    job, = _upload(client, "a.png")
    meta = _wait(client, job)
    assert [attempt["status"] for attempt in meta["attempts"]] == ["looped", "ok"] and meta["chosen"] == 1
    assert engine.temperatures == [0.0, 0.5]

    client.post(f"/api/jobs/{job}/ops", json={"ops": [{"op": "replace_colour",
                "old": client.get(f"/api/jobs/{job}/document").json()["colours"][0]["colour"], "new": "#010203"}]})

    # Another attempt that is worse than the current one leaves the result, and its edits, alone.
    assert client.post(f"/api/jobs/{job}/retry", json={"temperature": 0.7}).status_code == 200
    meta = _wait(client, job)
    assert len(meta["attempts"]) == 3 and meta["chosen"] == 1 and meta["edited"] is True
    assert client.get(f"/api/jobs/{job}/attempts/2.png").content[:4] == b"\x89PNG"
    assert "<svg" in client.get(f"/api/jobs/{job}/attempts/0.svg").text

    chosen = client.post(f"/api/jobs/{job}/choose", json={"attempt": 2}).json()
    assert chosen["chosen"] == 2 and chosen["edited"] is False and chosen["flagged_cells"]
    assert "#010203" not in client.get(f"/api/jobs/{job}/result.svg").text
    assert client.post(f"/api/jobs/{job}/choose", json={"attempt": 9}).status_code == 409

    archive = zipfile.ZipFile(io.BytesIO(client.get("/api/export.zip").content))
    assert archive.namelist() == ["a.svg"]
    assert repair.parses(archive.read("a.svg").decode())


def test_queue_runs_in_order_and_history_survives_a_restart(tmp_path):
    engine = ScriptedEngine(FLOWCHART, FLOWCHART, FLOWCHART)
    client = _client(tmp_path, engine)
    jobs = _upload(client, "one.png", "two.png", "one.png")
    assert all(_wait(client, job)["state"] == "done" for job in jobs)
    assert sorted(zipfile.ZipFile(io.BytesIO(client.get("/api/export.zip").content)).namelist()) == \
        ["one-2.svg", "one.svg", "two.svg"]

    again = _client(tmp_path, ScriptedEngine())
    listed = again.get("/api/jobs").json()
    assert {meta["id"] for meta in listed} == set(jobs) and all(meta["state"] == "done" for meta in listed)
    assert again.get(f"/api/jobs/{jobs[0]}/document").status_code == 200

    assert again.delete(f"/api/jobs/{jobs[0]}").status_code == 200
    assert again.get(f"/api/jobs/{jobs[0]}").status_code == 404
    assert len(again.delete("/api/jobs").json()["deleted"]) == 2 and again.get("/api/jobs").json() == []


def test_cancel_stops_a_running_conversion(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART * 20, delay=0.01))
    running, waiting = _upload(client, "slow.png", "next.png")
    deadline = time.time() + 10
    while client.get(f"/api/jobs/{running}").json()["live"] is None and time.time() < deadline:
        time.sleep(0.02)
    assert client.post(f"/api/jobs/{running}/ops", json={"ops": [{"op": "remove", "uid": "e2"}]}).status_code == 409
    assert client.post(f"/api/jobs/{waiting}/cancel").status_code == 200
    assert client.post(f"/api/jobs/{running}/cancel").status_code == 200
    assert _wait(client, running)["state"] == "cancelled"
    assert _wait(client, waiting)["state"] == "cancelled"
    assert client.get(f"/api/jobs/{running}/result.svg").status_code == 409


def test_uploads_are_checked(tmp_path):
    engine = ScriptedEngine(FLOWCHART)
    client = _client(tmp_path, engine)
    assert client.post("/api/jobs", files=[("files", ("notes.txt", b"hello", "text/plain"))]).status_code == 400
    mixed = client.post("/api/jobs", files=[("files", ("notes.txt", b"hello", "text/plain")),
                                             ("files", ("a.png", (FIXTURES / "flowchart.png").read_bytes(), "image/png"))])
    assert mixed.json()["refused"] == ["notes.txt"] and len(mixed.json()["added"]) == 1
    _wait(client, mixed.json()["added"][0]["id"])
    engine.up = False
    assert client.post("/api/jobs", files=[("files", ("a.png", b"x", "image/png"))]).status_code == 503
    assert client.get("/api/jobs/../../etc/passwd").status_code == 404


def test_live_preview_carries_the_tail_of_the_source():
    hub = web.Hub()
    box = hub.subscribe()
    live = web.Live("job", hub, 1)
    rects = "".join(f'<rect x="{n}" y="{n}" width="10" height="10" fill="#123456"/>\n' for n in range(200))
    text = repair.SVG_HEADER + '\n<g id="boxes">\n' + rects + '<rect x="1" y'
    assert len(text) > web.CODE_TAIL

    live.on_text(text)

    event = box.get_nowait()
    assert event["type"] == "preview" and event["job"] == "job" and event["attempt"] == 1
    assert event["code"] == text[-web.CODE_TAIL:] and event["code_cut"] is True
    assert repair.parses(event["svg"])


# --- editor operations ---------------------------------------------------------

def _layers(document):
    return [node for node in document.outline()["children"] if node["tag"] == "g"]


def _roundtrip(document, operations):
    """Apply, check the document changed, undo, check it is exactly as before, and redo."""
    before = document.to_svg()
    history = ops.History()
    history.apply(document, operations, "Edit")
    after = document.to_svg()
    assert after != before
    history.undo(document)
    assert document.to_svg() == before
    history.redo(document)
    assert document.to_svg() == after
    return after


def test_move_scale_and_rotate_combine_into_one_transform():
    document = ops.Document(FLOWCHART)
    layer = _layers(document)[2]["uid"]
    _roundtrip(document, [{"op": "move", "uid": layer, "dx": 10, "dy": -5}])
    assert document.find(layer).get("transform") == "translate(10 -5)"
    document.apply([{"op": "move", "uid": layer, "dx": 5, "dy": 5}])
    assert document.find(layer).get("transform") == "translate(15 0)"
    document.apply([{"op": "scale", "uid": layer, "sx": 2, "cx": 100, "cy": 100}])
    assert document.find(layer).get("transform") == "matrix(2 0 0 2 -70 -100)"
    document.apply([{"op": "rotate", "uid": layer, "degrees": 90, "cx": 0, "cy": 0}])
    assert document.find(layer).get("transform") == "matrix(0 2 -2 0 100 -70)"
    document.apply([{"op": "move", "uid": layer, "dx": -15, "dy": 0}, {"op": "move", "uid": layer, "dx": 15, "dy": 0}])
    assert repair.parses(document.to_svg(export=True))


def test_a_move_that_cancels_out_leaves_no_transform():
    document = ops.Document(FLOWCHART)
    layer = _layers(document)[2]["uid"]
    document.apply([{"op": "move", "uid": layer, "dx": 4, "dy": 4}, {"op": "move", "uid": layer, "dx": -4, "dy": -4}])
    assert document.find(layer).get("transform") is None


def test_moving_changes_the_picture_and_only_that_layer():
    document = ops.Document(FLOWCHART)
    layer = _layers(document)[2]["uid"]
    document.apply([{"op": "move", "uid": layer, "dx": 150, "dy": 0}])
    assert not score.same_picture(FLOWCHART, document.to_svg(export=True))
    assert sum("transform" in element.attrib for element in document.root.iter()) == 1


def test_reorder_respects_the_background():
    document = ops.Document(FLOWCHART)
    names = lambda: [node["id"] for node in _layers(document)]
    start = names()
    assert start[0] == "background"
    top = _layers(document)[-1]["uid"]
    _roundtrip(document, [{"op": "reorder", "uid": top, "to": "back"}])
    assert names() == [start[0], start[-1]] + start[1:-1]            # behind everything but the background
    assert document.apply([{"op": "reorder", "uid": top, "to": "back"}]) == []    # already there
    document.apply([{"op": "reorder", "uid": top, "to": "forward"}])
    assert names()[2] == start[-1]
    document.apply([{"op": "reorder", "uid": top, "to": "front"}])
    assert names() == start


def test_group_and_ungroup_keep_the_picture():
    document = ops.Document(FLOWCHART)
    original = document.to_svg(export=True)
    layers = _layers(document)
    chosen = [layers[4]["uid"], layers[2]["uid"]]
    grouped = _roundtrip(document, [{"op": "group", "uids": chosen, "name": "pair"}])
    group = next(node for node in _layers(document) if node["id"] == "pair")
    assert [child["uid"] for child in group["children"]] == [layers[2]["uid"], layers[4]["uid"]]
    document.apply([{"op": "move", "uid": group["uid"], "dx": 30, "dy": 0}])
    document.apply([{"op": "move", "uid": group["uid"], "dx": -30, "dy": 0}])
    assert "pair" in grouped

    # Ungrouping a model layer hands its styling down to its members.
    styled = next(node for node in _layers(document) if node["id"] == "flow-connectors")
    fill = document.find(styled["uid"]).get("fill")
    document.apply([{"op": "move", "uid": styled["uid"], "dx": 7, "dy": 0}])
    moved = document.to_svg(export=True)
    document.apply([{"op": "ungroup", "uid": styled["uid"]}])
    members = [document.find(uid) for uid in document.created]
    assert members and all(member.get("fill") == fill and member.get("transform") == "translate(7 0)" for member in members)
    assert score.same_picture(moved, document.to_svg(export=True), threshold=0.999)
    assert not score.same_picture(original, moved, threshold=0.9999)


def test_duplicate_gets_new_uids_and_names():
    document = ops.Document(FLOWCHART)
    layer = _layers(document)[2]
    _roundtrip(document, [{"op": "duplicate", "uid": layer["uid"], "dx": 20, "dy": 20}])
    twin = next(element for element in document.root.iter() if element.get("id") == f"{layer['id']}-copy")
    assert twin.get("id") == f"{layer['id']}-copy" and twin.get("transform") == "translate(20 20)"
    uids = [element.get(ops.UID) for element in document.root.iter()]
    ids = [element.get("id") for element in document.root.iter() if element.get("id")]
    assert len(uids) == len(set(uids)) and len(ids) == len(set(ids))
    document.apply([{"op": "duplicate", "uid": layer["uid"]}])
    assert document.find(document.created[0]).get("id") == f"{layer['id']}-copy2"


def test_stroke_width_and_opacity():
    document = ops.Document(FLOWCHART)
    layer = _layers(document)[2]["uid"]
    _roundtrip(document, [{"op": "set_stroke_width", "uid": layer, "value": 2.5}, {"op": "set_opacity", "uid": layer, "value": 0.4}])
    element = document.find(layer)
    assert element.get("stroke-width") == "2.5" and element.get("opacity") == "0.4"
    document.apply([{"op": "set_opacity", "uid": layer, "value": 1}])
    assert document.find(layer).get("opacity") is None


@pytest.mark.parametrize("operation", [
    {"op": "move", "uid": "e1", "dx": 1, "dy": 1},
    {"op": "move", "uid": "e3", "dx": "far", "dy": 1},
    {"op": "move", "uid": "e3", "dx": float("inf"), "dy": 1},
    {"op": "transform", "uid": "e3", "matrix": [1, 0, 0, 1]},
    {"op": "transform", "uid": "e3", "matrix": [0, 0, 0, 0, 0, 0]},
    {"op": "scale", "uid": "e3", "sx": 0},
    {"op": "reorder", "uid": "e3", "to": "sideways"},
    {"op": "group", "uids": []},
    {"op": "group", "uids": ["e3", "e3"]},
    {"op": "group", "uids": ["e3", "e1"]},
    {"op": "group", "uids": ["e3"], "name": "bad name"},
    {"op": "ungroup", "uid": "e3"},
    {"op": "set_opacity", "uid": "e3", "value": 3},
    {"op": "set_stroke_width", "uid": "e3", "value": -1},
    {"op": "_replace", "uid": "e1", "xml": "<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>"},
])
def test_bad_editor_operations_are_refused(operation):
    document = ops.Document(FLOWCHART)
    original = document.to_svg()
    with pytest.raises(ops.OperationError):
        document.apply([operation])
    assert document.to_svg() == original


def test_editor_operations_through_the_api(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART))
    job, = _upload(client, "a.png")
    _wait(client, job)
    document = client.get(f"/api/jobs/{job}/document").json()
    layers = [node for node in document["outline"]["children"] if node["tag"] == "g"]
    reply = client.post(f"/api/jobs/{job}/ops", json={"label": "Duplicate", "ops": [
        {"op": "duplicate", "uid": layers[2]["uid"], "dx": 12, "dy": 12}]}).json()
    assert len(reply["created"]) == 1 and reply["undo"] == "Duplicate"
    moved = client.post(f"/api/jobs/{job}/ops", json={"label": "Move", "ops": [
        {"op": "transform", "uid": reply["created"][0], "matrix": [1, 0, 0, 1, 5, 5]}]}).json()
    assert 'transform="translate(17 17)"' in moved["svg"]
    assert client.post(f"/api/jobs/{job}/undo").json()["created"] == []
    assert client.post(f"/api/jobs/{job}/undo").json()["svg"] == document["svg"]


def test_attempts_are_studied_once_and_ahead_of_time(tmp_path, monkeypatch):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART, BAR_CHART))
    job, = _upload(client, "flow.png")
    _wait(client, job)
    assert client.post(f"/api/jobs/{job}/retry", json={"temperature": 0.5}).status_code == 200
    _wait(client, job)
    kept = [tmp_path / "history" / job / f"attempt-{number}.json" for number in (0, 1)]
    deadline = time.time() + 20
    while not all(path.exists() for path in kept) and time.time() < deadline:
        time.sleep(0.05)
    assert all(path.exists() for path in kept)
    monkeypatch.setattr(web, "compare", lambda *args: pytest.fail("compared again"))
    for number, words in ((1, False), (0, True), (1, False)):
        meta = client.post(f"/api/jobs/{job}/choose", json={"attempt": number}).json()
        assert meta["chosen"] == number and not meta["edited"]
        assert ("Start" in client.get(f"/api/jobs/{job}/document").json()["svg"]) == words
    monkeypatch.undo()
    for path in kept:                       # kept by a version that judged differently: worked out again
        path.write_text('{"version": 0}')
    assert client.post(f"/api/jobs/{job}/choose", json={"attempt": 0}).json()["ssim"] > 0.95


def test_saving_waits_while_the_file_is_in_use(monkeypatch):
    from unlimitedsvg_ui import store as module
    monkeypatch.setattr(module, "WINDOWS", True)
    refusals = [PermissionError("in use"), PermissionError("in use")]

    def action(value, again):
        if refusals:
            raise refusals.pop()
        return value, again
    assert module._patient(action, 1, again=2) == (1, 2)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError):
        module._patient(lambda: (_ for _ in ()).throw(PermissionError("for good")))
