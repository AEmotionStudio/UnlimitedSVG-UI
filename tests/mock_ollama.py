"""A stand-in for Ollama, for trying the assistant without a model.

    python tests/mock_ollama.py --port 11435 --script replies.json --delay 0.4
    UNLIMITEDSVG_OLLAMA_URL=http://127.0.0.1:11435 unlimitedsvg-ui serve

The script maps a word to the replies given when a request contains it:

    {"red": [{"calls": [["set_fill", {"element": "title", "value": "#ff0000"}]]}, {"say": "The title is red."}],
     "": [{"say": "I can only do what my script says."}]}

The reply used is the next one after those already given for the current request.
"""

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_handler(script, delay):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/tags":
                self._json({"models": [{"name": "mock-small:9b", "size": 6 * 2**30}, {"name": "mock-large:26b", "size": 16 * 2**30}]})
            elif self.path == "/api/ps":
                self._json({"models": []})
            else:
                self._json({"version": "mock"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if self.path != "/api/chat":
                self._json({"done": True})
                return
            messages = body.get("messages", [])
            last_user = max(index for index, message in enumerate(messages) if message["role"] == "user")
            request = messages[last_user]["content"].split("\n\nThe document now:")[0].lower()
            given = sum(message["role"] == "assistant" for message in messages[last_user + 1:])
            replies = next((value for key, value in script.items() if key and key in request), script.get("", []))
            reply = replies[given] if given < len(replies) else {"say": "Done."}
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            try:
                time.sleep(delay)
                message = {"role": "assistant", "content": reply.get("say", "")}
                if reply.get("calls"):
                    message["tool_calls"] = [{"function": {"name": name, "arguments": arguments}} for name, arguments in reply["calls"]]
                self.wfile.write((json.dumps({"message": message, "done": False}) + "\n").encode())
                self.wfile.write((json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 12}) + "\n").encode())
            except (BrokenPipeError, ConnectionResetError):
                pass
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--script", help="JSON file of replies; see the top of this file")
    parser.add_argument("--delay", type=float, default=0.2, help="seconds before each reply")
    args = parser.parse_args()
    script = json.load(open(args.script)) if args.script else {"": [{"say": "I have no script, so I changed nothing."}]}
    print(f"mock Ollama on http://127.0.0.1:{args.port}")
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(script, args.delay)).serve_forever()


if __name__ == "__main__":
    main()
