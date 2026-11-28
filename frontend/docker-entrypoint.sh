#!/bin/sh
# Runs inside the Next.js image, before the office app starts.
# Applies Prisma migrations, then starts the server. The vision process
# does not create tables.

export PRISMA_TELEMETRY_DISABLED=1
export NEXT_TELEMETRY_DISABLED=1

PRISMA="node node_modules/prisma/build/index.js"

echo "[ENTRYPOINT] Starting ZRK Access..."

echo "[ENTRYPOINT] Waiting for the database..."
DB_READY=false
STATUS_OUT=""
i=1
while [ "$i" -le 20 ]; do
    STATUS_OUT=$($PRISMA migrate status 2>&1) || true
    if echo "$STATUS_OUT" | grep -q "P1001"; then
        echo "[ENTRYPOINT] Postgres is not reachable yet (attempt $i/20)"
    elif echo "$STATUS_OUT" | grep -q "P1000"; then
        echo "[ENTRYPOINT] Database login failed (attempt $i/20). Check POSTGRES_PASSWORD."
    elif echo "$STATUS_OUT" | grep -qiE "schema|migration|up to date|not yet been applied"; then
        DB_READY=true
        break
    else
        echo "[ENTRYPOINT] Waiting for the database... (attempt $i/20)"
    fi
    i=$((i + 1))
    sleep 3
done

if [ "$DB_READY" != "true" ]; then
    echo "[ENTRYPOINT] ERROR: Cannot connect to PostgreSQL. Migrations skipped."
    if [ -n "$STATUS_OUT" ]; then
        echo "$STATUS_OUT" | while IFS= read -r line || [ -n "$line" ]; do
            echo "[ENTRYPOINT]   $line"
        done
    fi
else
    echo "[ENTRYPOINT] Applying database migrations..."
    MAX_RETRIES=3
    RETRY_COUNT=0
    MIGRATE_SUCCESS=false
    MIGRATE_OUTPUT=""

    while [ "$RETRY_COUNT" -lt "$MAX_RETRIES" ]; do
        MIGRATE_OUTPUT=$($PRISMA migrate deploy 2>&1)
        MIGRATE_EXIT_CODE=$?
        if [ "$MIGRATE_EXIT_CODE" -eq 0 ]; then
            echo "[ENTRYPOINT] Database migrations applied successfully"
            MIGRATE_SUCCESS=true
            break
        fi
        RETRY_COUNT=$((RETRY_COUNT + 1))
        echo "[ENTRYPOINT] Migration attempt $RETRY_COUNT failed (exit ${MIGRATE_EXIT_CODE}):"
        if [ -n "$MIGRATE_OUTPUT" ]; then
            echo "$MIGRATE_OUTPUT" | while IFS= read -r line || [ -n "$line" ]; do
                echo "[ENTRYPOINT]   $line"
            done
        else
            echo "[ENTRYPOINT]   (no output from prisma migrate deploy)"
        fi
        if [ "$RETRY_COUNT" -lt "$MAX_RETRIES" ]; then
            echo "[ENTRYPOINT] Retrying in 5 seconds..."
            sleep 5
        fi
    done

    if [ "$MIGRATE_SUCCESS" != "true" ]; then
        echo "[ENTRYPOINT] WARNING: Database migrations failed after retries"
        echo "[ENTRYPOINT] The office screens will not match the database until this succeeds."
    fi
fi

echo "[ENTRYPOINT] Starting the application..."
exec node server.js
