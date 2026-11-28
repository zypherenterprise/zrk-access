"""
ZRK Access — PostgreSQL persistence layer
Tables: access_logs | alerts | cameras | zones | employee_zones | shutters | vehicles | …

Thread-safe: every function checks out a connection from the psycopg pool
(`DATABASE_URL` required) so camera-worker threads and FastAPI handlers can
run concurrently without sharing one handle.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from clip_description import describe_clip
# Derived on read like describe_clip above. hazard_flags imports THIS module
# lazily (inside its functions) precisely so this top-level import is not a
# cycle - see the note in backend/hazard_flags.py.
import hazard_flags
from plate_recognition import normalize_plate, validate_plate
from lifter_detection.normalize import QR_PAYLOAD_PREFIX, normalize_lifter_tag, qr_payload_for

from db.conn import IntegrityError, connect as _pg_connect  # noqa: F401

# ── Internal helpers ─────────────────────────────────────────────────────────

def _conn():
    return _pg_connect()


def _now() -> str:
    """UTC timestamp as 'YYYY-MM-DD HH:MM:SS'."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _safe_alter(conn, sql: str) -> None:
    """Run an ALTER TABLE safely — prefers ADD COLUMN IF NOT EXISTS on Postgres."""
    s = sql
    if re.search(r'ADD\s+COLUMN\s+(?!IF\s+NOT\s+EXISTS)', s, flags=re.I):
        s = re.sub(
            r'ADD\s+COLUMN\s+(?!IF\s+NOT\s+EXISTS)',
            'ADD COLUMN IF NOT EXISTS ',
            s,
            flags=re.I,
        )
    try:
        conn.execute(s)
    except Exception:
        pass


def _table_columns(conn, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name AS name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ?",
        (table,),
    ).fetchall()
    return {r["name"] for r in rows}


# ── Schema ───────────────────────────────────────────────────────────────────


def init_db() -> None:
    """Tables are owned by Prisma (frontend/prisma). Startup must not create or alter them."""
    return
    conn = _conn()  # pragma: no cover — kept below until the vision service drops this body
    try:
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS access_logs (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    name          TEXT    NOT NULL,
                    authorized    INTEGER NOT NULL DEFAULT 0,
                    confidence    REAL    NOT NULL DEFAULT 0.0,
                    gate          TEXT    NOT NULL DEFAULT 'Main Entrance',
                    timestamp     TEXT    NOT NULL,
                    access_status TEXT    NOT NULL DEFAULT 'authorized'
                );

                CREATE INDEX IF NOT EXISTS idx_logs_ts ON access_logs(timestamp);

                CREATE TABLE IF NOT EXISTS alerts (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    type        TEXT    NOT NULL,
                    severity    TEXT    NOT NULL DEFAULT 'medium',
                    description TEXT    NOT NULL,
                    gate        TEXT    NOT NULL DEFAULT '',
                    timestamp   TEXT    NOT NULL,
                    dismissed   INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(timestamp);
                CREATE INDEX IF NOT EXISTS idx_alerts_open
                    ON alerts(dismissed, timestamp DESC);

                CREATE TABLE IF NOT EXISTS cameras (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT    NOT NULL,
                    location    TEXT    NOT NULL DEFAULT '',
                    gate_label  TEXT    NOT NULL DEFAULT 'Main Entrance',
                    device_id   TEXT    NOT NULL DEFAULT '',
                    zone_name   TEXT    NOT NULL DEFAULT '',
                    status      TEXT    NOT NULL DEFAULT 'online',
                    last_seen   TEXT    NOT NULL DEFAULT '',
                    created_at  TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS zones (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT    NOT NULL UNIQUE,
                    description TEXT    NOT NULL DEFAULT '',
                    created_at  TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS employee_zones (
                    employee_name TEXT    NOT NULL,
                    zone_id       INTEGER NOT NULL,
                    assigned_at   TEXT    NOT NULL,
                    PRIMARY KEY (employee_name, zone_id)
                );

                -- Designation/role metadata (student, teacher, guard, custom, ...).
                -- Identity itself lives in embeddings/faces on disk (see CLAUDE.md);
                -- this table only holds the descriptive label, same precedent as
                -- employee_zones which also keys on the filesystem safe_name.
                CREATE TABLE IF NOT EXISTS employee_designations (
                    employee_name TEXT    PRIMARY KEY,
                    designation   TEXT    NOT NULL DEFAULT '',
                    updated_at    TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS system_settings (
                    key        TEXT PRIMARY KEY,
                    value      TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                -- Console operators who log into the dashboard. NOT the same
                -- population as enrolled employees: an enrolled employee has no
                -- login, and a console user need not be enrolled. Never join
                -- users.email to employee_zones.employee_name.
                --
                -- The administrator is NOT here — it stays env-based
                -- (ADMIN_USER/ADMIN_PASS); this table is non-admin users only.
                --
                -- session_version is the revocation mechanism. Sessions are
                -- stateless signed cookies with a 30-day life, so there is no
                -- store to delete from: the token carries the version it was
                -- minted with and auth.py rejects it once the row moves on.
                -- Bump it on every access change or demoting a user does
                -- nothing until their cookie expires.
                CREATE TABLE IF NOT EXISTS users (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    email           TEXT    NOT NULL UNIQUE,
                    name            TEXT    NOT NULL DEFAULT '',
                    password_hash   TEXT    NOT NULL,
                    bundle          TEXT    NOT NULL DEFAULT 'viewer',
                    status          TEXT    NOT NULL DEFAULT 'pending',
                    avatar_ext      TEXT    NOT NULL DEFAULT '',
                    session_version INTEGER NOT NULL DEFAULT 1,
                    created_at      TEXT    NOT NULL,
                    reviewed_at     TEXT    NOT NULL DEFAULT '',
                    reviewed_by     TEXT    NOT NULL DEFAULT '',
                    last_login_at   TEXT    NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);

                -- Short event clips (MP4 video) recorded per camera activity
                -- window. Many access_logs rows may reference one clip, which is
                -- how fragmented duplicate detections collapse into one "event".
                CREATE TABLE IF NOT EXISTS clips (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    camera_id   INTEGER,
                    start_ts    TEXT    NOT NULL,
                    end_ts      TEXT    NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    frame_count INTEGER NOT NULL DEFAULT 0,
                    path        TEXT    NOT NULL DEFAULT '',
                    poster      TEXT    NOT NULL DEFAULT '',
                    status      TEXT    NOT NULL DEFAULT 'recording',
                    created_at  TEXT    NOT NULL
                );

                -- Container shutters watched inside a camera's view. One camera
                -- may watch several. See docs/shutter-monitoring.md.
                --
                -- `quad` is FOUR (x, y) corners NORMALIZED to 0..1 of the
                -- frame, NOT pixels and NOT detection space. Pixels would bind
                -- the region to whatever CAPTURE_WIDTH/HEIGHT or
                -- INFER_WIDTH/HEIGHT was set the day an operator drew it, and
                -- CLAUDE.md records that changing those silently invalidates
                -- stored geometry - the region would drift onto the wrong part
                -- of the scene with no error and no symptom beyond "detection
                -- got worse". Normalized survives every one of those, and lets
                -- the browser draw on a downscaled preview without knowing the
                -- true frame size.
                --
                -- `state` / `state_since` are PERSISTED, not merely cached. The
                -- deployment host restarts containers on `unhealthy` and
                -- ./deploy.sh swaps on every update; an in-memory dwell clock
                -- would reset on each of those, so a shutter left open across a
                -- redeploy would never alert - the exact case this exists for.
                CREATE TABLE IF NOT EXISTS shutters (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    camera_id           INTEGER NOT NULL,
                    name                TEXT    NOT NULL,
                    quad                TEXT    NOT NULL DEFAULT '',
                    enabled             INTEGER NOT NULL DEFAULT 1,
                    open_threshold_secs INTEGER NOT NULL DEFAULT 0,
                    state               TEXT    NOT NULL DEFAULT 'unknown',
                    state_since         TEXT    NOT NULL DEFAULT '',
                    last_alert_at       TEXT    NOT NULL DEFAULT '',
                    created_at          TEXT    NOT NULL,
                    updated_at          TEXT    NOT NULL
                );

                -- Relay hardware — one row per HW-584 board/channel, each with
                -- its own LAN IP, so a factory with many gates can wire each
                -- gate's door to its own board instead of everyone sharing the
                -- single legacy door (door_relay.py / HW584_* env). `hold_secs`
                -- is this relay's own auto-relock window — replaces the
                -- site-wide DOOR_HOLD_SECS for any camera assigned here.
                CREATE TABLE IF NOT EXISTS relays (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    name          TEXT    NOT NULL,
                    backend       TEXT    NOT NULL DEFAULT 'hw584',
                    host          TEXT    NOT NULL DEFAULT '',
                    port          INTEGER NOT NULL DEFAULT 80,
                    path_port     TEXT    NOT NULL DEFAULT '30000',
                    channel       INTEGER NOT NULL DEFAULT 1,
                    hold_secs     INTEGER NOT NULL DEFAULT 5,
                    timeout_secs  REAL    NOT NULL DEFAULT 1.5,
                    enabled       INTEGER NOT NULL DEFAULT 1,
                    notes         TEXT    NOT NULL DEFAULT '',
                    last_test_at  TEXT    NOT NULL DEFAULT '',
                    last_test_ok  INTEGER,
                    last_test_msg TEXT    NOT NULL DEFAULT '',
                    created_at    TEXT    NOT NULL,
                    updated_at    TEXT    NOT NULL
                );

                -- Registered vehicles for the ANPR / gate-entry authorization
                -- feature (see CLAUDE.md "Vehicle authorization"). Phase 1 is
                -- this table + CRUD only - no detection/OCR yet. Mirrors the
                -- employee identity split: `plate_number` is what a human
                -- typed/sees (kept exactly as entered), `plate_normalized` is
                -- the canonical MATCH KEY (uppercase, letters+digits only, no
                -- separators - see plate_recognition/normalize.py) that every
                -- lookup and future OCR comparison uses, so "LEB-1234",
                -- "LEB 1234" and "LEB1234" are the same registration instead of
                -- three near-duplicate rows.
                CREATE TABLE IF NOT EXISTS vehicles (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    plate_number     TEXT    NOT NULL,
                    plate_normalized TEXT    NOT NULL,
                    owner_name       TEXT    NOT NULL DEFAULT '',
                    vehicle_type     TEXT    NOT NULL DEFAULT '',
                    color            TEXT    NOT NULL DEFAULT '',
                    plate_format     TEXT    NOT NULL DEFAULT '',
                    status           TEXT    NOT NULL DEFAULT 'active',
                    notes            TEXT    NOT NULL DEFAULT '',
                    photo_ext        TEXT    NOT NULL DEFAULT '',
                    created_at       TEXT    NOT NULL,
                    updated_at       TEXT    NOT NULL
                );

                -- ANPR events (Phase 6, plate_detection/). A SEPARATE table from
                -- access_logs on purpose: a vehicle event's evidence shape is a
                -- plate crop + per-track OCR vote quality, not a face/zone
                -- outcome, and access_logs' aggregation queries (get_person_summaries,
                -- get_chart_range) already had to special-case fire rows once
                -- (see CLAUDE.md "Fire rows in access_logs") — a second unrelated
                -- row shape in the same table would repeat that mistake. Denormalizes
                -- owner_name/vehicle_type from `vehicles` at event time (like
                -- access_logs.zone_name denormalizes the zone) so a later plate
                -- edit/delete never rewrites history, and `vehicle_id` is nullable
                -- with no FK enforcement for the same reason.
                CREATE TABLE IF NOT EXISTS vehicle_access_logs (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    plate_number     TEXT    NOT NULL DEFAULT '',
                    plate_normalized TEXT    NOT NULL DEFAULT '',
                    decision         TEXT    NOT NULL DEFAULT '',
                    confidence       REAL    NOT NULL DEFAULT 0.0,
                    agreement        REAL    NOT NULL DEFAULT 0.0,
                    vehicle_id       INTEGER,
                    owner_name       TEXT    NOT NULL DEFAULT '',
                    vehicle_type     TEXT    NOT NULL DEFAULT '',
                    reason           TEXT    NOT NULL DEFAULT '',
                    plate_image      TEXT    NOT NULL DEFAULT '',
                    scene_image      TEXT    NOT NULL DEFAULT '',
                    camera_id        INTEGER,
                    gate             TEXT    NOT NULL DEFAULT '',
                    zone_name        TEXT    NOT NULL DEFAULT '',
                    timestamp        TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vehicle_access_logs_ts
                    ON vehicle_access_logs(timestamp);

                -- Lifter (forklift) zone authorization. Mirrors vehicles +
                -- employee_zones together: an identity registry (this table)
                -- plus a many-to-many zone assignment (lifter_zones), because
                -- unlike a vehicle a lifter's authorization is scoped to
                -- specific zones, not just active/inactive. `tag_number` is
                -- SYSTEM-GENERATED (gap-filled, see _next_free_lifter_number)
                -- rather than typed by an admin like a vehicle plate — an
                -- admin can't invent a duplicate. `qr_payload` is a
                -- deterministic encoding of the same identity
                -- ("VAI-LFT:<tag_number>"), not an independent value, so the
                -- printed number and the printed QR can never drift apart.
                CREATE TABLE IF NOT EXISTS lifters (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    tag_number     TEXT    NOT NULL,
                    tag_normalized TEXT    NOT NULL,
                    qr_payload     TEXT    NOT NULL,
                    name           TEXT    NOT NULL DEFAULT '',
                    lifter_type    TEXT    NOT NULL DEFAULT '',
                    status         TEXT    NOT NULL DEFAULT 'active',
                    notes          TEXT    NOT NULL DEFAULT '',
                    photo_ext      TEXT    NOT NULL DEFAULT '',
                    created_at     TEXT    NOT NULL,
                    updated_at     TEXT    NOT NULL
                );

                -- Mirrors employee_zones exactly (see that table above) —
                -- same replace-all CRUD shape (set_lifter_zones), same JOIN
                -- pattern for lookups. The one behavioral difference lives in
                -- get_all_lifter_zone_names()/lifter_detection/authorize.py:
                -- a lifter with NO rows here is FAIL-CLOSED (denied
                -- everywhere), the opposite of an employee with no zone rows
                -- (authorized everywhere) — see CLAUDE.md "Lifter zone
                -- authorization".
                CREATE TABLE IF NOT EXISTS lifter_zones (
                    lifter_id   INTEGER NOT NULL,
                    zone_id     INTEGER NOT NULL,
                    assigned_at TEXT    NOT NULL,
                    PRIMARY KEY (lifter_id, zone_id)
                );

                -- A SEPARATE table from access_logs AND vehicle_access_logs,
                -- for the same reason vehicle_access_logs is separate from
                -- access_logs (see the comment above that table): a lifter
                -- event's evidence shape (tag crop + which detection channel
                -- produced it) doesn't belong mixed into either existing
                -- aggregate. `lifter_id` is nullable/unenforced like
                -- vehicle_access_logs.vehicle_id — deleting a lifter must
                -- never be blocked by, or corrupt, its own history.
                CREATE TABLE IF NOT EXISTS lifter_access_logs (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    lifter_id      INTEGER,
                    tag_number     TEXT    NOT NULL DEFAULT '',
                    name           TEXT    NOT NULL DEFAULT '',
                    lifter_type    TEXT    NOT NULL DEFAULT '',
                    decision       TEXT    NOT NULL DEFAULT '',
                    channel        TEXT    NOT NULL DEFAULT '',
                    confidence     REAL    NOT NULL DEFAULT 0.0,
                    agreement      REAL    NOT NULL DEFAULT 0.0,
                    reason         TEXT    NOT NULL DEFAULT '',
                    tag_image      TEXT    NOT NULL DEFAULT '',
                    scene_image    TEXT    NOT NULL DEFAULT '',
                    camera_id      INTEGER,
                    gate           TEXT    NOT NULL DEFAULT '',
                    zone_name      TEXT    NOT NULL DEFAULT '',
                    timestamp      TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lifter_access_logs_ts
                    ON lifter_access_logs(timestamp);

                -- HRM metadata keyed by the filesystem safe_name (see CLAUDE.md).
                -- Identity (ArcFace) stays on disk; this row holds PIN, code,
                -- ZK templates, and active/inactive for device user sync.
                CREATE TABLE IF NOT EXISTS hrm_employees (
                    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                    safe_name             TEXT    NOT NULL UNIQUE,
                    employee_code         TEXT    NOT NULL UNIQUE,
                    device_pin            TEXT    NOT NULL UNIQUE,
                    status                TEXT    NOT NULL DEFAULT 'ACTIVE',
                    fingerprint_enrolled  INTEGER NOT NULL DEFAULT 0,
                    fingerprint_template  TEXT,
                    face_enrolled         INTEGER NOT NULL DEFAULT 0,
                    face_template         TEXT,
                    deleted_at            TEXT,
                    created_at            TEXT    NOT NULL,
                    updated_at            TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_employees_pin
                    ON hrm_employees(device_pin);
                CREATE INDEX IF NOT EXISTS idx_hrm_employees_status
                    ON hrm_employees(status);

                CREATE TABLE IF NOT EXISTS hrm_devices (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    serial_number  TEXT    NOT NULL UNIQUE,
                    zone_id        INTEGER,
                    lan_ip         TEXT,
                    zk_port        INTEGER NOT NULL DEFAULT 4370,
                    zk_comm_key    INTEGER NOT NULL DEFAULT 0,
                    last_seen_at   TEXT,
                    status         TEXT    NOT NULL DEFAULT 'OFFLINE',
                    firmware       TEXT,
                    platform       TEXT,
                    fp_version     TEXT,
                    device_time_at TEXT,
                    health_json    TEXT,
                    last_health_at TEXT,
                    last_punch_at  TEXT,
                    model          TEXT    NOT NULL DEFAULT 'SpeedFace-V5L',
                    created_at     TEXT    NOT NULL,
                    updated_at     TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_devices_zone
                    ON hrm_devices(zone_id);

                CREATE TABLE IF NOT EXISTS hrm_device_commands (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id       INTEGER NOT NULL,
                    command_string  TEXT    NOT NULL,
                    status          TEXT    NOT NULL DEFAULT 'PENDING',
                    result_message  TEXT,
                    created_at      TEXT    NOT NULL,
                    sent_at         TEXT,
                    updated_at      TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_device_commands_pending
                    ON hrm_device_commands(device_id, status);

                CREATE TABLE IF NOT EXISTS hrm_device_backups (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id      INTEGER NOT NULL,
                    serial_number  TEXT    NOT NULL,
                    storage_path   TEXT    NOT NULL,
                    firmware       TEXT,
                    fp_version     TEXT,
                    byte_size      INTEGER NOT NULL DEFAULT 0,
                    note           TEXT,
                    created_at     TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_device_backups_device
                    ON hrm_device_backups(device_id);

                CREATE TABLE IF NOT EXISTS hrm_attendance_punches (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    employee_id      INTEGER,
                    device_id        INTEGER NOT NULL,
                    raw_pin          TEXT    NOT NULL,
                    punched_at       TEXT    NOT NULL,
                    raw_verify_mode  TEXT,
                    created_at       TEXT    NOT NULL,
                    UNIQUE (device_id, raw_pin, punched_at)
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_punches_emp
                    ON hrm_attendance_punches(employee_id, punched_at);

                CREATE TABLE IF NOT EXISTS hrm_attendance_records (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    employee_id  INTEGER NOT NULL,
                    date         TEXT    NOT NULL,
                    check_in_at  TEXT,
                    check_out_at TEXT,
                    status       TEXT    NOT NULL DEFAULT 'INCOMPLETE',
                    created_at   TEXT    NOT NULL,
                    updated_at   TEXT    NOT NULL,
                    UNIQUE (employee_id, date)
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_attendance_date
                    ON hrm_attendance_records(date);

                -- zone_id NULL = site-wide. Multiple rows per zone are allowed
                -- (Morning / Afternoon / Night). Attendance picks the best match.
                CREATE TABLE IF NOT EXISTS hrm_shift_windows (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    zone_id           INTEGER,
                    name              TEXT    NOT NULL DEFAULT 'Shift',
                    in_window_start   TEXT    NOT NULL,
                    in_window_end     TEXT    NOT NULL,
                    out_window_start  TEXT    NOT NULL,
                    created_at        TEXT    NOT NULL,
                    updated_at        TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_shift_zone
                    ON hrm_shift_windows(zone_id);

                -- Device Time Periods (door unlock windows). Separate from
                -- hrm_shift_windows (attendance Present/Late). Pushed to
                -- SpeedFace Acc via ADMS DATA UPDATE timezone + userauthorize.
                CREATE TABLE IF NOT EXISTS hrm_access_schedules (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    zone_id      INTEGER UNIQUE,
                    name         TEXT    NOT NULL DEFAULT 'Access hours',
                    always_open  INTEGER NOT NULL DEFAULT 1,
                    days_json    TEXT    NOT NULL DEFAULT '{}',
                    zk_tz_id     INTEGER NOT NULL DEFAULT 1,
                    created_at   TEXT    NOT NULL,
                    updated_at   TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS access_points (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    name           TEXT    NOT NULL,
                    zone_id        INTEGER,
                    controller     TEXT    NOT NULL,
                    hrm_device_id  INTEGER,
                    relay_id       INTEGER,
                    created_at     TEXT    NOT NULL,
                    updated_at     TEXT    NOT NULL
                );

                -- Dashboard-started fingerprint enroll on a SpeedFace (TCP 4370).
                CREATE TABLE IF NOT EXISTS hrm_enroll_sessions (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    employee_id   INTEGER NOT NULL,
                    device_id     INTEGER NOT NULL,
                    fid           INTEGER NOT NULL DEFAULT 0,
                    status        TEXT    NOT NULL DEFAULT 'queued',
                    presses       INTEGER NOT NULL DEFAULT 0,
                    last_score    INTEGER,
                    error         TEXT,
                    command_id    INTEGER,
                    started_by    TEXT,
                    created_at    TEXT    NOT NULL,
                    updated_at    TEXT    NOT NULL,
                    expires_at    TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hrm_enroll_sessions_active
                    ON hrm_enroll_sessions(device_id, status);
                CREATE INDEX IF NOT EXISTS idx_hrm_enroll_sessions_emp
                    ON hrm_enroll_sessions(employee_id, status);

                CREATE TABLE IF NOT EXISTS hrm_employee_device_sync (
                    employee_id  INTEGER NOT NULL,
                    device_id    INTEGER NOT NULL,
                    last_ok_at   TEXT,
                    last_error   TEXT,
                    updated_at   TEXT    NOT NULL,
                    PRIMARY KEY (employee_id, device_id)
                );

            """)

            # ESP32 backend rows are gone — coerce any leftover to HW-584.
            try:
                conn.execute("UPDATE relays SET backend = 'hw584' WHERE backend != 'hw584'")
            except Exception:
                pass

            # Safe migrations for existing DBs (adds columns if they don't exist)
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN access_status TEXT    NOT NULL DEFAULT 'authorized'")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN face_image    TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN camera_id     INTEGER")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN zone_name     TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN employee_key  TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN clip_id       INTEGER")
            _safe_alter(conn, "ALTER TABLE cameras     ADD COLUMN zone_name     TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE cameras     ADD COLUMN rtsp_url      TEXT")
            # The zone link is the id. zone_name on cameras is only a copy of
            # the label, kept so a raw read still shows something. A rename of
            # zones.name must not require rewriting every camera.
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN zone_id INTEGER")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN zone_id INTEGER")
            _safe_alter(conn, "ALTER TABLE vehicle_access_logs ADD COLUMN zone_id INTEGER")
            _safe_alter(conn, "ALTER TABLE lifter_access_logs ADD COLUMN zone_id INTEGER")
            for table in ("cameras", "access_logs", "vehicle_access_logs", "lifter_access_logs"):
                conn.execute(
                    f"UPDATE {table} AS t SET zone_id = z.id FROM zones AS z"
                    " WHERE t.zone_id IS NULL AND t.zone_name <> ''"
                    " AND lower(t.zone_name) = lower(z.name)"
                )

            # Detection mode moves from ONE global switch (system_settings.
            # vision_mode, see backend/vision_mode.py) to a per-camera column,
            # so a site can run one door on face recognition and another on
            # fire/smoke, or turn inference off entirely on a camera that only
            # needs to be watched by a human (or by shutter monitoring, which
            # is independent of this column - see CLAUDE.md "Shutter mode").
            # Values: 'face' | 'fire' | 'off'.
            cam_cols = _table_columns(conn, "cameras")
            detection_mode_is_new = "detection_mode" not in cam_cols
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN detection_mode TEXT NOT NULL DEFAULT 'face'")
            if detection_mode_is_new:
                # The ALTER above defaults every existing row to 'face'. If the
                # site was actually running fire mode globally, defaulting to
                # 'face' would silently stop fire detection on every camera on
                # upgrade with no error anywhere - so carry the PREVIOUS global
                # value forward instead of the column's own code default.
                prev = conn.execute(
                    "SELECT value FROM system_settings WHERE key = 'vision_mode'"
                ).fetchone()
                if prev and (prev["value"] or "").strip().lower() == "fire":
                    n = conn.execute("UPDATE cameras SET detection_mode = 'fire'").rowcount
                    if n:
                        print(f"[DB] detection_mode column added; {n} existing camera(s) "
                              f"carried forward from the site's global fire mode.")

            # detection_mode's 3-way exclusivity ('face'|'fire'|'off') is
            # superseded by four INDEPENDENT capability flags — a camera can
            # run face + vehicle + shutter at once now, which a single enum
            # column could never express. The ONLY exclusivity left is
            # face_enabled vs fire_enabled (both compete for INFERENCE_LOCK
            # and the relay/logging path the same way detection_mode used
            # to), enforced in create_camera()/update_camera() below.
            #
            # detection_mode itself is kept — same precedent as the legacy
            # system_settings.vision_mode it once replaced — purely so
            # bulk_set_camera_detection_mode()/GET /api/mode (the "switch
            # everything to fire for a drill" convenience) keep working.
            # CameraWorker no longer reads it.
            cap_cols_are_new = "face_enabled" not in cam_cols
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN face_enabled    INTEGER NOT NULL DEFAULT 1")
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN fire_enabled    INTEGER NOT NULL DEFAULT 0")
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN vehicle_enabled INTEGER NOT NULL DEFAULT 0")
            # Fifth capability, added later than the other four — a camera
            # watching for lifters (QR + painted tag, see CLAUDE.md "Lifter
            # zone authorization"). Not exclusive with anything, same as
            # vehicle_enabled; _check_capability_flags() is unchanged.
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN lifter_enabled  INTEGER NOT NULL DEFAULT 0")

            # Per-camera detection region — a polygon (>=3 [x,y] points,
            # NORMALIZED 0..1 like shutters.quad, for the same reason: it
            # survives a resolution/stream change untouched) that confines
            # face/fire/vehicle detection to one part of the frame. Empty
            # string = unrestricted (the default — existing cameras keep
            # detecting the whole frame with zero config change).
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN detection_roi   TEXT    NOT NULL DEFAULT ''")

            # Which relay hardware row (see the `relays` table below) this
            # camera's authorized/zone-cleared detections vote to unlock.
            # NULL = the legacy single global door (door_relay.py / HW584_*).
            # behaviour for every site that hasn't visited the Hardware tab).
            # No FK enforcement — same reasoning as vehicle_access_logs.vehicle_id:
            # deleting a relay must not be blocked by, or silently corrupt, a
            # camera row; delete_relay() below just clears this back to NULL.
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN relay_id        INTEGER")

            # How this camera participates in physical access. Default
            # camera_relay preserves today's face→relay behaviour.
            # zkteco / surveillance never pulse a relay (ZK or monitoring).
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN auth_mode        TEXT    NOT NULL DEFAULT 'camera_relay'")
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN access_point_id  INTEGER")
            _safe_alter(conn, "ALTER TABLE access_logs ADD COLUMN source        TEXT    NOT NULL DEFAULT 'camera'")

            # Active/inactive — an operator-facing pause distinct from
            # "offline" (which means the worker tried to connect and
            # couldn't). Inactive means no CameraWorker is ever started for
            # this row at all: no capture thread, no inference thread, no
            # RTSP/USB handle held, zero CPU or lock contention. Default 1
            # (every pre-existing camera keeps running unchanged); an admin
            # opts a specific camera OUT rather than opting cameras in, so a
            # bare upgrade never silently stops watching a gate.
            _safe_alter(conn, "ALTER TABLE cameras ADD COLUMN active          INTEGER NOT NULL DEFAULT 1")

            if cap_cols_are_new:
                # Backfill from the per-camera detection_mode that already
                # existed at this point in the migration — every camera keeps
                # exactly the behaviour it had a moment ago, nothing changes
                # on upgrade until an admin visits the new toggle grid.
                conn.execute("UPDATE cameras SET face_enabled = 1, fire_enabled = 0 WHERE detection_mode = 'face'")
                conn.execute("UPDATE cameras SET face_enabled = 0, fire_enabled = 1 WHERE detection_mode = 'fire'")
                conn.execute("UPDATE cameras SET face_enabled = 0, fire_enabled = 0 WHERE detection_mode = 'off'")
                print("[DB] face_enabled/fire_enabled/vehicle_enabled columns added; "
                      "backfilled from each camera's existing detection_mode.")

            # Backfill any pre-existing row saved with a blank device_id (the
            # simplified Add-Camera form auto-assigns one going forward, but
            # this catches rows created before that — see create_camera()) and
            # close any gap left by cameras deleted before the sequential
            # renumbering behaviour existed. Idempotent, cheap on every boot.
            _renumber_camera_device_ids(conn)

            # VLM appearance caption (backend/caption_worker.py). Unlike the
            # factual `description`, which is derived on read, this IS stored:
            # a GPU inference per page-load is not acceptable, and a caption
            # describes pixels that never change, so the staleness risk that
            # motivated deriving the factual line does not exist here.
            #
            # ! EVERY CLIP THAT ALREADY EXISTS IS STAMPED 'disabled', NOT
            #   'pending'. The column default has to be 'pending' (that is the
            #   right state for a row created from here on), so the back-fill of
            #   old rows is an explicit UPDATE below.
            #
            #   Without it, installing this feature silently queues the ENTIRE
            #   retention window - every clip recorded before the model existed -
            #   and the worker grinds through all of them at up to ~30s each,
            #   competing with the face pipeline for CPU on a machine whose real
            #   job is opening a door. It also lights up every tile in the UI as
            #   "generating" at once, which is how this was noticed.
            #   'disabled' is precisely the state for "recorded while captioning
            #   was not in effect"; VISION_CAPTION_BACKFILL=1 is the deliberate
            #   opt-in that reaches back over them.
            cols = _table_columns(conn, "clips")
            caption_cols_are_new = "caption" not in cols
            hazard_col_is_new    = "hazard_flags" not in cols

            _safe_alter(conn, "ALTER TABLE clips ADD COLUMN caption        TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE clips ADD COLUMN caption_status TEXT    NOT NULL DEFAULT 'pending'")
            _safe_alter(conn, "ALTER TABLE clips ADD COLUMN caption_model  TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE clips ADD COLUMN caption_ms     INTEGER NOT NULL DEFAULT 0")

            # Description-sourced hazard labels, MATERIALIZED so they can be
            # filtered in SQL (docs/hazard-flagging.md phase 2). Everywhere else
            # in this codebase a flag is derived on read, and that stays true for
            # RENDERING - this column exists solely because a derived value
            # cannot appear in a WHERE clause, so "show me only flagged clips"
            # would otherwise page over unflagged rows and return 24 clips of
            # which 2 are flagged.
            #
            # ! IT MUST BE RECOMPUTED WHENEVER THE WATCH/IGNORE LISTS CHANGE
            #   (hazard_flags.set_settings -> recompute_hazard_flags below).
            #   The phase-1 property being preserved is that editing the list
            #   re-flags the entire retention window instantly and at zero GPU
            #   cost; a stored column that is not recomputed silently drifts
            #   away from the settings that are supposedly driving it, and the
            #   filter then disagrees with the chips rendered on the same page.
            #
            # DETECTOR-sourced labels are deliberately NOT stored. fire/smoke
            # already live in access_logs.access_status, which is indexed and
            # queryable; duplicating them here would create a second copy that
            # can disagree with the first.
            _safe_alter(conn, "ALTER TABLE clips ADD COLUMN hazard_flags   TEXT    NOT NULL DEFAULT ''")
            _safe_alter(conn, "ALTER TABLE users ADD COLUMN role_id INTEGER")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS roles (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT    NOT NULL UNIQUE,
                    description TEXT    NOT NULL DEFAULT '',
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS role_permissions (
                    role_id    INTEGER NOT NULL,
                    permission TEXT    NOT NULL,
                    PRIMARY KEY (role_id, permission)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_notifications (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    recipient   TEXT    NOT NULL,
                    type        TEXT    NOT NULL,
                    title       TEXT    NOT NULL,
                    message     TEXT    NOT NULL DEFAULT '',
                    entity_type TEXT    NOT NULL DEFAULT '',
                    entity_id   TEXT    NOT NULL DEFAULT '',
                    is_read     INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT    NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notification_settings (
                    event_type  TEXT    PRIMARY KEY,
                    send_in_app INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_app_notifications_recipient ON app_notifications(recipient, is_read)")

            if caption_cols_are_new:
                n = conn.execute(
                    "UPDATE clips SET caption_status = 'disabled'"
                ).rowcount
                if n:
                    print(f"[DB] Caption columns added; {n} pre-existing clip(s) "
                          f"marked 'disabled' (set VISION_CAPTION_BACKFILL=1 to caption them).")

            # Indexes created AFTER migrations so they work on old DBs too
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_status ON access_logs(access_status)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_camera ON access_logs(camera_id)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_clip   ON access_logs(clip_id)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_clips_start ON clips(start_ts)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_person ON access_logs(employee_key)")
            # Composites for the hot list/analytics paths:
            #  - every list_clips call filters status='ready' and sorts by start_ts
            #  - log lists and range analytics filter status + timestamp together
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_clips_status_start ON clips(status, start_ts DESC)")
            # The caption sweep asks for (status='ready' AND caption_status='pending')
            # every VISION_CAPTION_SWEEP_SECS; without this it is a table scan.
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_clips_caption ON clips(caption_status)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_status_ts     ON access_logs(access_status, timestamp)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_logs_camera_ts     ON access_logs(camera_id, timestamp)")
            # PARTIAL index: the overwhelming majority of clips carry no hazard
            # label, so indexing only the ones that do keeps it tiny while still
            # covering the "flagged only" query, which is the whole point of the
            # column.
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_clips_hazard"
                              " ON clips(hazard_flags) WHERE hazard_flags != ''")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_shutters_camera"
                              " ON shutters(camera_id)")
            # UNIQUE, not just indexed: plate_normalized is the whole point of
            # normalizing on write (see the vehicles table comment above) - a
            # non-unique index would let "LEB-1234" and "LEB1234" both insert
            # as separate rows and silently defeat the reason the column exists.
            _safe_alter(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_vehicles_plate"
                              " ON vehicles(plate_normalized)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_vehicles_status"
                              " ON vehicles(status)")
            # UNIQUE for the same reason as idx_vehicles_plate above — the
            # match key must never silently fork into two rows.
            _safe_alter(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_lifters_tag"
                              " ON lifters(tag_normalized)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_lifters_status"
                              " ON lifters(status)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_lifter_zones_zone"
                              " ON lifter_zones(zone_id)")
            _safe_alter(conn, "CREATE INDEX IF NOT EXISTS idx_access_logs_source"
                              " ON access_logs(source)")
            # This site only registers SpeedFace-V5L readers. Stamp existing
            # rows so the Add Device UI and the list agree after upgrade.
            _safe_alter(conn, "ALTER TABLE hrm_devices ADD COLUMN model TEXT NOT NULL DEFAULT 'SpeedFace-V5L'")
            _safe_alter(conn, "ALTER TABLE hrm_devices ADD COLUMN last_punch_at TEXT")

            # Site-wide default shift (IN before 14:00, on-time ≤ 09:00).
            existing_global = conn.execute(
                "SELECT id FROM hrm_shift_windows WHERE zone_id IS NULL"
            ).fetchone()
            if existing_global is None:
                now = _now()
                conn.execute(
                    "INSERT INTO hrm_shift_windows"
                    " (zone_id, name, in_window_start, in_window_end, out_window_start, created_at, updated_at)"
                    " VALUES (NULL, 'Day', '09:00', '14:00', '14:00', ?, ?)",
                    (now, now),
                )

            # Site-wide default device Time Period = always open (fixes Acc
            # "Failed" when no period is defined on the reader).
            _safe_alter(
                conn,
                "CREATE TABLE IF NOT EXISTS hrm_access_schedules ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " zone_id INTEGER UNIQUE,"
                " name TEXT NOT NULL DEFAULT 'Access hours',"
                " always_open INTEGER NOT NULL DEFAULT 1,"
                " days_json TEXT NOT NULL DEFAULT '{}',"
                " zk_tz_id INTEGER NOT NULL DEFAULT 1,"
                " created_at TEXT NOT NULL,"
                " updated_at TEXT NOT NULL)"
            )
            existing_access = conn.execute(
                "SELECT id FROM hrm_access_schedules WHERE zone_id IS NULL"
            ).fetchone()
            if existing_access is None:
                now = _now()
                conn.execute(
                    "INSERT INTO hrm_access_schedules"
                    " (zone_id, name, always_open, days_json, zk_tz_id, created_at, updated_at)"
                    " VALUES (NULL, 'Whole site — always open', 1, '{}', 1, ?, ?)",
                    (now, now),
                )

        # Back-fill AFTER the migration transaction has committed: the recompute
        # opens its own connection (and reads system_settings for the watch
        # list), which must not happen inside an open write transaction.
        if hazard_col_is_new:
            n = recompute_hazard_flags()
            if n:
                print(f"[DB] Hazard flag column added; {n} existing clip(s) flagged "
                      f"from their stored captions.")
    finally:
        conn.close()


# ── Default data seeding ──────────────────────────────────────────────────────

def seed_default_zones() -> None:
    """Seed default zones on first run (no-op if zones already exist)."""
    conn = _conn()
    try:
        count = conn.execute("SELECT COUNT(*) FROM zones").fetchone()[0]
        if count == 0:
            defaults = [
                ("Main Entrance",    "Primary building entrance and exit"),
                ("Production Floor", "Manufacturing and assembly area"),
                ("Warehouse",        "Storage, logistics, and dispatch"),
                ("Server Room",      "IT infrastructure and server rack room"),
                ("Office Area",      "Administrative offices and meeting rooms"),
            ]
            with conn:
                for name, desc in defaults:
                    conn.execute(
                        "INSERT OR IGNORE INTO zones (name, description, created_at) VALUES (?, ?, ?)",
                        (name, desc, _now()),
                    )
    finally:
        conn.close()


# ── Access logs ───────────────────────────────────────────────────────────────

# access_logs holds THREE kinds of event: door-access decisions, fire/smoke
# detections (see vision_mode), and container-shutter state changes (see
# shutter_detection/ + backend/shutter_monitor.py). They share the table so the
# operator gets one timeline and so every kind gets an event clip for free —
# clips key off access_logs.clip_id and nothing else.
#
# ! ACCESS analytics must exclude the non-access rows. Otherwise COUNT(*) totals
#   include them while the authorized/unauthorized/missing breakdowns do not,
#   quietly skewing every rate, and — worst — get_person_summaries groups by
#   employee_key, so "Fire" or "Shutter" shows up as a PERSON in the
#   per-employee report. The log LIST still shows everything; only aggregates
#   are scoped, via _ACCESS_ONLY_SQL.
#
# ! ANY new status added here must stay OUT of ACCESS_STATUSES. That tuple is
#   the allow-list the three aggregates (get_chart_range, get_range_summary,
#   get_person_summaries) scope themselves to, so leaving a new status out is
#   what makes it safe by default. Adding one to it is the bug.
ACCESS_STATUSES  = ("authorized", "unauthorized", "missing")
FIRE_STATUSES    = ("fire", "smoke")
SHUTTER_STATUSES = ("shutter_open", "shutter_closed")
_ACCESS_ONLY_SQL = ("access_status IN ('" + "','".join(ACCESS_STATUSES) + "')")
_SHUTTER_ONLY_SQL = ("access_status IN ('" + "','".join(SHUTTER_STATUSES) + "')")


def _use_resolved_zone(d: dict) -> None:
    """Prefer the zone's current name (joined by zone_id) over the copied label."""
    resolved = d.pop("zone_name_resolved", None)
    if resolved:
        d["zone_name"] = resolved
    elif not d.get("zone_name"):
        d["zone_name"] = d.get("gate") or ""


def _person_key(name: str, employee_key: str = "") -> str:
    """Canonical person identifier for grouping (embedding stem or 'unknown')."""
    key = (employee_key or "").strip().lower()
    if key and key != "unknown":
        return key
    if name.strip().lower() in ("unknown", ""):
        return "unknown"
    return name.strip().lower().replace(" ", "_")


def log_access_event(
    name: str,
    authorized: bool,
    confidence: float,
    gate: str = "Main Entrance",
    access_status: str = "authorized",  # "authorized" | "unauthorized" | "missing"
    face_image: str = "",               # filename of captured face crop (MISSING only)
    camera_id: Optional[int] = None,    # which camera produced this event
    zone_name: str = "",                # zone label copied at event time
    zone_id: Optional[int] = None,      # zone at event time; name is read from this
    employee_key: str = "",             # enrolled face stem, e.g. "john_doe"
    clip_id: Optional[int] = None,      # event clip this detection belongs to
    source: str = "camera",             # camera | zkteco
) -> int:
    conn = _conn()
    try:
        with conn:
            zid = _zone_id_on(conn, zone_name, zone_id)
            cur = conn.execute(
                "INSERT INTO access_logs"
                " (name, authorized, confidence, gate, timestamp, access_status,"
                "  face_image, camera_id, zone_name, zone_id, employee_key, clip_id, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name, int(authorized), round(confidence, 3), gate, _now(),
                    access_status, face_image, camera_id,
                    zone_name or "", zid, employee_key or _person_key(name), clip_id,
                    source or "camera",
                ),
            )
            return cur.lastrowid or 0
    finally:
        conn.close()


def log_access_events(events: list[dict]) -> None:
    """Insert many access events in ONE connection / ONE transaction.

    A crowd hitting the gate can produce a dozen loggable faces in a single
    inference pass. Writing them via one batched INSERT beats spawning a
    thread + connection + transaction per face — the WAL writer is serialized
    anyway, so N separate writers just queue behind each other.
    Each dict takes the same keys as log_access_event().
    """
    if not events:
        return
    ts = _now()
    conn = _conn()
    try:
        with conn:
            known = {
                (r["name"] or "").lower(): int(r["id"])
                for r in conn.execute("SELECT id, name FROM zones").fetchall()
            }
            conn.executemany(
                "INSERT INTO access_logs"
                " (name, authorized, confidence, gate, timestamp, access_status,"
                "  face_image, camera_id, zone_name, zone_id, employee_key, clip_id, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        e["name"], int(e["authorized"]), round(e["confidence"], 3),
                        e.get("gate", "Main Entrance"), ts,
                        e.get("access_status", "authorized"), e.get("face_image", ""),
                        e.get("camera_id"), e.get("zone_name", "") or "",
                        int(e["zone_id"]) if e.get("zone_id") else known.get((e.get("zone_name") or "").strip().lower()),
                        e.get("employee_key") or _person_key(e["name"]),
                        e.get("clip_id"),
                        e.get("source") or "camera",
                    )
                    for e in events
                ],
            )
    finally:
        conn.close()


# ── Event clips ──────────────────────────────────────────────────────────────

def create_clip(camera_id: Optional[int], start_ts: str) -> int:
    """Open a new clip row (status='recording'); returns its id."""
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO clips (camera_id, start_ts, status, created_at)"
                " VALUES (?, ?, 'recording', ?)",
                (camera_id, start_ts, _now()),
            )
            return cur.lastrowid or 0
    finally:
        conn.close()


def finalize_clip(
    clip_id: int, end_ts: str, duration_ms: int, frame_count: int,
    path: str, poster: str, status: str = "ready",
    caption_status: Optional[str] = None,
) -> None:
    """Mark a clip complete with its media paths, or 'empty' if it produced no frames.

    `caption_status` stamps the VLM caption state at the same moment, in the
    same UPDATE — the caller knows whether captioning was enabled when this
    clip was recorded, and the DB layer does not. Left None it is derived:
    'pending' for a ready clip, 'skipped' for empty/error (there is no poster
    to caption, so those are terminal and the sweep must never retry them).
    """
    if caption_status is None:
        caption_status = "pending" if status == "ready" else "skipped"
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE clips SET end_ts=?, duration_ms=?, frame_count=?,"
                " path=?, poster=?, status=?, caption_status=? WHERE id=?",
                (end_ts, duration_ms, frame_count, path, poster, status,
                 caption_status, clip_id),
            )
    finally:
        conn.close()


# ── VLM captions (see backend/caption_worker.py) ─────────────────────────────
#
# caption_status: pending | ready | failed | skipped | disabled
#   pending   not attempted yet — also where every pre-existing row starts
#   ready     `caption` holds a sanitized appearance sentence
#   failed    attempted VISION_CAPTION_RETRIES times without a usable reply
#   skipped   no poster on disk, or the clip finalized empty/error. Terminal.
#   disabled  recorded while the feature was off. Distinct from `pending` so
#             enabling the feature does not stampede the whole retention window.

# ── Stored hazard labels (docs/hazard-flagging.md phase 2) ───────────────────
#
# WHY A DELIMITED STRING AND NOT JSON. The only query this column has to serve
# is "does this clip carry label X", and `hazard_flags LIKE '%,knife,%'` answers
# it exactly with the leading/trailing sentinel commas below. A JSON array would
# need either json_each() (no index) or a LIKE that can match a prefix of
# another label ('%"knife"%' matching "knifeblock"). The sentinels make the
# match unambiguous with a plain, indexable LIKE.
#
#   ""            no description-sourced label
#   ",knife,"     one
#   ",fire,knife," two, sorted for a stable value

def _pack_hazard_labels(labels: Iterable[str]) -> str:
    """[knife, fire] -> ',fire,knife,'. Sorted so the stored value is stable."""
    clean = sorted({str(x).strip().lower() for x in labels if str(x).strip()})
    return ("," + ",".join(clean) + ",") if clean else ""


def _hazard_labels_for_caption(caption: str) -> str:
    """Packed DESCRIPTION-sourced labels for one caption. Never raises.

    Detector labels are excluded on purpose - see the migration comment. This
    mirrors exactly what `HazardMatcher.flags_for` will render for the same
    text, so the filter and the chips on the page can never disagree.
    """
    text = (caption or "").strip()
    if not text:
        return ""
    try:
        flags = hazard_flags.current_matcher().flags_for(caption=text)
        return _pack_hazard_labels(
            f["label"] for f in flags if f.get("source") == "description"
        )
    except Exception:
        # A settings table that cannot be read must never block a caption write.
        return ""


def recompute_hazard_flags() -> int:
    """Re-derive the stored labels for every captioned clip. Returns rows changed.

    Pure text over a column that is already in the table: no model call, no
    network, no GPU. This is what `PUT /api/caption/hazards` runs so that editing
    the watch list still re-flags the ENTIRE retention window - the phase-1
    property that materializing the column would otherwise destroy.

    Cheap enough to run synchronously on the settings PUT: it touches only clips
    that have a caption, which is bounded by LOG_CLIP_RETENTION_DAYS.
    """
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, caption, hazard_flags FROM clips WHERE caption != ''"
        ).fetchall()
        updates = []
        for r in rows:
            packed = _hazard_labels_for_caption(r["caption"])
            if packed != (r["hazard_flags"] or ""):
                updates.append((packed, r["id"]))
        # Clips whose caption was cleared (a failed re-caption) must lose their
        # labels too, or a flag outlives the text that justified it.
        stale = conn.execute(
            "SELECT id FROM clips WHERE caption = '' AND hazard_flags != ''"
        ).fetchall()
        updates.extend(("", r["id"]) for r in stale)
        if updates:
            with conn:
                conn.executemany(
                    "UPDATE clips SET hazard_flags=? WHERE id=?", updates
                )
        return len(updates)
    finally:
        conn.close()


def set_clip_caption(
    clip_id: int, caption: str, model: str, elapsed_ms: int,
    status: str = "ready",
) -> None:
    """Store (or clear) a clip's appearance caption and its provenance.

    `model` is kept alongside the text so a model swap can be bulk-invalidated:
    without it, replacing moondream with another tag leaves an unidentifiable
    mix of old and new captions in the table.

    The stored hazard labels are written in the SAME statement as the text that
    produced them, so the two can never be out of step for a single clip.
    """
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE clips SET caption=?, caption_status=?, caption_model=?,"
                " caption_ms=?, hazard_flags=? WHERE id=?",
                (caption, status, model, int(elapsed_ms),
                 _hazard_labels_for_caption(caption), clip_id),
            )
    finally:
        conn.close()


def set_clip_caption_status(clip_id: int, status: str) -> None:
    """Move a clip's caption state without touching the text (re-queue, skip)."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE clips SET caption_status=? WHERE id=?", (status, clip_id)
            )
    finally:
        conn.close()


def promote_disabled_captions() -> int:
    """Move 'disabled' clips back to 'pending' so the sweep will caption them.

    This is what VISION_CAPTION_BACKFILL=1 does, and it is the ONLY way a clip
    recorded while captioning was off (or before the feature existed) ever gets
    a caption. Deliberately explicit and opt-in: the sweep must never discover
    a retention window's worth of old clips on its own.

    Returns the number of rows promoted.
    """
    conn = _conn()
    try:
        with conn:
            return conn.execute(
                "UPDATE clips SET caption_status = 'pending'"
                " WHERE caption_status = 'disabled' AND status = 'ready'"
                " AND poster != ''"
            ).rowcount
    finally:
        conn.close()


def clips_awaiting_caption(limit: int = 50) -> list[dict]:
    """Ready clips with no caption attempt yet, newest first.

    Newest-first because a fresh event is the one an operator is about to look
    at; a backlog drains from the present backwards.
    """
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, poster, camera_id, start_ts FROM clips"
            " WHERE status = 'ready' AND caption_status = 'pending'"
            " ORDER BY start_ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clip_snapshot_image(clip_id: int) -> str:
    """Filename of a CLEAN full-frame snapshot taken during this clip's window.

    Why not just caption the poster: the poster is a frame of the MJPEG
    stream, and the stream has the detection overlay drawn on it. A VLM sees
    those rectangles as part of the scene - measured on real clips, moondream
    described a green face box as "a square face on his shirt, which appears to
    be a computer-generated or photoshopped image", and on another poster
    invented a person who was not there. The same model on the unboxed frame
    was accurate.

    `access_logs.face_image` is exactly that unboxed frame: written by
    `_save_access_snapshot()` from `orig`, once per access-state per inference
    pass, for every row in this clip's window. So a clean image already exists
    on disk for every clip - no second poster, no extra encode in the capture
    loop. It also outlives the clip (CAPTURE_RETENTION_DAYS 30 vs
    LOG_CLIP_RETENTION_DAYS 14), so the caption path can never outlive its input.

    Prefers the earliest row of the window, matching the poster's mid-event
    intent closely enough while being the frame that opened the event.
    Returns '' when the window logged no snapshot; the caller falls back.
    """
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT face_image FROM access_logs"
            " WHERE clip_id = ? AND face_image != ''"
            " ORDER BY id LIMIT 1",
            (clip_id,),
        ).fetchone()
        return (row["face_image"] if row else "") or ""
    finally:
        conn.close()


def count_clips_awaiting_caption() -> int:
    conn = _conn()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM clips"
            " WHERE status = 'ready' AND caption_status = 'pending'"
        ).fetchone()[0]
    finally:
        conn.close()


def list_clips(
    limit: int = 50,
    offset: int = 0,
    camera_id: Optional[int] = None,
    search: str = "",
    person: str = "",
    start: str = "",
    end: str = "",
    # "all" | "granted" | "denied" | "zone_violation" | "fire" | "smoke"
    #       | "shutter" | "access"
    # — same vocabulary as get_access_logs()'s `status`, so Logs and Clips share
    # one status filter in the UI.
    status: str = "all",
    designation: str = "",       # filter by role label — same vocabulary as get_access_logs()
    # "" | "all" -> no filter · "any" -> carries at least one hazard flag ·
    # "<label>"  -> carries that specific one ("knife", "fire", a custom term).
    flag: str = "",
) -> dict:
    """Ready clips as an event feed, each aggregated with the identities/statuses
    of the access_logs rows that reference it."""
    conn = _conn()
    try:
        where = "c.status = 'ready'"
        params: list = []
        if camera_id is not None:
            where += " AND c.camera_id = ?"
            params.append(camera_id)
        if start:
            where += " AND c.start_ts >= ?"
            params.append(start)
        if end:
            where += " AND c.start_ts <= ?"
            params.append(end)

        status_map = {
            "granted": "authorized",
            "denied": "missing",
            "zone_violation": "unauthorized",
            "fire": "fire",
            "smoke": "smoke",
        }
        if status == "access":
            where += (
                " AND EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id"
                " AND l3." + _ACCESS_ONLY_SQL + ")"
            )
        elif status == "shutter":
            where += (
                " AND EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id"
                " AND l3." + _SHUTTER_ONLY_SQL + ")"
            )
        elif status in status_map:
            where += (
                " AND EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id"
                " AND l3.access_status = ?)"
            )
            params.append(status_map[status])

        needle = (person or search).strip().lower()
        if needle:
            where += (
                " AND EXISTS (SELECT 1 FROM access_logs l2 WHERE l2.clip_id = c.id"
                " AND (LOWER(l2.name) LIKE ? OR LOWER(l2.employee_key) LIKE ?))"
            )
            like = f"%{needle}%"
            params.extend([like, like])

        dkey = designation.strip()
        if dkey:
            where += (
                " AND EXISTS (SELECT 1 FROM access_logs l4 WHERE l4.clip_id = c.id"
                " AND l4.employee_key IN"
                " (SELECT employee_name FROM employee_designations WHERE designation = ?))"
            )
            params.append(dkey)

        # ── Hazard filter ────────────────────────────────────────────────────
        #
        # The two flag SOURCES live in two different places and the filter has
        # to union them, exactly as the rendered chips do:
        #   description -> c.hazard_flags, materialized (see the migration)
        #   detector    -> access_logs.access_status, already indexed
        # Querying only the column would silently hide every confirmed fire and
        # smoke clip from a "flagged" view - the ones an operator most wants.
        fkey = (flag or "").strip().lower()
        if fkey and fkey != "all":
            detector_exists = (
                "EXISTS (SELECT 1 FROM access_logs l5 WHERE l5.clip_id = c.id"
                " AND l5.access_status IN ('fire','smoke'))"
            )
            if fkey == "any":
                where += f" AND (c.hazard_flags != '' OR {detector_exists})"
            elif fkey in ("fire", "smoke"):
                # A label the detector can also produce: match either source.
                where += (
                    " AND (c.hazard_flags LIKE ? OR EXISTS (SELECT 1 FROM access_logs l5"
                    " WHERE l5.clip_id = c.id AND l5.access_status = ?))"
                )
                params.extend([f"%,{fkey},%", fkey])
            else:
                # Description-only label (knife, firearm, a custom watch term).
                where += " AND c.hazard_flags LIKE ?"
                params.append(f"%,{fkey},%")

        total = conn.execute(
            f"SELECT COUNT(*) FROM clips c WHERE {where}", params
        ).fetchone()[0]

        # Page first, THEN aggregate. The old query grouped the ENTIRE
        # access_logs table on every call before the LIMIT was applied; with
        # months of logs that made every Clips page load scale with total log
        # count. The CTE restricts the GROUP BY to just the page's clip ids
        # (via idx_logs_clip), so cost tracks page size instead.
        rows = conn.execute(
            f"""
            WITH page AS (
                SELECT c.id, c.camera_id, c.start_ts, c.end_ts, c.duration_ms,
                       c.frame_count, c.path, c.poster,
                       c.caption, c.caption_status
                FROM   clips c
                WHERE  {where}
                ORDER  BY c.start_ts DESC
                LIMIT  ? OFFSET ?
            ),
            agg AS (
                SELECT clip_id,
                       COUNT(*) AS detections,
                       SUM(CASE WHEN access_status = 'authorized'   THEN 1 ELSE 0 END) AS authorized_count,
                       SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized_count,
                       SUM(CASE WHEN access_status = 'missing'      THEN 1 ELSE 0 END) AS missing_count,
                       string_agg(DISTINCT name, ',') AS names
                FROM   access_logs
                WHERE  clip_id IN (SELECT id FROM page)
                GROUP  BY clip_id
            )
            SELECT p.*,
                   cam.name AS camera_name, cam.gate_label AS camera_gate_label,
                   COALESCE(agg.detections, 0)         AS detections,
                   COALESCE(agg.authorized_count, 0)   AS authorized_count,
                   COALESCE(agg.unauthorized_count, 0) AS unauthorized_count,
                   COALESCE(agg.missing_count, 0)      AS missing_count,
                   COALESCE(agg.names, '')             AS names
            FROM   page p
            LEFT   JOIN cameras cam ON cam.id = p.camera_id
            LEFT   JOIN agg          ON agg.clip_id = p.id
            ORDER  BY p.start_ts DESC
            """,
            [*params, limit, offset],
        ).fetchall()

        clips = []
        # Compiled ONCE for the page, not per row: the settings behind it are
        # cached anyway, but re-deriving a dozen regexes per clip is waste.
        matcher = hazard_flags.current_matcher()
        for r in rows:
            d = dict(r)
            d["names"] = [n for n in (d.pop("names") or "").split(",") if n]
            # Derived on read from the aggregates above - nothing is stored, so
            # it cannot go stale (see backend/clip_description.py).
            d["description"] = describe_clip(
                names=d["names"],
                authorized_count=d["authorized_count"],
                unauthorized_count=d["unauthorized_count"],
                missing_count=d["missing_count"],
                gate_label=d["camera_gate_label"] or "",
                camera_name=d["camera_name"] or "",
            )
            # COMPOSE, never merge. `description` is what the pipeline
            # established (who, and how the door responded); `caption` is what
            # a vision model saw (clothing, a bag, two people walking
            # together). They stay two fields all the way to the browser so an
            # operator auditing a record can tell an assertion from an
            # observation - merging them here would destroy that distinction
            # permanently. The caption may be empty; the description never is.
            d["caption"]        = d.get("caption") or ""
            d["caption_status"] = d.get("caption_status") or "pending"
            # Hazard markers, derived on read from the two rows above plus the
            # aggregated names (which carry the fire pipeline's "Fire"/"Smoke"
            # entries). Each flag names its own SOURCE - a confirmed detection
            # and a phrase matched in machine-generated text must never render
            # alike. See backend/hazard_flags.py.
            d["flags"] = matcher.flags_for(caption=d["caption"], names=d["names"])
            clips.append(d)
        return {"clips": clips, "total": total}
    finally:
        conn.close()


def get_clip(clip_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def prune_clips(older_than_iso: str) -> list[dict]:
    """Delete clip rows older than the cutoff; returns the deleted rows so the
    caller can unlink their media files."""
    conn = _conn()
    try:
        with conn:
            rows = conn.execute(
                "SELECT id, path, poster FROM clips WHERE start_ts < ?",
                (older_than_iso,),
            ).fetchall()
            conn.execute("DELETE FROM clips WHERE start_ts < ?", (older_than_iso,))
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _attach_row_flags(d: dict, matcher: "hazard_flags.HazardMatcher | None" = None) -> None:
    """Add `flags` to an access-log row and DROP the joined caption text.

    The caption is joined only to feed the matcher. It must not ship on the
    row: a clip's caption describes a whole camera activity window, so
    rendering it against one of the several rows inside that window would
    attribute a model's observation to the wrong event. This is the same reason
    access-log rows carry no `description` (see backend/clip_description.py) -
    both texts are clip-level by construction.
    """
    caption = d.pop("clip_caption", "") or ""
    # A caption only describes a window that actually produced a clip, so a row
    # whose clip never finished must not inherit it.
    if d.get("clip_status") != "ready":
        caption = ""
    m = matcher or hazard_flags.current_matcher()
    d["flags"] = m.flags_for(
        caption=caption, access_status=d.get("access_status") or "",
    )


def get_access_logs(
    limit: int = 100,
    offset: int = 0,
    # "all" | "granted" | "denied" | "zone_violation" | "fire" | "smoke"
    #       | "shutter" | "access"
    status: str = "all",
    search: str = "",
    camera_id: Optional[int] = None,
    start: str = "",             # inclusive UTC "YYYY-MM-DD HH:MM:SS"
    end: str = "",               # inclusive UTC "YYYY-MM-DD HH:MM:SS"
    person: str = "",            # filter by employee_key or display name
    designation: str = "",       # filter by role label (student/teacher/guard/...)
    source: str = "",            # "" | camera | zkteco
) -> dict:
    conn = _conn()
    try:
        # Filters are additive (AND). "l" = access_logs, "c" = joined cameras.
        conds:  list[str] = []
        params: list      = []

        if status == "granted":
            conds.append("l.access_status = 'authorized'")
        elif status == "denied":
            conds.append("l.access_status = 'missing'")
        elif status == "zone_violation":
            conds.append("l.access_status = 'unauthorized'")
        elif status == "fire":
            conds.append("l.access_status = 'fire'")
        elif status == "smoke":
            conds.append("l.access_status = 'smoke'")
        elif status == "shutter":
            # Both directions under one tab: an operator asking for "shutter"
            # wants the whole story (opened AND closed), not half of it.
            conds.append("l." + _SHUTTER_ONLY_SQL)
        elif status == "access":
            # Door-access events only, excluding fire/smoke/shutter rows.
            conds.append("l." + _ACCESS_ONLY_SQL)

        q = search.strip()
        if q:
            conds.append("(l.name LIKE ? OR l.gate LIKE ? OR l.zone_name LIKE ?)")
            params += [f"%{q}%", f"%{q}%", f"%{q}%"]

        pkey = person.strip().lower()
        if pkey:
            conds.append(
                "(LOWER(l.employee_key) = ? OR LOWER(REPLACE(l.name, ' ', '_')) = ? OR l.name LIKE ?)"
            )
            params += [pkey, pkey, f"%{person.strip()}%"]

        if camera_id is not None:
            conds.append("l.camera_id = ?")
            params.append(camera_id)

        src = source.strip().lower()
        if src in ("camera", "zkteco"):
            conds.append("l.source = ?")
            params.append(src)

        dkey = designation.strip()
        if dkey:
            conds.append(
                "l.employee_key IN (SELECT employee_name FROM employee_designations WHERE designation = ?)"
            )
            params.append(dkey)

        if start:
            conds.append("l.timestamp >= ?")
            params.append(start)
        if end:
            conds.append("l.timestamp <= ?")
            params.append(end)

        where = ("WHERE " + " AND ".join(conds)) if conds else ""

        total = conn.execute(
            f"SELECT COUNT(*) FROM access_logs l {where}", params
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT l.*,
                   COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), '') AS zone_name_resolved,
                   c.name       AS camera_name,
                   c.gate_label AS camera_gate_label,
                   clp.path        AS clip_path,
                   clp.poster      AS clip_poster,
                   clp.duration_ms AS clip_duration_ms,
                   clp.status      AS clip_status,
                   clp.caption     AS clip_caption
            FROM   access_logs l
            LEFT   JOIN cameras c    ON l.camera_id = c.id
            LEFT   JOIN zones zn     ON zn.id = l.zone_id
            LEFT   JOIN zones czn    ON czn.id = c.zone_id
            LEFT   JOIN clips   clp  ON l.clip_id   = clp.id
            {where}
            ORDER  BY l.timestamp DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

        logs = []
        matcher = hazard_flags.current_matcher()
        for r in rows:
            d = dict(r)
            _use_resolved_zone(d)
            # Only a *ready* clip has a playable path — a still-recording or
            # failed clip_id would otherwise dead-link the dashboard thumbnail.
            if d.get("clip_status") != "ready":
                d["clip_path"] = ""
                d["clip_poster"] = ""
            _attach_row_flags(d, matcher)
            logs.append(d)
        return {"total": total, "logs": logs}
    finally:
        conn.close()


def get_access_log(log_id: int) -> Optional[dict]:
    """Single row, same shape/joins as `get_access_logs` — used to deep-link
    from a dashboard activity card to its exact event regardless of the
    access-logs page's current filters/pagination."""
    conn = _conn()
    try:
        row = conn.execute(
            """
            SELECT l.*,
                   COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), '') AS zone_name_resolved,
                   c.name       AS camera_name,
                   c.gate_label AS camera_gate_label,
                   clp.path        AS clip_path,
                   clp.poster      AS clip_poster,
                   clp.duration_ms AS clip_duration_ms,
                   clp.status      AS clip_status,
                   clp.caption     AS clip_caption
            FROM   access_logs l
            LEFT   JOIN cameras c    ON l.camera_id = c.id
            LEFT   JOIN zones zn     ON zn.id = l.zone_id
            LEFT   JOIN zones czn    ON czn.id = c.zone_id
            LEFT   JOIN clips   clp  ON l.clip_id   = clp.id
            WHERE  l.id = ?
            """,
            (log_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        _use_resolved_zone(d)
        if d.get("clip_status") != "ready":
            d["clip_path"] = ""
            d["clip_poster"] = ""
        _attach_row_flags(d)
        return d
    finally:
        conn.close()


def get_events_today() -> int:
    conn = _conn()
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        return conn.execute(
            "SELECT COUNT(*) FROM access_logs WHERE timestamp >= ?",
            (f"{today} 00:00:00",),
        ).fetchone()[0]
    finally:
        conn.close()


def get_daily_chart(days: int = 30) -> list[dict]:
    """Return {date, events} counts for the last N days."""
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT substr(timestamp, 1, 10) AS day, COUNT(*) AS events
            FROM   access_logs
            WHERE  timestamp >= date('now', ?)
            GROUP  BY day
            ORDER  BY day
        """, (f"-{days} days",)).fetchall()
        return [{"date": r["day"], "events": r["events"]} for r in rows]
    finally:
        conn.close()


def get_chart_range(
    start: str = "",
    end: str = "",
    granularity: str = "day",           # "hour" | "day" (legacy; ignored when bucket_minutes is set)
    bucket_minutes: Optional[int] = None,  # arbitrary bucket width — see below
) -> list[dict]:
    """
    Aggregate access events over an explicit UTC range, grouped into fixed-width
    buckets. Timestamps are stored in UTC; the caller supplies UTC boundaries.
    Returns [{bucket, events, authorized, unauthorized, missing}] with `bucket`
    as a UTC "YYYY-MM-DD HH:MM:SS" string (the bucket's start).

    `bucket_minutes` gives the dashboard's quick-range pills fine control over
    point density (e.g. 5-minute buckets for "Last 1 Hour" so the chart shows
    every meaningful data point instead of 1-2 coarse dots). When omitted, the
    legacy `granularity` hour/day substring grouping is used for back-compat.
    """
    conn = _conn()
    try:
        conds:  list[str] = []
        params: list      = []
        if start:
            conds.append("timestamp >= ?"); params.append(start)
        if end:
            conds.append("timestamp <= ?"); params.append(end)
        conds.append(_ACCESS_ONLY_SQL)   # access analytics only — see ACCESS_STATUSES
        where = ("WHERE " + " AND ".join(conds)) if conds else ""

        if bucket_minutes and bucket_minutes > 0:
            bucket_secs = max(60, int(bucket_minutes) * 60)
            # Floor each row's epoch-seconds to the bucket width, then format
            # back to the same "YYYY-MM-DD HH:MM:SS" shape the frontend expects.
            bucket_expr = (
                "to_char(to_timestamp(FLOOR(EXTRACT(EPOCH FROM timestamp::timestamptz) / "
                f"{bucket_secs}) * {bucket_secs}), 'YYYY-MM-DD HH24:MI:SS')"
            )
        else:
            # substr length: 13 = "YYYY-MM-DD HH" (hour), 10 = "YYYY-MM-DD" (day)
            span = 13 if granularity == "hour" else 10
            bucket_expr = f"substr(timestamp, 1, {span})"

        rows = conn.execute(f"""
            SELECT {bucket_expr} AS bucket,
                   COUNT(*)                                              AS events,
                   SUM(CASE WHEN access_status = 'authorized'   THEN 1 ELSE 0 END) AS authorized,
                   SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized,
                   SUM(CASE WHEN access_status = 'missing'      THEN 1 ELSE 0 END) AS missing
            FROM   access_logs
            {where}
            GROUP  BY bucket
            ORDER  BY bucket
        """, params).fetchall()
        return [
            {
                "bucket":       r["bucket"],
                "events":       r["events"],
                "authorized":   r["authorized"]   or 0,
                "unauthorized": r["unauthorized"] or 0,
                "missing":      r["missing"]      or 0,
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_range_summary(start: str = "", end: str = "") -> dict:
    """Return event counts by status for an explicit UTC range."""
    conn = _conn()
    try:
        conds:  list[str] = []
        params: list      = []
        if start:
            conds.append("timestamp >= ?"); params.append(start)
        if end:
            conds.append("timestamp <= ?"); params.append(end)
        conds.append(_ACCESS_ONLY_SQL)   # access analytics only — see ACCESS_STATUSES
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        row = conn.execute(f"""
            SELECT COUNT(*)                                              AS total,
                   SUM(CASE WHEN access_status = 'authorized'   THEN 1 ELSE 0 END) AS authorized,
                   SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized,
                   SUM(CASE WHEN access_status = 'missing'      THEN 1 ELSE 0 END) AS missing
            FROM   access_logs
            {where}
        """, params).fetchone()

        # Distinct enrolled people with at least one authorized entry in range.
        people_where = where
        people_conds = list(conds)
        people_params = list(params)
        if people_conds:
            people_where = "WHERE " + " AND ".join(people_conds + [
                "access_status = 'authorized'",
                "LOWER(name) != 'unknown'",
            ])
        else:
            people_where = "WHERE access_status = 'authorized' AND LOWER(name) != 'unknown'"
        unique_people = conn.execute(f"""
            SELECT COUNT(DISTINCT
                CASE
                    WHEN employee_key != '' AND LOWER(employee_key) != 'unknown'
                        THEN LOWER(employee_key)
                    ELSE LOWER(REPLACE(name, ' ', '_'))
                END
            )
            FROM access_logs
            {people_where}
        """, people_params).fetchone()[0] or 0

        return {
            "total":          row["total"]        or 0,
            "authorized":     row["authorized"]   or 0,
            "unauthorized":   row["unauthorized"] or 0,
            "missing":        row["missing"]      or 0,
            "unique_people":  unique_people,
        }
    finally:
        conn.close()


def get_person_summaries(
    limit: int = 50,
    offset: int = 0,
    start: str = "",
    end: str = "",
    search: str = "",
) -> dict:
    """
    Person-centric access summary: one row per individual with entry counts,
    last seen time, and zones visited.
    """
    conn = _conn()
    try:
        conds:  list[str] = []
        params: list      = []
        if start:
            conds.append("l.timestamp >= ?"); params.append(start)
        if end:
            conds.append("l.timestamp <= ?"); params.append(end)
        q = search.strip()
        if q:
            conds.append("(l.name LIKE ? OR l.employee_key LIKE ?)")
            params += [f"%{q}%", f"%{q.lower().replace(' ', '_')}%"]
        # Without this, fire/smoke rows group into person_key 'fire'/'smoke' and
        # "Fire" appears as an employee in the people report.
        conds.append("l." + _ACCESS_ONLY_SQL)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""

        person_expr = """
            CASE
                WHEN LOWER(l.name) = 'unknown' OR LOWER(l.employee_key) = 'unknown'
                    THEN 'unknown'
                WHEN l.employee_key != ''
                    THEN LOWER(l.employee_key)
                ELSE LOWER(REPLACE(l.name, ' ', '_'))
            END
        """

        total = conn.execute(f"""
            SELECT COUNT(*) FROM (
                SELECT 1 FROM access_logs l
                {where}
                GROUP BY {person_expr}
            )
        """, params).fetchone()[0]

        rows = conn.execute(f"""
            WITH base AS (
                SELECT
                    {person_expr} AS person_key,
                    l.name,
                    l.access_status,
                    l.timestamp,
                    COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), l.gate, '') AS zone_resolved
                FROM access_logs l
                LEFT JOIN cameras c ON l.camera_id = c.id
                LEFT JOIN zones zn ON zn.id = l.zone_id
                LEFT JOIN zones czn ON czn.id = c.zone_id
                {where}
            ),
            latest AS (
                SELECT person_key, zone_resolved AS last_zone
                FROM (
                    SELECT person_key, zone_resolved,
                           ROW_NUMBER() OVER (PARTITION BY person_key ORDER BY timestamp DESC) AS rn
                    FROM base
                )
                WHERE rn = 1
            )
            SELECT
                b.person_key,
                MAX(b.name) AS display_name,
                COUNT(*)    AS total_entries,
                SUM(CASE WHEN b.access_status = 'authorized'   THEN 1 ELSE 0 END) AS authorized_entries,
                SUM(CASE WHEN b.access_status = 'unauthorized' THEN 1 ELSE 0 END) AS zone_violations,
                SUM(CASE WHEN b.access_status = 'missing'      THEN 1 ELSE 0 END) AS unknown_entries,
                MAX(b.timestamp) AS last_entry,
                MAX(lt.last_zone) AS last_zone,
                string_agg(DISTINCT b.zone_resolved, ',') AS zones_visited
            FROM base b
            JOIN latest lt ON lt.person_key = b.person_key
            GROUP BY b.person_key
            ORDER BY last_entry DESC
            LIMIT ? OFFSET ?
        """, params + [limit, offset]).fetchall()

        people = []
        for r in rows:
            d = dict(r)
            zones = [z for z in (d.pop("zones_visited") or "").split(",") if z]
            d["zones_visited"] = zones
            people.append(d)
        return {"total": total, "people": people}
    finally:
        conn.close()


def get_person_history(
    person_key: str,
    limit: int = 100,
    offset: int = 0,
    start: str = "",
    end: str = "",
) -> dict:
    """Full entry history for one person (by employee_key stem)."""
    conn = _conn()
    try:
        key = person_key.strip().lower()
        conds = [
            """(
                (LOWER(l.employee_key) = ? AND ? != 'unknown')
                OR (LOWER(REPLACE(l.name, ' ', '_')) = ? AND ? != 'unknown')
                OR (? = 'unknown' AND (LOWER(l.name) = 'unknown' OR LOWER(l.employee_key) = 'unknown'))
            )"""
        ]
        params: list = [key, key, key, key, key]

        if start:
            conds.append("l.timestamp >= ?"); params.append(start)
        if end:
            conds.append("l.timestamp <= ?"); params.append(end)
        where = "WHERE " + " AND ".join(conds)

        total = conn.execute(
            f"SELECT COUNT(*) FROM access_logs l {where}", params
        ).fetchone()[0]

        rows = conn.execute(f"""
            SELECT l.*,
                   COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), '') AS zone_name_resolved,
                   c.name       AS camera_name,
                   c.gate_label AS camera_gate_label
            FROM access_logs l
            LEFT JOIN cameras c ON l.camera_id = c.id
            LEFT JOIN zones zn ON zn.id = l.zone_id
            LEFT JOIN zones czn ON czn.id = c.zone_id
            {where}
            ORDER BY l.timestamp DESC
            LIMIT ? OFFSET ?
        """, params + [limit, offset]).fetchall()

        logs = []
        for r in rows:
            d = dict(r)
            _use_resolved_zone(d)
            logs.append(d)
        return {"total": total, "person_key": key, "logs": logs}
    finally:
        conn.close()


# ── Captured faces (unknown-person crops) ─────────────────────────────────────

def get_captured_faces(limit: int = 500) -> list[dict]:
    """
    Return distinct captured unknown-face crops (most recent first) drawn from
    MISSING access-log events that have a stored image. Each row carries enough
    metadata for the Faces management page.
    """
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT l.face_image,
                   MAX(l.timestamp)  AS timestamp,
                   MAX(l.confidence) AS confidence,
                   c.name            AS camera_name,
                   c.gate_label      AS camera_gate_label,
                   l.gate            AS gate
            FROM   access_logs l
            LEFT   JOIN cameras c ON l.camera_id = c.id
            WHERE  l.access_status = 'missing' AND l.face_image != ''
            GROUP  BY l.face_image
            ORDER  BY timestamp DESC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clear_face_image(filename: str) -> None:
    """Blank out references to a captured image (used when the file is deleted)."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE access_logs SET face_image = '' WHERE face_image = ?",
                (filename,),
            )
    finally:
        conn.close()


def get_stats(enrolled_count: int) -> dict:
    conn = _conn()
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        events_today = conn.execute(
            "SELECT COUNT(*) FROM access_logs WHERE timestamp >= ?",
            (f"{today} 00:00:00",),
        ).fetchone()[0]
        open_alerts = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE dismissed = 0"
        ).fetchone()[0]
        camera_count = conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
        return {
            "enrolled_count": enrolled_count,
            "events_today":   events_today,
            "active_cameras": max(camera_count, 1),
            "open_alerts":    open_alerts,
        }
    finally:
        conn.close()


# ── Alerts ───────────────────────────────────────────────────────────────────

def create_alert(
    type: str,
    severity: str,
    description: str,
    gate: str = "",
) -> int:
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO alerts (type, severity, description, gate, timestamp)"
                " VALUES (?, ?, ?, ?, ?)",
                (type, severity, description, gate, _now()),
            )
            alert_id = cur.lastrowid or 0
        try:
            import notifications as _notifications
            _notifications.on_alert(type, description, gate)
        except Exception as exc:
            print(f"[Notify] alert hook failed: {type(exc).__name__}")
        return alert_id
    finally:
        conn.close()


def get_alerts(
    include_dismissed: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict]:
    conn = _conn()
    try:
        where = "" if include_dismissed else "WHERE dismissed = 0"
        rows  = conn.execute(
            f"SELECT * FROM alerts {where} ORDER BY timestamp DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def count_alerts(include_dismissed: bool = False) -> int:
    conn = _conn()
    try:
        where = "" if include_dismissed else "WHERE dismissed = 0"
        return int(conn.execute(f"SELECT COUNT(*) FROM alerts {where}").fetchone()[0])
    finally:
        conn.close()


def dismiss_alert(alert_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("UPDATE alerts SET dismissed = 1 WHERE id = ?", (alert_id,))
    finally:
        conn.close()


# ── Cameras ──────────────────────────────────────────────────────────────────

_AUTO_DEVICE_ID_RE = re.compile(r"^CAM-(\d+)$")

# What a camera actually spends CPU on. Mutually exclusive per camera (they
# all compete for the same global INFERENCE_LOCK and, for face/fire, the same
# relay/logging path) - 'off' is the new option that lets a camera that only
# needs shutter monitoring (or nothing at all) skip inference entirely, which
# is the whole point of moving this out of the single global vision_mode
# switch. Shutter monitoring itself is independent of this column (see
# CLAUDE.md) - a camera can be 'off' here and still watch a configured shutter.
VALID_DETECTION_MODES = ("face", "fire", "off")
DEFAULT_DETECTION_MODE = "face"


def _check_capability_flags(face_enabled: bool, fire_enabled: bool) -> None:
    """The one exclusivity rule left after detection_mode's 3-way enum was
    replaced by four independent capability flags: face and fire both fight
    for INFERENCE_LOCK and the same relay/logging path, so a camera can never
    run both. Shutter and vehicle are unconstrained — they can combine with
    either of these, or with each other, or with neither."""
    if face_enabled and fire_enabled:
        raise ValueError("face_enabled and fire_enabled cannot both be on for the same camera")


def _derive_detection_mode(face_enabled: bool, fire_enabled: bool) -> str:
    """Collapse the two exclusive flags back into the legacy tri-state, kept
    in sync purely for bulk_set_camera_detection_mode()/GET /api/mode
    consumers — vehicle/shutter have no representation in this legacy value."""
    if fire_enabled:
        return "fire"
    if face_enabled:
        return "face"
    return "off"


def _renumber_camera_device_ids(conn) -> None:
    """Keep auto-assigned `CAM-NN` device ids gap-free and sorted by camera
    (row) id — so with two cameras left as CAM-01/CAM-05 after deletions,
    the next add gets CAM-02, not CAM-06, and deleting CAM-01 shifts CAM-05
    down to CAM-01 rather than leaving a hole. Must run inside the caller's
    transaction so a renumber is never observed half-done.

    Only rows whose current `device_id` already looks auto-assigned
    (`CAM-<digits>`, case-insensitive) or is blank are touched — a camera an
    admin manually pointed at a real identifier (a MAC address, a vendor
    serial) keeps it untouched and does not consume a slot in the sequence.
    """
    rows = conn.execute("SELECT id, device_id FROM cameras ORDER BY id").fetchall()
    seq = 0
    for row in rows:
        did = (row["device_id"] or "").strip()
        if did and not _AUTO_DEVICE_ID_RE.match(did.upper()):
            continue  # custom/manual id — leave it alone, don't renumber around it
        seq += 1
        new_id = f"CAM-{seq:02d}"
        if did != new_id:
            conn.execute("UPDATE cameras SET device_id = ? WHERE id = ?", (new_id, row["id"]))


_CAMERA_SELECT = (
    "SELECT c.*, z.name AS zone_name_live"
    " FROM cameras c"
    " LEFT JOIN zones z ON z.id = c.zone_id"
)


def _camera_row(r) -> dict:
    d = dict(r)
    # zone_id is the link. The name shown is the zone's current name, so a
    # rename shows up here without rewriting the camera row.
    if d.get("zone_id"):
        live = d.get("zone_name_live")
        if live:
            d["zone_name"] = live
    d.pop("zone_name_live", None)
    try:
        roi = json.loads(d.get("detection_roi") or "[]")
    except (ValueError, TypeError):
        roi = []
    d["detection_roi"] = roi if isinstance(roi, list) and len(roi) >= 3 else []
    d["auth_mode"] = d.get("auth_mode") or "camera_relay"
    return d


def _lookup_zone(zone_id, zone_name, *, id_was_set: bool) -> tuple[Optional[int], str]:
    """Turn a zone id (preferred) or a legacy zone name into (id, current name).

    An explicit empty id clears the camera's zone. A name that still matches
    a zone row is stored as that row's id, so later renames follow the id.
    """
    conn = _conn()
    try:
        if id_was_set:
            if not zone_id:
                return None, ""
            row = conn.execute(
                "SELECT id, name FROM zones WHERE id = ?", (int(zone_id),)
            ).fetchone()
            if not row:
                raise ValueError("Unknown zone")
            return int(row["id"]), row["name"]
        name = (zone_name or "").strip()
        if not name:
            return None, ""
        row = conn.execute(
            "SELECT id, name FROM zones WHERE lower(name) = lower(?)", (name,)
        ).fetchone()
        if row:
            return int(row["id"]), row["name"]
        return None, name
    finally:
        conn.close()


def _zone_id_on(conn, zone_name: str = "", zone_id: Optional[int] = None) -> Optional[int]:
    if zone_id:
        return int(zone_id)
    name = (zone_name or "").strip()
    if not name:
        return None
    row = conn.execute(
        "SELECT id FROM zones WHERE lower(name) = lower(?)", (name,)
    ).fetchone()
    return int(row["id"]) if row else None


def get_cameras() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(f"{_CAMERA_SELECT} ORDER BY c.id").fetchall()
        return [_camera_row(r) for r in rows]
    finally:
        conn.close()


def _normalize_roi(roi) -> str:
    """`roi` is a list of [x, y] pairs normalized 0..1 (same convention as
    `shutters.quad`). Fewer than 3 points is not a polygon, so it is stored
    as '' (unrestricted) rather than saved malformed — matches
    `core.utils.bbox_center_in_roi`'s own "<3 points = no restriction" rule."""
    if not roi:
        return ""
    try:
        pts = [[float(p[0]), float(p[1])] for p in roi]
    except (TypeError, ValueError, IndexError):
        return ""
    if len(pts) < 3:
        return ""
    return json.dumps(pts)


def create_camera(
    name: str = "",
    location: str = "",
    gate_label: str = "Main Entrance",
    device_id: str = "",
    zone_name: str = "",
    rtsp_url: Optional[str] = None,
    detection_mode: str = DEFAULT_DETECTION_MODE,
    face_enabled: Optional[bool] = None,
    fire_enabled: Optional[bool] = None,
    vehicle_enabled: bool = False,
    lifter_enabled: bool = False,
    detection_roi: Optional[list] = None,
    relay_id: Optional[int] = None,
    active: bool = True,
    auth_mode: str = "camera_relay",
    access_point_id: Optional[int] = None,
    zone_id: Optional[int] = None,
) -> dict:
    """`name`/`device_id` are optional — a non-technical admin adding a camera
    should not have to invent either. `name` is auto-assigned from the row id
    once it exists. `device_id`, when left blank, is auto-assigned by
    `_renumber_camera_device_ids()` instead of a bare `f"CAM-{new_id}"` — that
    function fills the lowest free `CAM-NN` slot (so deleting CAM-01 and
    re-adding gets CAM-01 back, not CAM-06), which is only correct because
    every delete re-runs the same renumber and keeps the sequence gap-free
    between calls. This is the ONE real value everywhere (persisted, not
    just a runtime default), so the dashboard's LiveFeed (which reads the
    raw `device_id` column) never gets an empty id for a camera the admin
    left blank.

    `detection_mode` defaults to 'face' so a freshly-added camera behaves the
    way every camera used to (the old global default), rather than silently
    doing nothing until an admin visits its settings. `face_enabled`/
    `fire_enabled` win over `detection_mode` when given explicitly (the new
    capability-grid callers pass these; `detection_mode` alone is kept only
    for any caller that hasn't moved to the grid yet, e.g. a bulk-apply)."""
    if detection_mode not in VALID_DETECTION_MODES:
        detection_mode = DEFAULT_DETECTION_MODE
    if face_enabled is None and fire_enabled is None:
        face_enabled = detection_mode == "face"
        fire_enabled = detection_mode == "fire"
    else:
        face_enabled = bool(face_enabled) if face_enabled is not None else False
        fire_enabled = bool(fire_enabled) if fire_enabled is not None else False
    _check_capability_flags(face_enabled, fire_enabled)
    vehicle_enabled = bool(vehicle_enabled)
    lifter_enabled = bool(lifter_enabled)
    detection_mode = _derive_detection_mode(face_enabled, fire_enabled)
    roi_json = _normalize_roi(detection_roi)
    zone_id, zone_name = _lookup_zone(zone_id, zone_name, id_was_set=zone_id is not None)
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO cameras (name, location, gate_label, device_id, zone_name, zone_id, rtsp_url, detection_mode,"
                " face_enabled, fire_enabled, vehicle_enabled, lifter_enabled, detection_roi, relay_id, active,"
                " auth_mode, access_point_id, status, last_seen, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'online', ?, ?)",
                (
                    name.strip(), location, gate_label, device_id.strip(), zone_name, zone_id, rtsp_url, detection_mode,
                    int(face_enabled), int(fire_enabled), int(vehicle_enabled), int(lifter_enabled), roi_json,
                    int(relay_id) if relay_id else None, int(bool(active)),
                    (auth_mode or "camera_relay"),
                    int(access_point_id) if access_point_id else None,
                    _now(), _now(),
                ),
            )
            new_id = cur.lastrowid
            if not name.strip():
                conn.execute("UPDATE cameras SET name = ? WHERE id = ?", (f"Camera {new_id}", new_id))
            if not device_id.strip():
                _renumber_camera_device_ids(conn)
            row = conn.execute(
                f"{_CAMERA_SELECT} WHERE c.id = ?", (new_id,)
            ).fetchone()
            return _camera_row(row)
    finally:
        conn.close()


def update_camera(camera_id: int, **kwargs) -> Optional[dict]:
    allowed = {
        "name", "location", "gate_label", "device_id", "status", "zone_name", "zone_id", "rtsp_url",
        "detection_mode", "face_enabled", "fire_enabled", "vehicle_enabled", "lifter_enabled",
        "detection_roi", "relay_id", "active", "auth_mode", "access_point_id",
    }
    zone_fields: dict = {}
    if "zone_id" in kwargs or "zone_name" in kwargs:
        zid, zname = _lookup_zone(
            kwargs.get("zone_id"),
            kwargs.get("zone_name"),
            id_was_set="zone_id" in kwargs,
        )
        zone_fields = {"zone_id": zid, "zone_name": zname}
    updates = {
        k: v for k, v in kwargs.items()
        if k in allowed and v is not None and k not in ("zone_id", "zone_name")
    }
    updates.update(zone_fields)
    # rtsp_url is nullable: allow explicitly clearing it (empty string → NULL)
    if "rtsp_url" in kwargs:
        rv = kwargs["rtsp_url"]
        updates["rtsp_url"] = rv.strip() if isinstance(rv, str) and rv.strip() else None
    # detection_roi/relay_id are both "clearable to nothing" fields (draw no
    # region / unassign hardware), so — like rtsp_url above — an explicit
    # empty value must go through rather than being filtered by the `is not
    # None` guard above, which would make "clear the ROI" a no-op forever.
    if "detection_roi" in kwargs:
        updates["detection_roi"] = _normalize_roi(kwargs["detection_roi"])
    if "relay_id" in kwargs:
        rid = kwargs["relay_id"]
        updates["relay_id"] = int(rid) if rid else None
    if "access_point_id" in kwargs:
        ap = kwargs["access_point_id"]
        updates["access_point_id"] = int(ap) if ap else None
    if "auth_mode" in updates:
        mode = str(updates["auth_mode"] or "camera_relay").strip().lower()
        if mode not in ("camera_relay", "zkteco", "surveillance"):
            mode = "camera_relay"
        updates["auth_mode"] = mode
    if "detection_mode" in updates and updates["detection_mode"] not in VALID_DETECTION_MODES:
        raise ValueError(f"invalid detection_mode {updates['detection_mode']!r}; expected one of {VALID_DETECTION_MODES}")

    # face_enabled/fire_enabled are the source of truth now; detection_mode in
    # the same call is only honoured when the flags themselves are absent, so
    # an old caller passing detection_mode='fire' still works exactly as
    # before (translated to fire_enabled=1/face_enabled=0 below) while a new
    # caller's explicit flags are never silently overridden by it.
    touches_flags = "face_enabled" in updates or "fire_enabled" in updates
    if "detection_mode" in updates and not touches_flags:
        dm = updates.pop("detection_mode")
        updates["face_enabled"] = dm == "face"
        updates["fire_enabled"] = dm == "fire"
        touches_flags = True
    if touches_flags:
        probe = _conn()
        try:
            current = probe.execute(
                "SELECT face_enabled, fire_enabled FROM cameras WHERE id = ?", (camera_id,)
            ).fetchone()
        finally:
            probe.close()
        cur_face = bool(current["face_enabled"]) if current else True
        cur_fire = bool(current["fire_enabled"]) if current else False
        new_face = bool(updates.get("face_enabled", cur_face))
        new_fire = bool(updates.get("fire_enabled", cur_fire))
        _check_capability_flags(new_face, new_fire)
        updates["face_enabled"] = int(new_face)
        updates["fire_enabled"] = int(new_fire)
        updates["detection_mode"] = _derive_detection_mode(new_face, new_fire)
    if "vehicle_enabled" in updates:
        updates["vehicle_enabled"] = int(bool(updates["vehicle_enabled"]))
    if "lifter_enabled" in updates:
        updates["lifter_enabled"] = int(bool(updates["lifter_enabled"]))
    if "active" in updates:
        updates["active"] = int(bool(updates["active"]))
    if not updates:
        return None
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE cameras SET {set_clause} WHERE id = ?",
                list(updates.values()) + [camera_id],
            )
            row = conn.execute(
                f"{_CAMERA_SELECT} WHERE c.id = ?", (camera_id,)
            ).fetchone()
            return _camera_row(row) if row else None
    finally:
        conn.close()


def bulk_set_camera_detection_mode(mode: str) -> int:
    """Apply one detection mode to EVERY camera at once — the quick
    "switch everything" convenience for a single-camera site or a
    facility-wide override. Fine-grained per-camera control still lives on
    each camera's own row via `update_camera()`. Returns the row count
    touched."""
    if mode not in VALID_DETECTION_MODES:
        raise ValueError(f"invalid detection_mode {mode!r}; expected one of {VALID_DETECTION_MODES}")
    face_enabled = 1 if mode == "face" else 0
    fire_enabled = 1 if mode == "fire" else 0
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE cameras SET detection_mode = ?, face_enabled = ?, fire_enabled = ?",
                (mode, face_enabled, fire_enabled),
            )
            return cur.rowcount
    finally:
        conn.close()


def delete_camera(camera_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            # A shutter is defined by a quad in ONE camera's view, so it cannot
            # outlive that camera - the coordinates would be meaningless. Same
            # transaction as the delete: an orphaned row observed between the
            # two would be monitored against a camera that no longer exists.
            conn.execute("DELETE FROM shutters WHERE camera_id = ?", (camera_id,))
            # Close the gap the deletion just left, e.g. CAM-01/CAM-05
            # surviving as CAM-01/CAM-05 after CAM-02..04 were removed one
            # by one would otherwise never re-tighten to CAM-01/CAM-02.
            _renumber_camera_device_ids(conn)
    finally:
        conn.close()


def touch_camera_heartbeat(camera_id: int) -> None:
    """Mark a camera as online with current timestamp."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE cameras SET status = 'online', last_seen = ? WHERE id = ?",
                (_now(), camera_id),
            )
    finally:
        conn.close()


# ── Container shutters (docs/shutter-monitoring.md) ──────────────────────────
#
# Configuration + last known state. The classification itself is model-free and
# lives in shutter_detection/; the thread that drives it is
# backend/shutter_monitor.py.
#
# `quad` is stored as a JSON list of four [x, y] pairs in ORIGINAL full-res
# frame coordinates (see the CREATE TABLE comment for why not detection space).

def _shutter_row(r) -> dict:
    d = dict(r)
    try:
        quad = json.loads(d.get("quad") or "[]")
    except (ValueError, TypeError):
        quad = []
    # Normalize to 4 numeric pairs or nothing at all. A half-parsed quad would
    # reach warp_quad() and be rejected there anyway, but callers (and the UI)
    # should never see a malformed one.
    if not (isinstance(quad, list) and len(quad) == 4):
        quad = []
    d["quad"] = quad
    d["enabled"] = bool(d.get("enabled", 1))
    return d


def get_shutters(camera_id: Optional[int] = None) -> list[dict]:
    conn = _conn()
    try:
        if camera_id is None:
            rows = conn.execute(
                "SELECT * FROM shutters ORDER BY camera_id, id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM shutters WHERE camera_id = ? ORDER BY id",
                (camera_id,),
            ).fetchall()
        return [_shutter_row(r) for r in rows]
    finally:
        conn.close()


def get_shutter(shutter_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM shutters WHERE id = ?", (shutter_id,)
        ).fetchone()
        return _shutter_row(row) if row else None
    finally:
        conn.close()


def create_shutter(
    camera_id: int,
    name: str,
    quad: Optional[list] = None,
    open_threshold_secs: int = 0,
) -> dict:
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO shutters (camera_id, name, quad, enabled,"
                " open_threshold_secs, state, state_since, last_alert_at,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, 1, ?, 'unknown', '', '', ?, ?)",
                (
                    camera_id,
                    name.strip() or f"Shutter {camera_id}",
                    json.dumps(quad or []),
                    max(0, int(open_threshold_secs or 0)),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM shutters WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        return _shutter_row(row)
    finally:
        conn.close()


def update_shutter(shutter_id: int, **fields) -> Optional[dict]:
    """Patch configuration fields. Silently ignores unknown keys."""
    allowed = {"name", "quad", "enabled", "open_threshold_secs"}
    sets: list[str] = []
    params: list = []
    for key, value in fields.items():
        if key not in allowed or value is None:
            continue
        if key == "quad":
            value = json.dumps(value or [])
        elif key == "enabled":
            value = 1 if value else 0
        elif key == "open_threshold_secs":
            value = max(0, int(value))
        else:
            value = str(value).strip()
        sets.append(f"{key} = ?")
        params.append(value)

    if not sets:
        return get_shutter(shutter_id)

    # Re-drawing the quad invalidates the stored state: the classifier is now
    # looking at different pixels, so the old verdict describes a region that is
    # no longer being watched. Fall back to 'unknown' and let the confirmer
    # re-establish it rather than carrying a stale open/closed forward.
    if "quad" in fields and fields["quad"] is not None:
        sets.append("state = 'unknown'")
        sets.append("state_since = ''")
        sets.append("last_alert_at = ''")

    sets.append("updated_at = ?")
    params.append(_now())
    params.append(shutter_id)

    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE shutters SET {', '.join(sets)} WHERE id = ?", params
            )
    finally:
        conn.close()
    return get_shutter(shutter_id)


def set_shutter_state(
    shutter_id: int,
    state: str,
    state_since: str = "",
    last_alert_at: Optional[str] = None,
) -> None:
    """Persist the confirmed state. Called only by the shutter monitor thread.

    Kept separate from update_shutter() because this is runtime state, not
    configuration - conflating them would let an API PATCH silently reset a
    dwell clock that an operator is waiting on.
    """
    sets = ["state = ?", "state_since = ?", "updated_at = ?"]
    params: list = [state, state_since, _now()]
    if last_alert_at is not None:
        sets.insert(2, "last_alert_at = ?")
        params.insert(2, last_alert_at)
    params.append(shutter_id)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE shutters SET {', '.join(sets)} WHERE id = ?", params
            )
    finally:
        conn.close()


def delete_shutter(shutter_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM shutters WHERE id = ?", (shutter_id,))
    finally:
        conn.close()


# ── Relay hardware (many gates, many boards — see backend/relay_manager.py) ──

def _relay_row(r) -> dict:
    d = dict(r)
    d["enabled"] = bool(d.get("enabled", 1))
    lt = d.get("last_test_ok")
    d["last_test_ok"] = bool(lt) if lt is not None else None
    return d


def get_relays() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM relays ORDER BY id").fetchall()
        return [_relay_row(r) for r in rows]
    finally:
        conn.close()


def get_relay(relay_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM relays WHERE id = ?", (relay_id,)).fetchone()
        return _relay_row(row) if row else None
    finally:
        conn.close()


def create_relay(
    name: str,
    backend: str = "hw584",
    host: str = "",
    port: int = 80,
    path_port: str = "30000",
    channel: int = 1,
    hold_secs: int = 5,
    timeout_secs: float = 1.5,
    enabled: bool = True,
    notes: str = "",
) -> dict:
    backend = "hw584"
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO relays (name, backend, host, port, path_port, channel,"
                " hold_secs, timeout_secs, enabled, notes, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name.strip() or "Relay", backend, host.strip(), int(port or 80),
                    str(path_port or "30000").strip(), max(1, min(16, int(channel or 1))),
                    max(1, int(hold_secs or 5)), float(timeout_secs or 1.5),
                    int(bool(enabled)), notes, now, now,
                ),
            )
            row = conn.execute("SELECT * FROM relays WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _relay_row(row)
    finally:
        conn.close()


def update_relay(relay_id: int, **fields) -> Optional[dict]:
    allowed = {
        "name", "backend", "host", "port", "path_port", "channel",
        "hold_secs", "timeout_secs", "enabled", "notes",
    }
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if "backend" in updates:
        updates["backend"] = "hw584"
    if "channel" in updates:
        updates["channel"] = max(1, min(16, int(updates["channel"])))
    if "hold_secs" in updates:
        updates["hold_secs"] = max(1, int(updates["hold_secs"]))
    if "enabled" in updates:
        updates["enabled"] = int(bool(updates["enabled"]))
    if not updates:
        return None
    updates["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE relays SET {set_clause} WHERE id = ?",
                list(updates.values()) + [relay_id],
            )
            row = conn.execute("SELECT * FROM relays WHERE id = ?", (relay_id,)).fetchone()
            return _relay_row(row) if row else None
    finally:
        conn.close()


def record_relay_test(relay_id: int, ok: bool, message: str = "") -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE relays SET last_test_at = ?, last_test_ok = ?, last_test_msg = ? WHERE id = ?",
                (_now(), int(bool(ok)), message[:300], relay_id),
            )
    finally:
        conn.close()


def delete_relay(relay_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM relays WHERE id = ?", (relay_id,))
            # No FK enforcement on cameras.relay_id (see the CREATE TABLE
            # comment) — clear it explicitly so a deleted relay doesn't leave
            # a camera silently pointing at a now-nonexistent id (which
            # relay_manager.request_unlock() would just no-op on forever,
            # with no visible error anywhere).
            conn.execute("UPDATE cameras SET relay_id = NULL WHERE relay_id = ?", (relay_id,))
    finally:
        conn.close()


def set_camera_shutters_enabled(camera_id: int, enabled: bool) -> int:
    """The camera-card "Shutter" toggle in the capability grid is a
    convenience over the real per-shutter `enabled` column (a camera can have
    several shutter rows) — flipping it bulk-applies to every shutter row
    already configured for this camera, pausing/resuming monitoring without
    touching the calibrated ROI/references. Returns the row count touched (0
    means the camera has no shutters yet — the caller should open the
    Shutters dialog to create one instead of expecting this to do anything)."""
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE shutters SET enabled = ?, updated_at = ? WHERE camera_id = ?",
                (1 if enabled else 0, _now(), camera_id),
            )
            return cur.rowcount
    finally:
        conn.close()


# ── Zones ─────────────────────────────────────────────────────────────────────

def get_zones() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM zones ORDER BY name").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_zone(name: str, description: str = "") -> dict:
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO zones (name, description, created_at) VALUES (?, ?, ?)",
                (name.strip(), description.strip(), _now()),
            )
            row = conn.execute("SELECT * FROM zones WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)
    finally:
        conn.close()


def update_zone(zone_id: int, **kwargs: str) -> Optional[dict]:
    allowed = {"name", "description"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        return None
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE zones SET {set_clause} WHERE id = ?",
                list(updates.values()) + [zone_id],
            )
            row = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
            return dict(row) if row else None
    finally:
        conn.close()


def delete_zone(zone_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM employee_zones WHERE zone_id = ?", (zone_id,))
            conn.execute("DELETE FROM lifter_zones WHERE zone_id = ?", (zone_id,))
            conn.execute(
                "UPDATE cameras SET zone_id = NULL, zone_name = '' WHERE zone_id = ?",
                (zone_id,),
            )
            conn.execute("UPDATE hrm_devices SET zone_id = NULL WHERE zone_id = ?", (zone_id,))
            conn.execute("UPDATE access_points SET zone_id = NULL WHERE zone_id = ?", (zone_id,))
            conn.execute("DELETE FROM hrm_shift_windows WHERE zone_id = ?", (zone_id,))
            conn.execute("DELETE FROM hrm_access_schedules WHERE zone_id = ?", (zone_id,))
            conn.execute("DELETE FROM zones WHERE id = ?", (zone_id,))
    finally:
        conn.close()


# ── Employee → Zone assignments ────────────────────────────────────────────────

def set_employee_zones(employee_name: str, zone_ids: list[int]) -> None:
    """Replace all zone assignments for an employee atomically."""
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM employee_zones WHERE employee_name = ?", (employee_name,))
            now = _now()
            for zid in zone_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO employee_zones (employee_name, zone_id, assigned_at)"
                    " VALUES (?, ?, ?)",
                    (employee_name, zid, now),
                )
    finally:
        conn.close()


def get_employee_zones(employee_name: str) -> list[dict]:
    """Return zone records for a specific employee."""
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT z.id, z.name, z.description
            FROM   employee_zones ez
            JOIN   zones z ON ez.zone_id = z.id
            WHERE  ez.employee_name = ?
            ORDER  BY z.name
        """, (employee_name,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def set_employee_designation(employee_name: str, designation: str) -> None:
    """Set/replace the role label for a person (e.g. student, teacher, guard)."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "INSERT INTO employee_designations (employee_name, designation, updated_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(employee_name) DO UPDATE SET"
                "   designation = excluded.designation, updated_at = excluded.updated_at",
                (employee_name, (designation or "").strip(), _now()),
            )
    finally:
        conn.close()


def get_employee_designation(employee_name: str) -> str:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT designation FROM employee_designations WHERE employee_name = ?",
            (employee_name,),
        ).fetchone()
        return row["designation"] if row else ""
    finally:
        conn.close()


def get_distinct_designations() -> list[str]:
    """Distinct non-empty designation labels currently assigned to anyone —
    powers the filter dropdown options in Access Logs / Clips."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT designation FROM employee_designations"
            " WHERE designation != '' ORDER BY designation COLLATE NOCASE"
        ).fetchall()
        return [r["designation"] for r in rows]
    finally:
        conn.close()


def get_all_employee_designations() -> dict[str, str]:
    """Return {employee_name: designation} for every person that has one set."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT employee_name, designation FROM employee_designations"
        ).fetchall()
        return {r["employee_name"]: r["designation"] for r in rows}
    finally:
        conn.close()


def delete_employee_designation(employee_name: str) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "DELETE FROM employee_designations WHERE employee_name = ?",
                (employee_name,),
            )
    finally:
        conn.close()


def rename_employee(old_name: str, new_name: str) -> None:
    """Cascade an identity-key rename everywhere it's stored.

    `employee_zones.employee_name`, `employee_designations.employee_name`
    and `access_logs.name`/`employee_key` all join on the filesystem
    safe_name (see FaceRegistrar.rename) — skipping any of these would fork
    one person's history under two different keys the moment recognition
    starts matching under the new name (get_person_summaries groups by
    employee_key, so the old and new key would show as two "people").
    """
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE employee_zones SET employee_name = ? WHERE employee_name = ?",
                (new_name, old_name),
            )
            conn.execute(
                "UPDATE employee_designations SET employee_name = ? WHERE employee_name = ?",
                (new_name, old_name),
            )
            conn.execute(
                "UPDATE access_logs SET name = ?, employee_key = ? WHERE employee_key = ?",
                (new_name, new_name, old_name),
            )
            conn.execute(
                "UPDATE hrm_employees SET safe_name = ?, updated_at = ? WHERE safe_name = ?",
                (new_name, _now(), old_name),
            )
    finally:
        conn.close()


def get_all_employee_zone_ids() -> dict[str, list[int]]:
    """{employee_name: [zone_id, ...]}. Membership checks use the id, not the label."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT employee_name, zone_id FROM employee_zones"
        ).fetchall()
        result: dict[str, list[int]] = {}
        for row in rows:
            result.setdefault(row["employee_name"], []).append(int(row["zone_id"]))
        return result
    finally:
        conn.close()


def get_all_employee_zone_names() -> dict[str, list[str]]:
    """
    Return a map of {employee_name: [zone_name, ...]} for ALL employees.
    Used by the camera loop cache — single DB call covers everyone.
    """
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT ez.employee_name, z.name AS zone_name
            FROM   employee_zones ez
            JOIN   zones z ON ez.zone_id = z.id
        """).fetchall()
        result: dict[str, list[str]] = {}
        for row in rows:
            result.setdefault(row["employee_name"], []).append(row["zone_name"])
        return result
    finally:
        conn.close()


# ── System settings (monitor PIN hash, etc.) ──────────────────────────────────

def get_setting(key: str) -> Optional[str]:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key = ?",
            (key,),
        ).fetchone()
        return row["value"] if row else None
    finally:
        conn.close()


def delete_setting(key: str) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM system_settings WHERE key = ?", (key,))
    finally:
        conn.close()


def ensure_administrator(email: str, password_hash: str, name: str = "Administrator") -> int:
    """One Administrator role and one user row. The role holds every permission."""
    import permissions as perms_mod
    email = (email or "").strip().lower()
    now = _now()
    conn = _conn()
    try:
        with conn:
            row = conn.execute(
                "SELECT id FROM roles WHERE name = ?",
                ("Administrator",),
            ).fetchone()
            if row:
                rid = int(row["id"])
            else:
                cur = conn.execute(
                    "INSERT INTO roles (name, description, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        "Administrator",
                        "Full access to every screen.",
                        now,
                        now,
                    ),
                )
                rid = int(cur.lastrowid)
            held = {
                r["permission"]
                for r in conn.execute(
                    "SELECT permission FROM role_permissions WHERE role_id = ?",
                    (rid,),
                )
            }
            for perm in sorted(perms_mod.PERMISSION_IDS):
                if perm not in held:
                    conn.execute(
                        "INSERT INTO role_permissions (role_id, permission) VALUES (?, ?)"
                        " ON CONFLICT DO NOTHING",
                        (rid, perm),
                    )
            user = conn.execute(
                "SELECT id FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if user:
                conn.execute(
                    "UPDATE users SET name = CASE WHEN name = '' THEN ? ELSE name END,"
                    " role_id = ?, status = 'approved', password_hash = ?"
                    " WHERE id = ?",
                    (name or "Administrator", rid, password_hash, int(user["id"])),
                )
                return int(user["id"])
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, bundle, role_id, status,"
                " created_at, reviewed_at, reviewed_by)"
                " VALUES (?, ?, ?, '', ?, 'approved', ?, ?, ?)",
                (email, name or "Administrator", password_hash, rid, now, now, "seed"),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def set_setting(key: str, value: str) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "INSERT INTO system_settings (key, value, updated_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, _now()),
            )
    finally:
        conn.close()


def get_setting_updated_at(key: str) -> Optional[str]:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT updated_at FROM system_settings WHERE key = ?",
            (key,),
        ).fetchone()
        return row["updated_at"] if row else None
    finally:
        conn.close()


# ── Console users ─────────────────────────────────────────────────────────────
#
# Full CRUD lives in backend/users.py; only the hot-path session lookup is here
# so auth.py can validate a cookie without importing the whole user module.

USER_STATUSES = ("pending", "approved", "rejected", "suspended")

#: Columns safe to serialise to a client. password_hash is absent by
#: construction rather than by remembering to strip it.
USER_PUBLIC_COLUMNS = (
    "id, email, name, bundle, role_id, status, avatar_ext, created_at, "
    "reviewed_at, reviewed_by, last_login_at"
)


def get_user_session_state(user_id: int) -> Optional[dict]:
    """Live status/bundle/version for a session cookie check (one PK lookup)."""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT id, name, email, bundle, role_id, status, session_version, avatar_ext"
            " FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def permissions_for_role(role_id: int | None) -> list[str]:
    if not role_id:
        return []
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT permission FROM role_permissions WHERE role_id = ? ORDER BY permission",
            (int(role_id),),
        ).fetchall()
        return [r["permission"] for r in rows]
    finally:
        conn.close()


def list_roles() -> list[dict]:
    conn = _conn()
    try:
        roles = [dict(r) for r in conn.execute(
            "SELECT id, name, description, created_at, updated_at FROM roles ORDER BY name"
        )]
        counts = {
            int(r["role_id"]): int(r["n"])
            for r in conn.execute(
                "SELECT role_id, COUNT(*) AS n FROM users"
                " WHERE role_id IS NOT NULL GROUP BY role_id"
            )
        }
        for role in roles:
            role["permissions"] = permissions_for_role(role["id"])
            role["user_count"] = counts.get(role["id"], 0)
        return roles
    finally:
        conn.close()


def get_role(role_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT id, name, description, created_at, updated_at FROM roles WHERE id = ?",
            (role_id,),
        ).fetchone()
        if not row:
            return None
        role = dict(row)
        role["permissions"] = permissions_for_role(role_id)
        return role
    finally:
        conn.close()


def save_role(name: str, description: str, perms: list[str], role_id: int | None = None) -> dict:
    import permissions as perms_mod
    clean = sorted({p for p in perms if p in perms_mod.PERMISSION_IDS})
    now = _now()
    conn = _conn()
    try:
        with conn:
            if role_id:
                conn.execute(
                    "UPDATE roles SET name = ?, description = ?, updated_at = ? WHERE id = ?",
                    (name.strip(), description.strip(), now, role_id),
                )
                rid = role_id
            else:
                cur = conn.execute(
                    "INSERT INTO roles (name, description, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (name.strip(), description.strip(), now, now),
                )
                rid = int(cur.lastrowid)
            conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (rid,))
            for perm in clean:
                conn.execute(
                    "INSERT INTO role_permissions (role_id, permission) VALUES (?, ?)",
                    (rid, perm),
                )
        return get_role(rid) or {}
    finally:
        conn.close()


def delete_role(role_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("UPDATE users SET role_id = NULL WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM roles WHERE id = ?", (role_id,))
    finally:
        conn.close()


def notification_enabled(event_type: str) -> bool:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT send_in_app FROM notification_settings WHERE event_type = ?",
            (event_type,),
        ).fetchone()
        if row is None:
            return True
        return bool(row["send_in_app"])
    finally:
        conn.close()


def list_notification_settings() -> list[dict]:
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT event_type, send_in_app FROM notification_settings ORDER BY event_type"
        )]
    finally:
        conn.close()


def set_notification_settings(rows: list[dict]) -> None:
    conn = _conn()
    try:
        with conn:
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO notification_settings (event_type, send_in_app)
                    VALUES (?, ?)
                    ON CONFLICT (event_type) DO UPDATE SET send_in_app = EXCLUDED.send_in_app
                    """,
                    (row["event_type"], 1 if row.get("send_in_app") else 0),
                )
    finally:
        conn.close()


def insert_notification(
    recipient: str, event_type: str, title: str, message: str,
    entity_type: str = "", entity_id: str = "",
) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO app_notifications
                    (recipient, type, title, message, entity_type, entity_id, is_read, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (recipient, event_type, title, message, entity_type, entity_id, _now()),
            )
    finally:
        conn.close()


def list_notifications(recipient: str, limit: int = 20) -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            """
            SELECT id, type, title, message, entity_type, entity_id, is_read, created_at
            FROM app_notifications
            WHERE recipient = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (recipient, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def unread_notification_count(recipient: str) -> int:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM app_notifications WHERE recipient = ? AND is_read = 0",
            (recipient,),
        ).fetchone()
        return int(row["n"] if row else 0)
    finally:
        conn.close()


def mark_notifications_read(recipient: str, ids: list[int] | None = None) -> None:
    conn = _conn()
    try:
        with conn:
            if ids:
                marks = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE app_notifications SET is_read = 1 WHERE recipient = ? AND id IN ({marks})",
                    (recipient, *ids),
                )
            else:
                conn.execute(
                    "UPDATE app_notifications SET is_read = 1 WHERE recipient = ?",
                    (recipient,),
                )
    finally:
        conn.close()


def notification_recipients(permissions: list[str]) -> list[str]:
    """Bootstrap admin plus every approved user whose role holds one of these."""
    if not permissions:
        return ["admin"]
    conn = _conn()
    try:
        marks = ",".join("?" for _ in permissions)
        rows = conn.execute(
            f"""
            SELECT DISTINCT u.id
            FROM users u
            JOIN role_permissions rp ON rp.role_id = u.role_id
            WHERE u.status = 'approved' AND rp.permission IN ({marks})
            """,
            tuple(permissions),
        ).fetchall()
        return ["admin", *[f"u:{int(r['id'])}" for r in rows]]
    finally:
        conn.close()


# ── Vehicles (ANPR / gate-entry authorization — Phase 1: CRUD only) ───────────
#
# See CLAUDE.md "Vehicle authorization". This section is deliberately just a
# registry today — no detection, no OCR, no access_logs integration yet. Those
# are later phases and, per the same "reuse, don't duplicate" instruction that
# shaped this feature, are planned to reuse access_logs/alerts/ClipRecorder the
# same way fire and shutter events do, not a parallel logging system.

VALID_VEHICLE_STATUSES = ("active", "inactive")
DEFAULT_VEHICLE_STATUS = "active"

#: Columns an admin may set directly. `plate_normalized` and `plate_format`
#: are DERIVED (from plate_number, via plate_recognition) and never accepted
#: as raw input — see _vehicle_plate_fields() below.
_VEHICLE_EDITABLE = {"owner_name", "vehicle_type", "color", "status", "notes"}


def _vehicle_plate_fields(plate_number: str) -> tuple[str, str, str]:
    """(plate_number as entered, plate_normalized match key, matched format id
    or ''). Centralised so create/update can't drift from each other on how a
    plate becomes its normalized form."""
    plate_number = (plate_number or "").strip()
    validation = validate_plate(plate_number)
    format_id = validation.format_id or ""
    return plate_number, validation.normalized, format_id


def get_vehicles(search: str = "", status: str = "", vehicle_type: str = "") -> list[dict]:
    """List vehicles, newest first. `search` matches plate (either
    representation) or owner name; `status`/`vehicle_type` are exact filters.
    Small-table (hundreds-to-low-thousands of rows) admin listing — no
    pagination yet, same as zones/cameras."""
    conds: list[str] = []
    params: list = []
    q = search.strip()
    if q:
        qn = normalize_plate(q)
        conds.append("(plate_number LIKE ? OR plate_normalized LIKE ? OR owner_name LIKE ?)")
        params += [f"%{q}%", f"%{qn}%", f"%{q}%"]
    if status:
        conds.append("status = ?")
        params.append(status)
    if vehicle_type:
        conds.append("vehicle_type = ?")
        params.append(vehicle_type)
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT * FROM vehicles {where} ORDER BY id DESC", params
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_vehicle(vehicle_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_vehicle_by_plate(plate: str) -> Optional[dict]:
    """Look up by EITHER representation of a plate — accepts "LEB-1234" or
    "LEB1234" alike by normalizing before the lookup. This is also the shape
    the future authorization engine will call (Phase 5): a live OCR reading
    normalized the same way, matched against this same column."""
    normalized = normalize_plate(plate)
    if not normalized:
        return None
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM vehicles WHERE plate_normalized = ?", (normalized,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_vehicle_near_miss(normalized_text: str, max_distance: int = 1) -> Optional[dict]:
    """Fuzzy fallback for the authorization engine (Phase 5,
    plate_detection/authorize.py): an OCR reading that does NOT exactly match
    any `plate_normalized` may still be a single misread character away from
    a real registration. Returns the closest active/registered vehicle
    within `max_distance` edits, but ONLY when it is the unique closest match
    — two candidates equally close is exactly the ambiguous case a fuzzy
    match must refuse to guess at, not resolve by picking one. Returns None
    on no match, no unique match, or an empty input.

    This is a small linear scan (Levenshtein against every row) rather than
    an index, which is fine at registry scale (tens-hundreds of vehicles,
    same assumption `get_distinct_vehicle_types` already makes) and keeps
    this a pure database-driven decision — never a function of the OCR
    engine's own reported confidence, per the authorization design."""
    normalized_text = normalize_plate(normalized_text)
    if not normalized_text:
        return None
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM vehicles WHERE status = 'active'").fetchall()
    finally:
        conn.close()

    best_row = None
    best_dist = max_distance + 1
    tie = False
    for row in rows:
        candidate = row["plate_normalized"]
        if not candidate or candidate == normalized_text:
            continue
        dist = _levenshtein(normalized_text, candidate)
        if dist > max_distance:
            continue
        if dist < best_dist:
            best_dist = dist
            best_row = row
            tie = False
        elif dist == best_dist:
            tie = True
    if best_row is None or tie:
        return None
    return dict(best_row)


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[-1]


def get_distinct_vehicle_types() -> list[str]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT vehicle_type FROM vehicles"
            " WHERE TRIM(vehicle_type) != '' ORDER BY vehicle_type COLLATE NOCASE"
        ).fetchall()
        return [r["vehicle_type"] for r in rows]
    finally:
        conn.close()


def create_vehicle(
    plate_number: str,
    owner_name: str = "",
    vehicle_type: str = "",
    color: str = "",
    status: str = DEFAULT_VEHICLE_STATUS,
    notes: str = "",
) -> dict:
    """Raises ValueError for an empty plate, an unrecognized status, or a
    plate whose NORMALIZED form is already registered (the same vehicle
    re-entered with different spacing/casing is a duplicate, not a new row —
    see the vehicles table comment)."""
    plate_number, plate_normalized, plate_format = _vehicle_plate_fields(plate_number)
    if not plate_normalized:
        raise ValueError("Plate number is required.")
    if status not in VALID_VEHICLE_STATUSES:
        raise ValueError(f"invalid status {status!r}; expected one of {VALID_VEHICLE_STATUSES}")
    conn = _conn()
    try:
        with conn:
            existing = conn.execute(
                "SELECT id FROM vehicles WHERE plate_normalized = ?", (plate_normalized,)
            ).fetchone()
            if existing:
                raise ValueError(f"Plate {plate_number!r} is already registered.")
            cur = conn.execute(
                "INSERT INTO vehicles"
                " (plate_number, plate_normalized, owner_name, vehicle_type, color,"
                "  plate_format, status, notes, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plate_number, plate_normalized, owner_name.strip(), vehicle_type.strip(),
                    color.strip(), plate_format, status, notes.strip(), _now(), _now(),
                ),
            )
            row = conn.execute("SELECT * FROM vehicles WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)
    finally:
        conn.close()


def update_vehicle(vehicle_id: int, **kwargs) -> Optional[dict]:
    """Patch editable fields. Changing `plate_number` re-derives
    `plate_normalized`/`plate_format` and re-checks the uniqueness constraint
    (excluding this row) — a plate edit is exactly as sensitive as a fresh
    registration, since it changes what future OCR readings must match."""
    updates: dict[str, object] = {
        k: v for k, v in kwargs.items() if k in _VEHICLE_EDITABLE and v is not None
    }
    if "status" in updates and updates["status"] not in VALID_VEHICLE_STATUSES:
        raise ValueError(f"invalid status {updates['status']!r}; expected one of {VALID_VEHICLE_STATUSES}")
    for k in ("owner_name", "vehicle_type", "color", "notes"):
        if k in updates and isinstance(updates[k], str):
            updates[k] = updates[k].strip()

    new_plate = kwargs.get("plate_number")
    conn = _conn()
    try:
        with conn:
            if new_plate is not None:
                plate_number, plate_normalized, plate_format = _vehicle_plate_fields(new_plate)
                if not plate_normalized:
                    raise ValueError("Plate number is required.")
                dupe = conn.execute(
                    "SELECT id FROM vehicles WHERE plate_normalized = ? AND id != ?",
                    (plate_normalized, vehicle_id),
                ).fetchone()
                if dupe:
                    raise ValueError(f"Plate {plate_number!r} is already registered to another vehicle.")
                updates["plate_number"] = plate_number
                updates["plate_normalized"] = plate_normalized
                updates["plate_format"] = plate_format

            if not updates:
                row = conn.execute("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,)).fetchone()
                return dict(row) if row else None

            updates["updated_at"] = _now()
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE vehicles SET {set_clause} WHERE id = ?",
                list(updates.values()) + [vehicle_id],
            )
            row = conn.execute("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            return dict(row) if row else None
    finally:
        conn.close()


def set_vehicle_photo_ext(vehicle_id: int, ext: str) -> None:
    """Records which file extension the reference photo was saved with (mirrors
    users.avatar_ext) — empty string clears it (photo removed)."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE vehicles SET photo_ext = ?, updated_at = ? WHERE id = ?",
                (ext, _now(), vehicle_id),
            )
    finally:
        conn.close()


def delete_vehicle(vehicle_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM vehicles WHERE id = ?", (vehicle_id,))
    finally:
        conn.close()


# ── Vehicle (ANPR) events — Phase 6 ──────────────────────────────────────────
#: Matches plate_detection.authorize.AuthDecision values, kept as a plain
#: string column (not an enum) the same way access_logs.access_status is.
VALID_VEHICLE_DECISIONS = ("authorized", "denied", "unauthorized", "review_required")


def log_vehicle_event(
    plate_number: str,
    plate_normalized: str,
    decision: str,
    confidence: float = 0.0,
    agreement: float = 0.0,
    vehicle_id: Optional[int] = None,
    owner_name: str = "",
    vehicle_type: str = "",
    reason: str = "",
    plate_image: str = "",
    scene_image: str = "",
    camera_id: Optional[int] = None,
    gate: str = "",
    zone_name: str = "",
    zone_id: Optional[int] = None,
) -> int:
    """Record one authorization decision for a tracked plate. Called from
    `CameraWorker._vehicle_loop_tick` exactly once per `VehicleAuthorizer`
    event (it already applies the per-plate cooldown, so every call here is
    a genuinely new event, not a per-frame repeat)."""
    conn = _conn()
    try:
        with conn:
            zid = _zone_id_on(conn, zone_name, zone_id)
            cur = conn.execute(
                "INSERT INTO vehicle_access_logs"
                " (plate_number, plate_normalized, decision, confidence, agreement,"
                "  vehicle_id, owner_name, vehicle_type, reason, plate_image, scene_image,"
                "  camera_id, gate, zone_name, zone_id, timestamp)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plate_number, plate_normalized, decision, confidence, agreement,
                    vehicle_id, owner_name, vehicle_type, reason, plate_image, scene_image,
                    camera_id, gate, zone_name, zid, _now(),
                ),
            )
            return cur.lastrowid or 0
    finally:
        conn.close()


def _present_vehicle_event(row) -> dict:
    d = dict(row)
    if d.get("zone_name_live"):
        d["zone_name"] = d["zone_name_live"]
    if d.get("owner_name_live"):
        d["owner_name"] = d["owner_name_live"]
    if d.get("vehicle_type_live"):
        d["vehicle_type"] = d["vehicle_type_live"]
    if d.get("plate_number_live"):
        d["plate_number"] = d["plate_number_live"]
    for k in ("zone_name_live", "owner_name_live", "vehicle_type_live", "plate_number_live"):
        d.pop(k, None)
    return d


_VEHICLE_EVENT_FROM = (
    " FROM vehicle_access_logs e"
    " LEFT JOIN vehicles v ON v.id = e.vehicle_id"
    " LEFT JOIN zones zn ON zn.id = e.zone_id"
)
_VEHICLE_EVENT_SELECT = (
    "SELECT e.*,"
    " COALESCE(zn.name, NULLIF(e.zone_name, '')) AS zone_name_live,"
    " COALESCE(v.owner_name, e.owner_name) AS owner_name_live,"
    " COALESCE(NULLIF(v.vehicle_type, ''), e.vehicle_type) AS vehicle_type_live,"
    " COALESCE(v.plate_number, e.plate_number) AS plate_number_live"
    + _VEHICLE_EVENT_FROM
)


def get_vehicle_event(event_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute(
            f"{_VEHICLE_EVENT_SELECT} WHERE e.id = ?", (event_id,)
        ).fetchone()
        return _present_vehicle_event(row) if row else None
    finally:
        conn.close()


def list_vehicle_events(
    limit: int = 50,
    offset: int = 0,
    decision: str = "",       # "" = all, else one of VALID_VEHICLE_DECISIONS
    search: str = "",         # matches plate (either representation) or owner
    camera_id: Optional[int] = None,
    start: str = "",          # inclusive UTC "YYYY-MM-DD HH:MM:SS"
    end: str = "",            # inclusive UTC "YYYY-MM-DD HH:MM:SS"
) -> dict:
    """Paginated event history for the Vehicles page's Activity tab, mirroring
    `get_access_logs`' filter shape."""
    conds: list[str] = []
    params: list = []

    if decision in VALID_VEHICLE_DECISIONS:
        conds.append("e.decision = ?")
        params.append(decision)

    q = search.strip()
    if q:
        conds.append(
            "(e.plate_number LIKE ? OR e.plate_normalized LIKE ? OR e.owner_name LIKE ?"
            " OR v.owner_name LIKE ? OR v.plate_number LIKE ?)"
        )
        norm = normalize_plate(q)
        params += [f"%{q}%", f"%{norm}%", f"%{q}%", f"%{q}%", f"%{q}%"]

    if camera_id is not None:
        conds.append("e.camera_id = ?")
        params.append(camera_id)
    if start:
        conds.append("e.timestamp >= ?")
        params.append(start)
    if end:
        conds.append("e.timestamp <= ?")
        params.append(end)

    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    conn = _conn()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) AS c {_VEHICLE_EVENT_FROM} {where}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"{_VEHICLE_EVENT_SELECT} {where}"
            " ORDER BY e.id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return {"items": [_present_vehicle_event(r) for r in rows], "total": total}
    finally:
        conn.close()


def get_vehicle_event_summary(hours: int = 24) -> dict:
    """Decision breakdown over the trailing window — powers the Activity tab's
    small summary strip, same idea as `get_range_summary` for access_logs."""
    conn = _conn()
    try:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=int(hours))
        ).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT decision, COUNT(*) AS c FROM vehicle_access_logs"
            " WHERE timestamp >= ? GROUP BY decision",
            (cutoff,),
        ).fetchall()
        out = {d: 0 for d in VALID_VEHICLE_DECISIONS}
        for r in rows:
            if r["decision"] in out:
                out[r["decision"]] = r["c"]
        out["total"] = sum(out.values())
        return out
    finally:
        conn.close()


# ── Lifters (forklift zone authorization) ────────────────────────────────────
#
# See CLAUDE.md "Lifter zone authorization". Mirrors two existing subsystems
# at once: `vehicles` for the identity-registry/event-log shape, and
# `employee_zones` for the many-to-many zone assignment — a lifter's
# authorization question is "is this lifter registered AND cleared for this
# camera's zone", not just "is this lifter registered". Two load-bearing
# differences from both blueprints:
#
#  1. `tag_number`/`qr_payload` are SYSTEM-GENERATED at create time (see
#     _next_free_lifter_number below), never admin-typed like a vehicle
#     plate — an admin cannot create a duplicate or a QR/number mismatch.
#  2. Zone assignment is FAIL-CLOSED: get_all_lifter_zone_names() returning
#     no zones for a lifter means denied everywhere, the opposite of
#     get_all_employee_zone_names()'s fail-open default. This was an
#     explicit, deliberate choice (not a copy/paste of the employee model) —
#     see lifter_detection/authorize.py.

VALID_LIFTER_STATUSES = ("active", "inactive")
DEFAULT_LIFTER_STATUS = "active"

#: Columns an admin may set directly. `tag_number`/`tag_normalized`/
#: `qr_payload` are DERIVED at creation and never accepted as raw input —
#: there is deliberately no "edit tag number" path (that would desync the
#: physical printed tag from the DB row silently).
_LIFTER_EDITABLE = {"name", "lifter_type", "status", "notes"}

# normalize_lifter_tag()/QR_PAYLOAD_PREFIX live in lifter_detection.normalize
# (imported above) — the same "pure string logic stays out of backend" split
# plate_recognition already applies to normalize_plate(), so the detection
# package's authorize.py can call the identical function without importing
# backend.database.


def _next_free_lifter_number(conn) -> int:
    """Lowest free tag number, gap-fill like `_renumber_camera_device_ids` —
    but, unlike that function, this NEVER renumbers an existing row. A
    lifter's tag number is physically printed on a card bolted to that
    machine; renumbering a survivor because a different lifter was deleted
    would silently invalidate a tag that is still mounted and unchanged.
    Deleting lifter #5 only frees slot 5 for the NEXT new lifter — #1-4/#6+
    keep their numbers forever."""
    rows = conn.execute("SELECT tag_normalized FROM lifters").fetchall()
    used: set[int] = set()
    for r in rows:
        try:
            used.add(int(r["tag_normalized"]))
        except (TypeError, ValueError):
            continue
    n = 1
    while n in used:
        n += 1
    return n


def _lifter_tag_fields(conn) -> tuple[str, str, str]:
    """(tag_number as printed, tag_normalized match key, qr_payload) for a
    NEW lifter. tag_number and tag_normalized are the same 3-digit string —
    there is no separate human-typed representation to normalize away from,
    unlike a vehicle plate."""
    n = _next_free_lifter_number(conn)
    tag = f"{n:03d}"
    return tag, tag, qr_payload_for(tag)


def get_lifters(search: str = "", status: str = "", lifter_type: str = "") -> list[dict]:
    """List lifters, newest first. Small-table admin listing, same
    no-pagination assumption as get_vehicles/get_zones."""
    conds: list[str] = []
    params: list = []
    q = search.strip()
    if q:
        conds.append("(tag_number LIKE ? OR name LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if status:
        conds.append("status = ?")
        params.append(status)
    if lifter_type:
        conds.append("lifter_type = ?")
        params.append(lifter_type)
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT * FROM lifters {where} ORDER BY id DESC", params
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_lifter(lifter_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM lifters WHERE id = ?", (lifter_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_lifter_by_tag(text: str) -> Optional[dict]:
    """Look up by ANY representation of a lifter's identity — a decoded QR
    payload ("VAI-LFT:007") or a raw OCR'd painted number ("7"/"07"/"007")
    alike, via normalize_lifter_tag(). This is the call both detection
    channels converge on (lifter_detection/authorize.py)."""
    normalized = normalize_lifter_tag(text)
    if not normalized:
        return None
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM lifters WHERE tag_normalized = ?", (normalized,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_lifter_near_miss(normalized_text: str, max_distance: int = 1) -> Optional[dict]:
    """Fuzzy fallback for the tag-OCR channel only (QR either decodes exactly
    or not at all — there is no "near miss" for a QR read). Mirrors
    find_vehicle_near_miss()'s unique-closest-match-or-nothing shape and the
    same rationale: this is a small linear scan over an active roster, and
    an ambiguous tie must refuse to guess rather than silently pick one."""
    normalized_text = normalize_lifter_tag(normalized_text)
    if not normalized_text:
        return None
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM lifters WHERE status = 'active'").fetchall()
    finally:
        conn.close()

    best_row = None
    best_dist = max_distance + 1
    tie = False
    for row in rows:
        candidate = row["tag_normalized"]
        if not candidate or candidate == normalized_text:
            continue
        dist = _levenshtein(normalized_text, candidate)
        if dist > max_distance:
            continue
        if dist < best_dist:
            best_dist = dist
            best_row = row
            tie = False
        elif dist == best_dist:
            tie = True
    if best_row is None or tie:
        return None
    return dict(best_row)


def get_distinct_lifter_types() -> list[str]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT lifter_type FROM lifters"
            " WHERE TRIM(lifter_type) != '' ORDER BY lifter_type COLLATE NOCASE"
        ).fetchall()
        return [r["lifter_type"] for r in rows]
    finally:
        conn.close()


def create_lifter(
    name: str = "",
    lifter_type: str = "",
    status: str = DEFAULT_LIFTER_STATUS,
    notes: str = "",
    zone_ids: Optional[list[int]] = None,
) -> dict:
    """Auto-generates tag_number/qr_payload — there is no plate-style input
    to validate here, only the optional descriptive fields. `zone_ids`, if
    given, is applied atomically in the same transaction as the insert, so a
    lifter is never briefly visible with zero (i.e. fail-closed-everywhere)
    zones when the caller intended to assign some immediately."""
    if status not in VALID_LIFTER_STATUSES:
        raise ValueError(f"invalid status {status!r}; expected one of {VALID_LIFTER_STATUSES}")
    conn = _conn()
    try:
        with conn:
            tag_number, tag_normalized, qr_payload = _lifter_tag_fields(conn)
            cur = conn.execute(
                "INSERT INTO lifters"
                " (tag_number, tag_normalized, qr_payload, name, lifter_type, status, notes,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tag_number, tag_normalized, qr_payload, name.strip(), lifter_type.strip(),
                    status, notes.strip(), _now(), _now(),
                ),
            )
            new_id = cur.lastrowid
            if zone_ids:
                now = _now()
                for zid in zone_ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO lifter_zones (lifter_id, zone_id, assigned_at)"
                        " VALUES (?, ?, ?)",
                        (new_id, zid, now),
                    )
            row = conn.execute("SELECT * FROM lifters WHERE id = ?", (new_id,)).fetchone()
            return dict(row)
    finally:
        conn.close()


def update_lifter(lifter_id: int, **kwargs) -> Optional[dict]:
    """Patch editable fields only — tag_number/tag_normalized/qr_payload are
    immutable once printed (see _LIFTER_EDITABLE). Zone assignment is a
    separate call (set_lifter_zones), same split as employees."""
    updates: dict[str, object] = {
        k: v for k, v in kwargs.items() if k in _LIFTER_EDITABLE and v is not None
    }
    if "status" in updates and updates["status"] not in VALID_LIFTER_STATUSES:
        raise ValueError(f"invalid status {updates['status']!r}; expected one of {VALID_LIFTER_STATUSES}")
    for k in ("name", "lifter_type", "notes"):
        if k in updates and isinstance(updates[k], str):
            updates[k] = updates[k].strip()
    conn = _conn()
    try:
        with conn:
            if not updates:
                row = conn.execute("SELECT * FROM lifters WHERE id = ?", (lifter_id,)).fetchone()
                return dict(row) if row else None
            updates["updated_at"] = _now()
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE lifters SET {set_clause} WHERE id = ?",
                list(updates.values()) + [lifter_id],
            )
            row = conn.execute("SELECT * FROM lifters WHERE id = ?", (lifter_id,)).fetchone()
            return dict(row) if row else None
    finally:
        conn.close()


def set_lifter_photo_ext(lifter_id: int, ext: str) -> None:
    """Mirrors set_vehicle_photo_ext — empty string clears it (photo removed)."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE lifters SET photo_ext = ?, updated_at = ? WHERE id = ?",
                (ext, _now(), lifter_id),
            )
    finally:
        conn.close()


def delete_lifter(lifter_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM lifter_zones WHERE lifter_id = ?", (lifter_id,))
            conn.execute("DELETE FROM lifters WHERE id = ?", (lifter_id,))
    finally:
        conn.close()


# ── Lifter → Zone assignments ─────────────────────────────────────────────────

def set_lifter_zones(lifter_id: int, zone_ids: list[int]) -> None:
    """Replace all zone assignments for a lifter atomically. Mirrors
    set_employee_zones exactly — the only difference is what an empty
    result MEANS downstream (fail-closed here vs fail-open for employees)."""
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM lifter_zones WHERE lifter_id = ?", (lifter_id,))
            now = _now()
            for zid in zone_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO lifter_zones (lifter_id, zone_id, assigned_at)"
                    " VALUES (?, ?, ?)",
                    (lifter_id, zid, now),
                )
    finally:
        conn.close()


def get_lifter_zones(lifter_id: int) -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT z.id, z.name, z.description
            FROM   lifter_zones lz
            JOIN   zones z ON lz.zone_id = z.id
            WHERE  lz.lifter_id = ?
            ORDER  BY z.name
        """, (lifter_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_lifter_zones_of(tag_normalized: str) -> list[str]:
    """Zone names for ONE lifter by its resolved tag_normalized identity —
    a single join query, unlike get_all_lifter_zone_names() below which
    returns every lifter at once for the camera-loop cache pattern. This is
    what `LifterAuthorizer`'s injected `lifter_zones_of` callable uses
    per-decision (backend/main.py) — infrequent enough (cooldown-gated,
    same as every other authorization call here) that a per-call query is
    fine, no cache needed."""
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT z.name AS zone_name
            FROM   lifter_zones lz
            JOIN   lifters l ON lz.lifter_id = l.id
            JOIN   zones z ON lz.zone_id = z.id
            WHERE  l.tag_normalized = ?
        """, (tag_normalized,)).fetchall()
        return [r["zone_name"] for r in rows]
    finally:
        conn.close()


def get_all_lifter_zone_names() -> dict[str, list[str]]:
    """{tag_normalized: [zone_name, ...]} for every lifter with at least one
    zone assigned. Used by the camera loop cache (30s TTL, same pattern as
    get_all_employee_zone_names) — single DB call covers every lifter.

    ! A tag_normalized with NO entry here means FAIL-CLOSED: denied at every
      camera. lifter_detection/authorize.py's LifterAuthorizer relies on
      this key being ABSENT (not present-with-empty-list) for that lifter,
      matching how this function only ever emits a key when a JOIN row
      exists — do not "helpfully" pre-populate every lifter with an empty
      list here, that would erase the distinction the fail-closed rule
      depends on. (There is none currently — `result.setdefault` below only
      creates a key on an actual JOIN hit.)
    """
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT l.tag_normalized, z.name AS zone_name
            FROM   lifter_zones lz
            JOIN   lifters l ON lz.lifter_id = l.id
            JOIN   zones z ON lz.zone_id = z.id
        """).fetchall()
        result: dict[str, list[str]] = {}
        for row in rows:
            result.setdefault(row["tag_normalized"], []).append(row["zone_name"])
        return result
    finally:
        conn.close()


# ── Lifter events ─────────────────────────────────────────────────────────────
#: Matches lifter_detection.authorize.LifterDecision values.
VALID_LIFTER_DECISIONS = ("authorized", "zone_violation", "denied", "unauthorized", "review_required")
#: Which detection channel produced the confirmed reading — surfaced on the
#: card/log so an operator can tell a QR read from an OCR'd painted number.
VALID_LIFTER_CHANNELS = ("qr", "tag")


def log_lifter_event(
    tag_number: str,
    decision: str,
    channel: str = "",
    lifter_id: Optional[int] = None,
    name: str = "",
    lifter_type: str = "",
    confidence: float = 0.0,
    agreement: float = 0.0,
    reason: str = "",
    tag_image: str = "",
    scene_image: str = "",
    camera_id: Optional[int] = None,
    gate: str = "",
    zone_name: str = "",
    zone_id: Optional[int] = None,
) -> int:
    """Record one authorization decision for a tracked lifter identity.
    Called from CameraWorker._lifter_loop_tick exactly once per
    LifterAuthorizer event (cooldown already applied there, keyed on
    tag_normalized so a QR read and a tag-OCR read of the SAME physical
    lifter collapse into one event instead of two)."""
    conn = _conn()
    try:
        with conn:
            zid = _zone_id_on(conn, zone_name, zone_id)
            cur = conn.execute(
                "INSERT INTO lifter_access_logs"
                " (lifter_id, tag_number, name, lifter_type, decision, channel, confidence, agreement,"
                "  reason, tag_image, scene_image, camera_id, gate, zone_name, zone_id, timestamp)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    lifter_id, tag_number, name, lifter_type, decision, channel, confidence, agreement,
                    reason, tag_image, scene_image, camera_id, gate, zone_name, zid, _now(),
                ),
            )
            return cur.lastrowid or 0
    finally:
        conn.close()


def _present_lifter_event(row) -> dict:
    d = dict(row)
    if d.get("zone_name_live"):
        d["zone_name"] = d["zone_name_live"]
    if d.get("name_live"):
        d["name"] = d["name_live"]
    if d.get("lifter_type_live"):
        d["lifter_type"] = d["lifter_type_live"]
    for k in ("zone_name_live", "name_live", "lifter_type_live"):
        d.pop(k, None)
    return d


_LIFTER_EVENT_FROM = (
    " FROM lifter_access_logs e"
    " LEFT JOIN lifters lf ON lf.id = e.lifter_id"
    " LEFT JOIN zones zn ON zn.id = e.zone_id"
)
_LIFTER_EVENT_SELECT = (
    "SELECT e.*,"
    " COALESCE(zn.name, NULLIF(e.zone_name, '')) AS zone_name_live,"
    " COALESCE(NULLIF(lf.name, ''), e.name) AS name_live,"
    " COALESCE(NULLIF(lf.lifter_type, ''), e.lifter_type) AS lifter_type_live"
    + _LIFTER_EVENT_FROM
)


def get_lifter_event(event_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        row = conn.execute(
            f"{_LIFTER_EVENT_SELECT} WHERE e.id = ?", (event_id,)
        ).fetchone()
        return _present_lifter_event(row) if row else None
    finally:
        conn.close()


def list_lifter_events(
    limit: int = 50,
    offset: int = 0,
    decision: str = "",       # "" = all, else one of VALID_LIFTER_DECISIONS
    search: str = "",         # matches tag_number or name
    camera_id: Optional[int] = None,
    start: str = "",          # inclusive UTC "YYYY-MM-DD HH:MM:SS"
    end: str = "",            # inclusive UTC "YYYY-MM-DD HH:MM:SS"
) -> dict:
    """Paginated event history for the Lifters page's Activity tab, mirroring
    list_vehicle_events' filter shape."""
    conds: list[str] = []
    params: list = []

    if decision in VALID_LIFTER_DECISIONS:
        conds.append("e.decision = ?")
        params.append(decision)

    q = search.strip()
    if q:
        conds.append("(e.tag_number LIKE ? OR e.name LIKE ? OR lf.name LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]

    if camera_id is not None:
        conds.append("e.camera_id = ?")
        params.append(camera_id)
    if start:
        conds.append("e.timestamp >= ?")
        params.append(start)
    if end:
        conds.append("e.timestamp <= ?")
        params.append(end)

    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    conn = _conn()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) AS c {_LIFTER_EVENT_FROM} {where}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"{_LIFTER_EVENT_SELECT} {where}"
            " ORDER BY e.id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return {"items": [_present_lifter_event(r) for r in rows], "total": total}
    finally:
        conn.close()


def get_lifter_event_summary(hours: int = 24) -> dict:
    """Decision breakdown over the trailing window — mirrors
    get_vehicle_event_summary."""
    conn = _conn()
    try:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=int(hours))
        ).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT decision, COUNT(*) AS c FROM lifter_access_logs"
            " WHERE timestamp >= ? GROUP BY decision",
            (cutoff,),
        ).fetchall()
        out = {d: 0 for d in VALID_LIFTER_DECISIONS}
        for r in rows:
            if r["decision"] in out:
                out[r["decision"]] = r["c"]
        out["total"] = sum(out.values())
        return out
    finally:
        conn.close()

