#!/usr/bin/env bash
# Set up UnlimitedSVG-UI in this folder. Everything it installs stays here: delete the folder to remove UnlimitedSVG-UI.
#
#   ./install.sh          check this computer, say what will be downloaded, ask, then install
#   ./install.sh --yes    the same without asking
#   ./install.sh --check  say nothing; succeed only if there is nothing to install
#   ./install.sh --llama  run the model with llama.cpp even where vLLM would work: a 4 GB download instead of 15
#
# Linux with an NVIDIA card of 12 GB runs the model with vLLM. Macs with Apple Silicon and other Linux computers
# use llama.cpp, which src/unlimitedsvg_ui/runner.py sets up. On Windows, use install.bat.
#
# ./start.sh runs this by itself when something is missing.
#
# Safe to run again: finished steps are skipped, and an interrupted download picks up where it stopped.
#
#   .uv/             uv itself (if it is not installed already), its Python 3.12 and its download cache
#   .venv/           UnlimitedSVG-UI
#   .venv-vllm/      vLLM, the server that runs the conversion model, or
#   runner/          llama.cpp, the other program that can
#   models/          the conversion model, from Hugging Face
#   data/            conversion history, logs and caches, made when UnlimitedSVG-UI runs

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

YES=0 CHECK=0 LLAMA=0
for arg in "$@"; do
  case "$arg" in
    -y|--yes) YES=1 ;;
    --check) CHECK=1 ;;
    --llama) LLAMA=1 ;;
    *) echo "usage: ./install.sh [--yes] [--llama] | --check" >&2; exit 2 ;;
  esac
done

# The model, from our mirror: an unmodified copy of baidu/Unlimited-SVG at revision b639846.
MODEL_REPO="AEmotionStudio/Unlimited-SVG"
MODEL_REVISION="de8e4f693ec8ba851175cccee33ecf83150e51b9"
MODEL_DIR="$ROOT/models/unlimited-svg"
WEIGHTS="model-00001-of-000001.safetensors" WEIGHTS_SIZE=6672547088
# The model server's pinned packages (from Baidu's README).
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
# What is here already.
holds() { [[ -f "$1" && "$(cat "$1")" == "$2" ]]; }       # a file says exactly this

app_stamp="$ROOT/.venv/.installed-lock"                   # which uv.lock the app's packages came from
lock="$(cksum < uv.lock)"
NEED_APP=0; NEED_SERVER=0; NEED_MODEL=0
[[ -x "$ROOT/.venv/bin/unlimitedsvg-ui" ]] && holds "$app_stamp" "$lock" || NEED_APP=1
vllm_stamp="$VLLM_VENV/.usvg-installed"
holds "$vllm_stamp" "${VLLM_PINS[*]}" || NEED_SERVER=1

# The model is ready when this script finished downloading it, or when someone put the files there by hand.
model_stamp="$MODEL_DIR/.revision"
model_ready() {
  holds "$model_stamp" "$MODEL_REVISION" && return
  [[ ! -f "$model_stamp" && -f "$MODEL_DIR/config.json" && -f "$MODEL_DIR/$WEIGHTS" ]] \
    && (( $(wc -c < "$MODEL_DIR/$WEIGHTS") == WEIGHTS_SIZE ))
}
model_ready || NEED_MODEL=1

runner() { "$ROOT/.venv/bin/python" -m unlimitedsvg_ui.runner "$@"; }      # llama.cpp and its model

if (( CHECK )); then
  (( NEED_APP )) && exit 1
  (( NEED_SERVER + NEED_MODEL == 0 )) && exit 0
  [[ -x "$ROOT/.venv/bin/python" ]] && runner check >/dev/null 2>&1 && exit 0 || exit 1
fi

# ---------------------------------------------------------------------------
bold "Checking this computer"

# vLLM needs all of this. Anything else is not a reason to stop: llama.cpp runs in far more places.
NO_VLLM=""
vllm_fits() {
  [[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || { NO_VLLM="it is made for Linux on x86-64"; return 1; }
  command -v nvidia-smi >/dev/null || { NO_VLLM="no NVIDIA driver was found (nvidia-smi is missing)"; return 1; }
  local line mib cuda
  line="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1)" || true
  mib="${line##*, }"
  [[ "$mib" =~ ^[0-9]+$ ]] || { NO_VLLM="nvidia-smi could not read the graphics card"; return 1; }
  ok "${line%,*}, $(((mib + 512) / 1024)) GB"
  (( mib >= MIN_GPU_MIB )) || { NO_VLLM="it needs a card with 12 GB"; return 1; }
  cuda="$(nvidia-smi | grep -oE 'CUDA (UMD )?Version: *[0-9]+(\.[0-9]+)?' | grep -oE '[0-9]+(\.[0-9]+)?$' | head -1 || true)"
  if [[ -z "$cuda" ]]; then
    echo "  ??    Could not read which CUDA version the driver supports; vLLM needs $MIN_CUDA_MAJOR or newer. Carrying on."
  elif (( ${cuda%%.*} < MIN_CUDA_MAJOR )); then
    NO_VLLM="the NVIDIA driver supports CUDA $cuda and it needs $MIN_CUDA_MAJOR; updating the driver would fix that"; return 1
  else
    ok "driver supports CUDA $cuda"
  fi
}

case "$(uname -s)" in
  Linux) ok "Linux on $(uname -m)$(grep -qi microsoft /proc/version 2>/dev/null && echo ' (WSL2)')" ;;
  Darwin) ok "macOS $(sw_vers -productVersion 2>/dev/null) on $(uname -m)" ;;
  *) fail "On Windows, run install.bat instead. This script is for Linux and Mac." ;;
esac
(( NEED_SERVER )) && [[ -d "$ROOT/runner" ]] && LLAMA=1      # chosen before, and vLLM is not there
if (( NEED_SERVER + NEED_MODEL )) && { (( LLAMA )) || ! vllm_fits; }; then
  (( LLAMA )) || [[ "$(uname -s)" == Darwin ]] || echo "        vLLM cannot be used here: $NO_VLLM. Using llama.cpp instead."
  LLAMA=1
else
  LLAMA=0
fi

# ---------------------------------------------------------------------------
# What to install: the app, and what converting images on this computer takes. Each is asked about.
ask() {
  (( YES )) && return 0
  [[ -t 0 ]] || fail "Run ./install.sh --yes to install without being asked."
  local answer
  read -r -p "$1 [Y/n] " answer
  [[ -z "$answer" || "$answer" =~ ^[Yy] ]]
}

if [[ -x "$UV_DIR/bin/uv" ]]; then UV="$UV_DIR/bin/uv"
elif command -v uv >/dev/null; then UV="$(command -v uv)"
else UV=""
fi

echo
if (( LLAMA )); then
  (( NEED_APP == 0 )) || bold "To install, in $ROOT (nothing is written outside it):"
elif (( NEED_APP + NEED_SERVER + NEED_MODEL == 0 )); then
  bold "Everything is installed. Checking the model server's settings."
else
  bold "To install, in $ROOT (nothing is written outside it):"
fi
need_gb=0
if (( NEED_APP )); then
  size="about 0.8 GB"; [[ -f "$app_stamp" ]] && size="an update; only what changed is downloaded"
  todo "UnlimitedSVG-UI's own packages, in .venv ($size)$([[ -n "$UV" ]] || echo ', and uv to fetch them, in .uv/bin (20 MB)')"
  ask "Install them?" || { echo "Nothing installed."; exit 1; }
  need_gb=1
fi
CONVERT=1
if (( ! LLAMA && NEED_SERVER + NEED_MODEL )); then
  size=0
  (( NEED_SERVER )) && { todo "the model server (vLLM, PyTorch and CUDA libraries), in .venv-vllm (about 9 GB)"; size=$((size + 9)); need_gb=$((need_gb + 10)); }
  (( NEED_MODEL )) && { todo "the Unlimited-SVG model, in models/unlimited-svg (about 6.3 GB)"; size=$((size + 6)); need_gb=$((need_gb + 7)); }
  echo "  Converting images on this computer needs this. Without it you can still edit and export."
  if ! ask "Download it, about $size GB?"; then
    CONVERT=0; need_gb=$NEED_APP
  fi
fi

if (( need_gb > 0 )); then
  free_gb=$(( $(df -Pk "$ROOT" | awk 'NR==2 {print $4}') / 1024 / 1024 ))
  (( free_gb >= need_gb )) || fail "This needs about $need_gb GB of free disk here; there is $free_gb GB."
  ok "$free_gb GB free on this disk"
fi

# ---------------------------------------------------------------------------
if [[ -z "$UV" ]]; then
  bold "Downloading uv"
  command -v curl >/dev/null || fail "curl is needed to download uv. Install curl, or install uv yourself (https://docs.astral.sh/uv/)."
  base="https://github.com/astral-sh/uv/releases/latest/download"
  case "$(uname -s) $(uname -m)" in
    "Linux x86_64") target="x86_64-unknown-linux-gnu" ;;
    "Linux aarch64") target="aarch64-unknown-linux-gnu" ;;
    "Darwin arm64") target="aarch64-apple-darwin" ;;
    "Darwin x86_64") target="x86_64-apple-darwin" ;;
    *) fail "There is no uv download for this computer. Install uv yourself (https://docs.astral.sh/uv/), then run this again." ;;
  esac
  archive="uv-$target.tar.gz"
  work="$UV_DIR/download"
  rm -rf "$work"; mkdir -p "$work" "$UV_DIR/bin"
  curl -fL --progress-bar -o "$work/$archive" "$base/$archive"
  curl -fsSL -o "$work/$archive.sha256" "$base/$archive.sha256"
  if command -v sha256sum >/dev/null; then sum="$(sha256sum < "$work/$archive")"; else sum="$(shasum -a 256 < "$work/$archive")"; fi
  [[ "${sum%% *}" == "$(awk '{print $1; exit}' "$work/$archive.sha256")" ]] || fail "The uv download did not match its checksum. Run this again."
  tar -xzf "$work/$archive" -C "$work"
  mv "$work/uv-$target/uv" "$work/uv-$target/uvx" "$UV_DIR/bin/"
  rm -rf "$work"
  UV="$UV_DIR/bin/uv"
fi
ok "uv $("$UV" --version | awk '{print $2}')"

bold "Installing UnlimitedSVG-UI"
"$UV" sync --locked --python 3.12
echo "$lock" > "$app_stamp"
ok "UnlimitedSVG-UI in .venv"

if (( LLAMA )); then
  bold "The conversion model"
  if (( YES )); then runner install --yes; else runner install; fi
  echo
  bold "UnlimitedSVG-UI is installed."
  [[ -n "${STARTING:-}" ]] || echo "Start it with ./start.sh."
  exit 0
fi

if (( ! CONVERT )); then
  echo
  bold "UnlimitedSVG-UI is installed, without the model."
  echo "./start.sh opens it for editing, and asks about the model again next time."
  exit 0
fi

bold "Installing the model server"
if (( ! NEED_SERVER )); then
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
if (( ! NEED_MODEL )); then
  ok "already in models/unlimited-svg"
else
  mkdir -p "$MODEL_DIR"
  HF_HOME="$ROOT/data/cache/huggingface" HF_HUB_DISABLE_TELEMETRY=1 \
    "$VLLM_VENV/bin/python" -m huggingface_hub.cli.hf download "$MODEL_REPO" \
    --revision "$MODEL_REVISION" --local-dir "$MODEL_DIR"
  [[ -f "$MODEL_DIR/config.json" ]] || fail "The model download did not finish. Run ./install.sh again to resume it."
  echo "$MODEL_REVISION" > "$model_stamp"
  ok "Unlimited-SVG at revision ${MODEL_REVISION:0:7}"
fi

# ---------------------------------------------------------------------------
echo
bold "UnlimitedSVG-UI is installed."
[[ -n "${STARTING:-}" ]] || echo "Start it with ./start.sh."
echo "The first start takes a few minutes while the model server prepares its kernels."
if ! command -v ollama >/dev/null; then
  echo
  echo "Optional: the Assistant tab needs Ollama (https://ollama.com) and a model that can call tools."
  echo "Converting and editing work without it."
fi
