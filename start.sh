#!/usr/bin/env bash
# Start UnlimitedSVG-UI: the web page, which loads the model server itself, then open the browser.
# Ctrl+C stops everything this script started.
#
#   ./start.sh              start and open http://127.0.0.1:8765
#   ./start.sh --no-browser start without opening the browser
#   ./start.sh --quiet      no live panel at the bottom of the terminal
#   ./start.sh --plain      no colour, art or live panel (for logs and pipes)
#   PORT=9000 ./start.sh    use another port for the web page
#
# The terminal shows a banner with this computer, the models and the settings, then a log
# of what happens, with the GPU, the conversions running and the assistant at the bottom.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
ENGINE_URL="http://127.0.0.1:10000"
OPEN_BROWSER=1
SERVE_FLAGS=()
for arg in "$@"; do
  case "$arg" in
    --no-browser) OPEN_BROWSER=0 ;;
    --quiet|--plain) SERVE_FLAGS+=("$arg") ;;
    *) echo "usage: ./start.sh [--no-browser] [--quiet] [--plain]" >&2; exit 2 ;;
  esac
done

red() { if [[ -t 2 ]]; then printf '\033[1;31m✖\033[0m %s\n' "$*" >&2; else printf 'ERROR: %s\n' "$*" >&2; fi; }

APP="$ROOT/.venv/bin/unlimitedsvg-ui"
# Anything missing, or out of date after a git pull: install.sh lists it and asks before downloading.
if ! "$ROOT/install.sh" --check && [[ -t 0 ]]; then
  STARTING=1 "$ROOT/install.sh" || [[ -x "$APP" ]] || exit 1
  echo
fi
if [[ ! -x "$APP" ]]; then
  red "UnlimitedSVG-UI is not installed. Run ./install.sh first."
  exit 1
fi

serve_pid=""
cleanup() {
  trap - EXIT INT TERM HUP
  if [[ -n "$serve_pid" ]]; then
    # Stopping the page also stops the model server it started; UnlimitedSVG-UI says so itself.
    kill "$serve_pid" 2>/dev/null || true
    wait "$serve_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM HUP    # HUP: the terminal window was closed

engine_ready() { curl -sf -o /dev/null --max-time 2 "$ENGINE_URL/health"; }

# UnlimitedSVG-UI starts the model server itself, so it can unload it for the assistant and load it again.
# A model server that is already running is used as it is, and the banner says so.
# Without the model there is nothing to start: the page still opens, for editing.
MANAGE=()
vllm_here() { [[ -f "$ROOT/models/unlimited-svg/config.json" && -x "${UNLIMITEDSVG_VLLM_VENV:-$ROOT/.venv-vllm}/bin/python" ]]; }
llama_here() { [[ -d "$ROOT/runner" ]] && "$ROOT/.venv/bin/python" -m unlimitedsvg_ui.runner manage; }
if ! engine_ready && { vllm_here || llama_here; }; then
  MANAGE=(--manage-engine)
fi

"$APP" serve --port "$PORT" ${MANAGE[@]+"${MANAGE[@]}"} ${SERVE_FLAGS[@]+"${SERVE_FLAGS[@]}"} &
serve_pid=$!

# Open the browser once the page answers, unless UnlimitedSVG-UI stopped (it prints why).
OPENER=xdg-open
[[ "$(uname -s)" == Darwin ]] && OPENER=open
if (( OPEN_BROWSER )) && command -v "$OPENER" >/dev/null; then
  for _ in $(seq 1 60); do
    kill -0 "$serve_pid" 2>/dev/null || break
    if curl -sf -o /dev/null --max-time 1 "http://127.0.0.1:$PORT/api/health"; then
      "$OPENER" "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true
      break
    fi
    sleep 0.5
  done
fi

status=0
wait "$serve_pid" || status=$?
serve_pid=""
exit "$status"
