#!/usr/bin/env bash
# Set up UnlimitedSVG-UI in this folder. Everything it installs stays here: delete the folder to remove UnlimitedSVG-UI.
#
#   ./install.sh          check this computer, say what will be downloaded, ask, then install
#   ./install.sh --yes    the same without asking
#
# Safe to run again: finished steps are skipped, and an interrupted download picks up where it stopped.
#
#   .uv/             uv itself (if it is not installed already), its Python 3.12 and its download cache
#   .venv/           UnlimitedSVG-UI
#   .venv-vllm/      vLLM, the server that runs the conversion model
#   third_party/unlimited-svg/model/   the model's weights, from Hugging Face
#   data/            conversion history, logs and caches, made when UnlimitedSVG-UI runs

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

YES=0
case "${1:-}" in
  -y|--yes) YES=1 ;;
  "") ;;
  *) echo "usage: ./install.sh [--yes]" >&2; exit 2 ;;
esac

# The model's pinned revision and the model server's pinned packages (from Baidu's README).
MODEL_REPO="baidu/Unlimited-SVG"
MODEL_REVISION="b639846504cd82058351bd2db65da17c4a848b6c"
MODEL_DIR="$ROOT/third_party/unlimited-svg/model"
VLLM_VENV="$ROOT/.venv-vllm"
VLLM_PINS=(vllm==0.33.0 torch==2.14.0 nvidia-cudnn-cu13==9.24.0.43 openai==3.60.0 pillow==13.0.0)
MIN_GPU_MIB=11000      # a 12 GB card reports about 12,200
MIN_CUDA_MAJOR=13

# Keep uv's Python and download cache in this folder too.
UV_DIR="$ROOT/.uv"
export UV_PYTHON_INSTALL_DIR="$UV_DIR/python" UV_CACHE_DIR="$UV_DIR/cache" UV_PYTHON_PREFERENCE=only-managed

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32mok\033[0m    %s\n' "$*"; }
todo() { printf '  \033[33mtodo\033[0m  %s\n' "$*"; }
fail() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
bold "Checking this computer"

case "$(uname -s)" in
  Linux) ;;
  Darwin) fail "UnlimitedSVG-UI's model server needs an NVIDIA GPU on Linux, so it cannot run on a Mac.
The workspace can still use a model server on another computer: see 'Other computers' in README.md." ;;
  *) fail "UnlimitedSVG-UI's model server needs Linux. On Windows, run this inside WSL2 (Ubuntu works)." ;;
esac
[[ "$(uname -m)" == x86_64 ]] || fail "UnlimitedSVG-UI's model server needs an x86-64 processor; this one is $(uname -m)."
ok "Linux on x86-64$(grep -qi microsoft /proc/version 2>/dev/null && echo ' (WSL2)')"

command -v nvidia-smi >/dev/null || fail "No NVIDIA driver found (nvidia-smi is missing). Install your distribution's NVIDIA driver, then run this again."
gpu_line="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1)" \
  || fail "nvidia-smi could not read the GPU. Check that the NVIDIA driver is loaded (a reboot after installing it is often needed)."
gpu_name="${gpu_line%,*}"; gpu_mib="${gpu_line##*, }"
[[ "$gpu_mib" =~ ^[0-9]+$ ]] || fail "Could not read the GPU's memory from nvidia-smi: '$gpu_line'"
(( gpu_mib >= MIN_GPU_MIB )) || fail "$gpu_name has $(((gpu_mib + 512) / 1024)) GB of memory; the model needs a card with 12 GB."
ok "$gpu_name, $(((gpu_mib + 512) / 1024)) GB"

cuda="$(nvidia-smi | grep -oE 'CUDA (UMD )?Version: *[0-9]+(\.[0-9]+)?' | grep -oE '[0-9]+(\.[0-9]+)?$' | head -1 || true)"
if [[ -z "$cuda" ]]; then
  echo "  ??    Could not read which CUDA version the driver supports; it needs $MIN_CUDA_MAJOR or newer. Carrying on."
elif (( ${cuda%%.*} < MIN_CUDA_MAJOR )); then
  fail "The NVIDIA driver supports CUDA $cuda; the model server needs CUDA $MIN_CUDA_MAJOR. Update the NVIDIA driver, then run this again."
else
  ok "driver supports CUDA $cuda"
fi

# ---------------------------------------------------------------------------
# What is left to do, and how much it downloads.
need_gb=0
steps=()

if [[ -x "$UV_DIR/bin/uv" ]]; then UV="$UV_DIR/bin/uv"
elif command -v uv >/dev/null; then UV="$(command -v uv)"
else UV=""; steps+=("uv, put in .uv/bin (about 20 MB)")
fi

[[ -x "$ROOT/.venv/bin/unlimitedsvg-ui" ]] || { steps+=("UnlimitedSVG-UI itself, in .venv (about 0.8 GB)"); need_gb=$((need_gb + 1)); }

vllm_stamp="$VLLM_VENV/.usvg-installed"
if [[ ! -f "$vllm_stamp" || "$(cat "$vllm_stamp")" != "${VLLM_PINS[*]}" ]]; then
  steps+=("the model server (vLLM, PyTorch and CUDA libraries), in .venv-vllm (about 9 GB)"); need_gb=$((need_gb + 10))
fi

model_stamp="$MODEL_DIR/.usvg-revision"
if [[ ! -f "$model_stamp" || "$(cat "$model_stamp")" != "$MODEL_REVISION" ]]; then
  steps+=("the model's weights from Hugging Face, in third_party/unlimited-svg/model (about 6.3 GB)"); need_gb=$((need_gb + 7))
fi

if (( need_gb > 0 )); then
  free_gb=$(( $(df -Pk "$ROOT" | awk 'NR==2 {print $4}') / 1024 / 1024 ))
  (( free_gb >= need_gb )) || fail "This needs about $need_gb GB of free disk here; there is $free_gb GB."
  ok "$free_gb GB free on this disk"
fi

if (( ${#steps[@]} == 0 )); then
  echo
  bold "Everything is installed. Checking the model server's settings."
else
  echo
  bold "To install, in $ROOT:"
  for step in "${steps[@]}"; do todo "$step"; done
  echo
  echo "Nothing is written outside this folder."
  if (( ! YES )); then
    [[ -t 0 ]] || fail "Run ./install.sh --yes to install without being asked."
    read -r -p "Continue? [Y/n] " answer
    [[ -z "$answer" || "$answer" =~ ^[Yy] ]] || { echo "Nothing installed."; exit 0; }
  fi
fi

# ---------------------------------------------------------------------------
if [[ -z "$UV" ]]; then
  bold "Downloading uv"
  command -v curl >/dev/null || fail "curl is needed to download uv. Install curl, or install uv yourself (https://docs.astral.sh/uv/)."
  base="https://github.com/astral-sh/uv/releases/latest/download"
  archive="uv-x86_64-unknown-linux-gnu.tar.gz"
  work="$UV_DIR/download"
  rm -rf "$work"; mkdir -p "$work" "$UV_DIR/bin"
  curl -fL --progress-bar -o "$work/$archive" "$base/$archive"
  curl -fsSL -o "$work/$archive.sha256" "$base/$archive.sha256"
  (cd "$work" && sha256sum -c --quiet "$archive.sha256") || fail "The uv download did not match its checksum. Run this again."
  tar -xzf "$work/$archive" -C "$work"
  mv "$work"/uv-x86_64-unknown-linux-gnu/uv "$work"/uv-x86_64-unknown-linux-gnu/uvx "$UV_DIR/bin/"
  rm -rf "$work"
  UV="$UV_DIR/bin/uv"
fi
ok "uv $("$UV" --version | awk '{print $2}')"

bold "Installing UnlimitedSVG-UI"
"$UV" sync --locked --python 3.12
ok "UnlimitedSVG-UI in .venv"

bold "Installing the model server"
if [[ -f "$vllm_stamp" && "$(cat "$vllm_stamp")" == "${VLLM_PINS[*]}" ]]; then
  ok "already installed"
else
  [[ -x "$VLLM_VENV/bin/python" ]] || "$UV" venv --relocatable --python 3.12 "$VLLM_VENV"
  "$UV" pip install --python "$VLLM_VENV/bin/python" "${VLLM_PINS[@]}"
fi
# Every time, in case vLLM was reinstalled: the patch only sets three values.
"$VLLM_VENV/bin/python" scripts/patch_vllm.py >/dev/null
echo "${VLLM_PINS[*]}" > "$vllm_stamp"
ok "vLLM in .venv-vllm, set to 2048 x 2048 images"

bold "Downloading the model"
if [[ -f "$model_stamp" && "$(cat "$model_stamp")" == "$MODEL_REVISION" ]]; then
  ok "already downloaded"
else
  mkdir -p "$MODEL_DIR"
  HF_HOME="$ROOT/data/cache/huggingface" HF_HUB_DISABLE_TELEMETRY=1 \
    "$VLLM_VENV/bin/python" -m huggingface_hub.cli.hf download "$MODEL_REPO" \
    --revision "$MODEL_REVISION" --exclude "assets/*" --local-dir "$MODEL_DIR"
  [[ -f "$MODEL_DIR/config.json" ]] || fail "The model download did not finish. Run ./install.sh again to resume it."
  echo "$MODEL_REVISION" > "$model_stamp"
  ok "Unlimited-SVG at revision ${MODEL_REVISION:0:7}"
fi

# ---------------------------------------------------------------------------
echo
bold "UnlimitedSVG-UI is installed."
echo "Start it with ./start.sh. The first start takes a few minutes while the model server prepares its kernels."
if ! command -v ollama >/dev/null; then
  echo
  echo "Optional: the Assistant tab needs Ollama (https://ollama.com) and a model that can call tools."
  echo "Converting and editing work without it."
fi
