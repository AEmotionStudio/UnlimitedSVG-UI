"""Sharing the graphics card between the conversion model and the assistant's model.

The conversion model holds about 10 GB of a 12 GB card, and an Ollama model
that fits the card needs 6 to 8 GB, so they take turns. `Card` knows who has
the card, and hands it over when asked:

  - before a conversion, it unloads the assistant's model and starts the
    conversion model if it is not running;
  - before the assistant works, it stops the conversion model.

It only ever stops what it started itself. With a conversion model started by
hand (`unlimitedsvg-ui engine` in another terminal) it leaves that alone and says so.
Other programs on the card are never touched; if they leave too little room,
the message names them.
"""

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time

from .paths import START, engine_log

# Free graphics memory vLLM needs to start (llama.cpp needs less, see runner.py): about 8.7 GB for itself with room for a
# whole 32768-token answer, and the 600 MB scripts/serve_vllm.sh leaves for everything else.
NEEDED_MIB = 9500
START_TIMEOUT = 600       # seconds to wait for the conversion model to come up
STOP_TIMEOUT = 30         # seconds to wait for it to go away


class CardError(RuntimeError):
    """The card could not be handed over. The message is shown to the user."""


def _smi(*query):
    try:
        done = subprocess.run(["nvidia-smi", *query, "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
        return [line.strip() for line in done.stdout.splitlines() if line.strip()] if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def free_mib():
    """Free graphics memory in MiB, or None if it cannot be read."""
    lines = _smi("--query-gpu=memory.free")
    try:
        return int(lines[0]) if lines else None
    except ValueError:
        return None


def total_mib():
    lines = _smi("--query-gpu=memory.total")
    try:
        return int(lines[0]) if lines else None
    except ValueError:
        return None


def gpu_info():
    """The first card, for the terminal: {name, driver, used, total, util, temp} (MiB, %, °C), or None."""
    lines = _smi("--query-gpu=name,driver_version,memory.used,memory.total,utilization.gpu,temperature.gpu")
    if not lines:
        return None
    parts = [part.strip() for part in lines[0].split(",")]
    if len(parts) < 6:
        return None

    def number(text):
        try:
            return int(float(text))
        except ValueError:
            return None
    return {"name": parts[0], "driver": parts[1], "used": number(parts[2]), "total": number(parts[3]),
            "util": number(parts[4]), "temp": number(parts[5])}


def users():
    """Programs using the card, largest first: ['python (9296 MiB)', ...]."""
    found = []
    for line in _smi("--query-compute-apps=used_memory,name") or []:
        used, _, name = line.partition(",")
        try:
            found.append((int(used), os.path.basename(name.strip().split(" ")[0]) or "a program"))
        except ValueError:
            continue
    return [f"{name} ({used} MiB)" for used, name in sorted(found, reverse=True)]


def _end_with_us(process):
    """Windows: have the system stop this process when ours ends, however that happens (the window closed, a crash)."""
    import ctypes
    from ctypes import wintypes

    class Limits(ctypes.Structure):                     # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("working_set", ctypes.c_size_t * 2),
                    ("processes", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Limits(flags=0x2000)                       # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel.AssignProcessToJobObject(job, int(process._handle))
    return job                                          # never closed by us: the system does it when we end


class EngineProcess:
    """The conversion model's server, started in its own process group so all of it can be stopped."""

    def __init__(self, command, log_path, env=None):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path = log_path
        with open(log_path, "ab") as log:
            # A group of its own also keeps Ctrl+C in the terminal from reaching it before we stop it.
            apart = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                     if sys.platform == "win32" else {"start_new_session": True})
            self.process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            env=env, **apart)
        self._job = _end_with_us(self.process) if sys.platform == "win32" else None

    def poll(self):
        return self.process.poll()

    def _signal(self, number):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, number)

    def stop(self, timeout=STOP_TIMEOUT):
        if sys.platform == "win32":                     # no signals there, and llama-server has nothing to save
            self.process.terminate()
            self.process.wait(timeout)
            return
        self._signal(signal.SIGTERM)
        try:
            self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self._signal(signal.SIGKILL)
            self.process.wait(10)


class Card:
    def __init__(self, healthy, launch=None, unload=lambda name: None, on_change=lambda: None,
                 free=free_mib, who=users, needed=NEEDED_MIB, poll=0.5, wait="about a minute"):
        """healthy(): is the conversion model answering. launch(): start it, returning something with
        poll() and stop(); None means UnlimitedSVG-UI does not manage it. unload(name): drop an Ollama model."""
        self.healthy, self.launch, self.unload, self.on_change = healthy, launch, unload, on_change
        self.free, self.who, self.needed, self.poll = free, who, needed, poll
        self.loaded = lambda: []          # names of the models Ollama has in memory, for the message below
        self.managed = launch is not None
        self._engine = None               # the conversion model's process, if this object started it
        self._model = None                # the Ollama model the assistant last used
        self.wait = wait                  # how long loading the conversion model takes, in words
        self._busy = None                 # what is happening now, in words, while switching
        self._note = None                 # the last thing that went wrong
        self._use = threading.Lock()      # held while a conversion or an assistant request is running
        self._drawing = False             # ComfyUI holds the card for text-to-SVG

    # ---- reporting --------------------------------------------------------

    def status(self):
        converting = self.healthy()
        return {"holder": "drawing" if self._drawing else "conversion" if converting else "assistant" if self._model else "nothing",
                "model": None if converting else self._model, "managed": self.managed,
                "busy": self._busy, "note": self._note}

    def can_convert(self):
        return self.managed or self.healthy()

    def _say(self, text, report=None):
        self._busy = text
        if report and text:
            report(text)
        self.on_change()

    # ---- handing over -----------------------------------------------------

    @contextlib.contextmanager
    def conversion(self, report=None):
        """Hold the card for a conversion, loading the conversion model first if needed."""
        with self._use:
            try:
                self._load_engine(report)
            finally:
                self._say(None)
            yield

    @contextlib.contextmanager
    def assistant(self, model, report=None):
        """Hold the card for the assistant, unloading the conversion model first if needed."""
        with self._use:
            try:
                if self.healthy():
                    if self._engine is None:
                        raise CardError("The conversion model was started outside UnlimitedSVG-UI, so UnlimitedSVG-UI will not unload it. "
                                        f"Stop it yourself, or start UnlimitedSVG-UI with {START}, then ask again.")
                    self._say("Unloading the conversion model to make room for the assistant.", report)
                    self._stop_engine()
                if self._model and self._model != model:
                    self.unload(self._model)
                self._model, self._note = model, None
                self._say(f"Loading {model}.", report)
            finally:
                self._say(None)
            yield

    def _load_engine(self, report):
        if self.healthy():
            return
        if not self.managed:
            raise CardError("The model server is not running. Start it with: unlimitedsvg-ui engine")
        if self._engine is not None and self._engine.poll() is not None:
            self._engine = None
        if self._engine is None:
            if self._model:
                self._say("Unloading the assistant to make room for the conversion model.", report)
                self.unload(self._model)
                self._model = None
            deadline = time.monotonic() + 20
            while (free := self.free()) is not None and free < self.needed and time.monotonic() < deadline:
                time.sleep(self.poll)
            if free is not None and free < self.needed:
                using = self.who()
                self._note = (f"Only {free} MiB of graphics memory is free and the conversion model needs about {self.needed}."
                              + (f" In use by: {', '.join(using[:4])}." if using else "")
                              + " Close what is using it and try again.")
                try:
                    held = self.loaded()
                except Exception:
                    held = []
                if held:
                    self._note += f" Ollama has {', '.join(held)} loaded; 'ollama stop {held[0]}' frees it."
                raise CardError(self._note)
            self._say(f"Loading the conversion model. This takes {self.wait}.", report)
            try:
                self._engine = self.launch()
            except OSError as error:
                self._note = f"The conversion model could not be started: {error}"
                raise CardError(self._note) from error
        deadline = time.monotonic() + START_TIMEOUT
        while not self.healthy():
            if self._engine.poll() is not None:
                self._engine = None
                self._note = f"The conversion model stopped while starting. See its log in {engine_log()}."
                raise CardError(self._note)
            if time.monotonic() > deadline:
                self._note = "The conversion model was not ready after 10 minutes."
                raise CardError(self._note)
            time.sleep(self.poll)
        self._note = None

    @contextlib.contextmanager
    def drawing(self, release, report=None):
        """Hold the card while ComfyUI draws a picture: unload the conversion model and the assistant's
        model first, and afterwards call release() to have ComfyUI give its memory back."""
        with self._use:
            try:
                if self.healthy():
                    if self._engine is None:     # not ours to stop: ComfyUI offloads what does not fit, slowly
                        self._say("The conversion model was started outside UnlimitedSVG-UI and stays loaded, so ComfyUI "
                                  "has less room and may be slow.", report)
                    else:
                        self._say("Unloading the conversion model to make room for ComfyUI.", report)
                        self._stop_engine()
                if self._model:
                    self._say(f"Unloading {self._model} to make room for ComfyUI.", report)
                    self.unload(self._model)
                    self._model = None
                self._drawing = True
                self._say("ComfyUI is drawing the picture.", report)
                yield
            finally:
                self._drawing = False
                self._say("ComfyUI is giving the graphics card back.", report)
                release()
                self._say(None)

    def _stop_engine(self):
        engine, self._engine = self._engine, None
        if engine is not None:
            engine.stop()
        deadline = time.monotonic() + 15           # the driver takes a moment to give the memory back
        while self.healthy() and time.monotonic() < deadline:
            time.sleep(self.poll)

    def warm(self):
        """Load the conversion model in the background at start-up, if UnlimitedSVG-UI manages it."""
        if not self.managed:
            return

        def load():
            try:
                with self.conversion():
                    pass
            except CardError:
                pass
            self.on_change()
        threading.Thread(target=load, daemon=True, name="unlimitedsvg-ui-engine-start").start()

    def shutdown(self):
        """Stop the conversion model if this object started it, and unload the assistant's model."""
        engine, self._engine = self._engine, None
        if engine is not None:
            self._say("Stopping the conversion model.")
            engine.stop()
        model, self._model = self._model, None
        if model:
            self._say(f"Unloading {model}.")
            self.unload(model)
        if engine is not None or model:
            self._say(None)
