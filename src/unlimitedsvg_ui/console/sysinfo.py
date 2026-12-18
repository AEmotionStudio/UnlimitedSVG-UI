"""What the terminal says about this computer and what is installed.

Every function returns None (or an empty value) when it cannot find out,
so a missing tool or an odd system never stops UnlimitedSVG-UI from starting.
"""

import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from ..gpu import NEEDED_MIB, gpu_info, users
from ..paths import ROOT, data_dir

MODEL_DIR = ROOT / "third_party" / "unlimited-svg" / "model"
VLLM_VENV = Path(os.environ.get("UNLIMITEDSVG_VLLM_VENV", ROOT / ".venv-vllm"))
# Settings read from the environment, shown when set.
ENV_SETTINGS = ("UNLIMITEDSVG_HOME", "UNLIMITEDSVG_ENGINE_URL", "UNLIMITEDSVG_OLLAMA_URL", "UNLIMITEDSVG_GPU_SHARE", "UNLIMITEDSVG_ENGINE_COMMAND",
                "UNLIMITEDSVG_ENGINE_NEEDED_MIB", "UNLIMITEDSVG_VLLM_VENV", "UNLIMITEDSVG_COMFYUI_URL", "UNLIMITEDSVG_COMFYUI_WORKFLOW",
                "CUDA_VISIBLE_DEVICES")


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def os_name():
    text = _read("/etc/os-release") or ""
    match = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', text, re.MULTILINE)
    name = match.group(1) if match else platform.system()
    wsl = "microsoft" in (_read("/proc/version") or "").lower()
    return f"{name}{' (WSL2)' if wsl else ''} · kernel {platform.release()}"


def cpu():
    text = _read("/proc/cpuinfo") or ""
    match = re.search(r"^model name\s*:\s*(.+)$", text, re.MULTILINE)
    name = re.sub(r"\s+", " ", match.group(1)).replace("(R)", "").replace("(TM)", "") if match else platform.processor()
    return {"name": name or None, "threads": os.cpu_count()}


def memory():
    """RAM in MiB: {total, available}, or None."""
    text = _read("/proc/meminfo") or ""
    values = {key: int(value) // 1024 for key, value in re.findall(r"^(\w+):\s+(\d+) kB", text, re.MULTILINE)}
    if "MemTotal" not in values:
        return None
    return {"total": values["MemTotal"], "available": values.get("MemAvailable", values.get("MemFree", 0))}


def disk(path=None):
    """Free and total bytes on the disk holding the data folder."""
    path = Path(path or data_dir())
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        usage = shutil.disk_usage(path)
        return {"free": usage.free, "total": usage.total}
    except OSError:
        return None


def cuda_version():
    try:
        out = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"CUDA (?:UMD )?Version:\s*([\d.]+)", out)
    return match.group(1) if match else None


def gpu():
    info = gpu_info()
    if info is None:
        return None
    info["cuda"] = cuda_version()
    info["users"] = users()
    return info


def ram_cap():
    """Whether the model server will run under its 12 GB RAM cap (same test as scripts/serve_vllm.sh)."""
    if not shutil.which("systemd-run"):
        return False
    try:
        return subprocess.run(["systemd-run", "--user", "--scope", "-q", "true"], capture_output=True,
                              timeout=10, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _size(path):
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def conversion_model():
    """The Unlimited-SVG weights and the model server: {present, size, revision, vllm}."""
    present = (MODEL_DIR / "config.json").exists()
    revision = (_read(MODEL_DIR / ".usvg-revision") or "").strip() or None
    vllm = None
    for info in (VLLM_VENV / "lib").glob("python3*/site-packages/vllm-*.dist-info"):
        vllm = info.name.removeprefix("vllm-").removesuffix(".dist-info")
        break
    return {"present": present, "size": _size(MODEL_DIR) if present else 0, "revision": revision,
            "vllm": vllm, "server": (VLLM_VENV / "bin" / "python").exists()}


def assistant_models(ollama, total_mib=None):
    """Ollama's models for the assistant: {models: [...], default, problem}. Each model: name, size, fits, loaded."""
    from .. import agent

    try:
        models = ollama.models()
    except agent.OllamaError as error:
        return {"models": [], "default": None, "problem": str(error)}
    try:
        loaded = set(ollama.loaded())
    except agent.OllamaError:
        loaded = set()
    for model in models:
        # The same rule as the page's model list (web/app.py, /api/assistant).
        model["fits"] = total_mib is None or model["size"] / 2**20 + 1500 < total_mib
        model["loaded"] = model["name"] in loaded
    preferred = [m["name"] for m in models if m["name"] in agent.PREFERRED] \
        or [m["name"] for m in models if m["fits"]] or [m["name"] for m in models]
    preferred.sort(key=lambda name: agent.PREFERRED.index(name) if name in agent.PREFERRED else 99)
    return {"models": models, "default": preferred[0] if preferred else None, "problem": None, "url": ollama.url}


def environment():
    return {name: os.environ[name] for name in ENV_SETTINGS if os.environ.get(name)}


def collect(ollama=None):
    """Everything the banner shows, gathered once at start."""
    from .. import agent

    card = gpu()
    return {
        "os": os_name(), "cpu": cpu(), "memory": memory(), "disk": disk(), "gpu": card,
        "needed_mib": int(os.environ.get("UNLIMITEDSVG_ENGINE_NEEDED_MIB", NEEDED_MIB)),
        "model": conversion_model(),
        "assistant": assistant_models(ollama or agent.Ollama(), card["total"] if card else None),
        "env": environment(), "ram_cap": ram_cap(), "data": str(data_dir()),
    }
