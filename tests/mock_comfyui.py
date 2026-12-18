"""A stand-in for ComfyUI, for trying text-to-SVG without an image model.

    python tests/mock_comfyui.py --port 8189 --picture tests/fixtures/flowchart.png --delay 1
    UNLIMITEDSVG_COMFYUI_URL=http://127.0.0.1:8189 unlimitedsvg-ui serve

It accepts any workflow, takes --delay seconds, and "draws" the --picture
file. It keeps the last workflow it was sent, filled in, for tests to read;
a prompt containing "fail" ends in an execution error.
"""

import argparse
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


class State:
    def __init__(self, picture, delay):
        self.picture, self.delay = Path(picture).read_bytes(), delay
        self.jobs = {}           # prompt id -> (started, failed)
        self.last = None         # the last workflow sent
        self.freed = 0           # times /free was called
        self.interrupted = 0


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, kind="application/json", status=200):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status=200):
            self._send(json.dumps(data).encode(), status=status)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/system_stats":
                self._json({"system": {"comfyui_version": "mock"}, "devices": []})
            elif url.path.startswith("/history/"):
                prompt_id = url.path.rsplit("/", 1)[1]
                started, failed = state.jobs.get(prompt_id, (None, False))
                if started is None or time.monotonic() - started < state.delay:
                    self._json({})
                elif failed:
                    self._json({prompt_id: {"outputs": {}, "status": {"status_str": "error", "completed": False, "messages": [
                        ["execution_error", {"node_type": "KSampler", "exception_message": "mock failure"}]]}}})
                else:
                    self._json({prompt_id: {"outputs": {"9": {"images": [
                        {"filename": "mock_00001_.png", "subfolder": "", "type": "output"}]}},
                        "status": {"status_str": "success", "completed": True, "messages": []}}})
            elif url.path == "/view" and parse_qs(url.query).get("filename") == ["mock_00001_.png"]:
                self._send(state.picture, "image/png")
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/prompt":
                workflow = body.get("prompt")
                if not isinstance(workflow, dict) or not workflow:
                    self._json({"error": {"message": "Prompt has no outputs"}, "node_errors": {}}, 400)
                    return
                state.last = workflow
                prompt_id = uuid.uuid4().hex
                state.jobs[prompt_id] = (time.monotonic(), "fail" in json.dumps(workflow))
                self._json({"prompt_id": prompt_id, "number": 1, "node_errors": {}})
            elif self.path == "/free":
                state.freed += 1
                self._json({})
            elif self.path == "/interrupt":
                state.interrupted += 1
                self._json({})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(port, picture, delay=0.0):
    """Start the stand-in in a thread. Returns (server, state)."""
    state = State(picture, delay)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8189)
    parser.add_argument("--picture", default=str(Path(__file__).parent / "fixtures" / "flowchart.png"))
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args()
    server, _ = serve(args.port, args.picture, args.delay)
    print(f"Stand-in ComfyUI on http://127.0.0.1:{args.port}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
