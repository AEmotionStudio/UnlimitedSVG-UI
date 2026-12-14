#!/usr/bin/env bash
# Start usvg: the web page, which loads the model server itself, then open the browser.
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
OPEN_BROWSER=1
[[ "${1:-}" == "--no-browser" ]] && OPEN_BROWSER=0

USVG="$ROOT/.venv/bin/usvg"
if [[ ! -x "$USVG" ]]; then
  echo "usvg is not installed. Run 'uv sync' in $ROOT first." >&2
  exit 1
fi

serve_pid=""
cleanup() {
  trap - EXIT INT TERM HUP
  echo
  if [[ -n "$serve_pid" ]]; then
    # Stopping the page also stops the model server it started.
    kill "$serve_pid" 2>/dev/null && echo "Stopping usvg and its model server."
    wait "$serve_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM HUP    # HUP: the terminal window was closed

engine_ready() { curl -sf -o /dev/null "$ENGINE_URL/health"; }

MANAGE=()
if engine_ready; then
  echo "A model server is already running; using it. This script will leave it running,"
  echo "and the assistant cannot use the GPU until you stop it."
else
  # usvg starts the model server itself, so it can unload it for the assistant and load it again.
  MANAGE=(--manage-engine)
  echo "Starting usvg. The model server loads in the background (about a minute)."
  echo "Its log: $ENGINE_LOG"
fi

"$USVG" serve --port "$PORT" "${MANAGE[@]}" &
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
