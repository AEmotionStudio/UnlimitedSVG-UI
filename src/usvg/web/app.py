"""The usvg workspace: convert images, compare, pick between attempts, edit, export.

Binds to 127.0.0.1 only (see cli.cmd_serve). Single user: one worker converts
queued images in turn, because the model server takes one request at a time.
Conversions are kept on disk by store.Store. Edits go through ops.Document, so
the page, and later an agent, change a document the same way.
"""

import io
import json
import queue
import threading
import time
import zipfile
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError

from ..clean import clean as clean_svg
from ..convert import TEMPERATURES, acceptable, pick_best, rank, run_attempt, warnings_for
from ..engine import Engine, EngineError
from ..ops import Document, History, OperationError
from ..prepare import flatten_alpha
from ..repair import repair_svg
from ..score import GRID, compare, render_png
from ..store import BUSY, Store

MAX_UPLOAD = 25 * 2**20
MAX_FILES = 20            # images accepted in one upload
PREVIEW_INTERVAL = 0.12   # seconds between live preview updates
CODE_TAIL = 6000          # characters of source sent with each preview
STATIC = Path(__file__).with_name("static")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


class Hub:
    """Sends events to every open page. A slow page loses previews, never anything else."""

    def __init__(self):
        self._subscribers = set()
        self._lock = threading.Lock()

    def subscribe(self):
        box = queue.Queue(maxsize=400)
        with self._lock:
            self._subscribers.add(box)
        return box

    def unsubscribe(self, box):
        with self._lock:
            self._subscribers.discard(box)

    def publish(self, event):
        with self._lock:
            subscribers = list(self._subscribers)
        for box in subscribers:
            try:
                if event["type"] == "preview" and box.qsize() > 20:
                    continue
                box.put_nowait(event)
            except queue.Full:
                pass


class Live:
    """What is known about the attempt being generated right now, for one conversion."""

    def __init__(self, job_id, hub, attempt_number):
        self.job_id, self.hub, self.attempt_number = job_id, hub, attempt_number
        self.preview = None       # latest partial SVG; only the newest is kept
        self.code = ""            # tail of the source text behind that preview
        self.code_cut = False     # whether the tail leaves out earlier text
        self.tokens = 0           # rough count of tokens written so far
        self.started = time.time()
        self.cancel = False
        self._last_preview = 0.0

    def on_text(self, text):
        self.tokens += 8          # convert calls this every 8 pieces of output
        now = time.monotonic()
        if now - self._last_preview < PREVIEW_INTERVAL:
            return
        svg = repair_svg(text)
        if svg:
            self._last_preview = now
            self.preview, self.code, self.code_cut = svg, text[-CODE_TAIL:], len(text) > CODE_TAIL
            self.hub.publish({"type": "preview", **self.snapshot()})

    def snapshot(self):
        return {"job": self.job_id, "svg": self.preview, "code": self.code, "code_cut": self.code_cut,
                "tokens": self.tokens, "attempt": self.attempt_number, "started": self.started}


class Workspace:
    def __init__(self, store, make_engine):
        self.store, self.make_engine = store, make_engine
        self.hub = Hub()
        self.live = {}                    # job id -> Live, while that job is generating
        self.cancelled = set()            # job ids cancelled while still waiting in the queue
        self.tasks = queue.Queue()
        self._locks = {}
        self._locks_guard = threading.Lock()
        for meta in store.list():         # anything left mid-run by a previous process
            if meta["state"] in BUSY:
                store.update(meta["id"], state="done" if meta["chosen"] is not None else "failed",
                             message="usvg was stopped before this conversion finished.")
        threading.Thread(target=self._work, daemon=True, name="usvg-worker").start()

    def lock(self, job_id):
        with self._locks_guard:
            return self._locks.setdefault(job_id, threading.Lock())

    def announce(self, job_id, kind="job"):
        try:
            self.hub.publish({"type": kind, "job": job_id, "meta": self.store.meta(job_id)})
        except KeyError:
            pass

    # ---- the worker -------------------------------------------------------

    def _work(self):
        while True:
            kind, job_id, temperature = self.tasks.get()
            try:
                if job_id in self.cancelled:
                    self.cancelled.discard(job_id)
                    meta = self.store.meta(job_id)
                    self.store.update(job_id, state="done" if meta["chosen"] is not None else "cancelled",
                                      message="Cancelled before it started.")
                else:
                    self._run(job_id, TEMPERATURES if kind == "convert" else (temperature,), retry=kind == "retry")
            except KeyError:
                pass                      # deleted while waiting
            except Exception as error:    # report anything to the page instead of stopping the worker
                try:
                    self.store.update(job_id, state="failed", message=f"Conversion failed: {error}")
                except KeyError:
                    pass
            finally:
                self.live.pop(job_id, None)
                self.announce(job_id)

    def _run(self, job_id, temperatures, retry):
        store = self.store
        image = store.image(job_id)
        meta = store.update(job_id, state="running", message=None)
        self.announce(job_id)
        engine = self.make_engine()
        stopped = False
        for temperature in temperatures:
            live = self.live[job_id] = Live(job_id, self.hub, len(meta["attempts"]) + 1)
            try:
                attempt = run_attempt(engine, image, temperature, on_text=live.on_text,
                                      should_stop=lambda: live.cancel)
            except EngineError as error:
                store.update(job_id, state="done" if meta["chosen"] is not None else "failed", message=str(error))
                return
            if attempt.status == "cancelled":
                stopped = True
                break
            if attempt.svg is not None:
                store.write(job_id, f"attempt-{len(meta['attempts'])}.svg", attempt.svg)
            last = acceptable(attempt) or temperature == temperatures[-1]
            # "finishing" tells the page that no further attempt is coming while the result is scored.
            meta = store.update(job_id, attempts=meta["attempts"] + [attempt.summary()],
                                state="finishing" if last else "running")
            self.hub.publish({"type": "attempt", "job": job_id, "meta": meta})
            if last:
                break

        best = pick_best(meta["attempts"])
        if best is None:
            store.update(job_id, state="cancelled" if stopped else "failed",
                         message="Cancelled." if stopped else "The model did not produce a usable SVG in any attempt.")
            return
        # After "Try again", keep the result in use (and any edits to it) unless the new attempt beats it.
        key = lambda attempt: rank(attempt["status"], attempt["flagged"], attempt["ssim"])
        latest, current = meta["attempts"][-1], meta["chosen"]
        if not retry or current is None:
            self.choose(job_id, best)
        elif not stopped and latest["ssim"] is not None and key(latest) < key(meta["attempts"][current]):
            self.choose(job_id, len(meta["attempts"]) - 1)
        store.update(job_id, state="done", message="Cancelled; kept the earlier attempts." if stopped else None)

    # ---- results and documents -------------------------------------------

    def choose(self, job_id, index):
        """Make one attempt the result. Any edits to the previous result are dropped."""
        store = self.store
        meta = store.meta(job_id)
        svg = store.read(job_id, f"attempt-{index}.svg") if 0 <= index < len(meta["attempts"]) else None
        if svg is None:
            raise HTTPException(409, "That attempt produced no SVG.")
        attempt = meta["attempts"][index]
        cleaned, notes = clean_svg(svg)
        score = compare(cleaned, store.image(job_id))
        with self.lock(job_id):
            store.write(job_id, "result.svg", cleaned)
            store.write(job_id, "doc.svg", Document(cleaned).to_svg())
            store.remove(job_id, "history.json")
            store.update(job_id, chosen=index, ssim=score.ssim, flagged_cells=score.flagged, notes=notes,
                         warnings=warnings_for(attempt["status"], score.ssim, len(score.flagged)), edited=False)

    def open(self, job_id):
        """(Document, History) for a conversion that has a result. Call with the job's lock held."""
        text = self.store.read(job_id, "doc.svg")
        if text is None:
            raise HTTPException(409, "This conversion has no SVG.")
        history = self.store.read(job_id, "history.json")
        return Document(text), History(json.loads(history) if history else None)

    def save(self, job_id, document, history):
        self.store.write(job_id, "doc.svg", document.to_svg())
        self.store.write(job_id, "history.json", json.dumps(history.data()))
        self.store.update(job_id, edited=bool(history.undo_stack))

    def describe(self, document, history):
        return {"svg": document.to_svg(), "outline": document.outline(), "colours": document.colours(),
                "texts": document.texts(),
                "undo": history.undo_stack[-1]["label"] if history.undo_stack else None,
                "redo": history.redo_stack[-1]["label"] if history.redo_stack else None,
                "created": document.created}

    def export_svg(self, job_id):
        with self.lock(job_id):
            return self.open(job_id)[0].to_svg(export=True)


def _read_image(data):
    try:
        image = flatten_alpha(Image.open(io.BytesIO(data)))
        image.load()
        return image
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def create_app(engine_url, store=None, make_engine=None):
    app = FastAPI(title="usvg", docs_url=None, redoc_url=None, openapi_url=None)
    make_engine = make_engine or (lambda: Engine(engine_url))
    space = Workspace(store or Store(), make_engine)
    store = space.store
    app.state.workspace = space

    @app.middleware("http")
    async def harden(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def meta_or_404(job_id):
        try:
            return store.meta(job_id)
        except KeyError:
            raise HTTPException(404, "This conversion no longer exists.")

    def finished(job_id):
        meta = meta_or_404(job_id)
        if meta["chosen"] is None:
            raise HTTPException(409, "This conversion has no SVG.")
        return meta

    def idle(job_id):
        meta = meta_or_404(job_id)
        if meta["state"] in BUSY:
            raise HTTPException(409, "This conversion is still running. Cancel it or wait for it to finish.")
        return meta

    def download(content, media_type, filename=None):
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'} if filename else {}
        return Response(content, media_type=media_type, headers=headers)

    def safe_name(name):
        return "".join(c if c.isalnum() or c in "-_. " else "_" for c in name)[:80] or "image"

    # ---- page -------------------------------------------------------------

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/health")
    def health():
        return {"engine": make_engine().healthy(), "engine_url": engine_url, "grid": GRID,
                "temperatures": list(TEMPERATURES)}

    @app.get("/api/events")
    def events():
        box = space.hub.subscribe()

        def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        yield f"data: {json.dumps(box.get(timeout=10))}\n\n"
                    except queue.Empty:
                        yield ": keep-alive\n\n"
            finally:
                space.hub.unsubscribe(box)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    # ---- conversions ------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs():
        return store.list()

    @app.post("/api/jobs")
    async def add_jobs(files: list[UploadFile]):
        if len(files) > MAX_FILES:
            raise HTTPException(413, f"Add at most {MAX_FILES} images at a time.")
        if not make_engine().healthy():
            raise HTTPException(503, "The model server is not running. Start it with: usvg engine")
        added, refused = [], []
        for file in files:
            data = await file.read(MAX_UPLOAD + 1)
            image = _read_image(data) if len(data) <= MAX_UPLOAD else None
            if image is None:
                refused.append(file.filename or "file")
                continue
            meta = store.create(file.filename, image)
            added.append(meta)
            space.tasks.put(("convert", meta["id"], None))
        if not added:
            raise HTTPException(400, "None of those files is an image this tool can read. "
                                     "Use PNG, JPEG or WebP, up to 25 MB.")
        for removed in store.prune(keep={meta["id"] for meta in added}):
            space.hub.publish({"type": "deleted", "job": removed})
        for meta in added:
            space.announce(meta["id"])
        return {"added": added, "refused": refused}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        meta = meta_or_404(job_id)
        live = space.live.get(job_id)
        return {"meta": meta, "live": live.snapshot() if live else None}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str):
        idle(job_id)
        store.delete(job_id)
        space.hub.publish({"type": "deleted", "job": job_id})
        return {"deleted": job_id}

    @app.delete("/api/jobs")
    def clear_jobs():
        deleted = []
        for meta in store.list():
            if meta["state"] not in BUSY:
                store.delete(meta["id"])
                deleted.append(meta["id"])
                space.hub.publish({"type": "deleted", "job": meta["id"]})
        return {"deleted": deleted}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        meta = meta_or_404(job_id)
        live = space.live.get(job_id)
        if live:
            live.cancel = True
        elif meta["state"] == "queued":
            space.cancelled.add(job_id)
        elif meta["state"] != "running":
            raise HTTPException(409, "This conversion is not running.")
        return {"cancelling": job_id}

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str, payload: dict = Body(default={})):
        meta = idle(job_id)
        temperature = payload.get("temperature", 0.5)
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 1.5:
            raise HTTPException(400, "Temperature must be between 0 and 1.5.")
        if not make_engine().healthy():
            raise HTTPException(503, "The model server is not running. Start it with: usvg engine")
        store.update(job_id, state="queued", message=None)
        space.tasks.put(("retry", job_id, float(temperature)))
        space.announce(job_id)
        return {"queued": job_id, "attempt": len(meta["attempts"]) + 1}

    @app.post("/api/jobs/{job_id}/choose")
    def choose(job_id: str, payload: dict = Body(...)):
        idle(job_id)
        index = payload.get("attempt")
        if isinstance(index, bool) or not isinstance(index, int):
            raise HTTPException(400, "Say which attempt to use.")
        space.choose(job_id, index)
        space.announce(job_id, "document")
        return store.meta(job_id)

    # ---- pictures ---------------------------------------------------------

    @app.get("/api/jobs/{job_id}/input.png")
    def input_png(job_id: str):
        meta_or_404(job_id)
        return FileResponse(store.path(job_id, "input.png"), media_type="image/png")

    @app.get("/api/jobs/{job_id}/thumb.png")
    def thumb_png(job_id: str):
        meta_or_404(job_id)
        return FileResponse(store.path(job_id, "thumb.png"), media_type="image/png")

    def attempt_svg_or_404(job_id, number):
        meta_or_404(job_id)
        svg = store.read(job_id, f"attempt-{number}.svg") if number >= 0 else None
        if svg is None:
            raise HTTPException(404, "That attempt produced no SVG.")
        return svg

    @app.get("/api/jobs/{job_id}/attempts/{number}.png")
    def attempt_png(job_id: str, number: int, width: int = 240):
        return download(render_png(attempt_svg_or_404(job_id, number), max(16, min(width, 2048))), "image/png")

    @app.get("/api/jobs/{job_id}/attempts/{number}.svg")
    def attempt_svg(job_id: str, number: int):
        return download(attempt_svg_or_404(job_id, number), "image/svg+xml")

    @app.get("/api/jobs/{job_id}/result.svg")
    def result_svg(job_id: str, download_file: bool = False):
        meta = finished(job_id)
        return download(space.export_svg(job_id), "image/svg+xml",
                        f"{safe_name(meta['name'])}.svg" if download_file else None)

    @app.get("/api/jobs/{job_id}/result.png")
    def result_png(job_id: str, width: int = 2048, download_file: bool = True):
        meta = finished(job_id)
        return download(render_png(space.export_svg(job_id), max(16, min(width, 8192))), "image/png",
                        f"{safe_name(meta['name'])}.png" if download_file else None)

    @app.get("/api/jobs/{job_id}/diff.png")
    def result_diff(job_id: str):
        finished(job_id)
        buffer = io.BytesIO()
        compare(space.export_svg(job_id), store.image(job_id)).difference.save(buffer, format="PNG")
        return download(buffer.getvalue(), "image/png")

    @app.get("/api/export.zip")
    def export_zip(ids: str = ""):
        wanted = [part for part in ids.split(",") if part]
        metas = [meta for meta in store.list() if meta["chosen"] is not None and (not wanted or meta["id"] in wanted)]
        if not metas:
            raise HTTPException(404, "There are no finished conversions to export.")
        buffer, used = io.BytesIO(), set()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for meta in reversed(metas):
                name, number = safe_name(meta["name"]), 2
                while name.lower() in used:
                    name = f"{safe_name(meta['name'])}-{number}"
                    number += 1
                used.add(name.lower())
                archive.writestr(f"{name}.svg", space.export_svg(meta["id"]))
        return download(buffer.getvalue(), "application/zip", "usvg-export.zip")

    # ---- editing ----------------------------------------------------------

    @app.get("/api/jobs/{job_id}/document")
    def get_document(job_id: str):
        finished(job_id)
        with space.lock(job_id):
            return space.describe(*space.open(job_id))

    def edit(job_id, change):
        finished(job_id)
        idle(job_id)
        with space.lock(job_id):
            document, history = space.open(job_id)
            try:
                change(document, history)
            except OperationError as error:
                raise HTTPException(400, str(error))
            space.save(job_id, document, history)
            described = space.describe(document, history)
        space.announce(job_id, "document")
        return described

    @app.post("/api/jobs/{job_id}/ops")
    def apply_operations(job_id: str, payload: dict = Body(...)):
        operations = payload.get("ops")
        if not isinstance(operations, list) or not operations or len(operations) > 500:
            raise HTTPException(400, "Send between 1 and 500 operations.")
        label = str(payload.get("label") or "Edit")[:80]
        return edit(job_id, lambda document, history: history.apply(document, operations, label))

    @app.post("/api/jobs/{job_id}/undo")
    def undo(job_id: str):
        return edit(job_id, lambda document, history: history.undo(document))

    @app.post("/api/jobs/{job_id}/redo")
    def redo(job_id: str):
        return edit(job_id, lambda document, history: history.redo(document))

    @app.post("/api/jobs/{job_id}/check")
    def check(job_id: str):
        """Compare the document as it is now with the image, and record the outcome."""
        meta = finished(job_id)
        score = compare(space.export_svg(job_id), store.image(job_id))
        status = meta["attempts"][meta["chosen"]]["status"]
        store.update(job_id, ssim=score.ssim, flagged_cells=score.flagged,
                     warnings=warnings_for(status, score.ssim, len(score.flagged)))
        space.announce(job_id)
        return store.meta(job_id)

    return app
