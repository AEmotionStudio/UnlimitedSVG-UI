"""Record the workspace as an animated GIF for the README.

Converts a slide and a logo, then reworks the logo: draws a peak with the pen,
joins it to a bar, moves a point, changes a colour, asks the assistant for
more, and shows the dark theme. Everything is done on the real page with real
mouse and keyboard events, so what the GIF shows is what the page does. The
mouse pointer is drawn in, because a headless browser has none.

Needs Chromium on PATH, Ollama for the assistant, and the app running with an
empty history and its own model server:

    UNLIMITEDSVG_HOME=$(mktemp -d) uv run unlimitedsvg-ui serve --manage-engine
    uv run python scripts/record_demo.py --out docs/demo.gif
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


ROOT = Path(__file__).resolve().parents[1]
SLIDE = ROOT / "bench/images/diagrams/gen_slide_process.png"
LOGO = ROOT / "bench/images/logos/seed_stacked.png"
REQUEST = "Make the orange bar blue and the brand name a little bigger."

DONE = ("(() => { const meta = document.getElementById('status'); "
        "if (meta.classList.contains('error')) return 'failed'; "
        "return !document.getElementById('export-box').hidden && document.querySelector('#holder svg') ? 'done' : ''; })()")
IDLE = "document.getElementById('stop').hidden && !document.getElementById('request').disabled"
# Finds the next "Write as text" button and marks it, so it can be pressed.
MARK_FIX = ("(() => { const button = [...document.querySelectorAll('#text-issues button')]"
            ".find(node => node.textContent === 'Write as text'); if (button) button.dataset.demo = 'fix'; return !!button; })()")
MARK_LEFTOVER = ("(() => { const name = [...document.querySelectorAll('#tree > li > .row .name')]"
                 ".find(node => node.textContent.trim() === 'subtitle'); if (name) name.dataset.demo = 'leftover'; return !!name; })()")
IDLE_EDIT = "!document.querySelector('[data-demo=fix]')"

POINTER = """(() => {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 16 24'); svg.setAttribute('width', 20); svg.setAttribute('height', 30);
  svg.innerHTML = '<path d="M1 1V18L5.2 14.2L8 21L11 19.8L8.2 13.2H14Z" fill="#111" stroke="#fff" stroke-width="1.4"/>';
  Object.assign(svg.style, { position: 'fixed', left: 0, top: 0, zIndex: 99999, pointerEvents: 'none' });
  document.body.append(svg);
  window.demoPointer = (x, y) => { svg.style.transform = `translate(${x - 1}px, ${y - 1}px)`; };
})()"""


class Film:
    """Drives the page like a person would, keeping a picture of every step."""

    def __init__(self, page):
        self.page, self.frames, self.at = page, [], (720, 420)

    async def shoot(self):
        at = time.monotonic()
        self.frames.append((await self.page.frame(), at))

    async def watch(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await self.shoot()
            await asyncio.sleep(0.08)

    async def until(self, expression, limit=240):
        """Film until the expression is true; returns its value."""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            await self.shoot()
            value = await self.page.evaluate(expression)
            if value:
                return value
            await asyncio.sleep(0.08)
        raise TimeoutError(expression)

    async def mouse(self, kind, modifiers=0, held=False):
        x, y = self.at
        pressed = kind != "mouseMoved"
        await self.page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, modifiers=modifiers,
                             button="left" if pressed or held else "none", buttons=1 if held or kind == "mousePressed" else 0,
                             clickCount=1 if pressed else 0)

    async def move(self, to, held=False):
        """Glide to a place on the screen, starting and ending gently."""
        (x0, y0), (x1, y1) = self.at, to
        steps = max(4, min(10, round(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 / 45)))
        for step in range(1, steps + 1):
            part = step / steps
            part = part * part * (3 - 2 * part)
            self.at = (x0 + (x1 - x0) * part, y0 + (y1 - y0) * part)
            await self.page.evaluate(f"demoPointer({self.at[0]}, {self.at[1]})")
            await self.mouse("mouseMoved", held=held)
            await self.shoot()

    async def click(self, to, shift=False):
        await self.move(to)
        modifiers = 8 if shift else 0
        await self.mouse("mousePressed", modifiers)
        await self.mouse("mouseReleased", modifiers)
        await self.watch(0.35)

    async def drag(self, start, to):
        await self.move(start)
        await self.mouse("mousePressed")
        await self.move(to, held=True)
        await self.mouse("mouseReleased")
        await self.watch(0.5)

    async def middle(self, selector):
        """The middle of an element, on the screen."""
        place = await self.page.evaluate(
            f"(() => {{ const node = document.querySelector({json.dumps(selector)}); if (!node || node.disabled) return null; "
            "const r = node.getBoundingClientRect(); return r.width ? [r.x + r.width / 2, r.y + r.height / 2] : null; })()")
        if not place:
            raise RuntimeError(f"{selector} is not on the page, or is disabled.")
        return tuple(place)

    async def press(self, selector, shift=False):
        await self.click(await self.middle(selector), shift)

    async def sheet(self, x, y):
        """Where a point of the drawing is on the screen."""
        return tuple(await self.page.evaluate(
            "(() => { const m = document.querySelector('#holder svg').getScreenCTM(); "
            f"return [m.a * {x} + m.e, m.d * {y} + m.f]; }})()"))

    async def type(self, text, step):
        for start in range(0, len(text), step):
            await self.page.call("Input.insertText", text=text[start:start + step])
            await self.shoot()

    async def key(self, name, code):
        for kind in ("keyDown", "keyUp"):
            await self.page.call("Input.dispatchKeyEvent", type=kind, key=name, windowsVirtualKeyCode=code)

    async def convert(self, image):
        await self.move(await self.middle("#add"))
        document = await self.page.call("DOM.getDocument")
        node = await self.page.call("DOM.querySelector", nodeId=document["root"]["nodeId"], selector="#file")
        # Setting the files fires the page's own change handler, which starts the conversion.
        await self.page.call("DOM.setFileInputFiles", nodeId=node["nodeId"], files=[str(image)])
        await self.watch(0.5)           # let the page switch to the new image before watching for the end
        outcome = await self.until(DONE)
        print(f"{image.name}: {outcome}. {await self.page.evaluate('document.getElementById(`status`).textContent')}")
        if outcome != "done":
            raise SystemExit("The conversion failed.")


async def record(page, url, size, request):
    """Returns [(frame, seconds shown)]."""
    width, height = size
    for domain in ("Page", "Runtime", "DOM"):
        await page.call(f"{domain}.enable")
    await page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
    await page.call("Page.navigate", url=url)
    await asyncio.sleep(2)
    await page.evaluate(POINTER)
    film = Film(page)
    await film.move((700, 420))

    # A slide, drawn beside its image as the model writes it, then compared with the slider.
    await film.press("[data-mode=side]")
    await film.convert(SLIDE)
    await film.watch(1.4)
    await film.press("[data-mode=slider]")
    x, y = await film.middle("#divider")
    await film.drag((x, y), (x - 170, y))
    await film.drag((x - 170, y), (x + 170, y))

    # A logo to rework.
    await film.press("[data-mode=side]")
    await film.convert(LOGO)
    await film.watch(1.2)
    await film.press("[data-mode=svg]")

    # Words the model drew as shapes, if it did this time: have them written as text.
    fixed = False
    for _ in range(4):
        if not await page.evaluate(MARK_FIX):
            break
        await film.press("[data-demo=fix]")
        await film.until(IDLE_EDIT, limit=30)
        await film.watch(0.8)
        fixed = True
    # Shapes of the old letters can be left over in their layer: delete it.
    if fixed and await page.evaluate(MARK_LEFTOVER):
        await film.press("[data-demo=leftover]")
        await film.watch(0.4)
        await film.press("#delete")
        await film.watch(0.8)

    # Draw a peak with the pen and join it to the red bar.
    await film.press("#pen")
    for x, y in ((432, 215), (512, 110), (592, 215), (432, 215)):
        await film.click(await film.sheet(x, y))
    await film.watch(0.5)
    await film.click(await film.sheet(372, 240), shift=True)
    await film.press("[data-combine=unite]")
    await film.watch(0.8)

    # Pull the top point up.
    await film.press("#edit-points")
    await film.drag(await film.sheet(512, 110), await film.sheet(512, 60))
    await film.press("#point-done")

    # Change a colour by its value.
    await film.press("[data-tab=colours]")
    await page.evaluate("(() => { const box = [...document.querySelectorAll('#swatches input[type=text]')]"
                        ".find(input => input.value === '#f13f40'); box.dataset.demo = 1; })()")
    await film.press("#swatches input[data-demo]")
    await page.evaluate("document.querySelector('#swatches input[data-demo]').select()")
    await film.type("#7c3aed", 2)
    await film.key("Enter", 13)
    await page.evaluate("document.activeElement.blur()")
    await film.key("Escape", 27)
    await film.watch(1.2)

    if request:
        # Ask the assistant: the steps and the canvas are filmed as they change.
        await film.press("[data-tab=assistant]")
        await film.press("#request")
        await film.type(request, 4)
        await film.watch(0.4)
        await film.press("#ask button[type=submit], #ask button.primary")
        await film.until(IDLE)
        print(f"asked: {request}\n  " + str(await page.evaluate(
            "(document.querySelector('#talk > li:last-child .answer, #talk > li:last-child .problem') || {}).textContent")))
        await film.watch(1.8)

    await page.evaluate("document.activeElement.blur()")
    await film.key("Escape", 27)
    await film.press("#theme")
    await film.watch(2.5)

    times = [at for _, at in film.frames] + [time.monotonic()]
    return [(frame, times[i + 1] - times[i]) for i, (frame, _) in enumerate(film.frames)]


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
    parser.add_argument("--out", default="docs/demo.gif")
    parser.add_argument("--url", default="http://127.0.0.1:8765/")
    parser.add_argument("--viewport", default="1560x900", help="browser size, WIDTHxHEIGHT")
    parser.add_argument("--width", type=int, default=1000, help="GIF width in pixels")
    parser.add_argument("--colors", type=int, default=192)
    parser.add_argument("--max-pause", type=float, default=1.5, metavar="SECONDS",
                        help="shorten any moment where nothing changes to this long, such as a model loading")
    parser.add_argument("--ask", default=REQUEST, metavar="REQUEST", help="what to ask the assistant; empty to leave it out")
    args = parser.parse_args()

    browser = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not browser:
        raise SystemExit("Chromium is not installed or not on PATH.")
    with urllib.request.urlopen(args.url.rstrip("/") + "/api/health") as answer:
        if not json.load(answer)["engine"]:
            raise SystemExit("The conversion model is not loaded, and the film would open on a minute of waiting. "
                             "Restart the app, wait until it says the model is ready, then run this again.")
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
                frames = await record(Page(socket), args.url, size, args.ask)
        finally:
            process.terminate()
            process.wait(timeout=10)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    count, seconds = write_gif(frames, out, args.width, args.colors, args.max_pause)
    print(f"{out}: {count} frames, {seconds:.1f} s, {out.stat().st_size / 2**20:.2f} MB")


if __name__ == "__main__":
    asyncio.run(main())
