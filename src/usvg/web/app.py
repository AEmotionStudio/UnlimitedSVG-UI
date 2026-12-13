"""Local web page for usvg: upload an image, watch the SVG being drawn, download it.

Binds to 127.0.0.1 only (see cli.cmd_serve). Jobs live in memory and the
oldest are dropped, so this is a single-user tool, not a service.
"""

import io
import json
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from PIL import Image, UnidentifiedImageError

from ..convert import convert
from ..engine import Engine, EngineError
from ..prepare import flatten_alpha
from ..repair import repair_svg
from ..score import GRID, render_png

MAX_UPLOAD = 25 * 2**20
MAX_JOBS = 20
PREVIEW_INTERVAL = 0.25   # seconds between live preview updates
INDEX = Path(__file__).with_name("index.html")


class Job:
    def __init__(self, name, image):
        self.name = Path(name or "image").stem or "image"
        self.image = image
        self.events = []          # small, ordered: attempts, then done or error
        self.preview = None       # latest partial SVG; only the newest is kept
        self.preview_version = 0
        self.result = None
        self.finished = False
        self._last_preview = 0.0

    def on_text(self, text):
        now = time.monotonic()
        if now - self._last_preview < PREVIEW_INTERVAL:
            return
        svg = repair_svg(text)
        if svg:
            self._last_preview = now
            self.preview = svg
            self.preview_version += 1

    def run(self, engine):
        try:
            result = convert(self.image, engine, on_text=self.on_text,
                             on_attempt=lambda attempt: self.events.append({"type": "attempt", **asdict(attempt)}))
            self.result = result
            self.events.append({"type": "done", "grid": GRID, **result.summary()})
        except EngineError as error:
            self.events.append({"type": "error", "message": str(error)})
        except Exception as error:  # report anything else to the page instead of hanging it
            self.events.append({"type": "error", "message": f"Conversion failed: {error}"})
        finally:
            self.finished = True


def create_app(engine_url):
    app = FastAPI(title="usvg", docs_url=None, redoc_url=None, openapi_url=None)
    jobs = OrderedDict()

    def job_or_404(job_id):
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "This conversion is no longer available. Convert the image again.")
        return job

    def finished_result(job_id):
        job = job_or_404(job_id)
        if job.result is None or not job.result.ok:
            raise HTTPException(409, "This conversion has no SVG.")
        return job

    @app.get("/", response_class=HTMLResponse)
    def index():
        return INDEX.read_text(encoding="utf-8")

    @app.get("/api/health")
    def health():
        return {"engine": Engine(engine_url).healthy(), "engine_url": engine_url}

    @app.post("/api/convert")
    async def start(file: UploadFile):
        data = await file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "That file is larger than 25 MB.")
        try:
            image = flatten_alpha(Image.open(io.BytesIO(data)))
            image.load()
        except (UnidentifiedImageError, OSError):
            raise HTTPException(400, "That file is not an image this tool can read. Use PNG, JPEG or WebP.")
        engine = Engine(engine_url)
        if not engine.healthy():
            raise HTTPException(503, "The model server is not running. Start it with: usvg engine")
        job_id = uuid.uuid4().hex
        jobs[job_id] = job = Job(file.filename, image)
        while len(jobs) > MAX_JOBS:
            jobs.popitem(last=False)
        threading.Thread(target=job.run, args=(engine,), daemon=True).start()
        return {"id": job_id, "name": job.name, "width": image.width, "height": image.height}

    @app.get("/api/jobs/{job_id}/events")
    def events(job_id: str):
        job = job_or_404(job_id)

        def stream():
            sent, version = 0, 0
            while True:
                if job.preview_version != version:
                    version = job.preview_version
                    yield f"data: {json.dumps({'type': 'preview', 'svg': job.preview})}\n\n"
                while sent < len(job.events):
                    yield f"data: {json.dumps(job.events[sent])}\n\n"
                    sent += 1
                if job.finished and sent == len(job.events):
                    return
                time.sleep(0.1)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def download(content, media_type, filename, attach):
        headers = {"Cache-Control": "no-store"}
        if attach:
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return Response(content, media_type=media_type, headers=headers)

    @app.get("/api/jobs/{job_id}/result.svg")
    def result_svg(job_id: str, download_file: bool = False):
        job = finished_result(job_id)
        return download(job.result.svg, "image/svg+xml", f"{job.name}.svg", download_file)

    @app.get("/api/jobs/{job_id}/result.png")
    def result_png(job_id: str, width: int = 2048):
        job = finished_result(job_id)
        width = max(16, min(width, 8192))
        return download(render_png(job.result.svg, width), "image/png", f"{job.name}.png", True)

    @app.get("/api/jobs/{job_id}/diff.png")
    def result_diff(job_id: str):
        job = finished_result(job_id)
        buffer = io.BytesIO()
        job.result.score.difference.save(buffer, format="PNG")
        return download(buffer.getvalue(), "image/png", f"{job.name}.diff.png", False)

    return app
