"""Tests for the terminal: the banner, the event log, and following the model server's log."""

import io
import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest
from rich.console import Console

from unlimitedsvg_ui.console import banner, monitor
from unlimitedsvg_ui.console.logo import MARK, MARK_SMALL, WORDMARK, colour_at, gradient
from unlimitedsvg_ui.paths import INSTALL
from unlimitedsvg_ui.web.app import Hub

SETTINGS = {"port": 8765, "engine_url": "http://127.0.0.1:10000/v1", "managed": True, "log": "data/logs/engine.log"}

FULL = {
    "os": "Testix 1 · kernel 6.0", "cpu": {"name": "Test CPU", "threads": 8},
    "memory": {"total": 32000, "available": 20000}, "disk": {"free": 50 * 2**30, "total": 500 * 2**30},
    "gpu": {"name": "Test GPU", "driver": "1.0", "cuda": "13.0", "used": 1000, "total": 12000, "util": 3, "temp": 40,
            "users": ["firefox (300 MiB)"]},
    "needed_mib": 9000,
    "model": {"present": True, "server": True, "size": 6 * 2**30, "revision": "b639846504cd", "vllm": "0.33.0"},
    "assistant": {"models": [{"name": "small:9b", "size": 5 * 2**30, "fits": True, "loaded": False},
                             {"name": "huge:26b", "size": 16 * 2**30, "fits": False, "loaded": False}],
                  "default": "small:9b", "problem": None},
    "env": {"UNLIMITEDSVG_GPU_SHARE": "0.7"}, "ram_cap": True, "data": "/x/data",
}
BARE = {"os": None, "cpu": None, "memory": None, "disk": None, "gpu": None, "needed_mib": 9000,
        "model": {"present": False, "server": False}, "assistant": {"models": [], "problem": "Ollama is not answering"},
        "env": {}, "ram_cap": False, "data": "/x/data"}


def console(width=120, terminal=True):
    return Console(file=io.StringIO(), width=width, force_terminal=terminal, color_system="truecolor" if terminal else None,
                   record=True)


def test_logo_art_fits_its_width():
    assert len(MARK) == 14 and max(map(len, MARK)) <= 32
    assert max(map(len, MARK_SMALL)) <= 24
    assert len(WORDMARK) == 3
    assert colour_at(0) == "#8b5cf6" and colour_at(1) == "#22d3ee"
    assert gradient(["ab", "c"]).plain == "ab\nc "


def test_banner_wide_shows_everything():
    out = console(130)
    banner.print_banner(out, FULL, SETTINGS)
    text = out.export_text()
    for needle in ("Æmotion Studio", "http://127.0.0.1:8765/mcp", "Test GPU", "room for the model", "Unlimited-SVG",
                   "revision b639846", "small:9b", "1 too big for this card", "UNLIMITEDSVG_GPU_SHARE=0.7", "firefox"):
        assert needle in text, needle
    assert MARK[2].strip() in text


def test_banner_narrow_and_with_nothing_installed():
    out = console(80)
    banner.print_banner(out, BARE, SETTINGS)
    text = out.export_text()
    assert MARK_SMALL[2].strip() in text
    assert "no NVIDIA GPU" in text and INSTALL in text and "ollama serve" in text
    assert max(len(line) for line in text.splitlines()) <= 80


def test_banner_warns_when_the_card_is_too_full():
    busy = dict(FULL, gpu=dict(FULL["gpu"], used=8000))
    out = console(130)
    banner.print_banner(out, busy, SETTINGS)
    assert "Only 3.9 GB of GPU memory is free" in out.export_text()


def test_banner_is_plain_text_without_a_terminal():
    out = console(terminal=False)
    banner.print_banner(out, FULL, SETTINGS)
    text = out.file.getvalue()
    assert "\x1b[" not in text and "▄" not in text
    assert text.startswith("UnlimitedSVG-UI ") and "Test GPU" in text


class FakeStore:
    def list(self):
        return []


class FakeCard:
    def status(self):
        return {"holder": "nothing", "model": None, "managed": True, "busy": None, "note": None}


class FakeSpace:
    def __init__(self):
        self.hub, self.store, self.card, self.live = Hub(), FakeStore(), FakeCard(), {}


def meta(state, **extra):
    return {"id": "j1", "name": "logo", "state": state, "attempts": [], "width": 64, "height": 32, "ssim": None,
            "warnings": [], "message": None, **extra}


def test_monitor_logs_a_conversion_and_the_assistant(tmp_path):
    out = console(140)
    watcher = monitor.TerminalMonitor(FakeSpace(), out, "http://127.0.0.1:8765", log_path=tmp_path / "engine.log",
                                      live=False)
    attempt = {"temperature": 0.0, "status": "ok", "seconds": 4.2, "tokens": 3100, "repaired": False, "ssim": 0.94,
               "flagged": []}
    for event in [
        {"type": "job", "meta": meta("queued")},
        {"type": "card", "card": {"holder": "nothing", "model": None, "managed": True, "note": None,
                                  "busy": "Loading the conversion model. This takes about a minute."}},
        {"type": "card", "card": {"holder": "conversion", "model": None, "managed": True, "busy": None, "note": None}},
        {"type": "job", "meta": meta("running")},
        {"type": "attempt", "meta": meta("finishing", attempts=[attempt])},
        {"type": "job", "meta": meta("finishing", attempts=[attempt])},
        {"type": "job", "meta": meta("done", attempts=[attempt], ssim=0.94, warnings=["Check the text."])},
        {"type": "assistant", "job": "j1", "event": {"kind": "start", "request": "make it red", "model": "small:9b"}},
        {"type": "assistant", "job": "j1", "event": {"kind": "step", "tool": "set_fill", "arguments": {"uid": "a1"},
                                                     "failed": False}},
        {"type": "assistant", "job": "j1", "event": {"kind": "done", "turn": {"changes": 1, "seconds": 3, "answer": "Done."}}},
        {"type": "job", "meta": {**meta("failed"), "id": "j2", "name": "chart", "message": "No usable SVG."}},
        {"type": "deleted", "job": "j2"},
    ]:
        watcher._handle(event)
    text = out.export_text()
    for needle in ("logo queued", "64×32 px", "Loading the conversion model", "Model server ready", "Converting logo",
                   "attempt 1: ok", "3.1k tokens", "logo done", "similarity 0.94 · 1 attempt", "Check the text.",
                   "Assistant on logo", "make it red", "set_fill(uid='a1')", "Assistant done: 1 change",
                   "chart failed", "No usable SVG.", "Removed chart"):
        assert needle in text, needle
    assert watcher.counts == {"done": 1, "failed": 1, "assistant": 1}


def test_monitor_shows_the_log_when_the_model_server_dies(tmp_path):
    log = tmp_path / "engine.log"
    log.write_text("old line\n")
    out = console(140)
    watcher = monitor.TerminalMonitor(FakeSpace(), out, "u", log_path=log, live=False)
    watcher._handle({"type": "card", "card": {"holder": "nothing", "model": None, "managed": True, "note": None,
                                              "busy": "Loading the conversion model."}})
    with open(log, "a") as handle:
        handle.write("INFO starting\nERROR torch.OutOfMemoryError: CUDA out of memory\n")
    watcher._handle({"type": "card", "card": {"holder": "nothing", "model": None, "managed": True, "busy": None,
                                              "note": f"The conversion model stopped while starting. See its log in {log}."}})
    text = out.export_text()
    assert "CUDA out of memory" in text and "old line" not in text and "model server log" in text


def test_footer_renders_while_working(tmp_path):
    space = FakeSpace()

    class Live:
        tokens, attempt_number, started = 4000, 2, time.time() - 10

    space.live["j1"] = Live()
    out = console(120)
    watcher = monitor.TerminalMonitor(space, out, "http://127.0.0.1:8765", live=False)
    watcher.jobs["j1"] = {"name": "logo", "state": "running", "since": time.monotonic(), "attempts": 1}
    watcher.gpu = {"used": 9000, "total": 12000, "util": 97, "temp": 61}
    watcher.engine.started, watcher.engine.stage = time.monotonic(), 3
    out.print(watcher.footer())
    text = out.export_text()
    for needle in ("GPU", "8.8 GB/11.7 GB", "97%", "logo  attempt 2", "4.0k tokens", "tok/s", "step 3/6",
                   "Compiling kernels"):
        assert needle in text, needle


VLLM_LINES = [
    "(EngineCore pid=1) INFO [core.py:139] Initializing a V1 LLM engine (v0.33.0) with config: model='x'",
    "Loading safetensors checkpoint shards:   0% Completed | 0/1 [00:00<?, ?it/s]",
    "(EngineCore pid=1) INFO [monitor.py:40] [backbone] Starting torch.compile",
    "(EngineCore pid=1) INFO [gpu_worker.py:772] Available KV cache memory: 2.45 GiB",
    "JIT kernel warmup (21 compile keys):   0%|          | 0/5",
    "Capturing CUDA graphs (decode, FULL):   0%|          | 0/1",
    "INFO:     Application startup complete.",
]


def test_vllm_stages_come_in_order(tmp_path):
    assert [monitor.stage_of(line) for line in VLLM_LINES] == [1, 2, 3, 4, 5, 6, 7]
    log = tmp_path / "engine.log"
    log.write_text("")
    load = monitor.EngineLoad(log)
    load.begin()
    log.write_text("\n".join(VLLM_LINES[:3]) + "\npartial line without an end")
    assert [number for number, _, _ in load.read()] == [1, 2, 3]
    with open(log, "a") as handle:
        handle.write("\n" + "\n".join(VLLM_LINES[3:]) + "\n")
    assert [name for _, name, _ in load.read()][-1] == "Ready"


def test_failed_loads_stop_the_progress_row(tmp_path):
    watcher = monitor.TerminalMonitor(FakeSpace(), console(), "u", log_path=tmp_path / "engine.log", live=False)
    loading = {"holder": "nothing", "model": None, "managed": True, "busy": "Loading the conversion model.", "note": None}
    for _ in range(2):          # the same failure twice: the second time the note is already the same
        watcher._handle({"type": "card", "card": loading})
        assert watcher.engine.active
        loading = dict(loading, note="The conversion model could not be started.")
        watcher._handle({"type": "card", "card": dict(loading, busy=None)})
        assert not watcher.engine.active


def test_a_port_is_free_right_after_its_server_stops():
    from unlimitedsvg_ui.cli import _port_free
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = server.accept()
    assert not _port_free(port)             # something is listening
    server.close()
    accepted.close()                        # the server hangs up first, so its side of the connection lingers
    client.close()
    assert _port_free(port)


@pytest.mark.skipif(sys.platform == "win32", reason="stops the server with a POSIX signal")
def test_serve_stops_while_a_page_is_open(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [sys.executable, "-c", "import sys; from unlimitedsvg_ui.cli import main; sys.exit(main())",
         "--engine-url", "http://127.0.0.1:9/v1", "serve", "--port", str(port), "--plain"],
        env={**os.environ, "UNLIMITEDSVG_HOME": str(tmp_path)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(150):
            try:
                httpx.get(url + "/api/health", timeout=2)
                break
            except httpx.TransportError:
                time.sleep(0.2)
        with httpx.stream("GET", url + "/api/events", timeout=10) as page:      # what an open browser tab holds
            chunks = page.iter_text()
            assert next(chunks).startswith("retry:")
            server.send_signal(signal.SIGTERM)
            assert "closing" not in "".join(chunks)
            output, _ = server.communicate(timeout=4)      # sooner than the 5 second limit on other requests
        assert "timeout graceful shutdown" not in output and "Traceback" not in output
    finally:
        server.kill()
        server.wait()
