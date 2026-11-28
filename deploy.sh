#!/usr/bin/env bash
# ZRK Access — build, swap, and verify the stack.
#
#   ./deploy.sh              build changed images, restart, wait for healthy
#   ./deploy.sh --no-build   just restart with current images (e.g. after .env edit)
#   ./deploy.sh --prune      also drop dangling images afterwards
#   ./deploy.sh --main       screens on 3000, reader on 8000 (no prompt)
#   ./deploy.sh --staging    screens on 2000, reader on 2800 (no prompt)
#
# Run this on the Linux server, from the unzipped folder. It prepares .env for
# Docker (database host `postgres`). Do not run it on the Windows dev PC.
#
# Why this exists rather than a bare `docker compose up -d --build`:
# that command stops the old containers FIRST and only then starts the build,
# so a slow rebuild (torch + insightface is minutes on this box) leaves the door
# system down for the whole build. Building first and swapping afterwards keeps
# the outage to a container restart. It also waits for the health gate instead
# of returning the moment containers are created, so a failed deploy is visible
# here rather than discovered at the gate.
set -euo pipefail

cd "$(dirname "$0")"

DO_BUILD=1
DO_PRUNE=0
DEPLOY_CHOICE=""
for arg in "$@"; do
  case "$arg" in
    --no-build) DO_BUILD=0 ;;
    --prune)    DO_PRUNE=1 ;;
    --main)     DEPLOY_CHOICE=1 ;;
    --staging)  DEPLOY_CHOICE=2 ;;
    -h|--help)  sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "ERROR: run ./deploy.sh on the Linux server. It rewrites .env for Docker." >&2
  echo "  On this PC, keep using pnpm dev. Ship the server with create-deployment.ps1." >&2
  exit 1
fi

# ── Main or staging ─────────────────────────────────────────────────────────
# Two folders on one host must not share ports, container names, or the database.
FOLDER_NAME=$(basename "$(pwd)")
if [[ -z "$DEPLOY_CHOICE" ]]; then
  if [[ "$FOLDER_NAME" == "staging-zrk-vision" ]]; then
    DEFAULT_CHOICE=2
  else
    DEFAULT_CHOICE=1
  fi
  if [[ -t 0 ]]; then
    echo "1) Main    (screens 3000, reader 8000)"
    echo "2) Staging (screens 2000, reader 2800)"
    read -r -p "Enter choice [1-2] (default: $DEFAULT_CHOICE): " DEPLOY_CHOICE
  fi
  DEPLOY_CHOICE="${DEPLOY_CHOICE:-$DEFAULT_CHOICE}"
fi

COMPOSE=(docker compose)
if [[ "$DEPLOY_CHOICE" == "1" ]]; then
  WEB_PORT=3000
  READER_PORT=8000
  VISION_PG_CONTAINER=visionai-postgres
  VISION_CONTAINER=visionai-backend
  VISION_WEB_CONTAINER=visionai-frontend
elif [[ "$DEPLOY_CHOICE" == "2" ]]; then
  WEB_PORT=2000
  READER_PORT=2800
  VISION_PG_CONTAINER=visionai-postgres-staging
  VISION_CONTAINER=visionai-backend-staging
  VISION_WEB_CONTAINER=visionai-frontend-staging
  COMPOSE=(docker compose -p visionai-staging)
  echo "Staging uses its own database. A GPU site should not run main and staging together."
else
  echo "ERROR: choose 1 or 2." >&2
  exit 1
fi
export WEB_PORT READER_PORT VISION_PG_CONTAINER VISION_CONTAINER VISION_WEB_CONTAINER

update_or_add_env() {
  local key=$1
  local value=$2
  local file=".env"
  if grep -q "^${key}=" "$file" 2>/dev/null; then
    grep -v "^${key}=" "$file" > "$file.tmp"
    echo "${key}=${value}" >> "$file.tmp"
    mv "$file.tmp" "$file"
  else
    echo "${key}=${value}" >> "$file"
  fi
}

is_placeholder_secret() {
  local val="$1"
  [[ -z "$val" ]] && return 0
  echo "$val" | grep -qiE "(change-me|change_me|generate-with|example|placeholder|dev-session-secret)" && return 0
  [[ "${#val}" -lt 24 ]] && return 0
  return 1
}

generate_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    tr -dc 'a-f0-9' < /dev/urandom | head -c 64
  fi
}

pg_pass_urlencode() {
  printf '%s' "$1" | sed 's/%/%25/g; s/+/%2B/g; s/\//%2F/g; s/=/%3D/g; s/@/%40/g; s/:/%3A/g; s/#/%23/g; s/?/%3F/g; s/&/%26/g'
}

if [[ ! -f .env ]]; then
  if [[ -f .env.example ]]; then
    cp .env.example .env
    echo "Created .env from .env.example"
  else
    echo "ERROR: .env and .env.example are both missing." >&2
    exit 1
  fi
fi

CURRENT_SECRET=$(grep "^SESSION_SECRET=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '"' | tr -d '\r' | xargs || true)
if is_placeholder_secret "$CURRENT_SECRET"; then
  update_or_add_env "SESSION_SECRET" "$(generate_secret)"
  echo "Generated SESSION_SECRET"
else
  echo "SESSION_SECRET already set"
fi

EXISTING_PG_PASS=$(grep "^POSTGRES_PASSWORD=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '"' | tr -d '\r' | xargs || true)
if is_placeholder_secret "$EXISTING_PG_PASS"; then
  PG_PASS=$(generate_secret)
  update_or_add_env "POSTGRES_PASSWORD" "$PG_PASS"
  echo "Generated POSTGRES_PASSWORD"
else
  PG_PASS="$EXISTING_PG_PASS"
  echo "POSTGRES_PASSWORD already set"
fi

EXISTING_ADMIN=$(grep "^ADMIN_PASS=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '"' | tr -d '\r' | xargs || true)
if [[ -z "$EXISTING_ADMIN" ]] || echo "$EXISTING_ADMIN" | grep -qiE 'change-me|change_me|placeholder'; then
  update_or_add_env "ADMIN_PASS" "$(generate_secret)"
  echo "Generated ADMIN_PASS. Read it from .env on the server. It is not printed here."
else
  echo "ADMIN_PASS already set"
fi

EXISTING_PIN=$(grep "^APP_PIN=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '"' | tr -d '\r' | xargs || true)
if [[ -z "$EXISTING_PIN" || "$EXISTING_PIN" == "000000" || "$EXISTING_PIN" == "change-me-before-production" ]]; then
  update_or_add_env "APP_PIN" "$(tr -dc '0-9' < /dev/urandom | head -c 6)"
  echo "Generated APP_PIN. Read it from .env on the server. It is not printed here."
else
  echo "APP_PIN already set"
fi

PG_PASS_ENC=$(pg_pass_urlencode "$PG_PASS")
update_or_add_env "DATABASE_URL" "postgresql://zrk_vision:${PG_PASS_ENC}@postgres:5432/zrk-vision"
update_or_add_env "POSTGRES_USER" "zrk_vision"
update_or_add_env "POSTGRES_DB" "zrk-vision"
update_or_add_env "WEB_PORT" "$WEB_PORT"
update_or_add_env "READER_PORT" "$READER_PORT"
update_or_add_env "VISION_PG_CONTAINER" "$VISION_PG_CONTAINER"
update_or_add_env "VISION_CONTAINER" "$VISION_CONTAINER"
update_or_add_env "VISION_WEB_CONTAINER" "$VISION_WEB_CONTAINER"
echo "DATABASE_URL points at the Docker database"

# ── Preflight ───────────────────────────────────────────────────────────────
# Fail here, with a readable message, rather than inside compose's interpolation
# error. These three are what compose marks required in docker-compose.yml.
if [[ ! -f .env ]]; then
  echo "ERROR: .env is missing. Create it first:" >&2
  echo "  cp .env.example .env" >&2
  echo "  python -c \"import secrets; print(secrets.token_hex(32))\"   # SESSION_SECRET" >&2
  exit 1
fi

missing=()
for key in SESSION_SECRET ADMIN_PASS APP_PIN; do
  # Matches KEY=<something non-empty>, ignoring commented lines.
  grep -Eq "^${key}=.+" .env || missing+=("$key")
done
if (( ${#missing[@]} )); then
  echo "ERROR: these must be set to a non-empty value in .env: ${missing[*]}" >&2
  exit 1
fi

# A shared or published SESSION_SECRET lets anyone forge an admin cookie and
# open the door, so refuse the placeholder outright instead of warning.
if grep -Eq '^SESSION_SECRET=(change-me|dev-session-secret)' .env; then
  echo "ERROR: SESSION_SECRET is still the placeholder. Generate one:" >&2
  echo "  python -c \"import secrets; print(secrets.token_hex(32))\"" >&2
  exit 1
fi

# Models are committed to the repo; a missing one means an incomplete clone
# (e.g. git-lfs not pulled), which otherwise surfaces as "recognition just
# doesn't work" long after the deploy looks successful.
for m in models/yunet/face_detection_yunet_2023mar.onnx \
         models/insightface/models/buffalo_sc/w600k_mbf.onnx; do
  [[ -f "$m" ]] || { echo "ERROR: missing model $m — incomplete checkout?" >&2; exit 1; }
done

# ── GPU preflight ───────────────────────────────────────────────────────────
# docker-compose.yml RESERVES a GPU, so without the container toolkit the swap
# below fails with "could not select device driver nvidia with capabilities:
# [[gpu]]" — accurate but not actionable, and by then the old containers are
# already down. Check it here, while everything is still serving.
#
# Skipped entirely for a CPU deployment (VISIONAI_GPU=0 in .env), which is the
# same switch that builds the image without the CUDA wheels.
# The trailing `|| true` is NOT optional. This script runs under `set -euo
# pipefail`, so a grep that simply FINDS NOTHING exits 1, pipefail propagates
# that through the pipeline, and set -e aborts the whole script — before any
# preflight has printed a single line. The symptom is `./deploy.sh` returning
# instantly with no output and no error, which looks like the script did
# nothing rather than like a bug. VISIONAI_GPU is optional and absent from
# most .env files, so this was the DEFAULT path, not an edge case.
VISIONAI_GPU="$(grep -E '^VISIONAI_GPU=' .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d "\"' " || true)"
if [[ "${VISIONAI_GPU:-1}" != "0" ]]; then
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "ERROR: no nvidia-smi on this host, but docker-compose.yml reserves a GPU." >&2
    echo "  Install the NVIDIA driver, or set VISIONAI_GPU=0 in .env and comment out" >&2
    echo "  the deploy.resources.reservations.devices block for a CPU-only site." >&2
    exit 1
  fi
  if ! docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q nvidia; then
    echo "ERROR: the NVIDIA container runtime is not registered with Docker." >&2
    echo "  The card is visible to the host but not to containers. Fix with:" >&2
    echo "    sudo apt install -y nvidia-container-toolkit" >&2
    echo "    sudo nvidia-ctk runtime configure --runtime=docker" >&2
    echo "    sudo systemctl restart docker" >&2
    exit 1
  fi
  # Free VRAM is shared with the captioning VLM (Ollama, a host process). Warn
  # rather than block: Ollama releases the model after OLLAMA_KEEP_ALIVE, so a
  # low reading here is often transient, and refusing to deploy the door
  # controller over a caption's memory would be the wrong priority.
  # `|| true` for the same reason as above — the check below is written to treat
  # an empty reading as "unknown, carry on", and without this a transient
  # nvidia-smi failure would abort the deploy instead.
  _free_vram="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 || true)"
  if [[ -n "$_free_vram" ]] && (( _free_vram < 2500 )); then
    echo "WARNING: only ${_free_vram} MiB VRAM free (the captioning model may be resident)." >&2
    echo "  Detection falls back to CPU if it cannot allocate. Check 'ollama ps' and" >&2
    echo "  GET /api/status's gpu.free_mb after the deploy." >&2
  fi
fi

# The backend image `apt-get`s from deb.debian.org. If THIS HOST cannot
# resolve that name, the build dies after ~12 minutes with
# `Unable to locate package libgl1` — fail here instead, with the Docker
# DNS fix that actually clears it on this class of Ubuntu box.
if (( DO_BUILD )); then
  if ! getent hosts deb.debian.org >/dev/null 2>&1; then
    echo "ERROR: this host cannot resolve deb.debian.org (needed to install OpenCV's runtime libs into the backend image)." >&2
    echo "  Point Docker at public DNS, then retry:" >&2
    echo "    echo '{\"dns\": [\"8.8.8.8\", \"1.1.1.1\"]}' | sudo tee /etc/docker/daemon.json" >&2
    echo "    sudo systemctl restart docker" >&2
    echo "  Also check /etc/resolv.conf on the host. A build that cannot resolve Debian will never finish." >&2
    exit 1
  fi
fi

# ── Build ───────────────────────────────────────────────────────────────────
if (( DO_BUILD )); then
  echo "==> Building images (old containers stay up and serving)"
  "${COMPOSE[@]}" build
fi

echo "==> Swapping containers"
"${COMPOSE[@]}" up -d --remove-orphans

# ── Health gate ─────────────────────────────────────────────────────────────
# start_period for the backend is 120s (cold model load), so allow more than
# that before calling it a failure.
echo "==> Waiting for health (up to 240s)"
deadline=$(( SECONDS + 240 ))
while (( SECONDS < deadline )); do
  state=$(docker inspect -f '{{.State.Health.Status}}' "$VISION_CONTAINER" 2>/dev/null || echo starting)
  case "$state" in
    healthy)
      echo "==> backend healthy"
      break
      ;;
    unhealthy)
      echo "ERROR: backend went unhealthy. Last 40 log lines:" >&2
      "${COMPOSE[@]}" logs --tail 40 vision >&2
      exit 1
      ;;
  esac
  sleep 5
done

if [[ "${state:-}" != "healthy" ]]; then
  echo "ERROR: backend did not become healthy in time. Last 40 log lines:" >&2
  "${COMPOSE[@]}" logs --tail 40 vision >&2
  exit 1
fi

if (( DO_PRUNE )); then
  echo "==> Pruning dangling images"
  docker image prune -f
fi

echo
"${COMPOSE[@]}" ps
echo
echo "Screens: http://localhost:${WEB_PORT}    Reader (Cloud Server): port ${READER_PORT}"
