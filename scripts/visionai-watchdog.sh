#!/usr/bin/env bash
# Keep ZRK Access containers up. Run from systemd timer every minute.
#
# Recovers from:
#   - host reboot (pairs with visionai.service)
#   - container exit (compose already has restart: unless-stopped; this is backup)
#   - Docker "unhealthy" state (compose does NOT restart on unhealthy alone)
#   - accidental docker compose stop / docker stop
set -euo pipefail

ROOT="${VISIONAI_ROOT:-/opt/visionAI}"
cd "$ROOT"

if ! command -v docker >/dev/null 2>&1; then
  echo "[visionai-watchdog] docker not found" >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "[visionai-watchdog] docker daemon not ready — starting docker"
  systemctl start docker || true
  sleep 3
fi

need_up=0
for name in visionai-backend visionai-frontend; do
  if ! docker inspect "$name" >/dev/null 2>&1; then
    echo "[visionai-watchdog] missing container $name"
    need_up=1
    continue
  fi
  running=$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || echo false)
  health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null || echo none)
  if [[ "$running" != "true" ]]; then
    echo "[visionai-watchdog] $name not running"
    need_up=1
  elif [[ "$health" == "unhealthy" ]]; then
    echo "[visionai-watchdog] $name unhealthy — restarting"
    docker restart "$name" >/dev/null || need_up=1
  fi
done

if (( need_up )); then
  echo "[visionai-watchdog] bringing stack up"
  docker compose up -d --remove-orphans
fi

# API probe — catches "container up but API dead" without waiting on Docker health.
if ! curl -fsS --max-time 5 http://127.0.0.1:8000/api/status >/dev/null 2>&1; then
  echo "[visionai-watchdog] /api/status failed — restarting backend"
  docker compose restart vision || docker compose up -d vision
  sleep 5
  if ! curl -fsS --max-time 5 http://127.0.0.1:8000/api/status >/dev/null 2>&1; then
    echo "[visionai-watchdog] backend still down after restart" >&2
    exit 1
  fi
fi

exit 0
