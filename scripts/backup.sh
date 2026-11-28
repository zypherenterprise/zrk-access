#!/usr/bin/env bash
# ZRK Access — back up everything that cannot be rebuilt from the repo.
#
#   scripts/backup.sh                 # writes backups/visionai-<timestamp>.tar.gz
#   scripts/backup.sh /mnt/usb        # writes it somewhere else
#
# What is worth backing up, and why:
#   data/embeddings/  THE CROWN JEWELS. Identity is NOT in the database — it is
#                this directory of NumPy vectors. Lose it and every employee
#                must be physically re-enrolled, one guided webcam session each.
#   data/faces/  the aligned crops each vector came from; what the admin sees in
#                the gallery, and what makes an embedding auditable.
#   vision_ai.sql
#                Postgres dump (zones, employee_zones, designations, console
#                users, settings, access history, alerts, clip index, HRM).
#   backend/profiles/   console-user avatars.
#
# Deliberately NOT included: backend/captured_faces/ (snapshots, unknown queue
# and event clips). It is the bulk of the disk, is pruned on a retention timer
# anyway, and is evidence rather than configuration — restoring it is never what
# gets a door working again. Add it yourself if your retention policy needs it.
set -euo pipefail

cd "$(dirname "$0")/.."

DEST_DIR="${1:-backups}"
mkdir -p "$DEST_DIR"

STAMP="$(date +%Y%m%d_%H%M%S)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

echo "==> Snapshotting PostgreSQL"
# Prefer pg_dump from the running compose postgres container so we get a
# consistent dump without installing client tools on the host. Fall back to a
# host `pg_dump` when DATABASE_URL points at a non-compose Postgres (Windows
# bare-metal / remote).
dumped=0
if docker compose ps --status running --services 2>/dev/null | grep -qx postgres; then
  docker compose exec -T postgres \
    pg_dump -U "${POSTGRES_USER:-vision}" -d "${POSTGRES_DB:-vision_ai}" \
    --no-owner --no-acl \
    > "$STAGE/vision_ai.sql"
  dumped=1
elif [[ -n "${DATABASE_URL:-}" ]] && command -v pg_dump >/dev/null 2>&1; then
  pg_dump "$DATABASE_URL" --no-owner --no-acl > "$STAGE/vision_ai.sql"
  dumped=1
fi
if [[ "$dumped" -eq 0 ]]; then
  echo "    (postgres not running / pg_dump missing — skipping DB dump)"
fi

echo "==> Collecting identity store"
for d in embeddings faces backend/profiles; do
  if [[ -d "$d" ]]; then
    mkdir -p "$STAGE/$(dirname "$d")"
    cp -r "$d" "$STAGE/$d"
  fi
done

# The config that is NOT in git (secrets, ESP address, DATABASE_URL). Without
# it a restore onto a fresh box signs every existing session out and loses the
# gate's IP / DB credentials.
[[ -f .env ]] && cp .env "$STAGE/.env"

ARCHIVE="$DEST_DIR/visionai-${STAMP}.tar.gz"
tar -czf "$ARCHIVE" -C "$STAGE" .

echo
echo "Backup written: $ARCHIVE  ($(du -h "$ARCHIVE" | cut -f1))"
echo "Restore (DB):   gunzip -c …/vision_ai.sql | docker compose exec -T postgres psql -U vision -d vision_ai"
echo "           or:  psql \"\$DATABASE_URL\" -f vision_ai.sql"
echo "Restore (files): extract embeddings/ faces/ backend/profiles/ .env to the repo root"
