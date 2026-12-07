#!/usr/bin/env bash
# Open Inspect's log viewer for the browser.
#
#   scripts/view.sh               # every log under logs/
#   scripts/view.sh logs/_pilot   # just the pilot
#   PORT=7600 scripts/view.sh     # another port
#
# GitHub Codespaces: the port forwarder rewrites Host and Origin to
# http://localhost:<port>, which the viewer trusts, but it also adds
# `X-Forwarded-Proto: https`. Uvicorn believes that header (the forwarder
# connects from 127.0.0.1), so the viewer sees an http origin on an https
# request and answers "403 Forbidden browser origin". Telling uvicorn to
# trust no proxy keeps the scheme as http and the check passes. The viewer
# still listens only on 127.0.0.1, and the forwarded port stays behind
# GitHub sign-in (keep it private).
set -euo pipefail
cd "$(dirname "$0")/.."

LOG_DIR="${1:-logs}"
PORT="${PORT:-7575}"

if [[ -n "${CODESPACE_NAME:-}" ]]; then
  export FORWARDED_ALLOW_IPS=""
  echo "Codespace detected. Once port ${PORT} is forwarded, open:"
  echo "  https://${CODESPACE_NAME}-${PORT}.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
fi

exec .venv/bin/inspect view --log-dir "$LOG_DIR" --port "$PORT"
