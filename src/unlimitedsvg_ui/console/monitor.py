"""The terminal while UnlimitedSVG-UI runs: a timestamped log of what happens, and a live panel at the bottom.

TerminalMonitor listens to the workspace's Hub exactly as an open page does, so
nothing in the conversion or assistant code knows about it. While UnlimitedSVG-UI loads
the model server it also reads the server's log, to show how far along it is
and, if it fails, why.
"""

import collections
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from ..gpu import gpu_info
from .banner import ACCENT, AMBER, BLUE, GREEN, RED, bar, gb
from .logo import gradient
from .sysinfo import memory

# What each model server's log says as it comes up, in order, and how the terminal names each stage.
VLLM_STAGES = [
    (re.compile(r"Initializing a V1 LLM engine|Initializing model"), "Starting the engine"),
    (re.compile(r"Loading safetensors|Loading weights"), "Loading weights"),
    (re.compile(r"torch\.compile|Compiling a graph"), "Compiling kernels"),
    (re.compile(r"Available KV cache memory|GPU KV cache size"), "Reserving GPU memory"),
    (re.compile(r"JIT kernel warmup|warmup"), "Warming up"),
    (re.compile(r"Capturing CUDA graphs|Graph capturing"), "Capturing CUDA graphs"),
]
LLAMA_STAGES = [
    (re.compile(r"llama_server: initializing"), "Starting the server"),
    (re.compile(r"load_model: loading model"), "Loading weights"),
    (re.compile(r"loaded multimodal model"), "Reserving memory"),
]
STAGES = {"llama.cpp": LLAMA_STAGES}        # anything else is vLLM
READY = re.compile(r"Application startup complete|server_\w+: listening on http")
TROUBLE = re.compile(r"\bERROR\b|^[\d.]+ E |Traceback|Error:|out of memory|OutOfMemory|Killed|RuntimeError|Exception")
GPU_POLL = 2.0


def stage_of(line, stages=VLLM_STAGES):
    """The stage a log line marks (1-based), len(stages) + 1 for ready, or None."""
    if READY.search(line):
        return len(stages) + 1
    for number, (pattern, _) in enumerate(stages, 1):
        if pattern.search(line):
            return number
    return None


def duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds // 60 % 60:02d} min"


def tokens_text(count):
    return f"{count / 1000:.1f}k" if count >= 1000 else str(count)


class EngineLoad:
    """Follows the model server's log while it starts."""

    def __init__(self, log_path, runner="vLLM"):
        self.runner, self.stages = runner, STAGES.get(runner, VLLM_STAGES)
        self.log_path = Path(log_path) if log_path else None
        self.offset = self._size()
        self.stage = 0
        self.started = None        # when loading began
        self.stage_started = None
        self.recent = collections.deque(maxlen=200)

    def _size(self):
        try:
            return self.log_path.stat().st_size if self.log_path else 0
        except OSError:
            return 0

    def begin(self):
        self.offset, self.stage, self.started = self._size(), 0, time.monotonic()
        self.stage_started = self.started
        self.recent.clear()

    @property
    def active(self):
        return self.started is not None

    def read(self):
        """New stages reached since the last call: [(number, name, seconds the previous stage took)]."""
        if not self.log_path:
            return []
        try:
            with open(self.log_path, "rb") as log:
                log.seek(self.offset)
                data = log.read()
        except OSError:
            return []
        if not data:
            return []
        cut = data.rfind(b"\n") + 1      # keep a half-written line for next time
        if not cut:
            return []
        self.offset += cut
        reached = []
        for raw in data[:cut].decode(errors="replace").replace("\r", "\n").splitlines():
            line = raw.strip()
            if not line:
                continue
            self.recent.append(line)
            number = stage_of(line, self.stages)
            if self.active and number and number > self.stage:
                now = time.monotonic()
                name = self.stages[number - 1][1] if number <= len(self.stages) else "Ready"
                reached.append((number, name, now - self.stage_started))
                self.stage, self.stage_started = number, now
        return reached

    def trouble(self, limit=14):
        """The lines most likely to say why the server stopped."""
        lines = list(self.recent)
        bad = [line for line in lines if TROUBLE.search(line)]
        picked = bad[-limit:] if bad else lines[-limit:]
        return [line if len(line) <= 220 else line[:217] + "..." for line in picked]

    def finish(self):
        took = time.monotonic() - self.started if self.started else 0
        self.started = None
        return took


class TerminalMonitor:
    def __init__(self, space, console, url, log_path=None, live=True, runner="vLLM"):
        self.space, self.console, self.url = space, console, url
        self.use_live = live and console.is_terminal
        self.engine = EngineLoad(log_path, runner)
        self.started = time.monotonic()
        self.jobs = {}                 # id -> {"name", "state", "since", "attempts"}
        self.counts = collections.Counter()
        self.card = space.card.status()
        self.assistant = None          # {"model", "request", "status", "since", "steps"}
        self.gpu, self.ram = None, None
        self.spinners = {}
        self._stop = threading.Event()
        self._box = None
        self._live = None
        self._threads = []

    # ---- life ---------------------------------------------------------------

    def start(self):
        for meta in self.space.store.list():
            self.jobs[meta["id"]] = {"name": meta["name"], "state": meta["state"], "since": time.monotonic(),
                                     "attempts": len(meta["attempts"])}
        self._box = self.space.hub.subscribe()
        if self.use_live:
            self._live = Live(get_renderable=self.footer, console=self.console, refresh_per_second=4,
                              transient=True, redirect_stdout=True, redirect_stderr=True)
            self._live.start()
        for target, name in ((self._events, "unlimitedsvg-ui-terminal-events"), (self._poll, "unlimitedsvg-ui-terminal-poll")):
            thread = threading.Thread(target=target, daemon=True, name=name)
            thread.start()
            self._threads.append(thread)
        if self.card["holder"] == "conversion" and not self.card["managed"]:
            self.log("●", BLUE, "Using the model server that is already running.")
        elif not self.card["managed"]:
            self.log("⚠", AMBER, "No model server is running, and UnlimitedSVG-UI was not asked to start one. "
                                 "Start it with: unlimitedsvg-ui engine")

    def stop(self):
        """Stop the live panel and say what happened in this session."""
        if self._stop.is_set():
            return
        self._stop.set()
        self._drain()
        if self._live:
            self._live.stop()
            self._live = None
        self.space.hub.unsubscribe(self._box)
        done, failed, asked = self.counts["done"], self.counts["failed"], self.counts["assistant"]
        summary = Text.assemble(
            ("■ ", "grey62"), ("Session  ", "bold"),
            (f"{done} converted", GREEN if done else "grey62"), ("  ·  ", "grey50"),
            (f"{failed} failed", RED if failed else "grey62"), ("  ·  ", "grey50"),
            (f"{asked} assistant request{'s' if asked != 1 else ''}", "grey62"), ("  ·  ", "grey50"),
            (f"up {duration(time.monotonic() - self.started)}", "grey62"))
        self._print(summary)
        self._print(Text.assemble(("  ", ""), gradient(["UnlimitedSVG-UI"]), (" stopped. ", "bold"),
                                  ("Thanks for using it.", "grey62")))

    # ---- output -------------------------------------------------------------

    def _print(self, renderable):
        self.console.print(renderable, highlight=False)

    def log(self, icon, colour, message, detail=None):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = Text.assemble((stamp, "grey50"), "  ", (icon, f"bold {colour}"), " ")
        line.append_text(message if isinstance(message, Text) else Text(message))
        if detail:
            line.append(f"  {detail}", style="grey62")
        self._print(line)

    def note(self, message):
        """A quieter line under the last one."""
        self._print(Text.assemble(("            ↳ ", "grey42"), (message, "grey62")))

    # ---- events -------------------------------------------------------------

    def _events(self):
        while not self._stop.is_set():
            try:
                event = self._box.get(timeout=0.5)
            except queue.Empty:
                continue
            self._handle(event)

    def _drain(self):
        while self._box is not None:
            try:
                event = self._box.get_nowait()
            except queue.Empty:
                break
            self._handle(event)

    def _handle(self, event):
        try:
            kind = event.get("type")
            if kind == "job":
                self._job(event["meta"])
            elif kind == "attempt":
                self._attempt(event["meta"])
            elif kind == "card":
                self._card(event["card"])
            elif kind == "assistant":
                self._assistant(event["job"], event["event"])
            elif kind == "deleted":
                job = self.jobs.pop(event["job"], None)
                if job:
                    self.log("−", "grey62", Text(f"Removed {job['name']}", style="grey62"))
        except Exception as error:  # noqa: BLE001 - a bad event must never take the terminal down
            self.log("!", RED, f"Could not show an event: {error}")

    def _name(self, meta):
        return Text(meta.get("name") or "image", style="bold")

    def _job(self, meta):
        job = self.jobs.get(meta["id"])
        state = meta["state"]
        if job is None:
            job = self.jobs[meta["id"]] = {"name": meta["name"], "state": None, "since": time.monotonic(),
                                           "attempts": len(meta["attempts"]), "message": None}
        job["drawing"] = bool(meta.get("drawing"))
        before = job["state"]
        if state == before:
            message = meta.get("message")
            if state == "queued" and message and message != job.get("message"):
                job["message"] = message           # waiting for the card: say why
                self.note(f"{meta['name']}: {message}")
            return
        job["state"] = state
        if state == "queued":
            job["since"] = time.monotonic()
            self.log("▶", BLUE, Text.assemble(self._name(meta), (" queued", "")),
                     f"{meta.get('width', '?')}×{meta.get('height', '?')} px")
        elif state == "running" and before != "finishing":
            job["since"] = time.monotonic()
            self.log("●", ACCENT, Text.assemble(("Converting ", ""), self._name(meta)),
                     f"{meta.get('width', '?')}×{meta.get('height', '?')} px")
        elif state == "done":
            self.counts["done"] += 1
            took = time.monotonic() - job["since"]
            attempts = len(meta["attempts"])
            similarity = f"similarity {meta['ssim']:.2f}" if meta.get("ssim") is not None else "no score"
            self.log("✔", GREEN, Text.assemble(self._name(meta), " done"),
                     f"{similarity} · {attempts} attempt{'s' if attempts != 1 else ''} · {duration(took)}")
            for warning in meta.get("warnings") or []:
                self.log("⚠", AMBER, Text(warning, style=AMBER))
            if meta.get("message"):
                self.note(meta["message"])
        elif state == "failed":
            self.counts["failed"] += 1
            self.log("✖", RED, Text.assemble(self._name(meta), (" failed", RED)))
            self.note(meta.get("message") or "No reason was given.")
        elif state == "cancelled":
            self.log("■", "grey62", Text.assemble(self._name(meta), (" cancelled", "grey62")))

    def _attempt(self, meta):
        job = self.jobs.get(meta["id"])
        attempts = meta.get("attempts") or []
        if not attempts or (job and job.get("attempts") == len(attempts)):
            return
        if job:
            job["attempts"] = len(attempts)
        last = attempts[-1]
        status = last.get("status") or "?"
        good = status == "ok" and last.get("ssim") is not None
        detail = [f"temperature {last.get('temperature', 0):g}", f"{last.get('seconds') or 0:.1f} s"]
        if last.get("tokens"):
            detail.append(f"{tokens_text(last['tokens'])} tokens")
        if last.get("ssim") is not None:
            detail.append(f"similarity {last['ssim']:.2f}")
        if last.get("repaired"):
            detail.append("repaired")
        self.note(Text.assemble(f"attempt {len(attempts)}: ",
                                (status, GREEN if good else AMBER), "  " + " · ".join(detail)).plain)

    def _card(self, card):
        before, self.card = self.card, card
        busy = card.get("busy")
        if busy and busy != before.get("busy"):
            self.log("◆", "#c084fc", busy)
            if busy.startswith("Loading the conversion model"):
                self.engine.begin()
        if card.get("note") and card["note"] != before.get("note"):
            self.log("✖", RED, Text(card["note"], style=RED))
            if "stopped while starting" in card["note"]:
                self._show_trouble()
        if card["holder"] != before.get("holder"):
            if card["holder"] == "conversion":
                if self.engine.active:
                    self._follow_engine()
                    took = self.engine.finish()
                    self.log("✔", GREEN, "Model server ready", f"loaded in {duration(took)}")
                else:
                    self.log("✔", GREEN, "Model server ready")
            elif card["holder"] == "assistant" and card.get("model"):
                self.log("◆", "#c084fc", Text.assemble("GPU handed to the assistant: ", (card["model"], "bold")))
            elif before.get("holder") == "conversion":
                self.log("◆", "#c084fc", Text("Model server unloaded; the GPU is free.", style="grey74"))
        # Loading ended without the server coming up (the reason was logged above): stop following it.
        if self.engine.active and not busy and card["holder"] != "conversion":
            self.engine.finish()

    def _show_trouble(self):
        self._follow_engine()
        lines = self.engine.trouble()
        if not lines:
            return
        body = Text("\n".join(lines), style="grey85", no_wrap=False)
        self._print(Panel(body, title=Text(" model server log ", style=f"bold {RED}"),
                          subtitle=Text(f" {self.engine.log_path} ", style="grey62"), border_style=RED,
                          padding=(0, 1)))

    def _assistant(self, job_id, event):
        kind = event.get("kind")
        name = self.jobs.get(job_id, {}).get("name", "a drawing")
        if kind == "start":
            self.counts["assistant"] += 1
            self.assistant = {"model": event.get("model"), "request": event.get("request"), "status": "Starting.",
                              "since": time.monotonic(), "steps": 0, "job": name}
            self.log("✦", "#c084fc", Text.assemble(("Assistant", "bold"), " on ", (name, "bold"), ": ",
                                                   (f"“{event.get('request')}”", "italic")), event.get("model"))
        elif kind == "status" and self.assistant:
            self.assistant["status"] = event.get("text")
        elif kind == "step" and self.assistant:
            self.assistant["steps"] += 1
            arguments = ", ".join(f"{key}={value!r}" for key, value in (event.get("arguments") or {}).items())
            arguments = arguments if len(arguments) <= 70 else arguments[:67] + "..."
            mark = ("✖ ", RED) if event.get("failed") else ("· ", "grey50")
            self._print(Text.assemble(("            ", ""), mark, (event.get("tool", "?"), BLUE),
                                      (f"({arguments})", "grey62")))
        elif kind == "done":
            turn = event.get("turn") or {}
            seconds = turn.get("seconds") or 0
            if turn.get("error"):
                self.log("✖", RED, Text.assemble(("Assistant failed: ", f"bold {RED}"), (turn["error"], RED)))
            elif turn.get("stopped"):
                self.log("■", "grey62", "Assistant stopped", duration(seconds))
            else:
                changes = turn.get("changes") or 0
                self.log("✔", GREEN, Text.assemble(("Assistant done", "bold"),
                                                   f": {changes} change{'s' if changes != 1 else ''}"),
                         duration(seconds))
                if turn.get("answer"):
                    self.note(turn["answer"][:200])
            self.assistant = None

    # ---- polling -------------------------------------------------------------

    def _follow_engine(self):
        for number, name, took in self.engine.read():
            if number <= len(self.engine.stages):
                self.note(f"model server: {name}" + (f"  (previous step {duration(took)})" if number > 1 else ""))

    def _poll(self):
        last_gpu = 0.0
        while not self._stop.wait(0.5):
            if self.engine.active:
                self._follow_engine()
            if time.monotonic() - last_gpu >= GPU_POLL:
                last_gpu = time.monotonic()
                self.gpu, self.ram = gpu_info(), memory()

    # ---- the live panel -------------------------------------------------------

    def _spinner(self, key, style=ACCENT):
        if key not in self.spinners:
            self.spinners[key] = Spinner("dots", style=style)
        return self.spinners[key]

    def footer(self):
        rows = Table.grid(padding=(0, 1))
        rows.add_column(width=2)
        rows.add_column(overflow="ellipsis", no_wrap=True)

        status = Text()
        gpu = self.gpu
        if gpu and gpu.get("total"):
            status.append("GPU ", style="bold")
            status.append_text(bar((gpu["used"] or 0) / gpu["total"], 12))
            status.append(f" {gb(gpu['used'] or 0)}/{gb(gpu['total'])}")
            if gpu.get("util") is not None:
                status.append(f" · {gpu['util']}%", style="grey62")
            if gpu.get("temp") is not None:
                status.append(f" · {gpu['temp']}°C", style="grey62")
            status.append("   ")
        if self.ram:
            used = self.ram["total"] - self.ram["available"]
            status.append("RAM ", style="bold")
            status.append(f"{gb(used)}/{gb(self.ram['total'])}   ", style="")
        holder = {"conversion": ("conversion model", GREEN), "assistant": (self.card.get("model") or "assistant", "#c084fc"),
                  "nothing": ("free", "grey62")}.get(self.card["holder"], ("?", "grey62"))
        status.append("Card ", style="bold")
        status.append(holder[0], style=holder[1])
        jobs = list(self.jobs.items())
        queued = sum(1 for _, job in jobs if job["state"] == "queued")
        if queued:
            status.append(f"   Queue {queued}", style=AMBER)
        status.append(f"   up {duration(time.monotonic() - self.started)}", style="grey50")
        rows.add_row(Text("▌", style=ACCENT), status)

        now = time.monotonic()
        if self.engine.active:
            stage, stages = self.engine.stage, self.engine.stages
            name = stages[stage - 1][1] if 0 < stage <= len(stages) else f"Launching {self.engine.runner}"
            line = Text.assemble(("Model server  ", "bold"), bar(stage / len(stages), 12),
                                 f"  step {stage}/{len(stages)} ", (name, ACCENT),
                                 (f"  {duration(now - self.engine.started)}", "grey62"))
            rows.add_row(self._spinner("engine", "#c084fc"), line)

        for job_id, live in list(self.space.live.items()):
            name = self.jobs.get(job_id, {}).get("name", "image")
            seconds = max(time.time() - live.started, 0.001)
            if self.jobs.get(job_id, {}).get("drawing"):
                rows.add_row(self._spinner(job_id), Text.assemble((name, "bold"), "  ComfyUI is drawing",
                                                                  ("  ·  ", "grey50"), (duration(seconds), "grey62")))
                continue
            rate = live.tokens / seconds
            line = Text.assemble((name, "bold"), f"  attempt {live.attempt_number}",
                                 ("  ·  ", "grey50"), f"{tokens_text(live.tokens)} tokens",
                                 ("  ·  ", "grey50"), (f"{rate:.0f} tok/s", ACCENT),
                                 ("  ·  ", "grey50"), (duration(seconds), "grey62"))
            rows.add_row(self._spinner(job_id), line)
        for job_id, job in jobs:
            if job["state"] in ("queued", "finishing") and job_id not in self.space.live:
                word = "waiting" if job["state"] == "queued" else "scoring"
                rows.add_row(Text("·", style="grey50"), Text.assemble((job["name"], ""), (f"  {word}", "grey62")))

        if self.assistant:
            assistant = self.assistant
            line = Text.assemble(("Assistant ", "bold"), (assistant["model"] or "", "#c084fc"),
                                 (f"  {assistant['status'] or ''}", ""),
                                 (f"  · {assistant['steps']} steps · {duration(now - assistant['since'])}", "grey62"))
            rows.add_row(self._spinner("assistant", "#c084fc"), line)

        if not self.engine.active and not self.space.live and not self.assistant and not queued:
            rows.add_row(Text(" "), Text.assemble(("Ready. Drop images at ", "grey50"), (self.url, f"underline {ACCENT}"),
                                                  ("  ·  Ctrl+C to stop", "grey50")))
        return Group(Text(""), rows)
