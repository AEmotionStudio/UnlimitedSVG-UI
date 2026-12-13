#!/usr/bin/env bash
# Start the local vLLM server for Unlimited-SVG on 127.0.0.1:10000.
# Flags follow Baidu's README. Differences: the model is served from the pinned
# local copy with no network access, and the server runs under a RAM cap.
#
# The vLLM environment must live at a path with no spaces: vLLM compiles a GPU
# kernel on first start and that build breaks on spaces. See bench/README.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${USVG_VLLM_VENV:-$HOME/.local/share/usvg/venv-svg-vllm}"
MODEL="$ROOT/third_party/unlimited-svg/model"

case "$VENV" in *" "*) echo "vLLM environment path must not contain spaces: $VENV" >&2; exit 1 ;; esac
[ -x "$VENV/bin/vllm" ] || { echo "no vLLM environment at $VENV (see bench/README.md)" >&2; exit 1; }

export PATH="$VENV/bin:$PATH"   # the kernel build needs the environment's ninja
export LD_LIBRARY_PATH="$VENV/lib/python3.12/site-packages/nvidia/cudnn/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CUDA_VISIBLE_DEVICES=0 VLLM_USE_V2_MODEL_RUNNER=0 TRITON_ALLOW_NON_CONSTEXPR_GLOBALS=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1

cd "$(dirname "$VENV")"
exec systemd-run --user --scope -q -p MemoryMax=12G -p MemorySwapMax=0 \
  "$VENV/bin/vllm" serve "$MODEL" \
  --served-model-name Unlimited-SVG --trust-remote-code \
  --no-enable-prefix-caching --mm-processor-cache-gb 0 \
  --limit-mm-per-prompt '{"image":1}' --max-model-len 32768 --max-num-seqs 1 \
  --gpu-memory-utilization "${USVG_GPU_SHARE:-0.8}" \
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY","cudagraph_capture_sizes":[1,2,4,8]}' \
  --host 127.0.0.1 --port 10000
