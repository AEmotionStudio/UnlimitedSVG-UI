#!/usr/bin/env bash
# Start the local vLLM server for Unlimited-SVG on 127.0.0.1:10000.
# Flags follow Baidu's README. Differences: the model is served from the pinned
# local copy with no network access, the server runs under a RAM cap where
# systemd allows, and everything it writes stays inside this folder.
#
# Set up with ./install.sh first.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${USVG_VLLM_VENV:-$ROOT/.venv-vllm}"
MODEL="$ROOT/third_party/unlimited-svg/model"
DATA="${USVG_HOME:-$ROOT/data}"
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
  RPC="${XDG_RUNTIME_DIR:-/tmp}/usvg-$(id -u)"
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

# Cap the server's RAM where systemd can, so a run that needs too much stops by itself instead of
# taking the desktop session down. Without a user systemd (containers, WSL2 by default, other init
# systems) the server runs uncapped.
CAP=()
if command -v systemd-run >/dev/null && systemd-run --user --scope -q true 2>/dev/null; then
  CAP=(systemd-run --user --scope -q -p MemoryMax=12G -p MemorySwapMax=0)
else
  echo "No user systemd here, so the model server runs without its 12 GB RAM cap." >&2
fi

cd "$DATA"
exec ${CAP[@]+"${CAP[@]}"} \
  "$VENV/bin/python" -m vllm.entrypoints.cli.main serve "$MODEL" \
  --served-model-name Unlimited-SVG --trust-remote-code \
  --no-enable-prefix-caching --mm-processor-cache-gb 0 \
  --limit-mm-per-prompt '{"image":1}' --max-model-len 32768 --max-num-seqs 1 \
  --gpu-memory-utilization "${USVG_GPU_SHARE:-0.8}" \
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY","cudagraph_capture_sizes":[1,2,4,8]}' \
  --host 127.0.0.1 --port 10000
