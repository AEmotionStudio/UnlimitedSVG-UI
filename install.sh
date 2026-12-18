#!/usr/bin/env bash
# Set up UnlimitedSVG-UI in this folder. Everything it installs stays here: delete the folder to remove UnlimitedSVG-UI.
#
#   ./install.sh          check this computer, say what will be downloaded, ask, then install
#   ./install.sh --yes    the same without asking
#   ./install.sh --check  say nothing; succeed only if everything is installed
#
# ./start.sh runs this by itself when something is missing.
#
# Safe to run again: finished steps are skipped, and an interrupted download picks up where it stopped.
#
#   .uv/             uv itself (if it is not installed already), its Python 3.12 and its download cache
#   .venv/           UnlimitedSVG-UI
#   .venv-vllm/      vLLM, the server that runs the conversion model
#   models/          the conversion model, from Hugging Face
#   data/            conversion history, logs and caches, made when UnlimitedSVG-UI runs

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

YES=0 CHECK=0
case "${1:-}" in
  -y|--yes) YES=1 ;;
  --check) CHECK=1 ;;
  "") ;;
  *) echo "usage: ./install.sh [--yes | --check]" >&2; exit 2 ;;
esac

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

if (( CHECK )); then
  (( NEED_APP + NEED_SERVER + NEED_MODEL == 0 )) && exit 0 || exit 1
fi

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
if (( NEED_APP + NEED_SERVER + NEED_MODEL == 0 )); then
  bold "Everything is installed. Checking the model server's settings."
else
  bold "To install, in $ROOT (nothing is written outside it):"
fi
need_gb=0
if (( NEED_APP )); then
  todo "UnlimitedSVG-UI's own packages, in .venv (about 0.8 GB)$([[ -n "$UV" ]] || echo ', and uv to fetch them, in .uv/bin (20 MB)')"
  ask "Install them?" || { echo "Nothing installed."; exit 1; }
  need_gb=1
fi
CONVERT=1
if (( NEED_SERVER + NEED_MODEL )); then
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
echo "$lock" > "$app_stamp"
ok "UnlimitedSVG-UI in .venv"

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
