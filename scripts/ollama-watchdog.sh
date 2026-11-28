#!/usr/bin/env bash
# Ping the local Ollama HTTP API; restart the systemd unit if it does not answer.
#
# Install (once, on the Ubuntu host that runs Ollama):
#   sudo cp scripts/ollama-watchdog.sh /usr/local/bin/ollama-watchdog.sh
#   sudo chmod +x /usr/local/bin/ollama-watchdog.sh
#   sudo cp scripts/systemd/ollama-watchdog.{service,timer} /etc/systemd/system/
#   sudo systemctl daemon-reload
#   sudo systemctl enable --now ollama-watchdog.timer
#
# Pair with OLLAMA_HOST=0.0.0.0:11434 in the ollama unit so the Docker backend
# can reach it via host.docker.internal (see CLAUDE.md / .env.example).

set -euo pipefail

OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434}"
UNIT="${OLLAMA_UNIT:-ollama}"
TIMEOUT_SECS="${OLLAMA_PROBE_TIMEOUT:-3}"

if curl -fsS --max-time "$TIMEOUT_SECS" "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then
  exit 0
fi

echo "[ollama-watchdog] $OLLAMA_URL not answering — restarting $UNIT"
systemctl restart "$UNIT"

# Give the service a moment, then probe once more for the journal.
sleep 2
if curl -fsS --max-time "$TIMEOUT_SECS" "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then
  echo "[ollama-watchdog] $UNIT is back"
  exit 0
fi

echo "[ollama-watchdog] $UNIT still unreachable after restart" >&2
exit 1
