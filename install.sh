#!/usr/bin/env bash
# naija-data-saver installer / starter for Linux, macOS and Termux (Android).
# Usage:
#   bash install.sh            install (if needed) and start in background
#   bash install.sh --start-only   just start (skip install checks)
#   bash install.sh --foreground   run in the foreground (Ctrl+C to stop)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="$ROOT/naija-data-saver.log"
PID_FILE="$ROOT/naija-data-saver.pid"
PORT="${PORT:-8899}"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

is_termux() {
  [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux/files/usr ]
}

find_python() {
  if command -v python3 >/dev/null 2>&1; then
    echo "python3"
  elif command -v python >/dev/null 2>&1; then
    echo "python"
  else
    echo ""
  fi
}

install_python() {
  if is_termux; then
    say "Installing Python via pkg (Termux)..."
    pkg update -y && pkg install -y python
  elif command -v apt-get >/dev/null 2>&1; then
    say "Installing Python via apt-get..."
    sudo apt-get update && sudo apt-get install -y python3
  elif command -v brew >/dev/null 2>&1; then
    say "Installing Python via Homebrew..."
    brew install python3
  else
    die "Python 3 not found and no supported package manager detected. Install Python 3.9+ manually, then re-run."
  fi
}

ensure_env() {
  if [ ! -f "$ROOT/.env" ] && [ -f "$ROOT/.env.example" ]; then
    cp "$ROOT/.env.example" "$ROOT/.env"
    say "Created .env from .env.example (edit it to change port/TTL/etc.)."
  fi
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

start_background() {
  local py="$1"
  if is_running; then
    say "naija-data-saver is already running (PID $(cat "$PID_FILE"))."
    say "Dashboard: http://127.0.0.1:$PORT/"
    return 0
  fi
  say "Starting naija-data-saver on 127.0.0.1:$PORT ..."
  nohup "$py" "$ROOT/server.py" > "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  # Wait briefly and check it came up
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if command -v curl >/dev/null 2>&1; then
      if curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
        say "Running. Dashboard: http://127.0.0.1:$PORT/"
        say "Point your browser proxy at 127.0.0.1 port $PORT (see README)."
        say "Stop it with: bash stop.sh"
        return 0
      fi
    else
      sleep 1
      if is_running; then
        say "Running (PID $(cat "$PID_FILE")). Dashboard: http://127.0.0.1:$PORT/"
        return 0
      fi
    fi
    sleep 0.5
  done
  die "Server did not come up. Check the log: $LOG_FILE"
}

main() {
  local mode="${1:-}"
  local py
  py="$(find_python)"

  if [ "$mode" != "--start-only" ] && [ "$mode" != "--foreground" ]; then
    if [ -z "$py" ]; then
      install_python
      py="$(find_python)"
      [ -n "$py" ] || die "Python installation did not provide python3."
    fi
    say "Using $py ($("$py" --version 2>&1)). No pip packages needed (stdlib only)."
    ensure_env
  fi

  [ -n "$py" ] || die "python3 not found. Run without --start-only to install."

  if [ "$mode" = "--foreground" ]; then
    say "Running in foreground on 127.0.0.1:$PORT (Ctrl+C to stop)..."
    exec "$py" "$ROOT/server.py"
  fi

  start_background "$py"
}

main "$@"
