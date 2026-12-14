#!/usr/bin/env bash
# Start usvg: the model server, then the web page, then open the browser.
# Ctrl+C stops everything this script started.
#
#   ./start.sh              start and open http://127.0.0.1:8765
#   ./start.sh --no-browser start without opening the browser
#   PORT=9000 ./start.sh    use another port for the web page

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
ENGINE_URL="http://127.0.0.1:10000"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/usvg"
ENGINE_LOG="$LOG_DIR/engine.log"
NEEDED_MIB=9000          # free GPU memory the model server needs
OPEN_BROWSER=1
[[ "${1:-}" == "--no-browser" ]] && OPEN_BROWSER=0

USVG="$ROOT/.venv/bin/usvg"
if [[ ! -x "$USVG" ]]; then
  echo "usvg is not installed. Run 'uv sync' in $ROOT first." >&2
  exit 1
fi

engine_pid=""
serve_pid=""
cleanup() {
  trap - EXIT INT TERM
  echo
  [[ -n "$serve_pid" ]] && kill "$serve_pid" 2>/dev/null && echo "Stopped the web page."
  if [[ -n "$engine_pid" ]]; then
    kill "$engine_pid" 2>/dev/null && echo "Stopped the model server."
    wait "$engine_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

engine_ready() { curl -sf -o /dev/null "$ENGINE_URL/health"; }

if engine_ready; then
  echo "The model server is already running; using it. This script will leave it running."
else
  if command -v nvidia-smi >/dev/null; then
    free_mib="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -n 1)"
    if (( free_mib < NEEDED_MIB )); then
      echo "Only ${free_mib} MiB of GPU memory is free; the model server needs about ${NEEDED_MIB}." >&2
      echo "These programs are using the GPU:" >&2
      nvidia-smi --query-compute-apps=pid,used_memory,name --format=csv,noheader | cut -c1-110 >&2
      echo "Close them and run this script again." >&2
      exit 1
    fi
  fi

  mkdir -p "$LOG_DIR"
  echo "Starting the model server (about a minute). Log: $ENGINE_LOG"
  "$USVG" engine >"$ENGINE_LOG" 2>&1 &
  engine_pid=$!

  waited=0
  until engine_ready; do
    if ! kill -0 "$engine_pid" 2>/dev/null; then
      echo "The model server stopped while starting. Last lines of its log:" >&2
      tail -n 15 "$ENGINE_LOG" >&2
      engine_pid=""
      exit 1
    fi
    if (( waited >= 600 )); then
      echo "The model server was not ready after 10 minutes. See $ENGINE_LOG" >&2
      exit 1
    fi
    sleep 2
    waited=$((waited + 2))
    printf '\r  waiting... %d s' "$waited"
  done
  printf '\r  ready after %d s.   \n' "$waited"
fi

"$USVG" serve --port "$PORT" &
serve_pid=$!
sleep 1.5
if ! kill -0 "$serve_pid" 2>/dev/null; then
  echo "The web page did not start. Port $PORT may be in use; try PORT=9000 ./start.sh" >&2
  serve_pid=""
  exit 1
fi

URL="http://127.0.0.1:$PORT"
echo "usvg is running at $URL  (Ctrl+C to stop)"
if (( OPEN_BROWSER )) && command -v xdg-open >/dev/null; then
  xdg-open "$URL" >/dev/null 2>&1 || true
fi

wait "$serve_pid"
