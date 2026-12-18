"""Record the web page converting images, as an animated GIF for the README.

Needs `unlimitedsvg-ui serve` running (and the model server behind it) and Chromium on
PATH. For a clean history in the picture, start the page with an empty store:
UNLIMITEDSVG_HOME=$(mktemp -d) unlimitedsvg-ui serve. Drives the real page in a headless browser, so what the GIF shows is
what the page does.

    uv run python scripts/record_demo.py bench/images/diagrams/seed_flowchart.png \\
        bench/images/logos/seed_wordmark.png --out docs/demo.gif
"""

import argparse
import asyncio
import base64
import io
import json
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets
from PIL import Image

DEBUG_PORT = 9333


class Page:
    """Just enough of the Chrome DevTools protocol to drive one tab."""

    def __init__(self, socket):
        self.socket, self.count = socket, 0

    async def call(self, method, **params):
        self.count += 1
        await self.socket.send(json.dumps({"id": self.count, "method": method, "params": params}))
        while True:
            message = json.loads(await self.socket.recv())
            if message.get("id") == self.count:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message["result"]

    async def evaluate(self, expression):
        result = await self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return result["result"].get("value")

    async def frame(self):
        shot = await self.call("Page.captureScreenshot", format="png")
        return Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("RGB")


DONE = ("(() => { const meta = document.getElementById('status'); "
        "if (meta.classList.contains('error')) return 'failed'; "
        "return !document.getElementById('export-box').hidden && document.querySelector('#holder svg') ? 'done' : ''; })()")


IDLE = "document.getElementById('stop').hidden && !document.getElementById('request').disabled"


async def record(page, url, images, size, hold, tour, requests=()):
    """Returns [(frame, seconds shown)]."""
    width, height = size
    await page.call("Page.enable")
    await page.call("Runtime.enable")
    await page.call("DOM.enable")
    await page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
    await page.call("Page.navigate", url=url)
    await asyncio.sleep(2)

    frames = []

    async def capture_for(seconds=None, until_done=False, limit=180, until=None):
        start = time.monotonic()
        while True:
            shot_at = time.monotonic()
            frames.append([await page.frame(), shot_at])
            if until:
                if await page.evaluate(until):
                    return None
                if shot_at - start > limit:
                    raise TimeoutError("The assistant did not finish.")
            elif until_done:
                outcome = await page.evaluate(DONE)
                if outcome:
                    return outcome
                if shot_at - start > limit:
                    raise TimeoutError("The conversion did not finish.")
            elif shot_at - start >= seconds:
                return None
            await asyncio.sleep(max(0.0, 0.1 - (time.monotonic() - shot_at)))

    async def act(script, seconds):
        await page.evaluate(script)
        await capture_for(seconds=seconds)

    await page.evaluate("document.querySelector('[data-mode=side]').click()")   # shows the whole drawing as it forms
    await capture_for(seconds=0.8)
    for image in images:
        document = await page.call("DOM.getDocument")
        node = await page.call("DOM.querySelector", nodeId=document["root"]["nodeId"], selector="#file")
        # Setting the files fires the page's own change handler, which starts the conversion.
        await page.call("DOM.setFileInputFiles", nodeId=node["nodeId"], files=[str(Path(image).resolve())])
        await capture_for(seconds=0.4)      # let the page switch to the new image before watching for the end
        outcome = await capture_for(until_done=True)
        status = await page.evaluate("document.getElementById('status').textContent")
        print(f"{Path(image).name}: {outcome}. {status}")
        await capture_for(seconds=hold)

    if tour:
        # A short look at what can be done with the result: compare, select a layer, change a colour.
        await act("document.querySelector('[data-mode=slider]').click()", 1.8)
        await act("document.querySelector('#tree > li:nth-child(2) .name').click()", 1.4)
        await act("document.querySelector('[data-tab=colours]').click()", 1.0)
        await act("(() => { const input = document.querySelector('#swatches input[type=color]'); input.value = '#c9245f'; "
                  "input.dispatchEvent(new Event('change', { bubbles: true })); })()", 2.0)
        await act("document.getElementById('undo').click()", 1.2)
        await act("document.querySelector('[data-tab=layers]').click()", 0.6)

    if requests:
        # Ask the assistant: the request is typed, then the steps and the canvas are filmed as they change.
        await act("document.querySelector('[data-mode=svg]').click()", 0.8)
        await act("document.querySelector('[data-tab=assistant]').click()", 1.0)
        for request in requests:
            for end in range(4, len(request) + 4, 4):          # a few letters at a time, as if typed
                await page.evaluate(f"document.getElementById('request').value = {json.dumps(request[:end])}")
                frames.append([await page.frame(), time.monotonic()])
                await asyncio.sleep(0.04)
            await capture_for(seconds=0.6)
            await page.evaluate("document.getElementById('ask').requestSubmit()")
            await capture_for(seconds=0.5)
            await capture_for(until=IDLE, limit=240)
            answer = await page.evaluate("(document.querySelector('#talk > li:last-child .answer, #talk > li:last-child .problem') || {}).textContent")
            print(f"asked: {request}\n  {answer}")
            await capture_for(seconds=hold + 1.5)

    end = time.monotonic()
    times = [at for _, at in frames] + [end]
    return [(frame, times[i + 1] - times[i]) for i, (frame, _) in enumerate(frames)]


def write_gif(frames, out, width, colors, max_pause=None):
    """Merge repeated frames, shrink, and share one palette so the file stays small."""
    merged = []
    for frame, seconds in frames:
        if merged and merged[-1][0].tobytes() == frame.tobytes():
            merged[-1][1] += seconds
        else:
            merged.append([frame, seconds])
    height = round(merged[0][0].height * width / merged[0][0].width)
    small = [frame.resize((width, height), Image.LANCZOS) for frame, _ in merged]
    # One palette for the whole film: a median cut over frames spread across it, then the flat colours it missed.
    # A small area that changes colour late (one recoloured shape) otherwise gets a grey neighbour.
    picks = small[:: max(1, len(small) // 24)] + small[-40::4] + [small[-1]]
    montage = Image.new("RGB", (width, height * len(picks)))
    for row, frame in enumerate(picks):
        montage.paste(frame, (0, row * height))
    spare = colors // 4
    cut = montage.quantize(colors=colors - spare, method=Image.Quantize.MEDIANCUT).getpalette()[: 3 * (colors - spare)]
    entries = [tuple(cut[i:i + 3]) for i in range(0, len(cut), 3)]
    flat = {}
    for frame in picks:
        for count, colour in frame.getcolors(width * height) or []:
            if count >= 100:
                flat[colour] = max(flat.get(colour, 0), count)
    for colour in sorted(flat, key=flat.get, reverse=True):
        if len(entries) >= colors:
            break
        if min(sum((a - b) ** 2 for a, b in zip(colour, entry)) for entry in entries) > 48:
            entries.append(colour)
    palette = Image.new("P", (1, 1))
    palette.putpalette([channel for entry in entries + entries[:1] * (256 - len(entries)) for channel in entry])
    indexed = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in small]
    durations = [max(20, round(min(seconds, max_pause or seconds) * 1000 / 10) * 10) for _, seconds in merged]
    indexed[0].save(out, save_all=True, append_images=indexed[1:], duration=durations, loop=0, optimize=False, disposal=1)
    return len(indexed), sum(durations) / 1000


async def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("images", nargs="+")
    parser.add_argument("--out", default="docs/demo.gif")
    parser.add_argument("--url", default="http://127.0.0.1:8765/")
    parser.add_argument("--viewport", default="1360x800", help="browser size, WIDTHxHEIGHT")
    parser.add_argument("--width", type=int, default=900, help="GIF width in pixels")
    parser.add_argument("--colors", type=int, default=192)
    parser.add_argument("--hold", type=float, default=2.0, help="seconds to stay on each finished result")
    parser.add_argument("--tour", action="store_true", help="end with a short look at comparing and editing")
    parser.add_argument("--max-pause", type=float, metavar="SECONDS",
                        help="shorten any moment where nothing changes to this long, such as a model loading")
    parser.add_argument("--ask", action="append", default=[], metavar="REQUEST",
                        help="then ask the assistant this (needs Ollama); may be given more than once")
    args = parser.parse_args()

    browser = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not browser:
        raise SystemExit("Chromium is not installed or not on PATH.")
    size = tuple(int(part) for part in args.viewport.split("x"))

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        process = subprocess.Popen(
            [browser, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}", f"--user-data-dir={profile}",
             "--no-first-run", "--hide-scrollbars", f"--window-size={size[0]},{size[1]}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                try:
                    tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json"))
                    break
                except OSError:
                    await asyncio.sleep(0.25)
            else:
                raise SystemExit("Chromium did not start.")
            tab = next(tab for tab in tabs if tab["type"] == "page")
            async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as socket:
                frames = await record(Page(socket), args.url, args.images, size, args.hold, args.tour, args.ask)
        finally:
            process.terminate()
            process.wait(timeout=10)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    count, seconds = write_gif(frames, out, args.width, args.colors, args.max_pause)
    print(f"{out}: {count} frames, {seconds:.1f} s, {out.stat().st_size / 2**20:.2f} MB")


if __name__ == "__main__":
    asyncio.run(main())
