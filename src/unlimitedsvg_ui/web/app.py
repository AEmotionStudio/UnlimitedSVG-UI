"""The UnlimitedSVG-UI workspace: convert images, compare, pick between attempts, edit, export.

Binds to 127.0.0.1 only (see cli.cmd_serve). Single user: one worker converts
queued images in turn, because the model server takes one request at a time.
Conversions are kept on disk by store.Store. Edits go through ops.Document, so
the page, and later an agent, change a document the same way.
"""

import contextlib
import io
import json
import logging
import queue
import threading
import time
import zipfile
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError

from .. import agent, comfy, export, palette, region, textcheck, textfix, tools
from ..clean import clean as clean_svg
from ..convert import TEMPERATURES, acceptable, pick_best, rank, run_attempt, warnings_for
from ..engine import Engine, EngineError
from ..gpu import Card, CardError, total_mib
from ..ops import Document, History, OperationError
from ..prepare import flatten_alpha
from ..repair import repair_svg
from ..score import GRID, compare, render_png
from ..store import BUSY, Store

log = logging.getLogger(__name__)

MAX_UPLOAD = 25 * 2**20
MAX_FILES = 20            # images accepted in one upload
STUDY_VERSION = 1        # raise when cleaning, scoring or the text check changes, so kept attempts are worked out again
MAX_PROMPT = 1000         # characters in a text-to-SVG description
DRAW_SIZE = 1024          # ComfyUI draws a square this many pixels across, when its workflow asks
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
        self.closing = False

    def close(self):
        """End every page's event stream: the web server waits for open connections before it stops."""
        self.closing = True
        self.publish({"type": "closing"})       # wakes the streams that are waiting for an event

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

    def __init__(self, job_id, hub, attempt_number, quiet=False):
        self.job_id, self.hub, self.attempt_number = job_id, hub, attempt_number
        self.quiet = quiet        # count tokens only: a redraw's preview would show the crop, not the sheet
        self.preview = None       # latest partial SVG; only the newest is kept
        self.code = ""            # tail of the source text behind that preview
        self.code_cut = False     # whether the tail leaves out earlier text
        self.tokens = 0           # rough count of tokens written so far
        self.started = time.time()
        self.cancel = False
        self._last_preview = 0.0

    def on_text(self, text):
        self.tokens += 8          # convert calls this every 8 pieces of output
        if self.quiet:
            return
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
    def __init__(self, store, make_engine, card=None, ollama=None, comfyui=None):
        self.store, self.make_engine = store, make_engine
        self.comfy = comfyui or comfy.ComfyUI()
        self.hub = Hub()
        self.ollama = ollama or agent.Ollama()
        self.card = card or Card(lambda: make_engine().healthy())
        self.card.unload, self.card.on_change = self.ollama.unload, self.announce_card
        self.card.loaded = self.ollama.loaded
        self.assisting = None             # {"job", "stop"} while the assistant is working
        self._assist_guard = threading.Lock()
        self.live = {}                    # job id -> Live, while that job is generating
        self.cancelled = set()            # job ids cancelled while still waiting in the queue
        self.selection = {}               # job id -> uids selected in the page, for tools that ask
        self.tasks = queue.Queue()
        self._locks = {}
        self._locks_guard = threading.Lock()
        for meta in store.list():         # anything left mid-run by a previous process
            if meta["state"] in BUSY:
                store.update(meta["id"], state="done" if meta["chosen"] is not None else "failed",
                             message="UnlimitedSVG-UI was stopped before this conversion finished.", redrawing=None, redraw_step=None, drawing=None)
        threading.Thread(target=self._work, daemon=True, name="unlimitedsvg-ui-worker").start()

    def lock(self, job_id):
        with self._locks_guard:
            return self._locks.setdefault(job_id, threading.Lock())

    def announce_card(self):
        self.hub.publish({"type": "card", "card": self.card.status()})

    def announce(self, job_id, kind="job"):
        try:
            self.hub.publish({"type": kind, "job": job_id, "meta": self.store.meta(job_id)})
        except KeyError:
            pass

    # ---- the worker -------------------------------------------------------

    def _work(self):
        while True:
            kind, job_id, detail = self.tasks.get()   # detail: a temperature, or the area to redraw
            try:
                if job_id in self.cancelled:
                    self.cancelled.discard(job_id)
                    meta = self.store.meta(job_id)
                    self.store.update(job_id, state="done" if meta["chosen"] is not None else "cancelled",
                                      message="Cancelled before it started.", redrawing=None, redraw_step=None, drawing=None)
                else:
                    def waiting(text, job_id=job_id):
                        self.store.update(job_id, message=text)
                        self.announce(job_id)
                    if kind == "draw":
                        with self.card.drawing(self.comfy.free, waiting):
                            drawn = self._draw(job_id, detail)
                        if not drawn:
                            continue
                    with self.card.conversion(waiting):       # waits for the assistant, loads the model if needed
                        if kind == "redraw":
                            self._redraw(job_id, detail)
                        else:
                            self._run(job_id, (detail,) if kind == "retry" else TEMPERATURES, retry=kind == "retry")
            except KeyError:
                pass                      # deleted while waiting
            except comfy.ComfyError as error:
                with contextlib.suppress(KeyError):
                    self.store.update(job_id, state="failed", drawing=None, message=str(error))
            except CardError as error:
                with contextlib.suppress(KeyError):
                    meta = self.store.meta(job_id)
                    self.store.update(job_id, state="done" if meta["chosen"] is not None else "failed",
                                      message=str(error), redrawing=None, redraw_step=None, drawing=None)
            except Exception as error:    # report anything to the page instead of stopping the worker
                try:
                    if kind == "redraw":      # the result is still there; only the redraw failed
                        self.store.update(job_id, state="done", redrawing=None, redraw_step=None, message=f"Redrawing failed: {error}")
                    else:
                        self.store.update(job_id, state="failed", drawing=None, message=f"Conversion failed: {error}")
                except KeyError:
                    pass
            finally:
                self.live.pop(job_id, None)
                self.announce(job_id)

    def _draw(self, job_id, detail):
        """Have ComfyUI draw the picture for a text-to-SVG job and put it in as the job's image.
        Returns False if it was cancelled."""
        store = self.store
        store.update(job_id, state="running", message="ComfyUI is drawing the picture.")
        self.announce(job_id)
        live = self.live[job_id] = Live(job_id, self.hub, None, quiet=True)
        picture = self.comfy.draw(comfy.load_workflow(), comfy.describe(detail["prompt"], detail["flat"]),
                                  width=DRAW_SIZE, height=DRAW_SIZE, should_stop=lambda: live.cancel)
        self.live.pop(job_id, None)
        if picture is None:
            store.update(job_id, state="cancelled", drawing=None, message="Cancelled while ComfyUI was drawing.")
            return False
        store.replace_image(job_id, flatten_alpha(picture))
        store.update(job_id, drawing=None, message=None)
        return True

    def draw_status(self):
        """Whether text-to-SVG can be offered: {"configured", "ready", "problem"}. Not configured means no
        workflow file, and then the page does not offer it at all."""
        configured = comfy.workflow_path().is_file()
        try:
            comfy.load_workflow()
        except comfy.ComfyError as error:
            return {"configured": configured, "ready": False, "problem": str(error)}
        if not self.comfy.healthy():
            return {"configured": True, "ready": False,
                    "problem": f"ComfyUI is not answering at {self.comfy.url}. Start it to draw from a description."}
        return {"configured": True, "ready": True, "problem": None}

    def add_drawing(self, prompt, flat=True):
        """Queue a text-to-SVG job: ComfyUI draws the picture, then it is converted. Returns its record."""
        prompt = " ".join(str(prompt or "").split())
        if not prompt:
            raise HTTPException(400, "Describe the picture to draw.")
        if len(prompt) > MAX_PROMPT:
            raise HTTPException(400, f"Keep the description under {MAX_PROMPT} characters.")
        if not self.card.can_convert():
            raise HTTPException(503, "The model server is not running. Start it with: unlimitedsvg-ui engine")
        status = self.draw_status()
        if not status["ready"]:
            raise HTTPException(503, status["problem"])
        meta = self.store.create(prompt[:60], Image.new("RGB", (DRAW_SIZE, DRAW_SIZE), "white"))
        meta = self.store.update(meta["id"], drawing={"prompt": prompt, "flat": bool(flat)})
        self.tasks.put(("draw", meta["id"], {"prompt": prompt, "flat": bool(flat)}))
        for removed in self.store.prune(keep={meta["id"]}):
            self.hub.publish({"type": "deleted", "job": removed})
        self.announce(meta["id"])
        return meta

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
        self.study_others(job_id)

    def queue_redraw(self, job_id, areas):
        """Queue redrawing areas of a finished result, one after another. Returns the areas, checked."""
        self.finished(job_id)
        self.idle(job_id)
        try:
            areas = [region.check_area(area) for area in areas]
        except ValueError as error:
            raise HTTPException(400, str(error))
        if not areas:
            raise HTTPException(400, "There is no area to redraw.")
        if not self.card.can_convert():
            raise HTTPException(503, "The model server is not running. Start it with: unlimitedsvg-ui engine")
        self.store.update(job_id, state="queued", message=None, redrawing=list(areas[0]), redraw_step=[1, len(areas)])
        self.tasks.put(("redraw", job_id, areas))
        self.announce(job_id)
        return areas

    def _redraw(self, job_id, areas):
        """Redraw each area in turn. Each one kept is its own undo step."""
        store = self.store
        image = store.image(job_id)
        live = self.live[job_id] = Live(job_id, self.hub, None, quiet=True)
        outcomes = []
        for number, area in enumerate(areas, 1):
            store.update(job_id, state="running", redrawing=list(area), redraw_step=[number, len(areas)], message=None)
            self.announce(job_id)
            outcome, text = self._redraw_area(job_id, image, area, live)
            outcomes.append(outcome)
            if outcome == "kept":
                self.announce(job_id, "document")      # the page shows each area as it is done
            if outcome in ("cancelled", "failed"):
                break
        self.check(job_id)                # the differing areas, measured again
        if len(areas) == 1:
            message = text
        else:
            kept = outcomes.count("kept")
            message = (f"Redrew {kept} of {len(areas)} areas"
                       + (f"; {outcomes.count('same')} matched the image no better and were left" if outcomes.count("same") else "")
                       + ("; then it was cancelled" if "cancelled" in outcomes else "")
                       + (f"; then it stopped: {text}" if "failed" in outcomes else "")
                       + (". Each redrawn area is one undo step." if kept else "."))
        store.update(job_id, state="done", redrawing=None, redraw_step=None, message=message)
        self.announce(job_id, "document")

    def _redraw_area(self, job_id, image, area, live):
        """Convert the crop around one area and splice the best redraw in, if it beats what is there.
        Returns (outcome, sentence): outcome is kept, same, cancelled or failed."""
        store = self.store
        with self.lock(job_id):
            current = self.open(job_id)[0].to_svg()
        asked, area = area, region.fit_area(Document(current), area)
        widened = any(abs(a - b) > 1e-3 for a, b in zip(asked, area))
        if widened:                       # show the area actually being redrawn
            store.update(job_id, redrawing=list(area))
            self.announce(job_id)
        try:
            lines = self.image_text(job_id)
        except Exception as error:        # no OCR: judge by the picture alone
            log.warning("text check skipped: %s", error)
            lines = None
        start = Document(current)
        before = region.score_area(start.to_svg(export=True), image, area, start, lines)
        best = None                       # (score, crop, crop svg, text only)
        try:
            for _temperature, crop, crop_svg, status in region.redraw(self.make_engine(), image, area,
                                                                       should_stop=lambda: live.cancel):
                if status == "cancelled":
                    return "cancelled", "Redrawing was cancelled; nothing more was changed."
                if crop_svg is None:
                    continue
                # The whole redraw, and, when the text can be checked, only its text over the old shapes:
                # the model often reads a crop's words right while drawing its pictures worse.
                for text_only in (False, True) if lines is not None else (False,):
                    trial = Document(current)
                    if region.splice(trial, crop_svg, image.size, crop, area, text_only=text_only) is None:
                        continue
                    score = region.score_area(trial.to_svg(export=True), image, area, trial, lines)
                    if best is None or score.key() < best[0].key():
                        best = (score, crop, crop_svg, text_only)
                if best and best[0].good_enough():
                    break
        except EngineError as error:
            return "failed", str(error)

        if best is None or not best[0].beats(before):
            return "same", "The redrawn area did not match the image any better, so nothing was changed."
        score, crop, crop_svg, text_only = best
        with self.lock(job_id):
            document, history = self.open(job_id)
            undo = region.splice(document, crop_svg, image.size, crop, area, text_only=text_only)
            history.undo_stack.append({"label": "Redraw the text of an area" if text_only else "Redraw an area",
                                       "undo": undo})
            history.redo_stack.clear()
            self.save(job_id, document, history)
        text = ""
        if before.text is not None and score.text != before.text:
            text = f"; text that disagreed with the image in {before.text} {'place' if before.text == 1 else 'places'}, now {score.text}"
        what = "the text of the area, keeping its shapes" if text_only else "the area"
        return "kept", (f"Redrew {what}{', widened to take in whole shapes' if widened else ''}: "
                        f"{before.differs:.0%} of it differed from the image, now {score.differs:.0%}{text}. Undo takes it back.")

    # ---- results and documents -------------------------------------------

    def choose(self, job_id, index):
        """Make one attempt the result. Any edits to the previous result are dropped."""
        store = self.store
        meta = store.meta(job_id)
        svg = store.read(job_id, f"attempt-{index}.svg") if 0 <= index < len(meta["attempts"]) else None
        if svg is None:
            raise HTTPException(409, "That attempt produced no SVG.")
        attempt = meta["attempts"][index]
        found = self.studied(job_id, index, svg)
        with self.lock(job_id):
            store.write(job_id, "result.svg", found["svg"])
            store.write(job_id, "doc.svg", found["document"])
            store.remove(job_id, "history.json")
            store.update(job_id, chosen=index, ssim=found["ssim"], flagged_cells=found["flagged"], notes=found["notes"],
                         warnings=warnings_for(attempt["status"], found["ssim"], len(found["flagged"])), edited=False,
                         text_issues=found["text_issues"])

    def studied(self, job_id, index, svg):
        """An attempt cleaned and compared with the image. Neither changes, so it is worked out once and kept."""
        name = f"attempt-{index}.json"
        with self.lock(f"{job_id} attempts"):
            kept = self.store.read(job_id, name)
            if kept is not None and (kept := json.loads(kept)).get("version") == STUDY_VERSION:
                return kept
            cleaned, notes = clean_svg(svg)
            score = compare(cleaned, self.store.image(job_id))
            document = Document(cleaned)
            found = {"version": STUDY_VERSION, "svg": cleaned, "document": document.to_svg(), "notes": notes,
                     "ssim": score.ssim, "flagged": score.flagged, "text_issues": self.text_issues(job_id, document)}
            if found["text_issues"] is not None:         # if the text could not be read, try again next time
                self.store.write(job_id, name, json.dumps(found))
            return found

    def study_others(self, job_id):
        """Work out the attempts that are not in use, in the background, so that switching to one is quick."""
        def run():
            try:
                for index in range(len(self.store.meta(job_id)["attempts"])):
                    svg = self.store.read(job_id, f"attempt-{index}.svg")
                    if svg is not None:
                        self.studied(job_id, index, svg)
            except (KeyError, OSError):                  # the conversion was deleted meanwhile
                pass
            except Exception as error:
                log.warning("could not prepare the other attempts: %s", error)
        threading.Thread(target=run, daemon=True, name="unlimitedsvg-ui-attempts").start()

    def image_text(self, job_id):
        """The text read from the job's image, read once and kept with the job."""
        kept = self.store.read(job_id, "ocr.json")
        if kept is not None:
            return [textcheck.Line(line["text"], tuple(line["box"])) for line in json.loads(kept)]
        lines = textcheck.read_image(self.store.image(job_id))
        self.store.write(job_id, "ocr.json", json.dumps([{"text": line.text, "box": list(line.box)} for line in lines]))
        return lines

    def text_issues(self, job_id, document):
        """Where the document's text disagrees with the image's, as plain data; None if the text cannot be read."""
        try:
            lines = self.image_text(job_id)
        except Exception as error:          # no OCR engine, or it failed: the picture check still stands
            log.warning("text check skipped: %s", error)
            return None
        issues, image = [], None
        for issue in textcheck.check(document, lines):
            item = issue.summary()
            item["sentence"] = issue.sentence()
            # One plain text element saying the wrong thing can be fixed by rewording it.
            only = issue.uids[0] if len(issue.uids) == 1 else None
            item["fix"] = only if issue.kind == "different" and only and len(document.find(only)) == 0 else None
            # Text drawn as shapes can be written as text in their place.
            item["write"] = None
            if issue.kind == "missing":
                image = image or self.store.image(job_id)
                try:
                    item["write"] = textfix.write_ops(document, image, issue.image, issue.area)
                except Exception as error:      # a fix that cannot be worked out leaves the issue as it was
                    log.warning("could not fit text: %s", error)
            issues.append(item)
        return issues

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
                "merges": palette.choices(document), "texts": document.texts(),
                "undo": history.undo_stack[-1]["label"] if history.undo_stack else None,
                "redo": history.redo_stack[-1]["label"] if history.redo_stack else None,
                "created": document.created}

    def export_svg(self, job_id):
        with self.lock(job_id):
            return self.open(job_id)[0].to_svg(export=True)

    # ---- used by the routes and by the tools --------------------------------

    def meta(self, job_id):
        try:
            return self.store.meta(job_id)
        except KeyError:
            raise HTTPException(404, "This conversion no longer exists.")

    def finished(self, job_id):
        meta = self.meta(job_id)
        if meta["chosen"] is None:
            raise HTTPException(409, "This conversion has no SVG.")
        return meta

    def idle(self, job_id):
        meta = self.meta(job_id)
        if meta["state"] in BUSY:
            raise HTTPException(409, "This conversion is still running. Cancel it or wait for it to finish.")
        return meta

    def view(self, job_id):
        """The document as it is now, for reading."""
        self.finished(job_id)
        with self.lock(job_id):
            return self.open(job_id)[0]

    def edit(self, job_id, change):
        """Run change(document, history), save, and tell every open page. Returns the described document."""
        self.finished(job_id)
        self.idle(job_id)
        with self.lock(job_id):
            document, history = self.open(job_id)
            try:
                change(document, history)
            except OperationError as error:
                raise HTTPException(400, str(error))
            self.save(job_id, document, history)
            described = self.describe(document, history)
        self.announce(job_id, "document")
        return described

    def check(self, job_id):
        """Compare the document as it is now with the image, and record the outcome."""
        meta = self.finished(job_id)
        with self.lock(job_id):
            document = self.open(job_id)[0]
        score = compare(document.to_svg(export=True), self.store.image(job_id))
        status = meta["attempts"][meta["chosen"]]["status"]
        self.store.update(job_id, ssim=score.ssim, flagged_cells=score.flagged,
                          warnings=warnings_for(status, score.ssim, len(score.flagged)),
                          text_issues=self.text_issues(job_id, document))
        self.announce(job_id)
        return self.store.meta(job_id)

    # ---- the assistant ------------------------------------------------------

    def conversation(self, job_id):
        text = self.store.read(job_id, "assistant.json")
        return json.loads(text) if text else []

    def assist(self, job_id, request, model, selection=(), think=False):
        """Start the assistant on a document. Returns at once; progress goes out as events."""
        self.finished(job_id)
        self.idle(job_id)
        if any(meta["state"] in BUSY for meta in self.store.list()):
            raise HTTPException(409, "A conversion is running. The assistant can start when it has finished.")
        with self._assist_guard:
            if self.assisting:
                raise HTTPException(409, "The assistant is already working. Stop it or wait for it to finish.")
            stop = threading.Event()
            self.assisting = {"job": job_id, "stop": stop, "request": request}
        threading.Thread(target=self._assist, args=(job_id, request, model, list(selection), think, stop),
                         daemon=True, name="unlimitedsvg-ui-assistant").start()

    def _assist(self, job_id, request, model, selection, think, stop):
        def tell(event):
            self.hub.publish({"type": "assistant", "job": job_id, "event": event})

        started = time.time()
        turn = {"request": request, "model": model, "answer": "", "steps": [], "error": None, "stopped": False, "changes": 0}
        tell({"kind": "start", "request": request, "model": model})
        try:
            with self.card.assistant(model, lambda text: tell({"kind": "status", "text": text})):
                tell({"kind": "status", "text": "Thinking."})
                known = {node["uid"] for node, _, _ in tools._nodes(self.view(job_id).outline())}
                session = tools.Session(self, job_id, [uid for uid in selection if uid in known])
                turn.update(agent.run(session, request, model, self.ollama, on_event=tell, should_stop=stop.is_set,
                                      earlier=self.conversation(job_id), think=think))
        except (CardError, HTTPException) as error:
            turn["error"] = str(getattr(error, "detail", error))
        except Exception as error:            # tell the page rather than leave it waiting
            turn["error"] = f"The assistant failed: {error}"
        finally:
            turn["seconds"] = round(time.time() - started, 1)
            with contextlib.suppress(KeyError, OSError):
                self.store.write(job_id, "assistant.json", json.dumps((self.conversation(job_id) + [turn])[-40:]))
            with self._assist_guard:
                self.assisting = None
            tell({"kind": "done", "turn": turn})
            self.announce_card()

    def add_image(self, name, image):
        """Queue an image for conversion. Returns its record."""
        if not self.card.can_convert():
            raise HTTPException(503, "The model server is not running. Start it with: unlimitedsvg-ui engine")
        meta = self.store.create(name, image)
        self.tasks.put(("convert", meta["id"], None))
        for removed in self.store.prune(keep={meta["id"]}):
            self.hub.publish({"type": "deleted", "job": removed})
        self.announce(meta["id"])
        return meta


def _read_image(data):
    try:
        image = flatten_alpha(Image.open(io.BytesIO(data)))
        image.load()
        return image
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def create_app(engine_url, store=None, make_engine=None, card=None, ollama=None, comfyui=None):
    from .mcp_server import build as build_mcp

    make_engine = make_engine or (lambda: Engine(engine_url))
    space = Workspace(store or Store(), make_engine, card, ollama, comfyui)
    store = space.store
    mcp_server, mcp_routes = build_mcp(space)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        space.card.warm()
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            space.card.shutdown()

    app = FastAPI(title="UnlimitedSVG-UI", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.workspace = space
    app.state.mcp = mcp_server
    app.router.routes.extend(mcp_routes)        # /mcp: the same tools for any MCP client

    @app.middleware("http")
    async def harden(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    meta_or_404, finished, idle, edit = space.meta, space.finished, space.idle, space.edit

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
        card = space.card.status()
        return {"engine": card["holder"] == "conversion", "engine_url": engine_url, "grid": GRID,
                "temperatures": list(TEMPERATURES), "card": card}

    @app.get("/api/events")
    def events():
        box = space.hub.subscribe()

        def stream():
            try:
                yield "retry: 2000\n\n"
                while not space.hub.closing:
                    try:
                        event = box.get(timeout=10)
                    except queue.Empty:
                        yield ": keep-alive\n\n"
                        continue
                    if event["type"] != "closing":      # only for this loop; the page has no use for it
                        yield f"data: {json.dumps(event)}\n\n"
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
        if not space.card.can_convert():
            raise HTTPException(503, "The model server is not running. Start it with: unlimitedsvg-ui engine")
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

    @app.get("/api/draw")
    def draw_state():
        return space.draw_status()

    @app.post("/api/draw")
    def draw(payload: dict = Body(...)):
        return space.add_drawing(payload.get("prompt"), payload.get("flat", True))

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        meta = meta_or_404(job_id)
        live = space.live.get(job_id)
        if len(meta["attempts"]) > 1 and meta["state"] not in BUSY:
            space.study_others(job_id)          # one made by an earlier version, or before a restart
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
        if not space.card.can_convert():
            raise HTTPException(503, "The model server is not running. Start it with: unlimitedsvg-ui engine")
        store.update(job_id, state="queued", message=None)
        space.tasks.put(("retry", job_id, float(temperature)))
        space.announce(job_id)
        return {"queued": job_id, "attempt": len(meta["attempts"]) + 1}

    @app.post("/api/jobs/{job_id}/redraw")
    def redraw(job_id: str, payload: dict = Body(...)):
        """Redraw areas of the result. Either x, y, width and height as shares of the sheet,
        or "flagged": true for every area the last check found different."""
        meta = finished(job_id)
        if payload.get("flagged") is True:
            areas = region.flagged_areas(meta["flagged_cells"], GRID)
            if not areas:
                raise HTTPException(400, "No area is flagged as different from the image.")
        else:
            areas = [[payload.get(name) for name in ("x", "y", "width", "height")]]
        return {"queued": job_id, "areas": space.queue_redraw(job_id, areas)}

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

    @app.get("/api/jobs/{job_id}/export")
    def export_file(job_id: str, format: str = "svg", transparent: bool = False, icon: int = 0,
                    single_colour: bool = False, animation: str = "fade", width: int = 2048):
        meta = finished(job_id)
        if format not in export.FORMATS:
            raise HTTPException(400, f"The format is one of: {', '.join(export.FORMATS)}.")
        if icon and not 8 <= icon <= 1024:
            raise HTTPException(400, "An icon grid is from 8 to 1024 units.")
        try:
            data = export.export(space.export_svg(job_id), format, meta["name"], transparent=transparent,
                                 icon=icon or None, single_colour=single_colour, animation=animation, width=width)
        except export.ExportError as error:
            raise HTTPException(400, str(error))
        media, ending, _ = export.FORMATS[format]
        name = export.component_name(meta["name"]) if format.startswith("react") else safe_name(meta["name"])
        return download(data, media, f"{name}{ending}")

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
        return download(buffer.getvalue(), "application/zip", "unlimitedsvg-ui-export.zip")

    # ---- editing ----------------------------------------------------------

    @app.get("/api/jobs/{job_id}/document")
    def get_document(job_id: str):
        finished(job_id)
        with space.lock(job_id):
            return space.describe(*space.open(job_id))

    @app.get("/api/jobs/{job_id}/points/{uid}")
    def get_points(job_id: str, uid: str):
        """A shape's points, for editing them on the canvas."""
        finished(job_id)
        with space.lock(job_id):
            document, _ = space.open(job_id)
            try:
                return {"uid": uid, "subpaths": document.points(uid)}
            except OperationError as error:
                raise HTTPException(400, str(error))

    def by_hand(job_id, change):
        """An edit from the page. Held off while the assistant is working on the same document."""
        if space.assisting and space.assisting["job"] == job_id:
            raise HTTPException(409, "The assistant is working on this document. Stop it or wait for it to finish.")
        return edit(job_id, change)

    @app.post("/api/jobs/{job_id}/ops")
    def apply_operations(job_id: str, payload: dict = Body(...)):
        operations = payload.get("ops")
        if not isinstance(operations, list) or not operations or len(operations) > 500:
            raise HTTPException(400, "Send between 1 and 500 operations.")
        label = str(payload.get("label") or "Edit")[:80]
        return by_hand(job_id, lambda document, history: history.apply(document, operations, label))

    @app.post("/api/jobs/{job_id}/undo")
    def undo(job_id: str):
        return by_hand(job_id, lambda document, history: history.undo(document))

    @app.post("/api/jobs/{job_id}/redo")
    def redo(job_id: str):
        return by_hand(job_id, lambda document, history: history.redo(document))

    # ---- the assistant ------------------------------------------------------

    @app.get("/api/assistant")
    def assistant_state():
        """The models Ollama has, which one to use, and whether a request is running."""
        try:
            models, problem = space.ollama.models(), None
        except agent.OllamaError as error:
            models, problem = [], str(error)
        room = total_mib()
        for model in models:
            model["fits"] = room is None or model["size"] / 2**20 + 1500 < room
        preferred = [model["name"] for model in models if model["name"] in agent.PREFERRED] \
            or [model["name"] for model in models if model["fits"]] or [model["name"] for model in models]
        preferred.sort(key=lambda name: agent.PREFERRED.index(name) if name in agent.PREFERRED else 99)
        return {"models": models, "default": preferred[0] if preferred else None, "problem": problem,
                "running": space.assisting["job"] if space.assisting else None, "card": space.card.status()}

    @app.get("/api/jobs/{job_id}/assistant")
    def assistant_conversation(job_id: str):
        meta_or_404(job_id)
        running = space.assisting if space.assisting and space.assisting["job"] == job_id else None
        return {"turns": space.conversation(job_id), "running": running["request"] if running else None}

    @app.post("/api/jobs/{job_id}/assistant")
    def assistant_start(job_id: str, payload: dict = Body(...)):
        request, model = payload.get("request"), payload.get("model")
        if not isinstance(request, str) or not request.strip() or len(request) > 2000:
            raise HTTPException(400, "Say what to change, in up to 2000 characters.")
        if not isinstance(model, str) or not model or len(model) > 200:
            raise HTTPException(400, "Choose a model.")
        selection = payload.get("selection") or []
        if not isinstance(selection, list) or not all(isinstance(uid, str) for uid in selection):
            raise HTTPException(400, "The selection is a list of uids.")
        space.assist(job_id, request.strip(), model, selection[:50], think=payload.get("think") is True)
        return {"started": job_id}

    @app.post("/api/assistant/stop")
    def assistant_stop():
        if not space.assisting:
            raise HTTPException(409, "The assistant is not working.")
        space.assisting["stop"].set()
        return {"stopping": space.assisting["job"]}

    @app.delete("/api/jobs/{job_id}/assistant")
    def assistant_forget(job_id: str):
        meta_or_404(job_id)
        if space.assisting and space.assisting["job"] == job_id:
            raise HTTPException(409, "The assistant is working on this document.")
        store.remove(job_id, "assistant.json")
        return {"forgotten": job_id}

    @app.post("/api/jobs/{job_id}/selection")
    def remember_selection(job_id: str, payload: dict = Body(...)):
        """What is selected in the page, so a tool that asks (through MCP) can be told."""
        meta_or_404(job_id)
        uids = payload.get("uids")
        if not isinstance(uids, list) or not all(isinstance(uid, str) and len(uid) < 20 for uid in uids):
            raise HTTPException(400, "The selection is a list of uids.")
        space.selection[job_id] = uids[:200]
        return {"selected": len(space.selection[job_id])}

    @app.post("/api/jobs/{job_id}/check")
    def check(job_id: str):
        return space.check(job_id)

    return app
