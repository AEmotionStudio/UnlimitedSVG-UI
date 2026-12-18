"""Draw a picture from a description with the user's own ComfyUI, for text-to-SVG.

UnlimitedSVG-UI does not ship an image model. It sends a description to a ComfyUI the
user runs (by default at 127.0.0.1:8188), with a text-to-image workflow the
user chose: in ComfyUI, build or open one, put {{prompt}} in its prompt text,
and save it with "Export (API)" as data/comfyui/text-to-image.json in this
folder (or point UNLIMITEDSVG_COMFYUI_WORKFLOW at it). Optional placeholders:
{{seed}}, {{width}} and {{height}}, each standing alone as a value.

The picture that comes back is converted like any other image. Without
ComfyUI or a workflow, text-to-SVG is not offered.
"""

import copy
import io
import json
import os
import random
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import httpx
from PIL import Image

from .paths import data_dir

DEFAULT_URL = "http://127.0.0.1:8188"
PROMPT = "{{prompt}}"
WAIT = 900                    # seconds a picture may take, model loading included
# Asked for when "flat" is on: what converts to clean, editable SVG.
FLAT = ("flat vector illustration: {prompt}. Clean solid shapes, few flat colours, crisp edges, "
        "plain white background, no texture, no photographic detail, no shadows")


class ComfyError(RuntimeError):
    """ComfyUI could not draw the picture. The message is shown to the user."""


def workflow_path():
    return Path(os.environ.get("UNLIMITEDSVG_COMFYUI_WORKFLOW") or data_dir() / "comfyui" / "text-to-image.json")


def load_workflow(path=None):
    """The workflow in ComfyUI's API format, checked for a {{prompt}} placeholder."""
    path = Path(path or workflow_path())
    if not path.is_file():
        raise ComfyError(f"No text-to-image workflow at {path}. In ComfyUI, put {PROMPT} in the prompt text and "
                         f"save it with Export (API) there.")
    try:
        workflow = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ComfyError(f"{path} is not a workflow ComfyUI exported: {error}") from error
    if not isinstance(workflow, dict) or "nodes" in workflow or not all(
            isinstance(node, dict) and "class_type" in node for node in workflow.values()):
        raise ComfyError(f"{path} is in ComfyUI's editor format. Save it with Export (API) instead.")
    if PROMPT not in json.dumps(workflow):
        raise ComfyError(f"{path} has no {PROMPT} for the description. Put it in the prompt text and export again.")
    return workflow


def fill(workflow, prompt, seed, width=None, height=None):
    """A copy of the workflow with the placeholders filled in."""
    values = {"{{seed}}": seed, "{{width}}": width, "{{height}}": height}
    filled = copy.deepcopy(workflow)
    for node in filled.values():
        inputs = node.get("inputs", {})
        for name, value in inputs.items():
            if not isinstance(value, str):
                continue
            if value in values and values[value] is not None:
                inputs[name] = values[value]
            elif PROMPT in value:
                inputs[name] = value.replace(PROMPT, prompt)
    return filled


def describe(prompt, flat=True):
    prompt = " ".join(prompt.split())
    return FLAT.format(prompt=prompt) if flat else prompt


class ComfyUI:
    def __init__(self, url=None, timeout=10.0):
        self.url = (url or os.environ.get("UNLIMITEDSVG_COMFYUI_URL") or DEFAULT_URL).rstrip("/")
        self.timeout = timeout

    def _get(self, path, **params):
        response = httpx.get(f"{self.url}{path}", params=params or None, timeout=self.timeout)
        response.raise_for_status()
        return response

    def healthy(self):
        try:
            self._get("/system_stats")
            return True
        except (httpx.HTTPError, OSError):
            return False

    def free(self):
        """Ask ComfyUI to unload its models, so the conversion model has room again."""
        try:
            httpx.post(f"{self.url}/free", json={"unload_models": True, "free_memory": True}, timeout=self.timeout)
        except (httpx.HTTPError, OSError):
            pass

    def interrupt(self):
        try:
            httpx.post(f"{self.url}/interrupt", timeout=self.timeout)
        except (httpx.HTTPError, OSError):
            pass

    def draw(self, workflow, prompt, seed=None, width=None, height=None, should_stop=None, wait=WAIT, poll=1.0):
        """Run the workflow and return the first picture it saves, as a PIL image; None if stopped."""
        seed = random.randrange(2**31) if seed is None else seed
        try:
            response = httpx.post(f"{self.url}/prompt", timeout=self.timeout,
                                  json={"prompt": fill(workflow, prompt, seed, width, height), "client_id": uuid.uuid4().hex})
        except (httpx.HTTPError, OSError) as error:
            raise ComfyError(f"ComfyUI is not answering at {self.url}. Start it, then try again.") from error
        if response.status_code != 200:
            raise ComfyError(f"ComfyUI refused the workflow: {_reason(response)}")
        prompt_id = response.json().get("prompt_id")
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                self.interrupt()
                return None
            try:
                history = self._get(f"/history/{prompt_id}").json().get(prompt_id)
            except (httpx.HTTPError, OSError, ValueError) as error:
                raise ComfyError(f"Lost touch with ComfyUI while it was drawing: {error}") from error
            if history:
                status = history.get("status", {})
                if status.get("status_str") == "error":
                    raise ComfyError("ComfyUI stopped with an error: " + _first_error(status))
                picture = self._first_image(history.get("outputs", {}))
                if picture is not None:
                    return picture
                if status.get("completed"):
                    raise ComfyError("The workflow finished without saving a picture. End it with a Save Image node.")
            time.sleep(poll)
        self.interrupt()
        raise ComfyError(f"ComfyUI had not drawn the picture after {wait // 60} minutes.")

    def _first_image(self, outputs):
        for output in outputs.values():
            for item in output.get("images", []):
                data = self._get("/view", filename=item["filename"], subfolder=item.get("subfolder", ""),
                                 type=item.get("type", "output")).content
                with Image.open(io.BytesIO(data)) as picture:
                    return picture.convert("RGB")
        return None


def _reason(response):
    try:
        body = response.json()
        error = body.get("error", {})
        message = error.get("message") if isinstance(error, dict) else str(error)
        details = [f"{node}: {item.get('message', '')}" for node, info in (body.get("node_errors") or {}).items()
                   for item in info.get("errors", [])[:1]]
        return "; ".join(filter(None, [message, *details[:3]])) or response.text[:300]
    except ValueError:
        return response.text[:300]


def _first_error(status):
    for kind, data in status.get("messages", []):
        if kind == "execution_error":
            return f"{data.get('node_type', 'a node')}: {data.get('exception_message', '').strip()[:300]}"
    return "no reason given"
