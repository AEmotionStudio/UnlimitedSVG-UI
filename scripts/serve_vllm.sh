#!/usr/bin/env bash
# Start the local vLLM server for Unlimited-SVG on 127.0.0.1:10000.
# Flags follow Baidu's README. Differences: the model is served from the pinned
# local copy with no network access, the server runs under a RAM cap where
# systemd allows, and everything it writes stays inside this folder.
#
# Set up with ./install.sh first.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${UNLIMITEDSVG_VLLM_VENV:-$ROOT/.venv-vllm}"
MODEL="$ROOT/models/unlimited-svg"
DATA="${UNLIMITEDSVG_HOME:-$ROOT/data}"
CACHE="$DATA/cache"

[ -x "$VENV/bin/python" ] || { echo "No model server environment at $VENV. Run ./install.sh first." >&2; exit 1; }
[ -f "$MODEL/config.json" ] || { echo "No model at $MODEL. Run ./install.sh first." >&2; exit 1; }
mkdir -p "$CACHE"

# Temporary files go in this folder too, like ComfyUI's temp folder.
export TMPDIR="$DATA/tmp/vllm"
# vLLM's processes talk over sockets named <folder>/<36-character id>, and Linux allows 107 characters,
# so the sockets go one level up, in data/tmp itself. When even that path is too long, they go in a
# private folder of the user's instead. Sockets hold no data.
RPC="$DATA/tmp"
if (( ${#RPC} + 37 > 107 )); then
  RPC="${XDG_RUNTIME_DIR:-/tmp}/unlimitedsvg-ui-$(id -u)"
  echo "This folder's path is too long for vLLM's sockets, so they go in $RPC." >&2
fi
mkdir -p "$TMPDIR" && mkdir -p -m 700 "$RPC"
export VLLM_RPC_BASE_PATH="$RPC"
# Clear what an earlier run left behind (vLLM leaves its sockets), unless a model server is running now.
if command -v curl >/dev/null && ! curl -s -o /dev/null --max-time 2 http://127.0.0.1:10000/health; then
  find "$TMPDIR" -mindepth 1 -delete 2>/dev/null || true
  find "$RPC" -maxdepth 1 -type s -delete 2>/dev/null || true
fi

export PATH="$VENV/bin:$PATH"   # kernel builds need the environment's ninja
export LD_LIBRARY_PATH="$VENV/lib/python3.12/site-packages/nvidia/cudnn/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}" VLLM_USE_V2_MODEL_RUNNER=0 TRITON_ALLOW_NON_CONSTEXPR_GLOBALS=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1

# FlashInfer's sampler compiles a kernel on first start, and that build fails when the path
# contains a space. PyTorch's sampler needs no build and samples from the same distribution.
export VLLM_USE_FLASHINFER_SAMPLER=0

# Keep every cache in this folder instead of ~/.cache, ~/.triton, ~/.nv and ~/.config.
export XDG_CACHE_HOME="$CACHE" XDG_CONFIG_HOME="$CACHE/config" \
  VLLM_CACHE_ROOT="$CACHE/vllm" VLLM_CONFIG_ROOT="$CACHE/config/vllm" \
  TRITON_CACHE_DIR="$CACHE/triton" TORCHINDUCTOR_CACHE_DIR="$CACHE/inductor" \
  TORCH_EXTENSIONS_DIR="$CACHE/torch_extensions" TORCH_HOME="$CACHE/torch" \
  FLASHINFER_WORKSPACE_BASE="$CACHE" CUTE_DSL_CACHE_DIR="$CACHE/cute" \
  CUDA_CACHE_PATH="$CACHE/nv" HF_HOME="$CACHE/huggingface"
# Some libraries (humming) have no setting for this and always write to the home folder: give them one here.
mkdir -p "$CACHE/home"
export HOME="$CACHE/home"

# Cap the server's RAM where systemd can, so a run that needs too much stops by itself instead of
# taking the desktop session down. Without a user systemd (containers, WSL2 by default, other init
# systems) the server runs uncapped.
CAP=()
if command -v systemd-run >/dev/null && systemd-run --user --scope -q true 2>/dev/null; then
  CAP=(systemd-run --user --scope -q -p MemoryMax=12G -p MemorySwapMax=0)
else
  echo "No user systemd here, so the model server runs without its 12 GB RAM cap." >&2
fi

# How much of the card the server takes. vLLM claims a share of the card's whole memory, so a fixed
# 80% only fits when little else is on it: with a browser or a video player holding some too, the
# server runs out partway through a conversion. Unless UNLIMITEDSVG_GPU_SHARE is set, the share is what is
# free now, less 600 MB for the server's own overhead and for what else is running, and at most 80%.
# The model needs about 8.7 GB for itself and a whole 32768-token answer; with less, vLLM refuses
# to start with a message about its token cache, so say plainly what is wrong first.
if [ -z "${UNLIMITEDSVG_GPU_SHARE:-}" ]; then
  SHARE="$("$VENV/bin/python" -c '
import torch
free, total = torch.cuda.mem_get_info()
room, needed = 600 * 2**20, 8900 * 2**20
if free - room < needed:
    print(f"short {free / 2**30:.1f} {(needed + room) / 2**30:.1f}")
else:
    print(f"{min(0.8, (free - room) / total):.3f}")' 2>/dev/null || echo 0.8)"
  if [[ "$SHARE" == short* ]]; then
    read -r _ FREE NEEDED <<<"$SHARE"
    echo "Only $FREE GB of graphics memory is free and the model server needs about $NEEDED GB." >&2
    echo "Close what is using the card (nvidia-smi lists it), or set UNLIMITEDSVG_GPU_SHARE to try anyway." >&2
    exit 1
  fi
  UNLIMITEDSVG_GPU_SHARE="$SHARE"
  echo "Taking ${UNLIMITEDSVG_GPU_SHARE} of the graphics card's memory, from what is free now." >&2
fi

cd "$DATA"
exec ${CAP[@]+"${CAP[@]}"} \
  "$VENV/bin/python" -m vllm.entrypoints.cli.main serve "$MODEL" \
  --served-model-name Unlimited-SVG --trust-remote-code \
  --no-enable-prefix-caching --mm-processor-cache-gb 0 \
  --limit-mm-per-prompt '{"image":1}' --max-model-len 32768 --max-num-seqs 1 \
  --gpu-memory-utilization "${UNLIMITEDSVG_GPU_SHARE:-0.8}" \
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY","cudagraph_capture_sizes":[1,2,4,8]}' \
  --host 127.0.0.1 --port 10000
