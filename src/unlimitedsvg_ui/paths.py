"""Where UnlimitedSVG-UI keeps its files: all inside the checkout, like ComfyUI, so deleting the folder removes everything.

    <checkout>/data/history/       one folder per conversion
    <checkout>/data/logs/          the model server's log
    <checkout>/data/cache/         compiled kernels and other caches of the model server
    <checkout>/data/tmp/           temporary files: usvg/ for uploads, vllm/ for the model server
    <checkout>/data/comfyui/       the ComfyUI workflow text-to-SVG uses, if you add one

UNLIMITEDSVG_HOME moves data/ elsewhere. A copy installed without its checkout falls back to the XDG folders.
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IN_CHECKOUT = (ROOT / "pyproject.toml").exists()

# What to tell the user to run, in this system's words.
WINDOWS = os.name == "nt"
INSTALL = "install.bat" if WINDOWS else "./install.sh"
START = "start.bat" if WINDOWS else "./start.sh"
OTHER_PORT = "start.bat -Port 9000" if WINDOWS else "PORT=9000 ./start.sh"


def data_dir():
    if os.environ.get("UNLIMITEDSVG_HOME"):
        return Path(os.environ["UNLIMITEDSVG_HOME"])
    if IN_CHECKOUT:
        return ROOT / "data"
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(base) / "unlimitedsvg-ui"


def history_dir():
    return data_dir() / "history"


def temp_dir():
    """UnlimitedSVG-UI's own temporary files, such as large uploads. The model server uses data/tmp/vllm."""
    return data_dir() / "tmp" / "usvg"


def engine_log():
    """Where the conversion model's output goes when UnlimitedSVG-UI starts it."""
    return data_dir() / "logs" / "engine.log"
