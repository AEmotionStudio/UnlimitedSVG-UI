"""The programs that can run the conversion model, and setting up the one that works almost anywhere.

vLLM        Linux with an NVIDIA card of 12 GB. Installed by install.sh, started by scripts/serve_vllm.sh.
llama.cpp   Windows, Linux and Apple Silicon Macs, with any graphics card of 8 GB, or slowly without one.
            This module downloads it into runner/, and its copy of the model into models/unlimited-svg-gguf/.

install.sh and install.ps1 use this module as a command:

    python -m unlimitedsvg_ui.runner install [--yes]    say what will be downloaded, ask, then install
    python -m unlimitedsvg_ui.runner check              say nothing; succeed if there is nothing to install
    python -m unlimitedsvg_ui.runner manage             say nothing; succeed if the app should start the model itself
"""

import argparse
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .gpu import NEEDED_MIB, free_mib
from .paths import ROOT, data_dir

PORT = 10000

# ---- vLLM -----------------------------------------------------------------
VLLM_SCRIPT = ROOT / "scripts" / "serve_vllm.sh"
VLLM_MODEL = ROOT / "models" / "unlimited-svg"


def vllm_python():
    return Path(os.environ.get("UNLIMITEDSVG_VLLM_VENV") or ROOT / ".venv-vllm") / "bin" / "python"


def vllm_ready():
    return os.name == "posix" and VLLM_SCRIPT.exists() and vllm_python().exists() and (VLLM_MODEL / "config.json").exists()


# ---- llama.cpp ------------------------------------------------------------
# Our builds, from github.com/AEmotionStudio/llama.cpp-unlimited-svg: llama.cpp with the changes the model needs.
VERSION = "v1"
BUILDS_URL = f"https://github.com/AEmotionStudio/llama.cpp-unlimited-svg/releases/download/{VERSION}"
# Converted from the weights vLLM runs; see models/README.md.
MODEL_URL = ("https://huggingface.co/AEmotionStudio/Unlimited-SVG-GGUF/resolve/"
             "4c99c490f44505d39d16c0d8ee76b2a920cc7814")


@dataclass(frozen=True)
class File:
    name: str
    size: int
    sha256: str


BUILDS = {
    ("Linux", "x86_64"): File("llama-server-linux-x64-vulkan.tar.gz", 29319078, "7718b71a8f384cb05e9a1473091c77f95cbc089da92283d3b61d14b7d97d84f7"),
    ("Windows", "x86_64"): File("llama-server-windows-x64-vulkan.zip", 22503437, "78f4c45a2872118918ccfc608bec6806ebbb90fd2812659fa08a8a471c7ff2af"),
    ("Darwin", "arm64"): File("llama-server-macos-arm64-metal.tar.gz", 7299654, "a56fdb64fec84263d3c64913f83303a83b200f63e37162696898cabf77e27736"),
}
DECODER = File("Unlimited-SVG-Q8_0.gguf", 3125988800, "d2c5a4baf02f8245be86e90dd8f1cc46efec7af234ea93f80faa73f48904aa6f")
ENCODER = File("mmproj-Unlimited-SVG-F16.gguf", 866402816, "e3f056ace757bf9d64a31ba2f97f604a7bf0f4be8035bc069d21e3ab8a69f799")
RUNNER_DIR = ROOT / "runner"
MODEL_DIR = ROOT / "models" / "unlimited-svg-gguf"

CARD_MIB = 7600            # an 8 GB card, or what a 16 GB Mac lets its graphics use
LLAMA_NEEDED_MIB = 6600    # measured: 26 conversions in a row with this much free
MEMORY_MIB = 11000         # RAM to run it on the processor: a 12 GB computer or more
# Graphics built into a processor. They report the computer's own memory as theirs and are slower than the processor.
BUILT_IN = re.compile(r"\b(U?HD|Iris|Xe) |Intel(\(R\))? Graphics|Arc(\(TM\))? Graphics|Radeon(\(TM\))? (Vega \d+ |\d{3,4}[MS] )?Graphics|llvmpipe|SwiftShader",
                      re.IGNORECASE)


class SetupError(RuntimeError):
    """The runner could not be set up. The message is shown to the user."""


def system():
    """This computer as (system, processor), in the words BUILDS uses."""
    machine = platform.machine().lower()
    return platform.system(), {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)


def build():
    return BUILDS.get(system())


def server():
    return RUNNER_DIR / ("llama-server.exe" if os.name == "nt" else "llama-server")


def _says(path, text):
    try:
        return path.read_text(encoding="utf-8").strip() == text
    except OSError:
        return False


def program_ready():
    return server().exists() and _says(RUNNER_DIR / ".version", VERSION)


def _whole(file):
    try:
        return (MODEL_DIR / file.name).stat().st_size == file.size
    except OSError:
        return False


def model_ready():
    return _whole(DECODER) and _whole(ENCODER)


def llama_ready():
    return program_ready() and model_ready()


def parse_devices(text):
    """llama-server --list-devices, as [{id, name, total, free}] in MiB."""
    return [{"id": found[1], "name": found[2], "total": int(found[3]), "free": int(found[4])}
            for found in re.finditer(r"^\s+(\w+): (.+) \((\d+) MiB, (\d+) MiB free\)\s*$", text, re.MULTILINE)]


def devices():
    if not server().exists():
        return []
    try:
        done = subprocess.run([str(server()), "--list-devices"], capture_output=True, text=True, timeout=60,
                              env=environment(), encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_devices(done.stdout + "\n" + done.stderr)


def choose(found):
    """The graphics card to use from devices(), or None for the processor. UNLIMITEDSVG_DEVICE decides when set."""
    wanted = os.environ.get("UNLIMITEDSVG_DEVICE")
    if wanted:
        return next((device for device in found if device["id"].lower() == wanted.lower()), None)
    fitting = [device for device in found if device["total"] >= CARD_MIB and not BUILT_IN.search(device["name"])]
    return max(fitting, key=lambda device: device["total"], default=None)


def environment():
    """The variables llama-server runs with: drivers keep their prepared shaders in data/cache, not the home folder."""
    cache = data_dir() / "cache"
    (cache / "nvidia").mkdir(parents=True, exist_ok=True)      # NVIDIA's driver keeps nothing if this is missing
    return {**os.environ, "XDG_CACHE_HOME": str(cache), "MESA_SHADER_CACHE_DIR": str(cache / "mesa"),
            "__GL_SHADER_DISK_CACHE_PATH": str(cache / "nvidia"), "LLAMA_CACHE": str(cache / "llama"),
            "LLAMA_ARG_OFFLINE": "1"}


def llama_command(device):
    """llama-server for one conversion at a time. With an 8-bit token cache it fits an 8 GB card."""
    where = ["--device", device["id"], "-ngl", "99"] if device else ["--device", "none", "--no-mmproj-offload"]
    return [str(server()), "-m", str(MODEL_DIR / DECODER.name), "--mmproj", str(MODEL_DIR / ENCODER.name), *where,
            "-c", "32768", "-np", "1", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--cache-ram", "0", "--fit", "off",
            "--jinja", "--no-ui", "--offline", "--alias", "Unlimited-SVG", "--host", "127.0.0.1", "--port", str(PORT)]


# ---- which one to start ---------------------------------------------------

@dataclass
class Runner:
    name: str                               # "vLLM" or "llama.cpp"
    command: list
    env: dict | None = None                 # None: this program's own
    needed: int = 0                         # graphics memory in MiB that must be free to start; 0 for the processor
    free: object = field(default=free_mib)  # how to read the free graphics memory
    device: dict | None = None              # the card llama.cpp uses; None for vLLM and for the processor
    on_cpu: bool = False


def installed():
    """The name of the runner that will be used, or None. UNLIMITEDSVG_RUNNER=llama.cpp or vLLM picks between two."""
    ready = [name for name, there in (("vLLM", vllm_ready()), ("llama.cpp", llama_ready())) if there]
    wanted = os.environ.get("UNLIMITEDSVG_RUNNER", "").lower()
    return next((name for name in ready if name.lower() == wanted), ready[0] if ready else None)


def current():
    """The installed runner, ready to start, or None."""
    name = installed()
    if name == "vLLM":
        return Runner("vLLM", ["bash", str(VLLM_SCRIPT)], needed=NEEDED_MIB)
    if name is None:
        return None
    card = choose(devices())
    nvidia = card is not None and "NVIDIA" in card["name"].upper()
    return Runner("llama.cpp", llama_command(card), environment(), LLAMA_NEEDED_MIB if card else 0,
                  free_mib if nvidia else lambda: None, card, on_cpu=card is None)


# ---- installing -----------------------------------------------------------

def _checksum(path):
    digest = hashlib.sha256()
    with open(path, "rb") as data:
        while block := data.read(4 << 20):
            digest.update(block)
    return digest.hexdigest()


def _bar(name, done, size):
    share = done / size if size else 1
    print(f"\r  {name}  {'█' * int(share * 24):<24} {share:4.0%}  {done / 1e9:.2f} of {size / 1e9:.2f} GB", end="", flush=True)


def download(url, target, file, tries=5):
    """Fetch a file and check it. What an interrupted download left in target.part is kept and continued."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    show = sys.stdout.isatty()
    trouble = None
    for attempt in range(tries):
        have = part.stat().st_size if part.exists() else 0
        if have > file.size:
            part.unlink()
            have = 0
        if have < file.size:
            if attempt:
                time.sleep(min(2 ** attempt, 15))
            try:
                with httpx.stream("GET", url, headers={"Range": f"bytes={have}-"} if have else {}, follow_redirects=True,
                                  timeout=httpx.Timeout(60, connect=20)) as response:
                    if response.status_code not in (200, 206):
                        trouble = f"the server answered {response.status_code}"
                        continue
                    if response.status_code == 200:      # the whole file, whatever was asked for
                        have = 0
                    with open(part, "ab" if have else "wb") as out:
                        shown = 0.0
                        for block in response.iter_raw(1 << 16):
                            out.write(block)
                            have += len(block)
                            if show and time.monotonic() - shown > 0.2:
                                shown = time.monotonic()
                                _bar(file.name, have, file.size)
            except httpx.HTTPError as error:
                trouble = str(error) or type(error).__name__
                continue
            if show:
                _bar(file.name, have, file.size)
                print()
            if have < file.size:
                trouble = "the connection closed early"
                continue
        if _checksum(part) == file.sha256:
            os.replace(part, target)
            return
        part.unlink()
        trouble = "what arrived did not match its checksum"
    raise SetupError(f"Could not download {file.name}: {trouble}. Run this again to continue.")


def install_program():
    file = build()
    archive = RUNNER_DIR.parent / "data" / "tmp" / file.name
    download(f"{BUILDS_URL}/{file.name}", archive, file)
    fresh = RUNNER_DIR.with_name("runner.new")
    shutil.rmtree(fresh, ignore_errors=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(fresh)
    else:
        with tarfile.open(archive) as packed:
            packed.extractall(fresh, filter="data")
    (fresh / ".version").write_text(VERSION + "\n", encoding="utf-8")
    shutil.rmtree(RUNNER_DIR, ignore_errors=True)
    os.replace(fresh, RUNNER_DIR)
    archive.unlink()


def problem():
    """Why this computer cannot run the model at all, or None."""
    from .console.sysinfo import memory

    if build() is None:
        name, machine = system()
        if name == "Darwin":
            return "The model needs a Mac with Apple Silicon; this one has an Intel processor."
        return f"There is no model runner for {name} on {machine}."
    ram = memory()
    if ram and ram["total"] < 6500:
        return f"The model needs a computer with at least 8 GB of memory; this one has {ram['total'] / 1024:.0f} GB."
    if ram and ram["total"] < MEMORY_MIB and program_ready() and not choose(devices()):
        return (f"The model needs a graphics card with 8 GB of memory of its own, or 12 GB of memory to run on the "
                f"processor; this computer has {ram['total'] / 1024:.0f} GB.")
    return None


def _ask(question, yes):
    if yes:
        return True
    if not sys.stdin.isatty():
        raise SetupError("Run the installer with --yes to install without being asked.")
    answer = input(f"{question} [Y/n] ").strip().lower()
    return not answer or answer.startswith("y")


def install(yes=False):
    """Set up llama.cpp and its model. Returns whether images can be converted afterwards."""
    reason = problem()
    if reason:
        print(f"  {reason}\n  UnlimitedSVG-UI opens for editing and exporting. It can also use a model server on "
              "another computer:\n  see 'Other computers' in README.md.")
        return False
    missing = [(url, file) for url, file in ((MODEL_URL, DECODER), (MODEL_URL, ENCODER)) if not _whole(file)]
    if not program_ready() or missing:
        size = sum(file.size for _, file in missing) + (0 if program_ready() else build().size)
        print("  To convert images on this computer: the Unlimited-SVG model, in models/unlimited-svg-gguf, and\n"
              "  llama.cpp, which runs it, in runner. Without them you can still edit and export.")
        if not _ask(f"Download them, about {size / 1e9:.1f} GB?", yes):
            return False
        free = shutil.disk_usage(ROOT).free
        if free < size * 1.05:
            raise SetupError(f"This needs about {size / 1e9:.1f} GB of free disk here; there is {free / 1e9:.1f} GB.")
    if not program_ready():
        install_program()
    found = devices()
    card = choose(found)
    if card:
        print(f"  Graphics card: {card['name']}, {card['total'] / 1024:.0f} GB")
    else:
        seen = ", ".join(f"{device['name']} ({device['total'] / 1024:.0f} GB)" for device in found) or "none"
        print(f"  No graphics card the model can use. It needs one with 8 GB of memory of its own. Found: {seen}.")
        if problem():
            print(f"  {problem()}\n  UnlimitedSVG-UI opens for editing and exporting.")
            return False
        print("  It can run on the processor instead, which is slow: from about a minute for an icon to ten or more\n"
              "  for a busy picture.")
        if missing and not _ask("Download the model for that?", yes):
            return False
    for url, file in missing:
        download(f"{url}/{file.name}", MODEL_DIR / file.name, file)
    print("  The first conversion takes up to a minute longer, while the graphics driver prepares the model."
          if card and system()[0] != "Darwin" else "  Ready.")
    return True


def _running():
    try:
        return httpx.get(f"http://127.0.0.1:{PORT}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m unlimitedsvg_ui.runner")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install")
    setup.add_argument("--yes", action="store_true")
    commands.add_parser("check")
    commands.add_parser("manage")
    args = parser.parse_args(argv)
    if args.command == "manage":
        return 0 if installed() and not _running() else 1
    if args.command == "check":
        return 0 if vllm_ready() or llama_ready() or problem() else 1
    try:
        install(args.yes)
    except SetupError as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run this again to continue where it left off.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
