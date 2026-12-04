#!/usr/bin/env bash
# Stop a background naija-data-saver started by install.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$ROOT/naija-data-saver.pid"

if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    # Give it a moment to exit cleanly
    for _ in 1 2 3 4 5; do
      kill -0 "$PID" 2>/dev/null || break
      sleep 0.5
    done
    if kill -0 "$PID" 2>/dev/null; then
      kill -9 "$PID" 2>/dev/null || true
    fi
    echo "Stopped naija-data-saver (PID $PID)."
  else
    echo "PID file exists but process $PID is not running."
  fi
  rm -f "$PID_FILE"
else
  echo "No PID file found — naija-data-saver does not appear to be running."
fi
