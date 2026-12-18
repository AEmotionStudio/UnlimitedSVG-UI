"""A stand-in for the vLLM server, for working on UnlimitedSVG-UI without the GPU.

    python tests/mock_engine.py [--port 10001] [--loop-first] [--delay 0.01] [--svg FILE]

Replays tests/fixtures/flowchart.svg, or the file given with --svg, as a token stream. With --loop-first,
any request at temperature 0 gets a looping output first, so the retry path
can be seen. Point UnlimitedSVG-UI at it with --engine-url http://127.0.0.1:10001/v1.
"""

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def make_handler(loop_first, delay, svg=None):
    good = Path(svg or FIXTURES / "flowchart.svg").read_text(encoding="utf-8")
    looped = good[:900] + '<path d="M1 2H3V4H1Z"/>\n' * 3000

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = looped if loop_first and request.get("temperature", 0) == 0 else good
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for start in range(0, len(text), 12):
                    chunk = {"choices": [{"delta": {"content": text[start:start + 12]}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(delay)
                usage = {"choices": [], "usage": {"completion_tokens": len(text) // 3}}
                self.wfile.write(f"data: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode())
            except (BrokenPipeError, ConnectionResetError):
                pass   # the client stopped reading, as UnlimitedSVG-UI does when it detects a loop

    return Handler


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=10001)
    parser.add_argument("--loop-first", action="store_true")
    parser.add_argument("--delay", type=float, default=0.01, help="seconds between chunks")
    parser.add_argument("--svg", help="replay this file instead of the flowchart")
    args = parser.parse_args()
    print(f"mock engine on http://127.0.0.1:{args.port}/v1")
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.loop_first, args.delay, args.svg)).serve_forever()
