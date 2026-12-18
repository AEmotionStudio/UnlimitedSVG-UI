"""Tests for text-to-SVG: ComfyUI draws a picture from a description, and it is converted."""

import json
import socket
import time

import pytest
from fastapi.testclient import TestClient

from unlimitedsvg_ui import comfy
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.web import app as web
from mock_comfyui import serve
from test_tools import make_card
from test_workspace import FIXTURES, ScriptedEngine, _wait

FLOWCHART = (FIXTURES / "flowchart.svg").read_text()
WORKFLOW = {
    "3": {"class_type": "KSampler", "inputs": {"seed": "{{seed}}", "steps": 8, "model": ["4", 0]}},
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": "{{width}}", "height": "{{height}}", "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}, high quality", "clip": ["4", 1]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "unlimitedsvg-ui"}},
}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def comfyui():
    port = free_port()
    server, state = serve(port, FIXTURES / "flowchart.png", delay=0.2)
    yield comfy.ComfyUI(f"http://127.0.0.1:{port}"), state
    server.shutdown()


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    path = tmp_path / "text-to-image.json"
    path.write_text(json.dumps(WORKFLOW))
    monkeypatch.setenv("UNLIMITEDSVG_COMFYUI_WORKFLOW", str(path))
    return path


# --- the workflow --------------------------------------------------------------------------

def test_the_placeholders_are_filled_in():
    filled = comfy.fill(WORKFLOW, "a red fox", 42, 1024, 768)
    assert filled["6"]["inputs"]["text"] == "a red fox, high quality"
    assert filled["3"]["inputs"]["seed"] == 42 and filled["5"]["inputs"]["width"] == 1024
    assert filled["5"]["inputs"]["height"] == 768 and filled["3"]["inputs"]["model"] == ["4", 0]
    assert WORKFLOW["6"]["inputs"]["text"].startswith("{{prompt}}")            # the original is left as it was
    assert comfy.describe("  a red   fox ", flat=False) == "a red fox"
    assert "flat vector illustration: a red fox." in comfy.describe("a red fox")


@pytest.mark.parametrize("content, problem", [
    (None, "No text-to-image workflow"),
    ("not json", "is not a workflow ComfyUI exported"),
    (json.dumps({"nodes": [], "links": []}), "editor format"),
    (json.dumps({"6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a fox"}}}), "has no {{prompt}}"),
])
def test_a_workflow_that_cannot_be_used_says_why(tmp_path, content, problem):
    path = tmp_path / "flow.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(comfy.ComfyError, match=problem.replace("{", r"\{").replace("}", r"\}")):
        comfy.load_workflow(path)


# --- talking to ComfyUI ----------------------------------------------------------------------

def test_comfyui_draws_the_picture(comfyui):
    client, state = comfyui
    assert client.healthy()
    picture = client.draw(WORKFLOW, "a flowchart", seed=7, width=1024, height=1024, poll=0.05)
    assert picture.size == (1024, 1024)
    assert state.last["6"]["inputs"]["text"] == "a flowchart, high quality" and state.last["3"]["inputs"]["seed"] == 7


def test_comfyui_errors_and_stopping_are_reported(comfyui):
    client, state = comfyui
    with pytest.raises(comfy.ComfyError, match="KSampler: mock failure"):
        client.draw(WORKFLOW, "please fail", poll=0.05)
    assert client.draw(WORKFLOW, "a fox", should_stop=lambda: True, poll=0.05) is None
    assert state.interrupted == 1
    assert not comfy.ComfyUI(f"http://127.0.0.1:{free_port()}").healthy()


# --- in the workspace ------------------------------------------------------------------------

def test_a_description_is_drawn_and_converted(tmp_path, comfyui, workflow):
    client_comfy, state = comfyui
    card_state = {}
    card, _, _ = make_card(card_state)
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                 make_engine=lambda: ScriptedEngine(FLOWCHART), card=card, comfyui=client_comfy)
    client = TestClient(application)
    assert client.get("/api/draw").json() == {"configured": True, "ready": True, "problem": None}

    with card.conversion():
        pass                                                    # the conversion model is loaded, as after start-up
    meta = client.post("/api/draw", json={"prompt": "a flowchart of an image tool", "flat": True}).json()
    assert meta["drawing"] == {"prompt": "a flowchart of an image tool", "flat": True}
    done = _wait(client, meta["id"])
    assert done["state"] == "done" and done["drawing"] is None and done["chosen"] == 0, done["message"]
    assert done["ssim"] > 0.9                                   # the stand-in drew the flowchart, and it was converted
    assert "flat vector illustration: a flowchart of an image tool." in state.last["6"]["inputs"]["text"]
    assert state.last["5"]["inputs"]["width"] == web.DRAW_SIZE
    assert card_state["stopped"] == 1 and card_state["launched"] == 2   # handed to ComfyUI and back
    assert state.freed == 1


def test_drawing_is_refused_with_a_reason(tmp_path, comfyui, workflow, monkeypatch):
    client_comfy, _ = comfyui
    card, _, _ = make_card({})
    client = TestClient(web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                       make_engine=lambda: ScriptedEngine(FLOWCHART), card=card, comfyui=client_comfy))
    assert client.post("/api/draw", json={"prompt": "  "}).status_code == 400
    assert client.post("/api/draw", json={"prompt": "x" * 1001}).status_code == 400
    workflow.unlink()
    assert client.get("/api/draw").json()["configured"] is False
    refused = client.post("/api/draw", json={"prompt": "a fox"})
    assert refused.status_code == 503 and "No text-to-image workflow" in refused.json()["detail"]


def test_a_failed_drawing_says_why(tmp_path, comfyui, workflow):
    client_comfy, _ = comfyui
    card, _, _ = make_card({})
    client = TestClient(web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                       make_engine=lambda: ScriptedEngine(FLOWCHART), card=card, comfyui=client_comfy))
    meta = client.post("/api/draw", json={"prompt": "this will fail"}).json()
    done = _wait(client, meta["id"])
    assert done["state"] == "failed" and "mock failure" in done["message"] and done["drawing"] is None


def test_mcp_clients_can_draw(tmp_path, comfyui, workflow):
    from unlimitedsvg_ui import tools
    client_comfy, _ = comfyui
    card, _, _ = make_card({})
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                 make_engine=lambda: ScriptedEngine(FLOWCHART), card=card, comfyui=client_comfy)
    session = tools.Session(application.state.workspace, None)
    said = tools.call(session, "draw_image", {"description": "a flowchart"})
    assert said.startswith("ComfyUI drew the picture and it was converted. Document id:"), said
    assert tools.call(session, "draw_image", {"description": " "}).startswith("Error: Describe the picture")
    assert "draw_image" not in [tool.name for tool in tools.TOOLS if not tool.mcp_only]


def test_drawing_leaves_a_conversion_model_it_did_not_start(tmp_path):
    from unlimitedsvg_ui import gpu
    said, released = [], []
    by_hand = gpu.Card(lambda: True)
    with by_hand.drawing(lambda: released.append(True), said.append):
        assert by_hand.status()["holder"] == "drawing"
    assert "started outside UnlimitedSVG-UI and stays loaded" in said[0] and released == [True]
    assert by_hand.status()["holder"] == "conversion"
