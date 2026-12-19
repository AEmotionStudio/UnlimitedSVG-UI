"""Tests for choosing, downloading and starting the program that runs the model."""

import hashlib
import io
import json
import os
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from unlimitedsvg_ui import gpu, runner
from unlimitedsvg_ui.console import monitor, sysinfo
from unlimitedsvg_ui.engine import Engine
from unlimitedsvg_ui.runner import File

# Printed by llama-server --list-devices on a real computer with both.
LISTED = """Available devices:
  Vulkan0: NVIDIA GeForce RTX 4070 (12528 MiB, 10491 MiB free)
  Vulkan1: Intel(R) HD Graphics 630 (KBL GT2) (23991 MiB, 21592 MiB free)
"""


def device(name, total):
    return {"id": "Vulkan0", "name": name, "total": total, "free": total}


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    for name in ("UNLIMITEDSVG_DEVICE", "UNLIMITEDSVG_RUNNER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("UNLIMITEDSVG_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("UNLIMITEDSVG_VLLM_VENV", str(tmp_path / "no-vllm"))
    monkeypatch.setattr(runner, "RUNNER_DIR", tmp_path / "runner")
    monkeypatch.setattr(runner, "MODEL_DIR", tmp_path / "model")


# ---- which card ------------------------------------------------------------

def test_the_real_card_is_chosen_over_built_in_graphics():
    found = runner.parse_devices(LISTED)
    assert [item["total"] for item in found] == [12528, 23991]
    assert runner.choose(found)["id"] == "Vulkan0"
    assert runner.choose(found[1:]) is None


@pytest.mark.parametrize("name, total, fits", [
    ("NVIDIA GeForce RTX 4060", 8188, True), ("NVIDIA GeForce GTX 1660", 6144, False),
    ("AMD Radeon RX 7800 XT (RADV NAVI32)", 16368, True), ("AMD Radeon(TM) Graphics", 16000, False),
    ("AMD Radeon Graphics (RADV RAPHAEL_MENDOCINO)", 16000, False), ("AMD Radeon 780M Graphics", 16000, False),
    ("Intel(R) Arc(TM) A770 Graphics", 16225, True), ("Intel(R) Arc(TM) Graphics", 16000, False),
    ("Intel(R) Iris(R) Xe Graphics", 16000, False), ("Intel(R) UHD Graphics 770", 16000, False),
    ("llvmpipe (LLVM 19, 256 bits)", 32000, False),
    ("Apple M1", 10922, True), ("Apple M2", 5461, False),         # what a 16 GB and an 8 GB Mac offer their graphics
])
def test_cards(name, total, fits):
    assert (runner.choose([device(name, total)]) is not None) == fits


def test_the_device_can_be_set(monkeypatch):
    found = runner.parse_devices(LISTED)
    monkeypatch.setenv("UNLIMITEDSVG_DEVICE", "vulkan1")
    assert runner.choose(found)["id"] == "Vulkan1"
    monkeypatch.setenv("UNLIMITEDSVG_DEVICE", "none")
    assert runner.choose(found) is None


# ---- what is started -------------------------------------------------------

def put_everything_there():
    runner.RUNNER_DIR.mkdir(parents=True)
    runner.MODEL_DIR.mkdir(parents=True)
    runner.server().write_text("")
    (runner.RUNNER_DIR / ".version").write_text(runner.VERSION + "\n")
    for file in (runner.DECODER, runner.ENCODER):
        with open(runner.MODEL_DIR / file.name, "wb") as out:
            out.truncate(file.size)          # a hole of the right size: takes no space on disk


def test_llama_runs_on_the_card_or_the_processor(monkeypatch):
    assert runner.installed() is None and runner.current() is None
    put_everything_there()
    monkeypatch.setattr(runner, "devices", lambda: runner.parse_devices(LISTED))
    ready = runner.current()
    assert ready.name == "llama.cpp" and not ready.on_cpu and ready.needed == runner.LLAMA_NEEDED_MIB
    assert ready.free is gpu.free_mib
    assert ready.command[ready.command.index("--device") + 1] == "Vulkan0"
    assert ready.command[ready.command.index("--host") + 1] == "127.0.0.1"
    monkeypatch.setattr(runner, "devices", lambda: [device("AMD Radeon RX 7800 XT", 16368)])
    assert runner.current().free() is None          # nvidia-smi says nothing about it, so it is not asked
    monkeypatch.setattr(runner, "devices", list)
    ready = runner.current()
    assert ready.on_cpu and ready.needed == 0 and "none" in ready.command


def test_caches_stay_in_the_data_folder(tmp_path):
    ours = runner.environment()
    for name in ("XDG_CACHE_HOME", "MESA_SHADER_CACHE_DIR", "__GL_SHADER_DISK_CACHE_PATH", "LLAMA_CACHE"):
        assert ours[name].startswith(str(tmp_path / "data"))
    assert os.path.isdir(ours["__GL_SHADER_DISK_CACHE_PATH"])       # the driver does not make it, and then keeps nothing


def test_an_old_or_partial_install_is_not_ready():
    put_everything_there()
    assert runner.llama_ready()
    with open(runner.MODEL_DIR / runner.DECODER.name, "r+b") as file:
        file.truncate(100)
    assert not runner.llama_ready()
    (runner.RUNNER_DIR / ".version").write_text("v0\n")
    assert not runner.program_ready()


# ---- downloading -----------------------------------------------------------

DATA = bytes(range(256)) * 5000


@pytest.fixture
def web():
    """A web server for DATA that can continue downloads, and can drop the connection or send other bytes."""
    state = {"drop": 0, "wrong": 0, "ranges": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            state["ranges"].append(start)
            body = DATA[start:]
            if state["wrong"]:
                state["wrong"] -= 1
                body = b"\0" * len(body)
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if state["drop"]:
                state["drop"] -= 1
                body = body[: len(body) // 2]
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)


WHOLE = File("thing", len(DATA), hashlib.sha256(DATA).hexdigest())


def test_a_dropped_download_continues_where_it_stopped(web, tmp_path, quick):
    web["drop"] = 1
    runner.download(web["url"], tmp_path / "thing", WHOLE)
    assert (tmp_path / "thing").read_bytes() == DATA
    assert web["ranges"][0] == 0 and web["ranges"][1] > 0
    assert not (tmp_path / "thing.part").exists()


def test_a_damaged_download_is_fetched_again_and_never_kept(web, tmp_path, quick):
    web["wrong"] = 1
    runner.download(web["url"], tmp_path / "thing", WHOLE)
    assert (tmp_path / "thing").read_bytes() == DATA
    web["wrong"] = 99
    with pytest.raises(runner.SetupError, match="checksum"):
        runner.download(web["url"], tmp_path / "other", WHOLE)
    assert not (tmp_path / "other").exists()


def test_installing_the_program_replaces_the_old_one(tmp_path, monkeypatch, quick):
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        entry = tarfile.TarInfo(runner.server().name)
        entry.size, entry.mode = 3, 0o755
        archive.addfile(entry, io.BytesIO(b"new"))
    data = packed.getvalue()
    monkeypatch.setitem(runner.BUILDS, runner.system(), File("program.tar.gz", len(data), hashlib.sha256(data).hexdigest()))
    monkeypatch.setattr(runner, "download", lambda url, target, file: (target.parent.mkdir(parents=True, exist_ok=True),
                                                                       target.write_bytes(data)))
    runner.RUNNER_DIR.mkdir()
    (runner.RUNNER_DIR / "old.dll").write_text("old")
    runner.install_program()
    assert runner.program_ready() and runner.server().read_bytes() == b"new"
    assert not (runner.RUNNER_DIR / "old.dll").exists()


# ---- asking ----------------------------------------------------------------

class Setup:
    """install() with its downloads replaced by notes of what was fetched."""

    def __init__(self, monkeypatch, listed, ram, answers=()):
        self.fetched, self.asked, answers = [], [], list(answers)
        monkeypatch.setitem(runner.BUILDS, runner.system(), File("program", 30_000_000, "0" * 64))
        monkeypatch.setattr(runner, "devices", lambda: listed)
        monkeypatch.setattr(sysinfo, "memory", lambda: {"total": ram, "available": ram})
        monkeypatch.setattr(runner, "program_ready", lambda: "program" in self.fetched)
        monkeypatch.setattr(runner, "install_program", lambda: self.fetched.append("program"))
        monkeypatch.setattr(runner, "download", lambda url, target, file: self.fetched.append(file.name))

        def ask(question, yes):
            self.asked.append(question)
            return yes or answers.pop(0)
        monkeypatch.setattr(runner, "_ask", ask)


MODEL = [runner.DECODER.name, runner.ENCODER.name]


def test_install_with_a_card_asks_once(monkeypatch):
    setup = Setup(monkeypatch, runner.parse_devices(LISTED), 16000, [True])
    assert runner.install() and setup.fetched == ["program", *MODEL]
    assert setup.asked == ["Download them, about 4.0 GB?"]


def test_saying_no_downloads_nothing(monkeypatch):
    setup = Setup(monkeypatch, runner.parse_devices(LISTED), 16000, [False])
    assert not runner.install() and setup.fetched == []


def test_without_a_card_it_says_it_will_be_slow_and_asks_again(monkeypatch, capsys):
    setup = Setup(monkeypatch, [], 16000, [True, False])
    assert not runner.install() and setup.fetched == ["program"]
    assert "processor instead, which is slow" in capsys.readouterr().out
    setup = Setup(monkeypatch, [], 16000, [True, True])
    assert runner.install() and setup.fetched == ["program", *MODEL]


def test_too_small_a_computer_only_edits(monkeypatch, capsys):
    setup = Setup(monkeypatch, [device("Apple M2", 5461)], 8192)
    assert not runner.install(yes=True) and setup.fetched == ["program"]
    assert runner.main(["check"]) == 0               # so start.sh does not ask about it every time
    setup = Setup(monkeypatch, [], 4000)
    assert not runner.install(yes=True) and setup.fetched == []
    monkeypatch.setattr(runner, "system", lambda: ("Darwin", "x86_64"))
    assert not runner.install(yes=True) and "Intel processor" in capsys.readouterr().out


def test_check_and_manage(monkeypatch):
    Setup(monkeypatch, [], 16000)
    assert runner.main(["check"]) == 1 and runner.main(["manage"]) == 1


# ---- talking to it ---------------------------------------------------------

@pytest.mark.parametrize("name, prompt, extra", [("uvicorn", "<image> SVG:", {}), ("llama.cpp", " SVG:", {"min_p": 0})])
def test_each_server_gets_its_own_request(name, prompt, extra):
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def version_string(self):
            return name

        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'data: {"choices": [{"delta": {"content": "<svg"}}]}\n\ndata: [DONE]\n\n')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        engine = Engine(f"http://127.0.0.1:{server.server_port}/v1")
        assert "".join(engine.stream(Image.new("RGB", (20, 10), "white"), 0.3)) == "<svg"
    finally:
        server.shutdown()
    body = asked[0]
    assert body["messages"][0]["content"][1]["text"] == prompt
    sampling = {key: value for key, value in body.items() if key not in ("messages", "model")}
    assert sampling == {"temperature": 0.3, "top_p": 1, "max_tokens": 30000, "top_k": 0, "repetition_penalty": 1,
                        "stream": True, "stream_options": {"include_usage": True}, **extra}


def test_the_server_process_gets_its_environment_and_is_stopped(tmp_path):
    log = tmp_path / "engine.log"
    process = gpu.EngineProcess([sys.executable, "-c", "import os, time; print(os.environ['MARK'], flush=True); time.sleep(60)"],
                                log, {**runner.environment(), "MARK": "here"})
    for _ in range(100):
        if log.read_bytes():
            break
        time.sleep(0.05)
    assert log.read_text().strip() == "here" and process.poll() is None
    process.stop(10)
    assert process.poll() is not None


# ---- what the terminal says ------------------------------------------------

def test_llama_stages_come_in_order():
    lines = ["0.00.047.309 I srv  llama_server: initializing ...",
             "0.00.049.344 I srv    load_model: loading model 'x.gguf'",
             "0.01.724.991 I srv    load_model: loaded multimodal model, 'y.gguf'",
             "0.01.766.968 I srv  server_on_li: listening on http://127.0.0.1:10000"]
    assert [monitor.stage_of(line, monitor.LLAMA_STAGES) for line in lines] == [1, 2, 3, 4]
    assert monitor.TROUBLE.search("0.00.500.000 E srv  load_model: failed to load model")


def test_mac_memory():
    pages = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:                 100000.\n"
             "Pages active:               300000.\nPages inactive:              50000.\nPages speculative:            10000.\n")
    assert sysinfo._mac_memory("17179869184", pages) == {"total": 16384, "available": 2500}
    assert sysinfo._mac_memory("", "") is None
