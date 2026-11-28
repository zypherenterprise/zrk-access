-- CreateSchema
CREATE SCHEMA IF NOT EXISTS "public";

-- CreateTable
CREATE TABLE "access_logs" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "authorized" INTEGER NOT NULL DEFAULT 0,
    "confidence" REAL NOT NULL DEFAULT 0.0,
    "gate" TEXT NOT NULL DEFAULT 'Main Entrance',
    "timestamp" TEXT NOT NULL,
    "access_status" TEXT NOT NULL DEFAULT 'authorized',
    "face_image" TEXT NOT NULL DEFAULT '',
    "camera_id" INTEGER,
    "zone_name" TEXT NOT NULL DEFAULT '',
    "employee_key" TEXT NOT NULL DEFAULT '',
    "clip_id" INTEGER,
    "source" TEXT NOT NULL DEFAULT 'camera',
    "zone_id" INTEGER,

    CONSTRAINT "access_logs_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "access_points" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "zone_id" INTEGER,
    "controller" TEXT NOT NULL,
    "hrm_device_id" INTEGER,
    "relay_id" INTEGER,
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "access_points_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "alerts" (
    "id" BIGSERIAL NOT NULL,
    "type" TEXT NOT NULL,
    "severity" TEXT NOT NULL DEFAULT 'medium',
    "description" TEXT NOT NULL,
    "gate" TEXT NOT NULL DEFAULT '',
    "timestamp" TEXT NOT NULL,
    "dismissed" INTEGER NOT NULL DEFAULT 0,

    CONSTRAINT "alerts_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "app_notifications" (
    "id" BIGSERIAL NOT NULL,
    "recipient" TEXT NOT NULL,
    "type" TEXT NOT NULL,
    "title" TEXT NOT NULL,
    "message" TEXT NOT NULL DEFAULT '',
    "entity_type" TEXT NOT NULL DEFAULT '',
    "entity_id" TEXT NOT NULL DEFAULT '',
    "is_read" INTEGER NOT NULL DEFAULT 0,
    "created_at" TEXT NOT NULL,

    CONSTRAINT "app_notifications_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "cameras" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "location" TEXT NOT NULL DEFAULT '',
    "gate_label" TEXT NOT NULL DEFAULT 'Main Entrance',
    "device_id" TEXT NOT NULL DEFAULT '',
    "zone_name" TEXT NOT NULL DEFAULT '',
    "status" TEXT NOT NULL DEFAULT 'online',
    "last_seen" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "rtsp_url" TEXT,
    "detection_mode" TEXT NOT NULL DEFAULT 'face',
    "face_enabled" INTEGER NOT NULL DEFAULT 1,
    "fire_enabled" INTEGER NOT NULL DEFAULT 0,
    "vehicle_enabled" INTEGER NOT NULL DEFAULT 0,
    "lifter_enabled" INTEGER NOT NULL DEFAULT 0,
    "detection_roi" TEXT NOT NULL DEFAULT '',
    "relay_id" INTEGER,
    "auth_mode" TEXT NOT NULL DEFAULT 'camera_relay',
    "access_point_id" INTEGER,
    "active" INTEGER NOT NULL DEFAULT 1,
    "zone_id" INTEGER,

    CONSTRAINT "cameras_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "clips" (
    "id" BIGSERIAL NOT NULL,
    "camera_id" INTEGER,
    "start_ts" TEXT NOT NULL,
    "end_ts" TEXT NOT NULL DEFAULT '',
    "duration_ms" INTEGER NOT NULL DEFAULT 0,
    "frame_count" INTEGER NOT NULL DEFAULT 0,
    "path" TEXT NOT NULL DEFAULT '',
    "poster" TEXT NOT NULL DEFAULT '',
    "status" TEXT NOT NULL DEFAULT 'recording',
    "created_at" TEXT NOT NULL,
    "caption" TEXT NOT NULL DEFAULT '',
    "caption_status" TEXT NOT NULL DEFAULT 'pending',
    "caption_model" TEXT NOT NULL DEFAULT '',
    "caption_ms" INTEGER NOT NULL DEFAULT 0,
    "hazard_flags" TEXT NOT NULL DEFAULT '',

    CONSTRAINT "clips_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "employee_designations" (
    "employee_name" TEXT NOT NULL,
    "designation" TEXT NOT NULL DEFAULT '',
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "employee_designations_pkey" PRIMARY KEY ("employee_name")
);

-- CreateTable
CREATE TABLE "employee_zones" (
    "employee_name" TEXT NOT NULL,
    "zone_id" INTEGER NOT NULL,
    "assigned_at" TEXT NOT NULL,

    CONSTRAINT "employee_zones_pkey" PRIMARY KEY ("employee_name","zone_id")
);

-- CreateTable
CREATE TABLE "hrm_access_schedules" (
    "id" BIGSERIAL NOT NULL,
    "zone_id" INTEGER,
    "name" TEXT NOT NULL DEFAULT 'Access hours',
    "always_open" INTEGER NOT NULL DEFAULT 1,
    "days_json" TEXT NOT NULL DEFAULT '{}',
    "zk_tz_id" INTEGER NOT NULL DEFAULT 1,
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_access_schedules_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_attendance_punches" (
    "id" BIGSERIAL NOT NULL,
    "employee_id" INTEGER,
    "device_id" INTEGER NOT NULL,
    "raw_pin" TEXT NOT NULL,
    "punched_at" TEXT NOT NULL,
    "raw_verify_mode" TEXT,
    "created_at" TEXT NOT NULL,

    CONSTRAINT "hrm_attendance_punches_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_attendance_records" (
    "id" BIGSERIAL NOT NULL,
    "employee_id" INTEGER NOT NULL,
    "date" TEXT NOT NULL,
    "check_in_at" TEXT,
    "check_out_at" TEXT,
    "status" TEXT NOT NULL DEFAULT 'INCOMPLETE',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_attendance_records_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_device_backups" (
    "id" BIGSERIAL NOT NULL,
    "device_id" INTEGER NOT NULL,
    "serial_number" TEXT NOT NULL,
    "storage_path" TEXT NOT NULL,
    "firmware" TEXT,
    "fp_version" TEXT,
    "byte_size" INTEGER NOT NULL DEFAULT 0,
    "note" TEXT,
    "created_at" TEXT NOT NULL,

    CONSTRAINT "hrm_device_backups_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_device_commands" (
    "id" BIGSERIAL NOT NULL,
    "device_id" INTEGER NOT NULL,
    "command_string" TEXT NOT NULL,
    "status" TEXT NOT NULL DEFAULT 'PENDING',
    "result_message" TEXT,
    "created_at" TEXT NOT NULL,
    "sent_at" TEXT,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_device_commands_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_devices" (
    "id" BIGSERIAL NOT NULL,
    "serial_number" TEXT NOT NULL,
    "zone_id" INTEGER,
    "lan_ip" TEXT,
    "zk_port" INTEGER NOT NULL DEFAULT 4370,
    "zk_comm_key" INTEGER NOT NULL DEFAULT 0,
    "last_seen_at" TEXT,
    "status" TEXT NOT NULL DEFAULT 'OFFLINE',
    "firmware" TEXT,
    "platform" TEXT,
    "fp_version" TEXT,
    "device_time_at" TEXT,
    "health_json" TEXT,
    "last_health_at" TEXT,
    "last_punch_at" TEXT,
    "model" TEXT NOT NULL DEFAULT 'SpeedFace-V5L',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_devices_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_employee_device_sync" (
    "employee_id" INTEGER NOT NULL,
    "device_id" INTEGER NOT NULL,
    "last_ok_at" TEXT,
    "last_error" TEXT,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_employee_device_sync_pkey" PRIMARY KEY ("employee_id","device_id")
);

-- CreateTable
CREATE TABLE "hrm_employees" (
    "id" BIGSERIAL NOT NULL,
    "safe_name" TEXT NOT NULL,
    "employee_code" TEXT NOT NULL,
    "device_pin" TEXT NOT NULL,
    "status" TEXT NOT NULL DEFAULT 'ACTIVE',
    "fingerprint_enrolled" INTEGER NOT NULL DEFAULT 0,
    "fingerprint_template" TEXT,
    "face_enrolled" INTEGER NOT NULL DEFAULT 0,
    "face_template" TEXT,
    "deleted_at" TEXT,
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_employees_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_enroll_sessions" (
    "id" BIGSERIAL NOT NULL,
    "employee_id" INTEGER NOT NULL,
    "device_id" INTEGER NOT NULL,
    "fid" INTEGER NOT NULL DEFAULT 0,
    "status" TEXT NOT NULL DEFAULT 'queued',
    "presses" INTEGER NOT NULL DEFAULT 0,
    "last_score" INTEGER,
    "error" TEXT,
    "command_id" INTEGER,
    "started_by" TEXT,
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,
    "expires_at" TEXT NOT NULL,

    CONSTRAINT "hrm_enroll_sessions_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "hrm_shift_windows" (
    "id" BIGSERIAL NOT NULL,
    "zone_id" INTEGER,
    "name" TEXT NOT NULL DEFAULT 'Shift',
    "in_window_start" TEXT NOT NULL,
    "in_window_end" TEXT NOT NULL,
    "out_window_start" TEXT NOT NULL,
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "hrm_shift_windows_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "lifter_access_logs" (
    "id" BIGSERIAL NOT NULL,
    "lifter_id" INTEGER,
    "tag_number" TEXT NOT NULL DEFAULT '',
    "name" TEXT NOT NULL DEFAULT '',
    "lifter_type" TEXT NOT NULL DEFAULT '',
    "decision" TEXT NOT NULL DEFAULT '',
    "channel" TEXT NOT NULL DEFAULT '',
    "confidence" REAL NOT NULL DEFAULT 0.0,
    "agreement" REAL NOT NULL DEFAULT 0.0,
    "reason" TEXT NOT NULL DEFAULT '',
    "tag_image" TEXT NOT NULL DEFAULT '',
    "scene_image" TEXT NOT NULL DEFAULT '',
    "camera_id" INTEGER,
    "gate" TEXT NOT NULL DEFAULT '',
    "zone_name" TEXT NOT NULL DEFAULT '',
    "timestamp" TEXT NOT NULL,
    "zone_id" INTEGER,

    CONSTRAINT "lifter_access_logs_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "lifter_zones" (
    "lifter_id" INTEGER NOT NULL,
    "zone_id" INTEGER NOT NULL,
    "assigned_at" TEXT NOT NULL,

    CONSTRAINT "lifter_zones_pkey" PRIMARY KEY ("lifter_id","zone_id")
);

-- CreateTable
CREATE TABLE "lifters" (
    "id" BIGSERIAL NOT NULL,
    "tag_number" TEXT NOT NULL,
    "tag_normalized" TEXT NOT NULL,
    "qr_payload" TEXT NOT NULL,
    "name" TEXT NOT NULL DEFAULT '',
    "lifter_type" TEXT NOT NULL DEFAULT '',
    "status" TEXT NOT NULL DEFAULT 'active',
    "notes" TEXT NOT NULL DEFAULT '',
    "photo_ext" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "lifters_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "notification_settings" (
    "event_type" TEXT NOT NULL,
    "send_in_app" INTEGER NOT NULL DEFAULT 1,

    CONSTRAINT "notification_settings_pkey" PRIMARY KEY ("event_type")
);

-- CreateTable
CREATE TABLE "relays" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "backend" TEXT NOT NULL DEFAULT 'hw584',
    "host" TEXT NOT NULL DEFAULT '',
    "port" INTEGER NOT NULL DEFAULT 80,
    "path_port" TEXT NOT NULL DEFAULT '30000',
    "channel" INTEGER NOT NULL DEFAULT 1,
    "hold_secs" INTEGER NOT NULL DEFAULT 5,
    "timeout_secs" REAL NOT NULL DEFAULT 1.5,
    "enabled" INTEGER NOT NULL DEFAULT 1,
    "notes" TEXT NOT NULL DEFAULT '',
    "last_test_at" TEXT NOT NULL DEFAULT '',
    "last_test_ok" INTEGER,
    "last_test_msg" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "relays_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "role_permissions" (
    "role_id" INTEGER NOT NULL,
    "permission" TEXT NOT NULL,

    CONSTRAINT "role_permissions_pkey" PRIMARY KEY ("role_id","permission")
);

-- CreateTable
CREATE TABLE "roles" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "description" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "roles_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "shutters" (
    "id" BIGSERIAL NOT NULL,
    "camera_id" INTEGER NOT NULL,
    "name" TEXT NOT NULL,
    "quad" TEXT NOT NULL DEFAULT '',
    "enabled" INTEGER NOT NULL DEFAULT 1,
    "open_threshold_secs" INTEGER NOT NULL DEFAULT 0,
    "state" TEXT NOT NULL DEFAULT 'unknown',
    "state_since" TEXT NOT NULL DEFAULT '',
    "last_alert_at" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "shutters_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "system_settings" (
    "key" TEXT NOT NULL,
    "value" TEXT NOT NULL DEFAULT '',
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "system_settings_pkey" PRIMARY KEY ("key")
);

-- CreateTable
CREATE TABLE "users" (
    "id" BIGSERIAL NOT NULL,
    "email" TEXT NOT NULL,
    "name" TEXT NOT NULL DEFAULT '',
    "password_hash" TEXT NOT NULL,
    "bundle" TEXT NOT NULL DEFAULT 'viewer',
    "status" TEXT NOT NULL DEFAULT 'pending',
    "avatar_ext" TEXT NOT NULL DEFAULT '',
    "session_version" INTEGER NOT NULL DEFAULT 1,
    "created_at" TEXT NOT NULL,
    "reviewed_at" TEXT NOT NULL DEFAULT '',
    "reviewed_by" TEXT NOT NULL DEFAULT '',
    "last_login_at" TEXT NOT NULL DEFAULT '',
    "role_id" INTEGER,

    CONSTRAINT "users_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "vehicle_access_logs" (
    "id" BIGSERIAL NOT NULL,
    "plate_number" TEXT NOT NULL DEFAULT '',
    "plate_normalized" TEXT NOT NULL DEFAULT '',
    "decision" TEXT NOT NULL DEFAULT '',
    "confidence" REAL NOT NULL DEFAULT 0.0,
    "agreement" REAL NOT NULL DEFAULT 0.0,
    "vehicle_id" INTEGER,
    "owner_name" TEXT NOT NULL DEFAULT '',
    "vehicle_type" TEXT NOT NULL DEFAULT '',
    "reason" TEXT NOT NULL DEFAULT '',
    "plate_image" TEXT NOT NULL DEFAULT '',
    "scene_image" TEXT NOT NULL DEFAULT '',
    "camera_id" INTEGER,
    "gate" TEXT NOT NULL DEFAULT '',
    "zone_name" TEXT NOT NULL DEFAULT '',
    "timestamp" TEXT NOT NULL,
    "zone_id" INTEGER,

    CONSTRAINT "vehicle_access_logs_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "vehicles" (
    "id" BIGSERIAL NOT NULL,
    "plate_number" TEXT NOT NULL,
    "plate_normalized" TEXT NOT NULL,
    "owner_name" TEXT NOT NULL DEFAULT '',
    "vehicle_type" TEXT NOT NULL DEFAULT '',
    "color" TEXT NOT NULL DEFAULT '',
    "plate_format" TEXT NOT NULL DEFAULT '',
    "status" TEXT NOT NULL DEFAULT 'active',
    "notes" TEXT NOT NULL DEFAULT '',
    "photo_ext" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,
    "updated_at" TEXT NOT NULL,

    CONSTRAINT "vehicles_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "zones" (
    "id" BIGSERIAL NOT NULL,
    "name" TEXT NOT NULL,
    "description" TEXT NOT NULL DEFAULT '',
    "created_at" TEXT NOT NULL,

    CONSTRAINT "zones_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE INDEX "idx_access_logs_source" ON "access_logs"("source");

-- CreateIndex
CREATE INDEX "idx_logs_camera" ON "access_logs"("camera_id");

-- CreateIndex
CREATE INDEX "idx_logs_camera_ts" ON "access_logs"("camera_id", "timestamp");

-- CreateIndex
CREATE INDEX "idx_logs_clip" ON "access_logs"("clip_id");

-- CreateIndex
CREATE INDEX "idx_logs_person" ON "access_logs"("employee_key");

-- CreateIndex
CREATE INDEX "idx_logs_status" ON "access_logs"("access_status");

-- CreateIndex
CREATE INDEX "idx_logs_status_ts" ON "access_logs"("access_status", "timestamp");

-- CreateIndex
CREATE INDEX "idx_logs_ts" ON "access_logs"("timestamp");

-- CreateIndex
CREATE INDEX "idx_alerts_open" ON "alerts"("dismissed", "timestamp" DESC);

-- CreateIndex
CREATE INDEX "idx_alerts_ts" ON "alerts"("timestamp");

-- CreateIndex
CREATE INDEX "idx_app_notifications_recipient" ON "app_notifications"("recipient", "is_read");

-- CreateIndex
CREATE INDEX "idx_clips_caption" ON "clips"("caption_status");

-- CreateIndex
CREATE INDEX "idx_clips_start" ON "clips"("start_ts");

-- CreateIndex
CREATE INDEX "idx_clips_status_start" ON "clips"("status", "start_ts" DESC);

-- CreateIndex
CREATE UNIQUE INDEX "hrm_access_schedules_zone_id_key" ON "hrm_access_schedules"("zone_id");

-- CreateIndex
CREATE INDEX "idx_hrm_punches_emp" ON "hrm_attendance_punches"("employee_id", "punched_at");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_attendance_punches_device_id_raw_pin_punched_at_key" ON "hrm_attendance_punches"("device_id", "raw_pin", "punched_at");

-- CreateIndex
CREATE INDEX "idx_hrm_attendance_date" ON "hrm_attendance_records"("date");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_attendance_records_employee_id_date_key" ON "hrm_attendance_records"("employee_id", "date");

-- CreateIndex
CREATE INDEX "idx_hrm_device_backups_device" ON "hrm_device_backups"("device_id");

-- CreateIndex
CREATE INDEX "idx_hrm_device_commands_pending" ON "hrm_device_commands"("device_id", "status");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_devices_serial_number_key" ON "hrm_devices"("serial_number");

-- CreateIndex
CREATE INDEX "idx_hrm_devices_zone" ON "hrm_devices"("zone_id");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_employees_safe_name_key" ON "hrm_employees"("safe_name");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_employees_employee_code_key" ON "hrm_employees"("employee_code");

-- CreateIndex
CREATE UNIQUE INDEX "hrm_employees_device_pin_key" ON "hrm_employees"("device_pin");

-- CreateIndex
CREATE INDEX "idx_hrm_employees_pin" ON "hrm_employees"("device_pin");

-- CreateIndex
CREATE INDEX "idx_hrm_employees_status" ON "hrm_employees"("status");

-- CreateIndex
CREATE INDEX "idx_hrm_enroll_sessions_active" ON "hrm_enroll_sessions"("device_id", "status");

-- CreateIndex
CREATE INDEX "idx_hrm_enroll_sessions_emp" ON "hrm_enroll_sessions"("employee_id", "status");

-- CreateIndex
CREATE INDEX "idx_hrm_shift_zone" ON "hrm_shift_windows"("zone_id");

-- CreateIndex
CREATE INDEX "idx_lifter_access_logs_ts" ON "lifter_access_logs"("timestamp");

-- CreateIndex
CREATE INDEX "idx_lifter_zones_zone" ON "lifter_zones"("zone_id");

-- CreateIndex
CREATE UNIQUE INDEX "idx_lifters_tag" ON "lifters"("tag_normalized");

-- CreateIndex
CREATE INDEX "idx_lifters_status" ON "lifters"("status");

-- CreateIndex
CREATE UNIQUE INDEX "roles_name_key" ON "roles"("name");

-- CreateIndex
CREATE INDEX "idx_shutters_camera" ON "shutters"("camera_id");

-- CreateIndex
CREATE UNIQUE INDEX "users_email_key" ON "users"("email");

-- CreateIndex
CREATE INDEX "idx_users_status" ON "users"("status");

-- CreateIndex
CREATE INDEX "idx_vehicle_access_logs_ts" ON "vehicle_access_logs"("timestamp");

-- CreateIndex
CREATE UNIQUE INDEX "idx_vehicles_plate" ON "vehicles"("plate_normalized");

-- CreateIndex
CREATE INDEX "idx_vehicles_status" ON "vehicles"("status");

-- CreateIndex
CREATE UNIQUE INDEX "zones_name_key" ON "zones"("name");

