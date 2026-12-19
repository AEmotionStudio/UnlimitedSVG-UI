"""Tests for install.sh and start.sh: what counts as installed, and that nothing is downloaded unasked."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pty = pytest.importorskip("pty", reason="the scripts are for Linux and Mac")

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "install.sh").read_text()
PINS = re.search(r"VLLM_PINS=\((.*)\)", SCRIPT).group(1)
REVISION = re.search(r'MODEL_REVISION="(\w+)"', SCRIPT).group(1)
WEIGHTS, SIZE = re.search(r'WEIGHTS="(.+?)" WEIGHTS_SIZE=(\d+)', SCRIPT).groups()

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the scripts are for Linux")


def program(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + text)
    path.chmod(0o755)


@pytest.fixture
def folder(tmp_path):
    """A checkout where everything is installed; the programs in it are stand-ins that only say they ran."""
    home = tmp_path / "with a space"
    home.mkdir()
    for name in ("install.sh", "start.sh", "uv.lock"):
        shutil.copy(ROOT / name, home / name)
    program(home / ".venv/bin/unlimitedsvg-ui", 'echo "app: $*"\n')
    lock = subprocess.run("cksum < uv.lock", shell=True, cwd=home, capture_output=True, text=True).stdout
    (home / ".venv/.installed-lock").write_text(lock)
    program(home / ".venv-vllm/bin/python", "exit 1\n")
    (home / ".venv-vllm/.usvg-installed").write_text(PINS + "\n")
    model = home / "models/unlimited-svg"
    model.mkdir(parents=True)
    (model / "config.json").write_text("{}")
    (model / ".revision").write_text(REVISION + "\n")
    tools = tmp_path / "tools"
    program(tools / "nvidia-smi", 'case "$*" in *query*) echo "Test GPU, 12282";; *) echo "CUDA Version: 13.0";; esac\n')
    program(tools / "curl", "exit 7\n")                 # no model server is running, and nothing can be fetched
    program(tools / "uv", 'echo "uv $*"\n')
    return home


def environment(folder):
    return {**os.environ, "PATH": f"{folder.parent / 'tools'}:{os.environ['PATH']}", "UNLIMITEDSVG_VLLM_VENV": ""}


def run(folder, *command):
    return subprocess.run(command, cwd=folder, env=environment(folder), stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=30)


def answering(folder, answers, *command):
    """Run a command in a terminal, with these answers typed in."""
    ours, theirs = pty.openpty()
    os.write(ours, answers.encode())
    try:
        return subprocess.run(command, cwd=folder, env=environment(folder), stdin=theirs, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=30).stdout
    finally:
        os.close(ours)
        os.close(theirs)


def complete(folder):
    result = run(folder, "./install.sh", "--check")
    assert result.stdout == result.stderr == ""
    return result.returncode == 0


def test_check_notices_each_missing_part(folder):
    assert complete(folder)
    for part in (".venv/bin/unlimitedsvg-ui", ".venv-vllm/.usvg-installed", "models/unlimited-svg/.revision"):
        (folder / part).rename(folder / "aside")
        assert not complete(folder), part
        (folder / "aside").rename(folder / part)
    assert complete(folder)
    (folder / "uv.lock").write_text("other packages, after a git pull")
    assert not complete(folder)


def test_a_model_put_there_by_hand_counts_when_it_is_whole(folder):
    model = folder / "models/unlimited-svg"
    (model / ".revision").unlink()
    with open(model / WEIGHTS, "wb") as weights:
        weights.truncate(int(SIZE) - 1)
    assert not complete(folder)
    with open(model / WEIGHTS, "wb") as weights:
        weights.truncate(int(SIZE))                     # a hole of the right size: takes no space on disk
    assert complete(folder)


def test_start_asks_nothing_when_everything_is_there(folder):
    said = answering(folder, "", "./start.sh", "--no-browser")
    assert said.strip() == "app: serve --port 8765 --manage-engine"


def test_saying_no_to_the_model_still_opens_the_app(folder):
    shutil.rmtree(folder / "models")
    said = answering(folder, "n\n", "./start.sh", "--no-browser")
    assert "models/unlimited-svg (about 6.3 GB)" in said and "without the model" in said
    assert said.strip().endswith("app: serve --port 8765")       # and it does not try to start the model
    assert not (folder / "models").exists()


def without_vllm(folder):
    """The same checkout on a computer vLLM was never installed on. Its Python notes what it was asked to run."""
    shutil.rmtree(folder / "models")
    shutil.rmtree(folder / ".venv-vllm")
    program(folder / ".venv/bin/python", 'echo "python: $*"\n[[ "$*" != *check* ]]\n')


def test_a_smaller_card_gets_llama(folder):
    without_vllm(folder)
    program(folder.parent / "tools/nvidia-smi",
            'case "$*" in *query*) echo "Small GPU, 8188";; *) echo "CUDA Version: 13.0";; esac\n')
    assert not complete(folder)
    said = run(folder, "./install.sh", "--yes").stdout
    assert "needs a card with 12 GB" in said and "python: -m unlimitedsvg_ui.runner install --yes" in said
    assert not (folder / ".venv-vllm").exists()


def test_llama_can_be_chosen_and_stays_chosen(folder):
    without_vllm(folder)
    said = run(folder, "./install.sh", "--yes", "--llama").stdout
    assert "runner install --yes" in said and "vLLM" not in said
    (folder / "runner").mkdir()
    assert "runner install --yes" in run(folder, "./install.sh", "--yes").stdout
    program(folder / ".venv/bin/python", "exit 0\n")         # everything is there now
    assert complete(folder)
    said = answering(folder, "", "./start.sh", "--no-browser")
    assert said.strip() == "app: serve --port 8765 --manage-engine"


def test_a_mac_gets_llama(folder):
    without_vllm(folder)
    program(folder.parent / "tools/uname", 'case "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n')
    (folder.parent / "tools/nvidia-smi").unlink()
    result = run(folder, "./install.sh", "--yes")
    assert "macOS" in result.stdout and "runner install --yes" in result.stdout and "vLLM" not in result.stdout, result.stderr


def test_saying_no_to_the_app_installs_nothing(folder):
    shutil.rmtree(folder / ".venv")
    said = answering(folder, "n\n", "./start.sh", "--no-browser")
    assert "Nothing installed." in said and "uv sync" not in said and "app:" not in said


def test_without_a_terminal_nothing_is_asked_or_downloaded(folder):
    shutil.rmtree(folder / "models")
    result = run(folder, "./start.sh", "--no-browser")
    assert result.stdout.strip() == "app: serve --port 8765"
    shutil.rmtree(folder / ".venv")
    result = run(folder, "./start.sh", "--no-browser")
    assert result.returncode == 1 and "./install.sh" in result.stderr
