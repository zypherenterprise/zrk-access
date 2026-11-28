"""
ZRK Access Authorization — FastAPI Backend
  GET /video/stream  — MJPEG stream
  WS  /ws/meta       — metadata (faces + access_state) at ~15 fps
  REST               — faces, access-logs, alerts, cameras, zones, auth
Run: uvicorn backend.main:app --reload --port 8000
"""
from __future__ import annotations
import asyncio
import base64
import math
import concurrent.futures
import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import qrcode
from urllib.parse import urlparse
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

_BACKEND_DIR = Path(__file__).parent
_REPO_ROOT    = _BACKEND_DIR.parent
# vision/ holds the detection packages; imports stay `import core`, etc.
sys.path.insert(0, str(_REPO_ROOT / "vision"))
sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(_BACKEND_DIR))

import env_loader  # noqa: F401 — loads .env before config below
from env_loader import env

# ── CPU thread caps (must be set BEFORE cv2/onnxruntime are imported) ────────
# Uncapped, OpenCV + OpenMP/ONNX each try to use every core: the recognizer,
# the JPEG stream encoder, ffmpeg clip encodes and API thumbnailing then fight
# each other and the live feed stutters. Half the logical cores (2–4) is the
# sweet spot for the models; docker-compose overrides via env as before.
#
# ON A GPU DEPLOYMENT THE TRADE-OFF INVERTS and these should be RAISED from
# docker-compose.yml, not left at the code default. The cap exists to stop ONNX
# starving the feed — but once detection runs on the GPU, the feed (RTSP decode,
# resize, JPEG encode) is essentially the *only* thing left on the CPU, and
# these numbers become a ceiling on how many cameras the box can stream rather
# than a protection for them. The code default stays conservative because it is
# also the CPU-fallback path.
_CPU_THREAD_CAP = max(2, min(4, (os.cpu_count() or 4) // 2))
os.environ.setdefault("OMP_NUM_THREADS", str(_CPU_THREAD_CAP))

import cv2
import numpy as np

# Cap OpenCV's internal parallelism (resize/encode/decode). Same rationale.
try:
    cv2.setNumThreads(int(os.getenv("VISION_CV2_THREADS", str(_CPU_THREAD_CAP))))
except Exception:
    pass
from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Form, HTTPException, Request, Response, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from pydantic import BaseModel

from face_detection.yunet import FaceDetector
from face_recognition.recognize import FaceRecognizer
from face_recognition.register import FaceRegistrar, _sanitize_name
from object_detection.detect import create_object_detector, NullObjectDetector, ObjectDetector
from fire_detection.detect import create_fire_detector, NullFireDetector, FireDetector
from fire_detection.confirm import FireConfirmer, FireEvent
from plate_detection.detect import create_plate_detector, NullPlateDetector, PlateDetector
from plate_detection.preprocess import crop_plate, preprocess_plate
from plate_detection.ocr import create_plate_ocr, NullPlateOCR, PlateOCR
from plate_detection.aggregate import PlateAggregator, PlateReading
from plate_detection.authorize import AuthDecision, VehicleAuthorizer
import plate_recognition
from lifter_detection.qr import QrReader, get_qr_reader
from lifter_detection.detect import (
    create_lifter_tag_detector, NullLifterTagDetector, LifterTagDetector,
)
from lifter_detection.aggregate import LifterAggregator, LifterTagReading
from lifter_detection.authorize import LifterDecision, LifterAuthorizer
from lifter_detection.config import (
    LIFTER_INFER_INTERVAL, LIFTER_CARD_DECAY_SECS,
    LIFTER_REQUIRE_BODY, LIFTER_BODY_MARGIN_PX, LIFTER_BODY_CACHE_TTL,
)
from lifter_detection.normalize import qr_payload_for
from lifter_detection.body import (
    create_lifter_body_detector, NullLifterBodyDetector, LifterBodyDetector,
    bbox_center, point_in_expanded_bbox,
)
from backend import vision_mode
from backend import welcome_announce
from core.device import (
    apply_torch_memory_cap,
    gpu_memory_info,
    gpu_status,
    log_device_summary,
)
from core.pipeline import VisionPipeline
from core.pose import estimate_pose, all_bins, bin_label
from core.utils import EMBEDDINGS_DIR, FACES_DIR, align_face, INFER_WIDTH, INFER_HEIGHT, bbox_center_in_roi
from core.async_io import disk_io
from face_recognition.recognize import (
    count_enrolled_people, list_enrolled_names, ENROLL_CONFLICT_THRESHOLD,
)

# Directory where captured face crops (MISSING detections) are stored
CAPTURED_FACES_DIR = Path(__file__).parent / "captured_faces"
CAPTURED_FACES_DIR.mkdir(exist_ok=True)

# Directory where short event clips (MP4 video + poster) are stored
CLIPS_DIR = CAPTURED_FACES_DIR / "clips"
CLIPS_DIR.mkdir(exist_ok=True)

import database
import auth as gate_auth
import permissions
import users
import notifications
import enrollment_backup
import door_relay
import media_thumbs
from relay_arbiter import RelayArbiter
import relay_manager
import caption_worker
import hazard_flags
import shutter_monitor

# ── PIN session gate (see backend/auth.py) ────────────────────────────────────

# ── Default camera DB row id ──────────────────────────────────────────────────
_DEFAULT_CAM_ID: Optional[int] = None

# ── The door ──────────────────────────────────────────────────────────────────
# Shared by every CameraWorker: any camera can request an unlock, and this
# object alone decides when the relay actually pulses and when it re-locks.
relay = RelayArbiter(hold_secs=door_relay.DOOR_HOLD_SECS)


# ---------------------------------------------------------------------------
# App state
# ---------------------------------------------------------------------------

class AppState:
    # Shared, loaded-once model instances (never duplicated per camera)
    face_detector:   FaceDetector | None   = None
    face_recognizer: FaceRecognizer | None = None
    object_detector: ObjectDetector | NullObjectDetector | None = None
    # Fire/smoke detector. Loaded lazily on first switch into fire mode so a
    # face-only deployment never pays for it, then kept — unloading and
    # reloading around a global INFERENCE_LOCK is a bug farm for ~50 MB.
    fire_detector:   FireDetector | NullFireDetector | None = None
    fire_lock:       threading.Lock        = threading.Lock()
    # Plate detector + OCR (ANPR, Phase 2/3). Same lazy/keep-once story as
    # fire above, gated on VISION_PLATE_ENABLED and loaded on first switch
    # into vehicle mode rather than at boot.
    plate_detector:  PlateDetector | NullPlateDetector | None = None
    plate_ocr:       PlateOCR | NullPlateOCR | None = None
    plate_lock:      threading.Lock        = threading.Lock()
    # Lifter tag-number detector (see CLAUDE.md "Lifter zone authorization").
    # No dedicated model shipped yet, so this is USUALLY the same object as
    # `plate_detector` above (create_lifter_tag_detector() returns the
    # fallback it's given rather than loading a second model) — the
    # separate field exists so a future dedicated model swaps in cleanly.
    # OCR reads reuse `plate_ocr` directly (digits-only post-filter at the
    # call site); there is no separate lifter OCR instance.
    lifter_tag_detector: "LifterTagDetector | NullLifterTagDetector | PlateDetector | NullPlateDetector | None" = None
    lifter_tag_lock:     threading.Lock        = threading.Lock()
    # Vehicle-body presence gate (see lifter_detection/body.py) — a SEPARATE
    # model instance from lifter_tag_detector/plate_detector above, even
    # though it may load the same yolo11n.pt weights `object_detection`
    # uses: it answers a different question ("is a vehicle-shaped body
    # here at all") with a different class filter, and must stay available
    # regardless of whether VISION_ENABLE_YOLO (an unrelated toggle) is on.
    lifter_body_detector: "LifterBodyDetector | NullLifterBodyDetector | None" = None
    lifter_body_lock:     threading.Lock        = threading.Lock()
    registrar:       FaceRegistrar | None  = None
    recognizer:      FaceRecognizer | None = None
    esp_unlocked:    bool                  = False

state = AppState()

# One authorizer shared by every camera worker — cooldown keys off the plate
# TEXT, not the camera, so the same real vehicle crossing two cameras seconds
# apart (or losing/regaining its track behind a pillar) still counts as one
# event, not two. `VehicleAuthorizer` is explicitly not thread-safe (mirrors
# `FireConfirmer`'s "one instance" contract), so every access is serialized
# through `_vehicle_auth_lock` rather than one instance per worker.
_vehicle_authorizer = VehicleAuthorizer(
    lookup_exact=lambda text: database.get_vehicle_by_plate(text),
    lookup_near_miss=lambda text: database.find_vehicle_near_miss(text),
)
_vehicle_auth_lock = threading.Lock()

# Same shape as _vehicle_authorizer above, but with an extra injected lookup
# (`lifter_zones_of`) for the zone-clearance check `VehicleAuthorizer` has no
# equivalent of — a plate has no zone concept yet (see CLAUDE.md "Vehicle
# authorization (ANPR)" > "What's still not built"), while a lifter's
# authorization question is explicitly zone-scoped and FAILS CLOSED with no
# assignment. `get_lifter_zones_of` is a single-row join, cheap enough to
# call live on every (cooldown-gated, therefore infrequent) decision rather
# than needing a cache the way the employee zone check does.
_lifter_authorizer = LifterAuthorizer(
    lookup_exact=lambda text: database.get_lifter_by_tag(text),
    lookup_near_miss=lambda text: database.find_lifter_near_miss(text),
    lifter_zones_of=lambda tag: database.get_lifter_zones_of(tag),
)
_lifter_auth_lock = threading.Lock()

# ── Shared multi-camera state (written by CameraWorker threads) ───────────────
# Keyed by device_id so the frontend can request a specific camera's feed.
latest_frames:   dict[str, np.ndarray] = {}   # newest raw BGR frame per camera
latest_jpeg:     dict[str, bytes]      = {}   # newest pre-encoded JPEG per camera
latest_jpeg_gen: dict[str, int]        = {}   # increments on each published JPEG (ETag)
latest_results:  dict[str, dict]       = {}   # newest detection metadata per camera
latest_frame_ts: dict[str, float]      = {}   # monotonic-ish wall time of last frame
# Last time anyone actually ASKED for this camera's video (see
# _note_stream_viewer / _stream_encode_params). Plain dict writes of a float
# under CPython need no lock. `stream_viewers` is any /video/* hit (dashboard
# tiles, dialogs); `stream_viewers_live` is the kiosk /monitor path, which
# is what raises encode size and fps.
stream_viewers:       dict[str, float] = {}   # device_id -> last /video/* fetch ts
stream_viewers_live:  dict[str, float] = {}   # device_id -> last live-monitor fetch ts

camera_workers: list["CameraWorker"] = []

# ── Model locks — one per model family, NOT one global ───────────────────────
# This used to be a single process-wide INFERENCE_LOCK, justified by "on
# CPU-only hardware concurrent inference gives no speed-up". That reasoning
# does not survive the move to GPU: with one lock, a camera's face pass queued
# behind another camera's 400-800 ms fire pass, so the lock — not the hardware —
# set the ceiling on how many cameras the box could carry.
#
# Split by what each lock actually protects:
#
#   FACE_MODEL_LOCK  YuNet (cv2.FaceDetectorYN) + ArcFace. YuNet is OpenCV DNN
#                    and is genuinely NOT safe to call concurrently, and the
#                    two run back-to-back inside one process_frame() call, so
#                    they share one lock rather than nesting two.
#   YOLO_MODEL_LOCK  fire + plate detectors. These are separate model objects
#                    and would be safe to run concurrently, but they are held
#                    under ONE lock ON PURPOSE: it is a VRAM bound, not a
#                    thread-safety bound. Two simultaneous YOLO forwards at
#                    imgsz 960 double peak activation memory on a card that is
#                    already sharing space with the captioning VLM, and the
#                    resulting OOM would land on whichever model asked second.
#   OCR_MODEL_LOCK   PaddleOCR, which is not thread-safe and stays on CPU.
#
# Anything heavy under any of these still stalls every camera contending for
# THAT model - keep the critical sections short.
FACE_MODEL_LOCK = threading.Lock()
YOLO_MODEL_LOCK = threading.Lock()
OCR_MODEL_LOCK  = threading.Lock()

# How many capture frames to skip between inferences (CPU tuning).
# Lower = higher recognition Hz (smoother unknown-position tracking, fewer
# duplicate logs) at more CPU. Compounds with INFERENCE_MIN_INTERVAL below.
INFERENCE_FRAME_SKIP = max(1, int(os.getenv("INFERENCE_FRAME_SKIP", "2")))

# Burst mode: while a face was seen within this window, the frame-skip gate is
# bypassed so recognition runs at the full INFERENCE_MIN_INTERVAL rate (~2x).
# Extra CPU is only spent exactly when someone is at the gate — a fast walker
# in a crowd gets twice the recognition passes, which is what prevents missed
# entries. 0 disables (always honor the frame skip).
INFERENCE_BURST_WINDOW = max(0.0, float(os.getenv("INFERENCE_BURST_WINDOW", "2.0")))

# INFER_WIDTH / INFER_HEIGHT imported from core.utils (single source of truth for
# detection geometry — env INFER_WIDTH/INFER_HEIGHT). yunet + pipeline import the
# same values, so all three paths resize to identical dimensions.

# Digital zoom applied before the 640×480 resize. Outdoor gates with a high /
# wide camera leave heads at ~12 px after downscale — ArcFace can't match
# those. Zoom 1.5–2.5 crops the centre (doorway) so faces fill more of the
# infer frame. Aspect ratio of the source is preserved, so the 16:9→4:3
# squash (and therefore embedding geometry) stays identical to enrollment.
# 1.0 = off (full frame). Boxes are mapped back to full-frame infer space
# for the live overlay.
INFER_ZOOM = max(1.0, float(os.getenv("VISION_INFER_ZOOM", "1.0")))

CAPTURE_WIDTH  = int(os.getenv("CAPTURE_WIDTH", "1280"))
CAPTURE_HEIGHT = int(os.getenv("CAPTURE_HEIGHT", "720"))

# Default USB device index for a local (non-RTSP) camera. 0 is usually the
# built-in laptop webcam; a plugged-in USB camera is often 1. Override globally
# with VISION_CAMERA_INDEX, or per-camera by putting a bare number in the
# camera's RTSP-URL field (see _resolve_source).
LOCAL_CAMERA_INDEX = int(os.getenv("VISION_CAMERA_INDEX", "0"))

STREAM_MAX_WIDTH    = int(os.getenv("STREAM_MAX_WIDTH", "960"))
STREAM_JPEG_QUALITY = int(os.getenv("STREAM_JPEG_QUALITY", "72"))
# Dashboard tiles / dialogs — someone is looking, but not on the kiosk.
STREAM_TARGET_FPS   = max(5.0, float(os.getenv("STREAM_TARGET_FPS", "12")))
# Live monitor (/monitor, `?view=live`). Higher size and fps than the
# dashboard, paid only while that page is open. Width defaults to the
# capture size so a kiosk at 1280x720 is not watching an upscaled 960.
STREAM_LIVE_MAX_WIDTH    = int(os.getenv("STREAM_LIVE_MAX_WIDTH", str(CAPTURE_WIDTH)))
STREAM_LIVE_JPEG_QUALITY = int(os.getenv("STREAM_LIVE_JPEG_QUALITY", "82"))
STREAM_LIVE_FPS          = max(5.0, float(os.getenv("STREAM_LIVE_FPS", "20")))
# ── Viewer-gated encoding ────────────────────────────────────────────────────
# Every camera used to JPEG-encode at STREAM_TARGET_FPS forever, whether or not
# a single browser was open. That is invisible on a two-camera site and is the
# dominant CPU cost on a fifteen-camera one: resize + imencode, per camera, per
# frame, for nobody. With no viewer we drop to the floor the ClipRecorder needs
# (it samples the already-encoded JPEGs — see ClipRecorder.feed — so encoding
# must not stop entirely, or event clips would come out empty).
#
# Two watched rates, not one: the kiosk (`stream_viewers_live`) encodes at
# STREAM_LIVE_* (full capture width, higher fps/quality); a dashboard tile
# (`stream_viewers`) stays on STREAM_MAX_WIDTH / STREAM_TARGET_FPS. Opening
# Cameras must not put every card onto the kiosk bill.
#
# The frontend's LiveFeed chains single-frame fetches, so "is anyone watching"
# is answered exactly by how recently /video/frame was hit for this device_id.
# STREAM_IDLE_AFTER_SECS must stay comfortably above LiveFeed's slowest poll
# interval (the grid's TILE_POLL_MS/TILE_MAX_FPS) or a live tile would flap
# between the two rates.
STREAM_IDLE_AFTER_SECS = max(0.0, float(os.getenv("STREAM_IDLE_AFTER_SECS", "10")))
# 0 = follow CLIP_FPS (the clip recorder's sampling rate, defined below).
STREAM_IDLE_FPS = max(0.0, float(os.getenv("STREAM_IDLE_FPS", "0")))
CAPTURE_BUFFER_FLUSH = max(0, int(os.getenv("CAPTURE_BUFFER_FLUSH", "6")))
# Grab-time threshold that separates "frame was already buffered" (fast) from
# "grab() blocked waiting for a live frame" (slow) in _read_latest_frame.
# Must sit between the decode time of a buffered frame (~2–10 ms for 720p
# H.264 on a desktop CPU) and the camera frame interval (33 ms @ 30 fps,
# 66 ms @ 15 fps).
CAPTURE_DRAIN_FRESH_SECS = max(0.002, float(os.getenv("CAPTURE_DRAIN_FRESH_SECS", "0.015")))
# HEVC (H.265) cameras emit a run of undecodable P-frames until the next
# IDR. Reconnecting on the first failed grab() joins mid-GOP again and
# never recovers — that is the "[hevc] Could not find ref with POC" /
# "Stream lost" loop. Stay on the same TCP session through one GOP.
STREAM_FAIL_RECONNECT = max(4, int(os.getenv("VISION_STREAM_FAIL_RECONNECT", "40")))
# RTSP transport. TCP (the default) guarantees ordered delivery, which is
# exactly wrong on a lossy Wi-Fi link to the camera: a single dropped/
# retransmitted packet blocks every frame already buffered behind it, so
# the decoder stalls and then dumps a burst of frames the moment the
# retransmit lands — the "freeze, then jump" pattern. UDP drops only the
# affected frame instead of blocking the ones after it — worse per-frame
# artifacting, but no multi-second stall. Try VISION_RTSP_TRANSPORT=udp
# on a site with a flaky camera link; this is a .env change, no rebuild.
RTSP_TRANSPORT = os.getenv("VISION_RTSP_TRANSPORT", "tcp").strip().lower()
if RTSP_TRANSPORT not in ("tcp", "udp"):
    RTSP_TRANSPORT = "tcp"
# Extra decoded-frame slack to absorb short jitter without stalling. Raise
# this on a box with CPU/RAM to spare (adds a little latency, not cost) —
# see CAPTURE_DRAIN_FRESH_SECS, which still keeps the *display* at the
# live edge once a frame has decoded.
RTSP_BUFFER_FRAMES = max(1, int(os.getenv("VISION_RTSP_BUFFER_FRAMES", "3")))
# Removing `fflags;nobuffer|flags;low_delay` fixed the HEVC "Stream lost"
# loop (see _open_capture), but it also re-enables FFmpeg's default RTSP
# jitter buffering — the direct cause of a STEADY multi-second glass-to-
# glass delay (as opposed to the earlier freeze-then-jump stutter, which
# was TCP head-of-line blocking on packet loss). The two symptoms have
# different fixes and can both be present on the same flaky Wi-Fi link.
# Opt back into the low-latency flags here once STREAM_FAIL_RECONNECT's
# GOP tolerance is what actually keeps the stream up (verify with a VLC
# test against the raw RTSP URL first — if VLC itself shows several
# seconds of lag, the delay is inherent to the camera/network and no
# flag here will remove it).
RTSP_LOW_LATENCY = os.getenv("VISION_RTSP_LOW_LATENCY", "").strip() in ("1", "true", "True")
# Safety net for the failure mode behind "the monitor is stuck N minutes in
# the past while the backend reports no error": the live-edge drain in
# _read_latest_frame ALWAYS stops as soon as one grab() blocks, but if a
# backlog is being fed faster than CAPTURE_BUFFER_FLUSH grabs/read can clear
# it, every read exhausts its cap without ever finding that blocking grab —
# so the drain is running, just perpetually behind, and the gap only grows.
# This never trips on an ordinary Wi-Fi blip (that clears within a handful
# of reads); it trips only when the backlog is structurally not shrinking,
# and forces a hard reconnect — a fresh RTSP session starts at the CURRENT
# live position, which is a reliable way back to real time when nothing
# else indicates how deep the backlog actually is. 0 disables.
RTSP_DRAIN_STALL_LIMIT = max(0, int(os.getenv("VISION_RTSP_DRAIN_STALL_LIMIT", "40")))
# If the drift is measured in MINUTES and a full reconnect (which starts a
# brand-new RTSP session at the camera's current live position) doesn't fix
# it, the backlog isn't something RTSP_DRAIN_STALL_LIMIT can see or reset —
# it's sitting inside an FFmpeg-internal buffer that cv2.VideoCapture's
# wrapper never exposes to Python (OPENCV_FFMPEG_CAPTURE_OPTIONS and
# CAP_PROP_BUFFERSIZE have no guaranteed effect across OpenCV/FFmpeg build
# combinations). "ffmpeg" bypasses that wrapper: a persistent ffmpeg CLI
# subprocess decodes the RTSP stream and a background thread drains its
# stdout pipe as fast as the OS allows, keeping only the newest frame —
# there is no Python-side queue and the OS pipe itself (default 64 KB on
# Linux) is far too small to hold more than a fraction of one frame, so a
# slow consumer back-pressures the ffmpeg process almost immediately
# instead of a buffer growing unseen for minutes. See _FFmpegRawCapture.
RTSP_CAPTURE_BACKEND = os.getenv("VISION_RTSP_CAPTURE_BACKEND", "opencv").strip().lower()
if RTSP_CAPTURE_BACKEND not in ("opencv", "ffmpeg"):
    RTSP_CAPTURE_BACKEND = "opencv"


def _rtsp_ffmpeg_options() -> str:
    opts = f"rtsp_transport;{RTSP_TRANSPORT}|stimeout;5000000"
    if RTSP_LOW_LATENCY:
        opts += "|fflags;nobuffer|flags;low_delay|max_delay;500000"
    return opts
INFERENCE_MIN_INTERVAL = max(0.05, float(os.getenv("INFERENCE_MIN_INTERVAL", "0.10")))
CAMERA_INFER_STAGGER   = max(0.0, float(os.getenv("CAMERA_INFER_STAGGER", "0.05")))
# Throughput reporting. A saturation warning always prints (it means the feed is
# lagging); VISION_DEBUG_PERF=1 also prints the healthy rate for tuning.
PERF_REPORT_SECS = max(5.0, float(os.getenv("VISION_PERF_REPORT_SECS", "60")))
_DEBUG_PERF = os.getenv("VISION_DEBUG_PERF", "").strip() in ("1", "true", "True")

# Off by default — the ANPR pipeline otherwise only prints once a reading has
# already survived detection + OCR + the temporal vote, which gives zero
# visibility into WHY nothing ever got that far (no box found at all? boxes
# found but every crop unreadable? readable but never 3 consistent frames?).
# Set VISION_DEBUG_VEHICLE=1 to print every raw detection + OCR attempt per
# tick while diagnosing a camera/plate that "does nothing" on the monitor.
_DEBUG_VEHICLE = os.getenv("VISION_DEBUG_VEHICLE", "").strip() in ("1", "true", "True")

# Unknown-person crops are saved from the ORIGINAL full-resolution frame at high
# quality so they are clear enough to view AND to re-enroll the person later.
CAPTURE_JPEG_QUALITY  = 98
SNAPSHOT_JPEG_QUALITY = 88

ACCESS_LOG_MAX_WIDTH    = int(os.getenv("ACCESS_LOG_MAX_WIDTH", "1280"))
ACCESS_LOG_JPEG_QUALITY = int(os.getenv("ACCESS_LOG_JPEG_QUALITY", "88"))

# ── Event-clip recording (short MP4 per camera activity window) ───────────────
# One clip per camera time-window; every access-log row in that window links to
# it, so fragmented duplicate detections collapse into a single "event".
CLIP_ENABLED       = os.getenv("LOG_CLIP_ENABLED", "1").strip().lower() in ("1", "true", "yes")
CLIP_FPS           = max(1.0, float(os.getenv("LOG_CLIP_FPS", "4")))       # sampled frames/sec
CLIP_PREROLL_SECS  = max(0.0, float(os.getenv("LOG_CLIP_PREROLL", "2.0"))) # seconds kept before the trigger
CLIP_COOLDOWN_SECS = max(0.5, float(os.getenv("LOG_CLIP_COOLDOWN", "2.5")))# close this long after the last event
CLIP_MAX_SECS      = max(3.0, float(os.getenv("LOG_CLIP_MAX", "15.0")))    # hard cap on one clip
CLIP_RETENTION_DAYS = float(os.getenv("LOG_CLIP_RETENTION_DAYS", "14"))
_CLIP_MAX_FRAMES   = int(CLIP_FPS * CLIP_MAX_SECS)

# Resolved here rather than beside STREAM_IDLE_FPS because it needs CLIP_FPS.
_STREAM_IDLE_FPS = STREAM_IDLE_FPS if STREAM_IDLE_FPS > 0 else CLIP_FPS


def _note_stream_viewer(device_id: str, live: bool = False) -> None:
    """Record that someone just asked for this camera's video.

    Called from every endpoint that hands out frames. Cheap by design — this
    runs on the hot path of a client-paced feed, so it must stay dict writes.
    `live=True` is the kiosk path and is what lifts encode size/fps; a
    dashboard tile must not set it.
    """
    now = time.time()
    stream_viewers[device_id] = now
    if live:
        stream_viewers_live[device_id] = now


def _stream_encode_params(device_id: str, now: float) -> tuple[float, int, int]:
    """Seconds between JPEG encodes, max width, and JPEG quality for this camera.

    Highest current demand wins: live monitor > dashboard preview > idle.
    STREAM_IDLE_AFTER_SECS=0 restores always-on preview encoding (the previous
    always-on behaviour) without putting every camera on the kiosk bill.
    """
    if STREAM_IDLE_AFTER_SECS <= 0:
        return (1.0 / STREAM_TARGET_FPS, STREAM_MAX_WIDTH, STREAM_JPEG_QUALITY)
    last_live = stream_viewers_live.get(device_id, 0.0)
    if (now - last_live) <= STREAM_IDLE_AFTER_SECS:
        return (1.0 / STREAM_LIVE_FPS, STREAM_LIVE_MAX_WIDTH, STREAM_LIVE_JPEG_QUALITY)
    last = stream_viewers.get(device_id, 0.0)
    if (now - last) <= STREAM_IDLE_AFTER_SECS:
        return (1.0 / STREAM_TARGET_FPS, STREAM_MAX_WIDTH, STREAM_JPEG_QUALITY)
    return (1.0 / max(0.5, _STREAM_IDLE_FPS), STREAM_MAX_WIDTH, STREAM_JPEG_QUALITY)


def _etag_token(raw: str | None) -> str:
    """Strip RFC 7232 quoting / weak-validator prefix from If-None-Match."""
    if not raw:
        return ""
    t = raw.strip()
    if t.startswith("W/"):
        t = t[2:].strip()
    return t.strip('"')


# ── Fire / smoke detection ───────────────────────────────────────────────────
# Fire develops over seconds, so the detector runs FAR slower than the face
# pipeline — ~1 Hz is ample and keeps the model locks free. Alerts are
# additionally gated by fire_detection.confirm (k-of-n over a time window), so
# this interval only controls how often evidence is gathered.
FIRE_INFER_INTERVAL   = float(os.getenv("VISION_FIRE_INTERVAL", "1.0"))
# Min seconds between access_log rows for the same label on the same camera.
# Longer than the face debounce: an ongoing fire must not produce a row per tick.
FIRE_LOG_DEBOUNCE     = float(os.getenv("VISION_FIRE_LOG_DEBOUNCE", "60.0"))
FIRE_ALERT_DEBOUNCE   = float(os.getenv("VISION_FIRE_ALERT_DEBOUNCE", "120.0"))

# ── Vehicle / plate detection ────────────────────────────────────────────────
# A plate is stationary for at least a couple of seconds at a gate (unlike a
# fast walker), so this can run well under the face rate without missing
# anything — same reasoning as FIRE_INFER_INTERVAL above. Raised 0.5 -> 1.0:
# a YOLO detect + PaddleOCR read on CPU is genuinely heavy (comparable to the
# fire model's ~400-800ms/frame — see CLAUDE.md), and at 0.5s that duty cycle
# was competing hard enough for CPU with the live-monitor stream encoder to
# be felt as lag on weaker hardware. 1Hz still resolves a plate within the
# same handful-of-frames the aggregator needs (VISION_PLATE_MIN_CONSISTENT_
# FRAMES), it just costs ~1s more wall-clock, which a stationary vehicle at
# a gate always has.
VEHICLE_INFER_INTERVAL = float(os.getenv("VISION_PLATE_INTERVAL", "1.0"))
# How long a tracked vehicle's card keeps showing on the live monitor between
# authorization events (which are cooldown-gated and therefore NOT per-tick) —
# short enough that a vehicle that actually left frame disappears promptly,
# long enough to bridge normal detection gaps while it's still there.
VEHICLE_CARD_DECAY_SECS = float(os.getenv("VISION_PLATE_CARD_DECAY", "4.0"))

MISSING_CAPTURE_INTERVAL = float(os.getenv("MISSING_CAPTURE_INTERVAL", "1.5"))
PREVIEW_CAPTURE_INTERVAL = float(os.getenv("PREVIEW_CAPTURE_INTERVAL", "0.6"))
ENROLL_EVAL_INTERVAL     = float(os.getenv("ENROLL_EVAL_INTERVAL", "3.5"))
CAPTURE_BLUR_THRESHOLD   = float(os.getenv("CAPTURE_BLUR_THRESHOLD", "120.0"))
CAPTURE_MIN_ALIGNED_SHARPNESS = float(os.getenv("CAPTURE_MIN_ALIGNED_SHARPNESS", "130.0"))
CAPTURE_MIN_WIDTH        = 280
CAPTURE_ALIGNED_SIZE     = 256
CAPTURE_MIN_ENROLL_SCORE = float(os.getenv("CAPTURE_MIN_ENROLL_SCORE", "0.82"))
CAPTURE_MIN_DET_CONF     = float(os.getenv("CAPTURE_MIN_DET_CONF", "0.88"))
CAPTURE_MIN_BBOX_WIDTH   = int(os.getenv("CAPTURE_MIN_BBOX_WIDTH",   "72"))
CAPTURE_MIN_BBOX_HEIGHT  = int(os.getenv("CAPTURE_MIN_BBOX_HEIGHT",  "80"))
CAPTURE_MIN_FACE_AREA_RATIO = float(os.getenv("CAPTURE_MIN_FACE_AREA_RATIO", "0.12"))

# ── Evidence floor: what counts as "a person was here" ───────────────────────
# YUNET_SCORE_THRESHOLD decides what is a *candidate* detection; it is kept
# permissive so distant heads still get tracked. Writing a permanent record
# (access_logs row + snapshot + event clip + a high-severity alert) needs more
# evidence than that. Without this split, outdoor foliage/bark scoring ~0.5-0.7
# produced a steady stream of "Unknown person" rows and clips of an empty gate.
# These gates apply to the log/alert/clip/relay path only.
LOG_MIN_DET_CONF   = float(os.getenv("VISION_LOG_MIN_DET_CONF", "0.82"))
# Absolute floor on the detection's short side, in detection-space px. Kills
# specks without touching real distant faces (VISION_SMALL_FACE_SIDE refine
# handles those). Scale it with INFER_WIDTH/HEIGHT if you change the geometry.
LOG_MIN_FACE_PX    = int(os.getenv("VISION_LOG_MIN_FACE_PX", "20"))
# An UNKNOWN must be seen this many times on one position track before its first
# log. A recognized identity is its own evidence and is exempt. At ~6 Hz/camera
# two hits cost ~0.3 s — imperceptible for someone walking in, but a flickering
# false box on a branch never survives it. 1 disables the confirmation.
LOG_CONFIRM_FRAMES = max(1, int(os.getenv("VISION_LOG_CONFIRM_FRAMES", "2")))

# Access-log / alert dedup. Recognized people dedup by identity; unknown people
# dedup by position track (see _match_unknown_track) so distinct strangers are
# each logged instead of collapsing into one "Unknown" entry per window.
LOG_DEBOUNCE_SECS   = float(os.getenv("LOG_DEBOUNCE_SECS", "15"))
ALERT_DEBOUNCE_SECS = float(os.getenv("ALERT_DEBOUNCE_SECS", "60"))
# Association radius for unknown tracks, as a multiple of the face box size.
# Larger follows a moving person better but risks merging two nearby strangers.
UNKNOWN_TRACK_REACH = float(os.getenv("UNKNOWN_TRACK_REACH", "1.2"))

# ── Multi-pose enrolment (Phase 1 — guided webcam wizard) ─────────────────────
ENROLL_SESSION_TTL      = float(os.getenv("VISION_ENROLL_SESSION_TTL", "300"))
# Centre alone is a valid enrolment — it is the identity anchor, and the extra
# pose bins only widen the gallery. Raise this to force a fuller sweep.
ENROLL_MIN_BINS         = max(1, int(os.getenv("VISION_ENROLL_MIN_BINS", "1")))
ENROLL_MAX_SESSIONS     = 24                       # bound in-memory session count
ENROLL_FRAME_MIN_INTERVAL = 0.30                   # ≤~3 /frame calls per second per session
# /frame evaluation runs under FACE_MODEL_LOCK; the wizard aborts its upload at
# ~10 s, so anything slower than this is worth a log line, and past the timeout
# the request is failed rather than left to hold a thread the client already gave up on.
ENROLL_FRAME_SLOW_SECS    = float(os.getenv("VISION_ENROLL_FRAME_SLOW_SECS", "1.5"))
ENROLL_FRAME_TIMEOUT_SECS = float(os.getenv("VISION_ENROLL_FRAME_TIMEOUT_SECS", "20"))
# Per-shot quality floor for the wizard (a turned/tilted pose scores a touch
# lower than a dead-frontal one, so keep this at/below the queue's bar).
ENROLL_WIZARD_MIN_SCORE = float(os.getenv("VISION_ENROLL_WIZARD_MIN_SCORE", str(CAPTURE_MIN_ENROLL_SCORE)))
# Turned/tilted wizard poses drop YuNet's detection confidence a little; allow a
# touch lower than the frontal queue's 0.88 (the pose+score gates still apply).
ENROLL_WIZARD_MIN_DET_CONF = float(os.getenv("VISION_ENROLL_WIZARD_MIN_DET_CONF", "0.80"))
# Looser pose-bin thresholds for the wizard ONLY (an eye-level webcam can't tilt
# far, so up/down/diagonals need a lower bar than the gate's global thresholds).
# These do NOT affect gate/Phase-2 binning (which uses core.pose defaults).
# Kept as fallbacks for telemetry / legacy clients; acceptance uses ENROLL_POSE_SPECS.
ENROLL_YAW_CENTER_MAX   = float(os.getenv("VISION_ENROLL_YAW_CENTER_MAX",   "0.12"))
# Keep in step with VISION_ENROLL_YAW_TURN_EASY below — this one only labels the
# echoed `detected_bin`, but a lower value made that telemetry claim "left" for
# poses the acceptance window rejects.
ENROLL_YAW_TURN_MIN     = float(os.getenv("VISION_ENROLL_YAW_TURN_MIN",     "0.18"))
ENROLL_PITCH_CENTER_MAX = float(os.getenv("VISION_ENROLL_PITCH_CENTER_MAX", "0.16"))
ENROLL_PITCH_TILT_MIN   = float(os.getenv("VISION_ENROLL_PITCH_TILT_MIN",   "0.035"))
# Steep chin-up poses drop YuNet confidence; allow a touch lower for up* bins only.
ENROLL_WIZARD_UP_MIN_DET_CONF = float(os.getenv("VISION_ENROLL_WIZARD_UP_MIN_DET_CONF", "0.55"))
# Hard poses (up/diagonals) score lower — keep floors reachable so capture stays smooth.
ENROLL_WIZARD_UP_MIN_SCORE = float(os.getenv(
    "VISION_ENROLL_WIZARD_UP_MIN_SCORE", str(max(0.66, ENROLL_WIZARD_MIN_SCORE - 0.16))))
# Wizard sharpness: above photo-queue junk, but not so high that auto-capture stalls.
ENROLL_WIZARD_MIN_SHARPNESS = float(os.getenv("VISION_ENROLL_WIZARD_MIN_SHARPNESS", "105"))
# Chin-up / diagonal crops are softer; a 105 floor stalled those bins on phones.
ENROLL_WIZARD_UP_MIN_SHARPNESS = float(os.getenv("VISION_ENROLL_WIZARD_UP_MIN_SHARPNESS", "88"))
# Max edge length before /enroll/frame downscales (client sends aspect-correct
# 960×540; 960 == this cap so it passes through un-resized). A safety net only.
ENROLL_FRAME_MAX_EDGE = int(os.getenv("VISION_ENROLL_FRAME_MAX_EDGE", "960"))
# Sequential Face-ID-style order: centre, yaw, pitch, then the four corners.
# Corner bins stay in the wizard for gallery coverage, but they accept a
# small turn + chin move (see ENROLL_DIAG_CLOSE_AFTER / yaw slack) so they
# do not exhaust people the way a steep combined tilt used to.
ENROLL_TARGET_ORDER = [
    "center", "left", "right", "up", "down",
    "up-left", "up-right", "down-left", "down-right",
]


def _enroll_pose_specs() -> dict[str, dict[str, float]]:
    """Per-bin acceptance windows on (yaw_ratio, pitch_ratio) for the wizard.

    yaw: + = person's left; pitch: + = looking down, − = looking up.
    Independent of gate Phase-2 thresholds in core.pose.
    """
    yc = ENROLL_YAW_CENTER_MAX
    pc = ENROLL_PITCH_CENTER_MAX
    # Eye-level webcams barely reach pitch — keep tilt floors tiny and yaw loose.
    pt_up = float(os.getenv("VISION_ENROLL_PITCH_UP_MIN", "0.0"))
    pt_dn = float(os.getenv("VISION_ENROLL_PITCH_DOWN_MIN", "0.02"))
    yaw_card_loose = float(os.getenv("VISION_ENROLL_YAW_CARD_LOOSE", "0.28"))
    pitch_card_loose = float(os.getenv("VISION_ENROLL_PITCH_CARD_LOOSE", "0.28"))
    # Yaw floor for left/right. This MUST clear the centre window (yc) with a
    # dead-band, or the two bins overlap. yaw_ratio ~= 0.5*sin(head_yaw), so the
    # old 0.07 floor was only ~8 degrees — inside the noise of a face looking
    # straight ahead (the nose rarely sits exactly between the eyes, and an
    # off-axis webcam biases it further). At that floor "turn left" fired while
    # the subject was still centred, and the left/right bins filled with frontal
    # crops. 0.18 ~= 21 degrees: a deliberate turn, still easier than the gate's
    # global 0.20 (core.pose.YAW_TURN_MIN).
    yt_easy = float(os.getenv("VISION_ENROLL_YAW_TURN_EASY", "0.18"))
    # Diagonals carry most of their signal on the pitch axis, so their yaw floor
    # sits below the cardinals' — but not at ~0, or "up-left" accepts a plain
    # "up" and the two bins store the same pose twice.
    yd = float(os.getenv("VISION_ENROLL_YAW_DIAG_MIN", "0.06"))
    pd_up = float(os.getenv("VISION_ENROLL_PITCH_DIAG_UP_MIN", "0.0"))
    pd_dn = float(os.getenv("VISION_ENROLL_PITCH_DIAG_DOWN_MIN", "0.008"))
    hi = 2.0  # open-ended outer bound
    return {
        "center":     {"yaw_min": -yc, "yaw_max": yc, "pitch_min": -pc, "pitch_max": pc},
        "left":       {"yaw_min": yt_easy, "yaw_max": hi, "pitch_min": -pitch_card_loose, "pitch_max": pitch_card_loose},
        "right":      {"yaw_min": -hi, "yaw_max": -yt_easy, "pitch_min": -pitch_card_loose, "pitch_max": pitch_card_loose},
        "up":         {"yaw_min": -yaw_card_loose, "yaw_max": yaw_card_loose, "pitch_min": -hi, "pitch_max": -pt_up},
        "down":       {"yaw_min": -yaw_card_loose, "yaw_max": yaw_card_loose, "pitch_min": pt_dn, "pitch_max": hi},
        "up-left":    {"yaw_min": yd, "yaw_max": hi, "pitch_min": -hi, "pitch_max": -pd_up},
        "up-right":   {"yaw_min": -hi, "yaw_max": -yd, "pitch_min": -hi, "pitch_max": -pd_up},
        "down-left":  {"yaw_min": yd, "yaw_max": hi, "pitch_min": pd_dn, "pitch_max": hi},
        "down-right": {"yaw_min": -hi, "yaw_max": -yd, "pitch_min": pd_dn, "pitch_max": hi},
    }


ENROLL_POSE_SPECS = _enroll_pose_specs()

# Pitch bins are RELATIVE to the session's accepted centre shot, not absolute.
# The absolute up/down bounds above assume the camera is at eye level: a resting
# face already reads pitch_ratio ~ +0.05..+0.15 (nose tip sits below the eye-mouth
# midpoint), so "up" (<= -0.01) needed a steep tilt that YuNet's coarse 5-point
# regression under-reports — while a phone held below the face passed the same
# bound without moving at all and stored a duplicate of centre. Once the centre
# shot exists, an up*/down* bin is "moved at least this far from YOUR resting
# pitch", which is camera-position invariant and a genuinely different pose.
# Yaw stays absolute (left/right capture fine as-is).
# YuNet's 5-point pitch barely moves on a real chin-up (it under-reports vs
# MediaPipe and vs what a person sees in the preview). 0.06 / 0.045 made
# up / up-left / up-right skippable on webcams and phones alike.
ENROLL_PITCH_REL_MIN      = float(os.getenv("VISION_ENROLL_PITCH_REL_MIN", "0.028"))
ENROLL_PITCH_REL_DIAG_MIN = float(os.getenv("VISION_ENROLL_PITCH_REL_DIAG_MIN", "0.012"))
# Extra YuNet slack on the hard edge of up*/down* (pitch) and diagonals (yaw).
ENROLL_PITCH_UP_SLACK     = float(os.getenv("VISION_ENROLL_PITCH_UP_SLACK", "0.04"))
ENROLL_YAW_DIAG_SLACK     = float(os.getenv("VISION_ENROLL_YAW_DIAG_SLACK", "0.06"))
# After this many wrong_pose misses, accept a directionally-correct tilt even
# if YuNet's 5-point pitch never crossed the relative floor.
ENROLL_UP_CLOSE_AFTER     = int(os.getenv("VISION_ENROLL_UP_CLOSE_AFTER", "1"))
# Corners: accept the first shot that is on the right side (turn + chin), so
# people are not asked to hold a steep combined pose.
ENROLL_DIAG_CLOSE_AFTER   = int(os.getenv("VISION_ENROLL_DIAG_CLOSE_AFTER", "0"))


def _effective_enroll_spec(label: str, center_pose: dict | None) -> dict[str, float] | None:
    """The acceptance window for `label`, with pitch re-based on the centre shot.

    center_pose is {"yaw_ratio", "pitch_ratio"} from the session's accepted centre
    (or None before it exists / for sweep mode, in which case the absolute window
    applies unchanged). Served to the client the same way, so both sides arm on
    the same numbers.
    """
    spec = ENROLL_POSE_SPECS.get(label)
    if spec is None:
        return None
    spec = dict(spec)
    if center_pose is None:
        return spec
    cp = float(center_pose.get("pitch_ratio", 0.0))
    rel = ENROLL_PITCH_REL_DIAG_MIN if "-" in label else ENROLL_PITCH_REL_MIN
    if label.startswith("up"):
        spec["pitch_max"] = cp - rel
    elif label.startswith("down"):
        spec["pitch_min"] = cp + rel
    return spec


def _session_center_pose(session: dict | None) -> dict | None:
    """Ratios of the session's accepted centre shot, or None."""
    if not session:
        return None
    shot = session["shots"].get(("center", "center"))
    if not shot or "pitch_ratio" not in shot:
        return None
    return {"yaw_ratio": float(shot["yaw_ratio"]), "pitch_ratio": float(shot["pitch_ratio"])}


def _ratios_match_enroll_bin(yaw: float, pitch: float, label: str,
                             center_pose: dict | None = None,
                             extra_yaw_slack: float = 0.0,
                             extra_pitch_slack: float = 0.0) -> bool:
    spec = _effective_enroll_spec(label, center_pose)
    if spec is None:
        return False
    # YuNet under-reports chin-up vs the live coach; a hair of slack on those
    # hard edges is what lets auto-capture land instead of looping Skip.
    yaw_sl = (ENROLL_YAW_DIAG_SLACK if "-" in label else 0.0) + extra_yaw_slack
    pitch_sl = (
        ENROLL_PITCH_UP_SLACK
        if label.startswith("up") or label.startswith("down")
        else 0.0
    ) + extra_pitch_slack
    return (spec["yaw_min"] - yaw_sl <= yaw <= spec["yaw_max"] + yaw_sl
            and spec["pitch_min"] - pitch_sl <= pitch <= spec["pitch_max"] + pitch_sl)


def _tilt_pose_close_enough(yaw: float, pitch: float, label: str,
                            center_pose: dict | None) -> bool:
    """Head moved the right way — even if short of the numeric floor.

    Corners only need a small turn on the correct side plus a chin that moved
    up or down from rest. Cardinal up/down keep a slightly firmer pitch check.
    """
    if not (label.startswith("up") or label.startswith("down")):
        return False
    spec = _effective_enroll_spec(label, center_pose)
    if spec is None:
        return False
    cp = float((center_pose or {}).get("pitch_ratio", 0.0))
    if "-" in label:
        if "left" in label and yaw < 0.02:
            return False
        if "right" in label and yaw > -0.02:
            return False
        if label.startswith("up"):
            return pitch <= (cp - 0.004 if center_pose else 0.08)
        return pitch >= (cp + 0.004 if center_pose else -0.02)
    yaw_sl = 0.08
    if not (spec["yaw_min"] - yaw_sl <= yaw <= spec["yaw_max"] + yaw_sl):
        return False
    if label.startswith("up"):
        if center_pose is None:
            return pitch <= 0.05
        return pitch <= cp - 0.006
    if center_pose is None:
        return pitch >= 0.0
    return pitch >= cp + 0.006


def _enroll_reject_code(msg: str) -> str:
    m = (msg or "").lower()
    if "blurry" in m or "sharpness" in m:
        return "too_blurry"
    if "no face" in m:
        return "no_face"
    if "multiple" in m:
        return "multiple_faces"
    if "confidence" in m:
        return "low_confidence"
    if "closer" in m or "eye" in m:
        return "too_small"
    if "align" in m:
        return "align_failed"
    if "center your face" in m or "oval" in m:
        return "center_face"
    if "hold still" in m:
        return "hold_still"
    if "turn" in m or "tilt" in m or "pose" in m or "chin" in m or "level" in m:
        return "wrong_pose"
    return "rejected"

# ── Passive self-augmentation (Phase 2 — OFF by default) ──────────────────────
# Grows a known person's gallery from the real gate feed. Every capture is gated
# hard (score+margin+conflict+pose-novelty+cooldown) and, in the default `review`
# mode, lands in a holding area that DOES NOT affect matching until an admin
# approves it in the per-employee gallery. With AUGMENT_ENABLED=0 none of this
# runs and the system behaves exactly as before.
AUGMENT_ENABLED       = os.getenv("VISION_AUGMENT_ENABLED", "0").strip().lower() in ("1", "true", "yes")
AUGMENT_MODE          = os.getenv("VISION_AUGMENT_MODE", "review").strip().lower()   # review | auto
AUGMENT_MIN_SCORE     = float(os.getenv("VISION_AUGMENT_MIN_SCORE", "0.62"))         # ≫ 0.40 door
AUGMENT_MIN_MARGIN    = float(os.getenv("VISION_AUGMENT_MIN_MARGIN", "0.12"))        # ≫ 0.05 match margin
AUGMENT_CONFLICT_GAP  = float(os.getenv("VISION_AUGMENT_CONFLICT_GAP", "0.06"))
AUGMENT_MAX_PER_BIN   = max(1, int(os.getenv("VISION_AUGMENT_MAX_PER_BIN", "2")))
AUGMENT_COOLDOWN      = float(os.getenv("VISION_AUGMENT_COOLDOWN", "20"))
AUGMENT_DAILY_MAX     = max(1, int(os.getenv("VISION_AUGMENT_DAILY_MAX", "8")))

# Holding area for pending gate-augmentation captures (review mode). Kept OUTSIDE
# embeddings/ so the recognizer never loads them — a pending capture can never
# open the door. Approving moves the triple into embeddings/ + faces/.
AUGMENT_DIR = CAPTURED_FACES_DIR / "augment"
AUGMENT_DIR.mkdir(exist_ok=True)


# ── Guided-enrolment session store (Phase 1) ──────────────────────────────────
# Short-lived in-memory sessions accumulate one accepted embedding per pose bin
# so the wizard can guide the user and give per-shot feedback; the conflict check
# runs once on the whole set at commit. Sessions hold at most 9 tiny crops.
_enroll_sessions: dict[str, dict] = {}
_enroll_sessions_lock = threading.Lock()


def _bin_from_label(label: str) -> tuple[str, str] | None:
    """Map a pose-bin label ("center","up","down-left",…) back to (yaw, pitch)."""
    label = (label or "").strip().lower()
    for yb, pb in all_bins(True):
        if bin_label(yb, pb) == label:
            return (yb, pb)
    return None


def _prune_enroll_sessions(now: float) -> None:
    """Drop expired sessions (prune-on-access — no background thread needed)."""
    removed = False
    with _enroll_sessions_lock:
        stale = [sid for sid, s in _enroll_sessions.items()
                 if (now - s["last_seen"]) > ENROLL_SESSION_TTL]
        for sid in stale:
            _enroll_sessions.pop(sid, None)
            removed = True
    if removed:
        _maybe_resume_local_cameras_after_enroll()


def _enroll_session_view(session: dict) -> list[str]:
    """Sorted list of captured bin labels for UI progress."""
    return [bin_label(*b) for b in session["shots"].keys()]


def _safe_component(s: str) -> bool:
    """Reject path traversal in a name/stem URL component."""
    return bool(s) and ".." not in s and "/" not in s and "\\" not in s


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ── Augmentation holding area (Phase 2 — review mode) ─────────────────────────
# A captured augmentation is NEVER written straight into the live store. It lands
# here, keyed by a shared stem, and does not affect matching until an admin
# approves it (moving the triple into embeddings/ + faces/).

def _augment_person_dir(safe_name: str) -> Path:
    return AUGMENT_DIR / safe_name


def _augment_meta_path(npy: Path) -> Path:
    return npy.with_name(npy.stem + ".meta.json")


def _write_augment_capture(
    safe_name: str, embedding: np.ndarray, display256: np.ndarray,
    pose, score: float, camera: str, match_conf: float,
) -> str:
    """Persist one pending gate-augmentation triple (.npy + .jpg + .meta.json)."""
    d = _augment_person_dir(safe_name)
    d.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    np.save(str(d / f"{stem}.npy"), embedding.astype(np.float32))
    meta = {
        "yaw_bin":   pose.yaw_bin,
        "pitch_bin": pose.pitch_bin,
        "score":     round(float(score), 4),
        "source":    "gate_augment",
        "camera":    camera,
        "yaw_deg":   round(float(pose.yaw_deg), 1),
        "pitch_deg": round(float(pose.pitch_deg), 1),
        "match_confidence": round(float(match_conf), 4),
        "ts":        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    (d / f"{stem}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    disk_io.submit(
        cv2.imwrite, str(d / f"{stem}.jpg"), display256,
        [cv2.IMWRITE_JPEG_QUALITY, 92],
    )
    return stem


def _list_augmentations(safe_name: str) -> list[dict]:
    d = _augment_person_dir(safe_name)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for npy in d.glob("*.npy"):
        meta = _read_json(_augment_meta_path(npy))
        stem = npy.stem
        yb = meta.get("yaw_bin", "center")
        pb = meta.get("pitch_bin", "center")
        try:
            mtime = npy.stat().st_mtime
        except OSError:
            mtime = 0.0
        out.append({
            "stem":      stem,
            "thumb_url": f"/api/faces/{safe_name}/augmentations/{stem}/thumb",
            "source":    meta.get("source", "gate_augment"),
            "yaw_bin":   yb,
            "pitch_bin": pb,
            "bin":       bin_label(yb, pb),
            "score":     meta.get("score"),
            "match_confidence": meta.get("match_confidence"),
            "camera":    meta.get("camera", ""),
            "date":      meta.get("ts", ""),
            "mtime":     mtime,
        })
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def _augment_bin_pending(safe_name: str, pose_bin: tuple[str, str]) -> int:
    """How many pending holding-area captures already target this bin (so Phase 2
    doesn't flood the review queue with the same bin before approval)."""
    try:
        return sum(1 for a in _list_augmentations(safe_name)
                   if (a["yaw_bin"], a["pitch_bin"]) == pose_bin)
    except Exception:
        return 0


def _augment_triple_paths(safe_name: str, stem: str) -> tuple[Path, Path, Path]:
    d = _augment_person_dir(safe_name)
    npy = d / f"{stem}.npy"
    return npy, _augment_meta_path(npy), d / f"{stem}.jpg"


def _approve_augment(safe_name: str, stem: str) -> tuple[bool, str]:
    """Move a pending capture into the live store (cheap — no re-embed)."""
    npy, meta_p, jpg = _augment_triple_paths(safe_name, stem)
    if not npy.exists():
        return False, "Pending capture not found."
    if state.face_recognizer is None:
        return False, "Recognizer not ready."
    meta = _read_json(meta_p)
    try:
        emb = np.load(str(npy))
    except Exception as e:
        return False, f"Could not load embedding: {e}"
    crop = cv2.imread(str(jpg)) if jpg.is_file() else None
    pose_bin = (meta.get("yaw_bin", "center"), meta.get("pitch_bin", "center"))
    state.face_recognizer.add_embedding(
        safe_name, emb, pose_bin=pose_bin, score=meta.get("score"),
        source="gate_augment", camera=meta.get("camera", ""),
        display_crop=crop, yaw_deg=meta.get("yaw_deg"), pitch_deg=meta.get("pitch_deg"),
        stem=stem,
    )
    for p in (npy, meta_p, jpg):
        p.unlink(missing_ok=True)
    return True, "Augmentation approved."


def _reject_augment(safe_name: str, stem: str) -> bool:
    npy, meta_p, jpg = _augment_triple_paths(safe_name, stem)
    existed = npy.exists()
    for p in (npy, meta_p, jpg):
        p.unlink(missing_ok=True)
    return existed


def _match_unknown_track(bbox: list, tracks: list[dict], now: float) -> dict:
    """
    Associate an unknown-face detection with a recent position track, or start a
    new one. Unknown faces all carry the name "Unknown", so keying the log
    debounce on the name collapses every distinct stranger into a single entry
    per window. Tracking them by position instead lets each person who passes be
    logged once per LOG_DEBOUNCE_SECS while a single lingering person is deduped.
    Stale tracks (unseen for a full debounce window) are pruned in place so the
    list can't grow unbounded.
    """
    cx = bbox[0] + bbox[2] / 2.0
    cy = bbox[1] + bbox[3] / 2.0
    reach = UNKNOWN_TRACK_REACH * max(bbox[2], bbox[3], 1)
    tracks[:] = [t for t in tracks if (now - t["last_seen"]) <= LOG_DEBOUNCE_SECS]
    best, best_d = None, reach
    for t in tracks:
        d = ((t["cx"] - cx) ** 2 + (t["cy"] - cy) ** 2) ** 0.5
        if d <= best_d:
            best, best_d = t, d
    if best is None:
        best = {"cx": cx, "cy": cy, "last_seen": now,
                "last_log": 0.0, "last_alert": 0.0, "hits": 1}
        tracks.append(best)
    else:
        best["cx"], best["cy"], best["last_seen"] = cx, cy, now
        best["hits"] = best.get("hits", 0) + 1
    return best


# Serialize inference across cameras so two RTSP streams don't pile up on CPU.
_infer_slot_lock = threading.Lock()
_last_global_infer_ts = 0.0

def _enroll_meta_path(jpg_path: Path) -> Path:
    return jpg_path.with_name(jpg_path.stem + ".meta.json")


def _write_enroll_meta(
    jpg_path: Path,
    score: float,
    camera: str = "",
    sharpness: float = 0.0,
    det_conf: float = 0.0,
) -> None:
    """Sidecar for an unknown-face capture (score/quality, for diagnostics)."""
    meta = {
        "score":      round(score, 4),
        "sharpness":  round(sharpness, 1),
        "det_conf":   round(det_conf, 4),
        "camera":     camera,
        "timestamp":  time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
    }
    _enroll_meta_path(jpg_path).write_text(json.dumps(meta), encoding="utf-8")


# Face-quality gate for automatic unknown-face capture (feeds the live
# monitor's "Unknown person" card — see _save_aligned_face). A captured crop
# is only kept when the face is clear, frontal and well-framed — i.e. good
# enough that the recognizer would reliably match it later, should an admin
# ever enrol from it manually via Employees ▸ Enroll (camera tab). Values are
# ratios relative to the inter-eye distance (scale-invariant) unless noted.
FACE_MIN_DET_CONF   = float(os.getenv("FACE_MIN_DET_CONF",   "0.88"))
FACE_MIN_EYE_DIST   = float(os.getenv("FACE_MIN_EYE_DIST",   "45"))
FACE_MAX_YAW_RATIO  = float(os.getenv("FACE_MAX_YAW_RATIO",  "0.26"))
FACE_MAX_ROLL_RATIO = float(os.getenv("FACE_MAX_ROLL_RATIO", "0.24"))

# Bounding-box overlay colours (BGR) keyed by access state.
BOX_COLORS = {
    "authorized":   (80, 200, 80),    # green
    "unauthorized": (0, 170, 240),    # amber
    "missing":      (60, 60, 230),    # red
    # Fire mode reuses the same overlay path; distinct hues so an operator can
    # tell flame from smoke at a glance on the kiosk.
    "fire":         (40, 90, 255),    # orange-red
    "smoke":        (200, 200, 200),  # light grey
}

# device_id of the primary/default camera (used for legacy stream alias).
PRIMARY_DEVICE_ID: str = "CAM-01"


def _save_access_snapshot(frame: np.ndarray, astate: str, frame_id: int) -> str:
    """Queue a full-frame snapshot write — returns the filename immediately."""
    h, w = frame.shape[:2]
    disp = frame
    if w > ACCESS_LOG_MAX_WIDTH:
        disp = cv2.resize(frame, (ACCESS_LOG_MAX_WIDTH, int(h * ACCESS_LOG_MAX_WIDTH / w)))
    ts_str = time.strftime("%Y%m%d_%H%M%S")
    fn = f"snapshot_{astate}_{ts_str}_{int(frame_id) % 10000:04d}.jpg"
    path = str(CAPTURED_FACES_DIR / fn)
    disk_io.submit(
        cv2.imwrite, path, disp.copy(),
        [cv2.IMWRITE_JPEG_QUALITY, ACCESS_LOG_JPEG_QUALITY],
    )
    return fn


def _save_unknown_crop(orig: np.ndarray, bbox, sx: float, sy: float, frame_id: int) -> str:
    """Tight face crop for enrolling an unknown person later."""
    x, y, w, h = [float(v) for v in bbox[:4]]
    cx = (x + w / 2) * sx
    cy = (y + h / 2) * sy
    ow = w * sx
    oh = h * sy
    orig_h, orig_w = orig.shape[:2]
    side = max(ow, oh) * 1.8
    x1 = int(max(0, cx - side / 2))
    y1 = int(max(0, cy - side / 2))
    x2 = int(min(orig_w, cx + side / 2))
    y2 = int(min(orig_h, cy + side / 2))
    if x2 <= x1 or y2 <= y1:
        return ""
    crop = orig[y1:y2, x1:x2]
    if crop.shape[1] < CAPTURE_MIN_WIDTH:
        scale = CAPTURE_MIN_WIDTH / crop.shape[1]
        crop = cv2.resize(
            crop,
            (int(crop.shape[1] * scale), int(crop.shape[0] * scale)),
            interpolation=cv2.INTER_CUBIC,
        )
    ts_str = time.strftime("%Y%m%d_%H%M%S")
    fn = f"unknown_{ts_str}_{int(frame_id) % 10000:04d}.jpg"
    cv2.imwrite(
        str(CAPTURED_FACES_DIR / fn), crop,
        [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY],
    )
    return fn


def enroll_crop_from_snapshot(snapshot_fn: str) -> str:
    """Map a snapshot filename to its companion unknown-person enrolment crop."""
    if snapshot_fn.startswith("snapshot_unknown_"):
        return "unknown_" + snapshot_fn[len("snapshot_unknown_"):]
    return snapshot_fn


def _sharpness(img: np.ndarray) -> float:
    """Variance of the Laplacian — a cheap focus/blur metric (higher = sharper)."""
    if img is None or img.size == 0:
        return 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _face_is_frontal(face) -> bool:
    """True when the face is roughly frontal and large enough for the enrolment
    queue. Geometry (yaw/roll/size/plausibility) comes from the shared
    core.pose.estimate_pose so there is one pose definition in the codebase, but
    the thresholds stay the queue's own FACE_MAX_* — deliberately NOT the
    estimator's stricter center bin, which would reject the pitched-down gate
    faces we still want to capture. Pitch is intentionally not gated here."""
    lm = getattr(face, "landmarks", None)
    if not lm or len(lm) < 5:
        return False
    try:
        pose = estimate_pose(lm, None)   # frame_wh=None → skip solvePnP (cheap)
    except Exception:
        return False
    if not pose.ok:
        return False                                   # implausible geometry
    if pose.eye_dist < FACE_MIN_EYE_DIST:
        return False                                   # too small / far away
    if abs(pose.yaw_ratio) > FACE_MAX_YAW_RATIO:
        return False                                   # head turned left/right
    if abs(pose.roll_ratio) > FACE_MAX_ROLL_RATIO:
        return False                                   # head tilted (roll)
    return True


def _detection_is_credible(face) -> bool:
    """Is this detection solid enough to act on at all (log/alert/clip/relay)?

    Deliberately weaker than `_face_quality_ok` — that one asks "is this good
    enough to ENROL from" (sharp, frontal, large). This one only asks "is there
    really a person here", so a blurry face in profile still logs. It exists
    because YuNet's own threshold has to stay low for distant heads, which lets
    high-texture background (foliage, bark, railings) through as ~0.5-0.7
    boxes; those must never reach the operator's timeline.
    """
    if getattr(face, "detection_confidence", 1.0) < LOG_MIN_DET_CONF:
        return False
    bbox = getattr(face, "bbox", None)
    if not bbox or len(bbox) < 4:
        return False
    if min(float(bbox[2]), float(bbox[3])) < LOG_MIN_FACE_PX:
        return False
    return True


def _face_quality_ok(face, crop, min_det_conf: float | None = None) -> bool:
    """Gate for the enrolment queue: clear (sharp), frontal, confidently detected."""
    det_floor = min_det_conf if min_det_conf is not None else FACE_MIN_DET_CONF
    if getattr(face, "detection_confidence", 1.0) < det_floor:
        return False
    if not _face_is_frontal(face):
        return False
    if not _bbox_size_ok(face):
        return False
    if _sharpness(crop) < CAPTURE_BLUR_THRESHOLD:
        return False
    return True


def _passes_registration_quality(
    face,
    crop: np.ndarray,
    aligned: np.ndarray,
    score: float,
    sx: float,
    sy: float,
) -> bool:
    """Composite gate — score alone is not enough; image must be sharp and frontal."""
    if score < CAPTURE_MIN_ENROLL_SCORE:
        return False
    if not _face_quality_ok(face, crop, min_det_conf=CAPTURE_MIN_DET_CONF):
        return False
    if not _face_fills_crop(face, crop, sx, sy):
        return False
    aligned_sharp = _sharpness(aligned)
    if aligned_sharp < CAPTURE_MIN_ALIGNED_SHARPNESS:
        return False
    return True


def _effective_infer_interval() -> float:
    """Scale per-camera inference spacing by the count of cameras actually
    contending for the face path's inference slot.

    Counts only cameras with face_enabled=True — a camera running fire-only,
    vehicle-only, or nothing at all never reaches this interval (the fire
    branch `continue`s before it, and the face path itself is skipped
    entirely when face_enabled is off, in `_inference_loop`), so including
    them here would throttle every face camera to make room for cameras that
    aren't competing for this budget at all. This is exactly the CPU saving
    per-camera capability flags are for: two cameras, one on face and one on
    fire, now run the face camera at its full single-camera rate instead of
    being halved for a neighbour it never shares this slot with.
    """
    n = sum(1 for w in camera_workers if getattr(w, "_face_enabled", True))
    n = max(1, n)
    return INFERENCE_MIN_INTERVAL * n


def _effective_fire_interval() -> float:
    """Same idea as `_effective_infer_interval`, for the fire/smoke path.

    Unlike face, this scaling did NOT exist before — every fire-enabled
    camera ticked at a flat `FIRE_INFER_INTERVAL` (1s) regardless of how
    many other cameras also had fire enabled, and every tick briefly holds
    the shared `YOLO_MODEL_LOCK` for a YOLO11s pass that costs 400-800ms on
    CPU — ~15-25ms on GPU, which is why this scaling matters far less after
    the GPU migration, but it is kept because the lock is still shared with
    the plate detector and the CPU fallback path still exists. Two fire
    cameras already
    demand up to ~160% of one lock's capacity; three or four turn the lock
    into a permanent queue that starves every OTHER camera's face/fire/
    vehicle tick too, which reads as "the whole backend got slow/stuck"
    exactly when a site scales up cameras and capabilities, not just when
    one camera misbehaves. Scaling the interval by the fire-enabled count
    keeps total fire CPU/lock demand roughly constant as more fire cameras
    are added, the same trade-off face already makes.
    """
    n = sum(1 for w in camera_workers if getattr(w, "_fire_enabled", False))
    n = max(1, n)
    return FIRE_INFER_INTERVAL * n


def _effective_vehicle_interval() -> float:
    """Same idea as `_effective_fire_interval`, for the vehicle/ANPR path
    (YOLO plate detector under `YOLO_MODEL_LOCK`, PaddleOCR under
    `OCR_MODEL_LOCK`)."""
    n = sum(1 for w in camera_workers if getattr(w, "_vehicle_enabled", False))
    n = max(1, n)
    return VEHICLE_INFER_INTERVAL * n


def _effective_lifter_interval() -> float:
    """Same idea as `_effective_vehicle_interval`, for the lifter tag-number
    (YOLO+OCR) channel — the FIFTH detector added to the capability grid,
    and CLAUDE.md is explicit that skipping this scaling reproduces the
    exact fire/vehicle CPU-stall bug once more than one lifter-enabled
    camera is running: every lifter-enabled camera would otherwise tick its
    YOLO pass at a flat `LIFTER_INFER_INTERVAL` regardless of how many other
    cameras also share `YOLO_MODEL_LOCK`/`OCR_MODEL_LOCK`. The QR channel
    (lifter_detection/qr.py) is NOT throttled by this — it is plain OpenCV,
    no model lock, cheap enough to run every tick regardless of camera
    count, mirroring how the vehicle path's registry fast-check runs
    unthrottled too."""
    n = sum(1 for w in camera_workers if getattr(w, "_lifter_enabled", False))
    n = max(1, n)
    return LIFTER_INFER_INTERVAL * n


def _acquire_global_infer_slot() -> bool:
    """Stagger inference across cameras so two streams don't stampede the CPU."""
    global _last_global_infer_ts
    with _infer_slot_lock:
        now = time.time()
        if (now - _last_global_infer_ts) < CAMERA_INFER_STAGGER:
            return False
        _last_global_infer_ts = now
        return True


def _bbox_size_ok(face) -> bool:
    """Reject tiny / far-away detections that produce unusable enrolment crops."""
    try:
        bbox = face.bbox
        if not bbox or len(bbox) < 4:
            return False
        _, _, w, h = [float(v) for v in bbox[:4]]
        return w >= CAPTURE_MIN_BBOX_WIDTH and h >= CAPTURE_MIN_BBOX_HEIGHT
    except Exception:
        return False


def _face_fills_crop(face, crop, sx: float, sy: float) -> bool:
    """Face bbox must occupy a meaningful fraction of the saved crop."""
    try:
        _, _, w, h = [float(v) for v in face.bbox[:4]]
        face_area  = (w * sx) * (h * sy)
        crop_area  = float(crop.shape[0] * crop.shape[1])
        if crop_area <= 0:
            return False
        return (face_area / crop_area) >= CAPTURE_MIN_FACE_AREA_RATIO
    except Exception:
        return False


def _enrollment_score(aligned: np.ndarray, det_conf: float) -> tuple[float, float]:
    """Composite enrolment score using the same formula as FaceRegistrar."""
    sharp = _sharpness(aligned)
    sharp_score = min(1.0, sharp / 160.0)
    score = round(0.35 * det_conf + 0.65 * sharp_score, 4)
    return min(1.0, max(0.0, score)), sharp


def _save_aligned_face(
    aligned: np.ndarray,
    score: float,
    camera: str = "",
    sharpness: float = 0.0,
    det_conf: float = 0.0,
) -> str:
    """Save the best-quality unknown-face crop this pass — feeds the live
    monitor's "Unknown person" card (photo + quality %, see _inference_loop)
    and is available for manual enrolment via Employees ▸ Enroll if an admin
    recognizes the person later."""
    display = aligned
    if display.shape[0] != CAPTURE_ALIGNED_SIZE or display.shape[1] != CAPTURE_ALIGNED_SIZE:
        display = cv2.resize(
            display, (CAPTURE_ALIGNED_SIZE, CAPTURE_ALIGNED_SIZE),
            interpolation=cv2.INTER_LANCZOS4,
        )
    ts_str = time.strftime("%Y%m%d_%H%M%S")
    fn = f"unknown_{ts_str}_{int(time.time() * 1000) % 10000:04d}.jpg"
    path = CAPTURED_FACES_DIR / fn

    def _write() -> None:
        cv2.imwrite(
            str(path), display,
            [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY],
        )
        _write_enroll_meta(path, score, camera, sharpness=sharpness, det_conf=det_conf)

    disk_io.submit(_write)
    return fn


def _save_preview_face(crop: np.ndarray) -> str:
    """Queue a fast preview crop for the live monitor card."""
    h, w = crop.shape[:2]
    side = max(h, w)
    preview = crop
    if side > 320:
        scale = 320 / side
        preview = cv2.resize(
            crop,
            (int(w * scale), int(h * scale)),
            interpolation=cv2.INTER_AREA,
        )
    ts_str = time.strftime("%Y%m%d_%H%M%S")
    fn = f"preview_unknown_{ts_str}_{int(time.time() * 1000) % 10000:04d}.jpg"
    path = str(CAPTURED_FACES_DIR / fn)
    disk_io.submit(cv2.imwrite, path, preview.copy(), [cv2.IMWRITE_JPEG_QUALITY, 90])
    return fn


def _overlay_label(state: str, name: str = "", tracker_id=None) -> str:
    # Tracker ids stay on FaceResult / the API payload; they are not shown
    # on the live overlay (they climb when YuNet boxes jitter and confuse operators).
    _ = tracker_id
    if state in ("fire", "smoke"):
        return state
    if state == "missing":
        return "Unknown"
    return name or state


def _draw_face_boxes(
    disp: np.ndarray,
    boxes: list,
    scale_x: float,
    scale_y: float,
    tracer=None,
) -> None:
    """Draw boxes, labels, and motion traces onto the display frame.

    `boxes` items are (x, y, w, h, state[, label[, tracker_id]]) in
    inference-space coordinates.
    """
    from core.sv_bridge import annotate_overlay
    annotate_overlay(disp, boxes, scale_x, scale_y, tracer=tracer)


def _draw_shutter_overlays(disp: np.ndarray, shutters: list) -> None:
    """Draw each configured shutter's ROI + OPEN/CLOSED label on the feed.

    Quads are normalized 0..1, so this needs no inference-space scaling — it
    works on whatever size the stream frame happens to be.
    """
    from core.sv_bridge import annotate_shutters
    annotate_shutters(disp, shutters)


def _camera_is_live(device_id: str, max_age: float = 8.0) -> bool:
    """A camera counts as online if it produced a frame within max_age seconds."""
    ts = latest_frame_ts.get(device_id)
    return ts is not None and (time.time() - ts) <= max_age


def clear_all_identity_caches() -> None:
    """Clear the recognition cache on every running camera worker."""
    for w in camera_workers:
        try:
            w.pipeline.clear_identity_cache()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# MJPEG stream encoder (off capture hot path)
# ---------------------------------------------------------------------------

class _StreamEncoder(threading.Thread):
    """Encodes the latest camera frame to JPEG on a background thread."""

    def __init__(
        self, device_id: str, boxes_supplier, running_check, trace_supplier=None,
        shutter_supplier=None,
    ) -> None:
        super().__init__(daemon=True)
        self.device_id      = device_id
        self._boxes_supplier = boxes_supplier
        self._running_check  = running_check
        self._trace_supplier = trace_supplier
        self._shutter_supplier = shutter_supplier
        self._pending: np.ndarray | None = None
        self._frame_lock    = threading.Lock()

    def submit(self, orig: np.ndarray) -> None:
        with self._frame_lock:
            self._pending = orig

    def run(self) -> None:
        last_encode     = 0.0
        while self._running_check():
            now_t = time.time()
            # Re-read per iteration, not once at thread start: a viewer opening
            # the kiosk must speed this camera back up within one wake, and a
            # viewer closing it must let the rate fall again without a restart.
            encode_interval, max_width, quality = _stream_encode_params(
                self.device_id, now_t,
            )
            remaining = encode_interval - (now_t - last_encode)
            if remaining > 0.004:
                time.sleep(0.004)
                continue
            if remaining > 0:
                time.sleep(remaining)
                continue
            with self._frame_lock:
                orig = self._pending
                self._pending = None
            if orig is None:
                time.sleep(0.005)
                continue

            orig_h, orig_w = orig.shape[:2]
            if orig_w > max_width:
                disp = cv2.resize(
                    orig,
                    (max_width, int(orig_h * max_width / orig_w)),
                    interpolation=cv2.INTER_AREA,
                )
            else:
                disp = orig.copy()

            # Shutter ROIs first, so a face box drawn over one stays readable.
            # Wrapped: the overlay is cosmetic and must never stop the feed.
            if self._shutter_supplier is not None:
                try:
                    shutters = self._shutter_supplier()
                    if shutters:
                        _draw_shutter_overlays(disp, shutters)
                except Exception:
                    pass

            boxes = self._boxes_supplier()
            if boxes:
                disp_h2, disp_w2 = disp.shape[:2]
                tracer = self._trace_supplier() if self._trace_supplier else None
                _draw_face_boxes(
                    disp, boxes,
                    disp_w2 / INFER_WIDTH, disp_h2 / INFER_HEIGHT,
                    tracer=tracer,
                )

            ok, buf = cv2.imencode(
                ".jpg", disp, [cv2.IMWRITE_JPEG_QUALITY, quality],
            )
            if ok:
                latest_jpeg[self.device_id] = buf.tobytes()
                latest_jpeg_gen[self.device_id] = (
                    latest_jpeg_gen.get(self.device_id, 0) + 1
                )
            last_encode = now_t


class ClipRecorder:
    """Records a short MP4 clip per camera *activity window*.

    Design: a clip is keyed to (camera, time-window), never to a single log row.
    `on_event()` opens a session on the first detection and every access-log row
    in the window links to the same clip id; the session stays open until
    CLIP_COOLDOWN_SECS after the last event (capped at CLIP_MAX_SECS). This makes
    the clip robust to the tracker fragmenting one person into several rows — they
    all collapse onto one video. Frames are sampled from the already-encoded MJPEG
    stream, so capturing costs ~nothing extra. All work is wrapped defensively so
    it can never disturb the capture/inference loops that gate the door.
    """

    def __init__(self, device_id: str, camera_id: Optional[int]) -> None:
        self.device_id = device_id
        self.camera_id = camera_id
        self._lock = threading.Lock()
        self._ring: deque[tuple[float, bytes]] = deque(
            maxlen=max(1, int((CLIP_PREROLL_SECS + 1.0) * CLIP_FPS))
        )
        self._active: dict | None = None   # {clip_id, frames, start, last_event}
        self._last_sample = 0.0
        self._last_jpeg: bytes | None = None

    def feed(self, now: float, jpeg: bytes | None) -> None:
        """Called from the capture loop; samples stream frames at CLIP_FPS.

        Sampling is capped at the rate the encoder actually produces: this reads
        `latest_jpeg`, so asking for more frames per second than _StreamEncoder
        is encoding just yields the same bytes twice. The identity check drops
        those duplicates, which matters once CLIP_FPS is raised above the idle
        encode floor (an unwatched camera drops to _STREAM_IDLE_FPS). Dropping
        them rather than padding with them is what keeps a clip's real elapsed
        time intact for _encode_clip_mp4's framerate calculation — otherwise a
        clip from an idle camera would play back several times too fast.

        `is` not `==`: the encoder publishes one bytes object per encode, so
        identity is exact here AND free, where `==` would memcmp a ~40 KB buffer
        on the capture hot path for every camera.
        """
        if not CLIP_ENABLED or not jpeg:
            return
        if (now - self._last_sample) < (1.0 / CLIP_FPS):
            return
        if jpeg is self._last_jpeg:
            return
        self._last_sample = now
        self._last_jpeg = jpeg
        with self._lock:
            self._ring.append((now, jpeg))
            if self._active is not None and len(self._active["frames"]) < _CLIP_MAX_FRAMES:
                self._active["frames"].append((now, jpeg))

    def on_event(self, now: float) -> Optional[int]:
        """Called from the inference loop when a log event fires. Opens or extends
        the session and returns the clip id to attach to the log row."""
        if not CLIP_ENABLED:
            return None
        try:
            with self._lock:
                if self._active is None:
                    clip_id = database.create_clip(self.camera_id, _iso(now))
                    self._active = {
                        "clip_id":    clip_id,
                        "frames":     list(self._ring),   # pre-roll
                        "start":      now,
                        "last_event": now,
                    }
                    return clip_id
                self._active["last_event"] = now
                return self._active["clip_id"]
        except Exception as e:
            print(f"[Clip] on_event failed: {e}")
            return None

    def tick(self, now: float) -> None:
        """Called from the capture loop; finalizes a session past its cooldown."""
        if not CLIP_ENABLED:
            return
        with self._lock:
            a = self._active
            if a is None:
                return
            expired  = (now - a["last_event"]) >= CLIP_COOLDOWN_SECS
            too_long = (now - a["start"]) >= CLIP_MAX_SECS
            if not (expired or too_long):
                return
            self._active = None
        threading.Thread(target=self._finalize, args=(a, now), daemon=True).start()

    def close(self, now: float) -> None:
        with self._lock:
            a = self._active
            self._active = None
        if a is not None:
            self._finalize(a, now)

    def _finalize(self, a: dict, end_now: float) -> None:
        clip_id = a["clip_id"]
        frames  = a["frames"]
        try:
            if len(frames) < 2:
                database.finalize_clip(clip_id, _iso(end_now), 0, len(frames), "", "", status="empty")
                return

            mp4_fn    = f"clip_{clip_id}.mp4"
            poster_fn = f"clip_{clip_id}.jpg"
            mp4_path  = CLIPS_DIR / mp4_fn

            frame_count = _encode_clip_mp4(frames, mp4_path)
            if frame_count < 2:
                mp4_path.unlink(missing_ok=True)
                database.finalize_clip(clip_id, _iso(end_now), 0, frame_count, "", "", status="empty")
                return

            # Poster = the middle frame's original JPEG bytes (cheap, sharp).
            # It is also the ONLY asset the VLM caption needs: already decoded,
            # already on disk, mid-event by construction - so captioning costs
            # one file read, no video decode and no extra sampling here.
            with open(CLIPS_DIR / poster_fn, "wb") as f:
                f.write(frames[len(frames) // 2][1])

            total_ms = int((frames[-1][0] - frames[0][0]) * 1000)
            database.finalize_clip(
                clip_id, _iso(end_now), total_ms, frame_count, mp4_fn, poster_fn,
                caption_status=caption_worker.initial_caption_status(),
            )
            # Best-effort hand-off. The worker's periodic sweep is the safety
            # net, which is what lets this be wrapped and forgotten: a clip
            # must never fail to finalize because a caption could not be queued.
            try:
                caption_worker.enqueue(clip_id)
            except Exception:
                pass
        except Exception as e:
            print(f"[Clip] finalize failed for clip {clip_id}: {e}")
            try:
                database.finalize_clip(clip_id, _iso(end_now), 0, 0, "", "", status="error")
            except Exception:
                pass


def _clip_playback_fps(frames: list[tuple[float, bytes]]) -> float:
    """Frames-per-second to mux at, measured from the samples' own timestamps.

    CLIP_FPS is what the recorder *asks* for; this is what it got. The two
    diverge whenever the stream encoder was running slower than the sampler —
    most often on a camera nobody is watching, which drops to _STREAM_IDLE_FPS
    (viewer-gated encoding), and also on any box under load. Muxing at the
    requested rate in that case produces a clip that plays back too fast and
    reports a duration shorter than the event really was, on a record an
    operator audits.

    Clamped to a sane range so a single stalled sample can't produce a 0.2 fps
    slideshow or a 60 fps blur, and so the value stays inside what browsers will
    play back sensibly.
    """
    span = frames[-1][0] - frames[0][0]
    if span <= 0:
        return CLIP_FPS
    measured = (len(frames) - 1) / span
    return max(1.0, min(CLIP_FPS, round(measured, 2)))


def _encode_clip_mp4(frames: list[tuple[float, bytes]], out_path: Path) -> int:
    """Mux sampled MJPEG frames into an H.264 MP4. Returns frames written."""
    jpeg_frames = [jb for _, jb in frames if jb]
    if len(jpeg_frames) < 2:
        return 0
    fps = _clip_playback_fps(frames)

    # Prefer ffmpeg (browser-compatible H.264). Fall back to OpenCV if unavailable.
    try:
        import subprocess
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [
            ffmpeg, "-y",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-framerate", str(fps),
            "-i", "-",
            "-an",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(
            cmd,
            input=b"".join(jpeg_frames),
            capture_output=True,
            timeout=60,
        )
        if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
            return len(jpeg_frames)
        if proc.stderr:
            print(f"[Clip] ffmpeg encode failed: {proc.stderr.decode(errors='replace')[-400:]}")
    except Exception as e:
        print(f"[Clip] ffmpeg encode unavailable: {e}")

    # OpenCV fallback (may not play in all browsers, but still a valid video file).
    decoded: list[np.ndarray] = []
    for jb in jpeg_frames:
        arr = np.frombuffer(jb, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            decoded.append(img)
    if len(decoded) < 2:
        return 0

    h, w = decoded[0].shape[:2]
    for fourcc_str in ("avc1", "H264", "mp4v"):
        writer = cv2.VideoWriter(
            str(out_path),
            cv2.VideoWriter_fourcc(*fourcc_str),
            fps,
            (w, h),
        )
        if not writer.isOpened():
            writer.release()
            continue
        for frame in decoded:
            if frame.shape[:2] != (h, w):
                frame = cv2.resize(frame, (w, h))
            writer.write(frame)
        writer.release()
        if out_path.exists() and out_path.stat().st_size > 0:
            return len(decoded)

    return 0


def _get_fire_detector():
    """Load the fire detector on first use, then reuse it.

    Deferred rather than loaded at startup so a face-only deployment never pays
    the import/model cost, and a missing weights file is not a boot failure.
    Once loaded it stays — unloading around YOLO_MODEL_LOCK to reclaim ~50 MB
    of host RAM (or its VRAM footprint on the GPU) would be a poor trade for
    the added race surface. If VRAM ever gets tight enough to want this back,
    lower VISION_TORCH_MEM_FRACTION or VISION_FIRE_IMGSZ instead.
    """
    if state.fire_detector is not None:
        return state.fire_detector
    with state.fire_lock:
        if state.fire_detector is None:
            state.fire_detector = create_fire_detector()
    return state.fire_detector


def _get_plate_detector():
    """Load the plate (license-plate) YOLO detector on first use, then reuse
    it — same deferred-load reasoning as `_get_fire_detector`, so a
    face-only deployment (or one without paddleocr installed) never pays
    for it."""
    if state.plate_detector is not None:
        return state.plate_detector
    with state.plate_lock:
        if state.plate_detector is None:
            state.plate_detector = create_plate_detector()
    return state.plate_detector


def _get_plate_ocr():
    """Load PaddleOCR on first use, then reuse it. Falls back to
    `NullPlateOCR` (plates detected but never read) when paddleocr/
    paddlepaddle isn't installed — see plate_detection/ocr.py."""
    if state.plate_ocr is not None:
        return state.plate_ocr
    with state.plate_lock:
        if state.plate_ocr is None:
            state.plate_ocr = create_plate_ocr()
    return state.plate_ocr


def _get_lifter_tag_detector():
    """Load the lifter tag-number detector on first use, then reuse it —
    same deferred-load story as `_get_plate_detector`. Passes the already-
    loaded shared plate detector in as `fallback`, so on every site without
    a dedicated `models/lifter/lifter_tag_detector.{onnx,pt}` file this
    returns THAT SAME OBJECT rather than loading a second model (zero extra
    VRAM — see CLAUDE.md "GPU inference & the VRAM budget"). OCR reuses
    `_get_plate_ocr()` directly at the call site; there is no separate
    lifter OCR getter."""
    if state.lifter_tag_detector is not None:
        return state.lifter_tag_detector
    with state.lifter_tag_lock:
        if state.lifter_tag_detector is None:
            state.lifter_tag_detector = create_lifter_tag_detector(fallback=_get_plate_detector())
    return state.lifter_tag_detector


def _get_lifter_body_detector():
    """Load the vehicle-body presence gate's detector on first use. See
    lifter_detection/body.py's module docstring for what this is checking
    and why it's a weak COCO-class proxy rather than a true forklift
    detector. Returns NullLifterBodyDetector() (never raises) when
    VISION_LIFTER_REQUIRE_BODY=0 or the shared weights fail to load."""
    if state.lifter_body_detector is not None:
        return state.lifter_body_detector
    with state.lifter_body_lock:
        if state.lifter_body_detector is None:
            state.lifter_body_detector = create_lifter_body_detector()
    return state.lifter_body_detector


def _iso(ts: float) -> str:
    """UTC timestamp string matching database._now() ('%Y-%m-%d %H:%M:%S')."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _prune_old_clips() -> None:
    """Delete clip rows + media older than LOG_CLIP_RETENTION_DAYS."""
    if CLIP_RETENTION_DAYS <= 0:
        return
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=CLIP_RETENTION_DAYS)) \
            .strftime("%Y-%m-%d %H:%M:%S")
        removed = database.prune_clips(cutoff)
        for row in removed:
            for fn in (row.get("path"), row.get("poster")):
                if fn:
                    try:
                        (CLIPS_DIR / fn).unlink(missing_ok=True)
                    except Exception:
                        pass
        if removed:
            print(f"[Clip] Pruned {len(removed)} clip(s) older than {CLIP_RETENTION_DAYS}d.")
    except Exception as e:
        print(f"[Clip] Prune failed: {e}")


# Retention for the flat captured_faces/ dir (snapshots, previews and unknown-
# face captures for the live monitor's "Unknown person" card). Nothing pruned
# it before, so long uptimes grew an ever-larger directory that wasted disk.
CAPTURE_RETENTION_DAYS = max(0, int(os.getenv("CAPTURE_RETENTION_DAYS", "30")))


def _prune_captured_faces() -> None:
    """Delete captured_faces media older than CAPTURE_RETENTION_DAYS.

    Covers snapshot_*/preview_*/unknown_* files, their .meta.json sidecars and
    orphaned .thumbs entries. Runs on a background thread at startup — it only
    touches the filesystem, never the models or the inference lock.
    """
    if CAPTURE_RETENTION_DAYS <= 0:
        return
    try:
        cutoff = time.time() - CAPTURE_RETENTION_DAYS * 86400
        removed = 0
        for pattern in ("snapshot_*.jpg", "preview_*.jpg", "unknown_*.jpg"):
            for p in CAPTURED_FACES_DIR.glob(pattern):
                try:
                    if p.stat().st_mtime >= cutoff:
                        continue
                    p.unlink(missing_ok=True)
                    _enroll_meta_path(p).unlink(missing_ok=True)
                    removed += 1
                except Exception:
                    pass
        # Drop cached thumbnails whose source image is gone.
        thumbs_dir = CAPTURED_FACES_DIR / ".thumbs"
        if thumbs_dir.is_dir():
            for t in thumbs_dir.glob("*.jpg"):
                stem = t.stem.rsplit("_w", 1)[0]
                if not (CAPTURED_FACES_DIR / f"{stem}.jpg").exists():
                    try:
                        t.unlink(missing_ok=True)
                    except Exception:
                        pass
        if removed:
            print(f"[Capture] Pruned {removed} media file(s) older than {CAPTURE_RETENTION_DAYS}d.")
    except Exception as e:
        print(f"[Capture] Prune failed: {e}")


# ---------------------------------------------------------------------------
# Multi-camera worker manager
# ---------------------------------------------------------------------------

class _FFmpegRawCapture:
    """Raw-pipe RTSP capture via a persistent ffmpeg subprocess — bypasses
    cv2.VideoCapture's FFmpeg wrapper entirely.

    Opt in with VISION_RTSP_CAPTURE_BACKEND=ffmpeg. Exists for a drift that
    survives a full reconnect: if a brand-new RTSP session (which always
    starts at the camera's CURRENT live position) still shows footage that
    is minutes old, the backlog cannot be inside anything this process
    reconnects — it is invisible/uncontrollable FFmpeg-internal state behind
    OpenCV's wrapper. A background thread here drains the ffmpeg process's
    stdout pipe as fast as the OS allows and keeps only the newest decoded
    frame; there is no Python-side queue for a backlog to hide in, and the
    OS pipe itself (default 64 KB on Linux) is far too small to hold more
    than a fraction of one raw frame, so a slow reader back-pressures the
    ffmpeg process almost immediately rather than accumulating for minutes.

    Deliberately duck-types only the subset of cv2.VideoCapture that
    CameraWorker uses (read/isOpened/release) — grab()/retrieve() have no
    equivalent here (the reader thread already collapses everything to
    "latest frame only"), so _read_latest_frame special-cases this backend.
    """

    # Frames older than this are treated as a stalled/dead process rather
    # than "just polling faster than the camera's own fps" — generous
    # enough that normal frame-to-frame gaps (camera at ~15 fps) never trip
    # it, but short enough to catch a genuinely wedged decode quickly.
    STALE_SECS = 8.0

    def __init__(self, url: str, width: int, height: int, transport: str = "tcp"):
        import imageio_ffmpeg
        self.width, self.height = width, height
        self._frame_bytes = width * height * 3          # bgr24
        self._lock         = threading.Lock()
        self._latest: np.ndarray | None = None
        self._latest_ts    = 0.0
        self._running      = True
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        # force_original_aspect_ratio + pad: guarantees an exact WxH output
        # (the reader needs a fixed frame_bytes) without squashing a source
        # whose native aspect isn't exactly width:height.
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
        cmd = [
            ffmpeg_bin, "-nostdin", "-loglevel", "error",
            "-rtsp_transport", transport, "-stimeout", "5000000",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-i", url,
            "-an", "-vf", vf, "-pix_fmt", "bgr24", "-f", "rawvideo",
            "-vsync", "0", "-",
        ]
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        self._reader = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader.start()

    def _reader_loop(self) -> None:
        proc, pipe = self._proc, self._proc.stdout
        buf = bytearray()
        try:
            while self._running and proc.poll() is None:
                chunk = pipe.read(self._frame_bytes - len(buf))
                if not chunk:
                    break
                buf += chunk
                if len(buf) >= self._frame_bytes:
                    frame = np.frombuffer(bytes(buf), dtype=np.uint8).reshape(
                        self.height, self.width, 3
                    )
                    with self._lock:
                        self._latest, self._latest_ts = frame, time.time()
                    buf = bytearray()
        except Exception:
            pass

    def read(self):
        if self._proc is None or self._proc.poll() is not None:
            return False, None
        with self._lock:
            frame, ts = self._latest, self._latest_ts
        if frame is None or (time.time() - ts) > self.STALE_SECS:
            return False, None
        return True, frame

    def isOpened(self) -> bool:  # noqa: N802 - matches cv2.VideoCapture's API
        return self._proc is not None and self._proc.poll() is None

    def release(self) -> None:
        self._running = False
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        if self._reader is not None:
            self._reader.join(timeout=1)


class CameraWorker(threading.Thread):
    """
    One thread per camera with a decoupled capture + inference design:

    - **Capture loop** (this thread): reads frames continuously, drains RTSP
      buffers, and publishes MJPEG — never blocked by face recognition.
    - **Inference loop** (background thread): runs detection/recognition and unknown-face capture.

    Zone-aware access: only AUTHORIZED faces (recognized AND cleared for the
    camera's zone) are logged as granted access. The primary camera also
    triggers the ESP door (TURN_ON / TURN_OFF) via HTTP + MQTT fallback.
    """

    def __init__(self, camera: dict, source):
        super().__init__(daemon=True)
        self.camera        = camera
        self.camera_id     = camera["id"]
        self.device_id     = camera.get("device_id") or f"CAM-{camera['id']}"
        self.source        = source                       # int index or rtsp URL
        # EVERY camera can open the door. Ownership of the relay lives in
        # `relay_arbiter` (which serialises the pulses and owns the auto-lock)
        # — this used to be `camera["id"] == _DEFAULT_CAM_ID`, which meant a
        # recognised, zone-cleared person at any non-primary camera was logged
        # as authorized and then left standing at a locked door.
        self.controls_esp  = True
        self.running       = True
        self.frame_count   = 0
        # Latest face boxes to draw on the live stream between inferences.
        # Items: (x, y, w, h, state[, label[, tracker_id]]) in inference-space.
        self._draw_boxes: list = []
        # Most recent saved unknown-face crop for this camera (reused by the
        # live-monitor card AND the access-log entry so both show the same image).
        self._last_missing = {"file": "", "ts": 0.0, "score": 0.0}
        self._last_preview   = {"file": "", "ts": 0.0}
        # Best enrolment candidate during a missing-person event (score + sharpness).
        self._enroll_candidate: dict = {
            "score": 0.0, "sharpness": 0.0, "aligned": None, "since": 0.0,
        }
        self._last_enroll_eval = 0.0
        self._frame_lock  = threading.Lock()
        self._boxes_lock  = threading.Lock()
        self._latest_orig: np.ndarray | None = None
        # Records short event clips (MP4) per activity window.
        self._clip_recorder = ClipRecorder(self.device_id, self.camera_id)
        # ── Fire mode state (inert while in face mode) ────────────────────
        self._fire_confirmer = FireConfirmer()
        # Overlay ids only — FireConfirmer still owns event confirmation.
        from core.sv_bridge import OverlayIdMap, make_byte_track, make_trace_annotator
        self._fire_track = make_byte_track()
        self._trace_annotator = make_trace_annotator()
        self._overlay_ids = OverlayIdMap()
        self._fire_last_infer = 0.0
        self._fire_log_ts:   dict[str, float] = {}   # label -> last access_log ts
        self._fire_alert_ts: dict[str, float] = {}   # label -> last alert ts
        # ── Vehicle / plate detection state (inert unless vehicle_enabled) ──
        self._plate_aggregator = PlateAggregator()
        # plate_normalized -> last-known card payload + timestamp, so the live
        # monitor keeps showing a lingering vehicle's card between the
        # (cooldown-gated) authorization events that actually hit the DB —
        # mirrors OverlayIdMap's short decay for unknown-face association.
        self._vehicle_last_seen: dict[str, dict] = {}
        # ── Lifter (forklift) zone-authorization state (inert unless
        # lifter_enabled) — mirrors the vehicle block above. `_qr_reader` is
        # the process-wide singleton (stateless, no per-camera cost); the
        # per-camera object is only the tag-OCR track aggregator, same
        # "one PlateAggregator per CameraWorker" rule.
        self._lifter_aggregator = LifterAggregator()
        self._lifter_last_seen: dict[str, dict] = {}
        self._lifter_last_infer = 0.0
        self._qr_reader: QrReader = get_qr_reader()
        # Vehicle-body presence gate cache (see lifter_detection/body.py) —
        # refreshed on the SAME throttle as the tag-number pass below, and
        # consulted by BOTH channels (QR runs every tick, so it reads
        # whatever the last throttled body-detection pass found). Empty +
        # zero timestamp at construction means "no confirmation yet" —
        # `_lifter_body_confirmed()` treats that as fail-closed, same as a
        # stale cache, not as "gate not applicable".
        self._lifter_body_boxes: list[list[int]] = []
        self._lifter_body_boxes_ts: float = 0.0
        # What THIS camera runs — five INDEPENDENT capability flags
        # (backend/database.py: face_enabled/fire_enabled/vehicle_enabled/
        # lifter_enabled, plus shutter monitoring which reads `_latest_orig`
        # directly and never checks these at all). The only exclusivity is
        # face vs fire — enforced at the database layer on every write —
        # everything else can combine freely. Read once here, not re-polled
        # per tick: any change goes through PATCH /api/cameras/{id}, which
        # already calls restart_all_workers() and hands this constructor a
        # fresh `camera` dict, so a live in-loop refresh would be redundant
        # with the restart that is about to happen anyway. This replaced a
        # single global `vision_mode` switch, then a 3-way per-camera
        # `detection_mode` enum — see CLAUDE.md.
        self._face_enabled    = bool(camera.get("face_enabled", 1))
        self._fire_enabled    = bool(camera.get("fire_enabled", 0))
        self._vehicle_enabled = bool(camera.get("vehicle_enabled", 0))
        self._lifter_enabled  = bool(camera.get("lifter_enabled", 0))
        self._auth_mode       = (camera.get("auth_mode") or "camera_relay")
        if self._face_enabled and self._fire_enabled:
            # Should never happen (database.py rejects this combination on
            # write) — fail safe toward face rather than silently running
            # neither or double-counting this camera in both CPU budgets.
            print(f"[{self.device_id}] face_enabled and fire_enabled both set - disabling fire for this camera.")
            self._fire_enabled = False
        self._vehicle_last_infer = 0.0
        # Per-camera pipeline over the shared models (no model reload)
        self.pipeline = VisionPipeline(
            state.face_detector, state.face_recognizer, state.object_detector
        )

    # -- crop helpers ------------------------------------------------------

    def _make_crop(self, orig, bbox_infer, sx, sy, orig_w, orig_h):
        """Extract a square, well-framed face crop from the ORIGINAL high-res
        frame, upscaling small crops so distant faces stay clear."""
        try:
            x, y, w, h = [float(v) for v in bbox_infer[:4]]
        except Exception:
            return None
        cx = (x + w / 2) * sx
        cy = (y + h / 2) * sy
        ow = w * sx
        oh = h * sy
        side = max(ow, oh) * 1.8
        x1 = int(max(0, cx - side / 2))
        y1 = int(max(0, cy - side / 2))
        x2 = int(min(orig_w, cx + side / 2))
        y2 = int(min(orig_h, cy + side / 2))
        if x2 <= x1 or y2 <= y1:
            return None
        crop = orig[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        if crop.shape[1] < CAPTURE_MIN_WIDTH:
            scale = CAPTURE_MIN_WIDTH / crop.shape[1]
            crop = cv2.resize(
                crop,
                (int(crop.shape[1] * scale), int(crop.shape[0] * scale)),
                interpolation=cv2.INTER_CUBIC,
            )
        return crop

    def _save_crop(self, crop) -> str:
        ts_str = time.strftime("%Y%m%d_%H%M%S")
        fn = f"unknown_{ts_str}_{int(time.time() * 1000) % 10000:04d}.jpg"
        cv2.imwrite(str(CAPTURED_FACES_DIR / fn), crop,
                    [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY])
        return fn

    # -- capture helpers ---------------------------------------------------

    def _open_capture(self):
        if isinstance(self.source, str) and self.source.startswith("rtsp"):
            if RTSP_CAPTURE_BACKEND == "ffmpeg":
                return _FFmpegRawCapture(
                    self.source, CAPTURE_WIDTH, CAPTURE_HEIGHT, RTSP_TRANSPORT
                )
            # HEVC needs a GOP of reference frames before the first picture
            # can be reconstructed. `fflags;nobuffer` + `flags;low_delay`
            # throw that GOP away; every later P-frame then fails with
            # "Could not find ref with POC" / "Error constructing the frame
            # RPS", grab() returns False, and we reconnect mid-GOP forever.
            # VISION_RTSP_LOW_LATENCY=1 opts back into them (see comment at
            # RTSP_LOW_LATENCY above) — only safe now because
            # STREAM_FAIL_RECONNECT rides out the resulting decode failures
            # instead of tearing the session down on the first one.
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = _rtsp_ffmpeg_options()
            cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
            # A 1-frame buffer is the same failure mode as nobuffer for HEVC.
            # The live-edge drain in _read_latest_frame still keeps the
            # monitor current once a frame has actually decoded.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1 if RTSP_LOW_LATENCY else RTSP_BUFFER_FRAMES)
        else:
            cap = cv2.VideoCapture(int(self.source))
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH,  CAPTURE_WIDTH)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_HEIGHT)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _read_latest_frame(self, cap, drain: bool = True):
        """Return the newest camera frame, draining only ALREADY-BUFFERED
        stale frames.

        The drain must stop at the live edge: ``grab()`` BLOCKS until the
        next frame arrives when the buffer is empty, so a fixed N-grab drain
        (the old behaviour) consumed N future frames per iteration — a 15 fps
        RTSP stream degraded to ~15/N fps published in N-frame "chunks",
        which is exactly the 1–2 s chunky lag seen on the monitor. Instead we
        time each grab: a fast grab (< CAPTURE_DRAIN_FRESH_SECS) decoded a
        frame that was already buffered (stale — keep draining), a slow grab
        had to WAIT for a live frame (fresh — stop and use it).

        ``drain=False`` is for the wait-for-IDR window after open /
        reconnect: throwing away packets there discards the keyframe HEVC
        needs to start decoding.

        Returns ``(ret, frame, exhausted)`` — ``exhausted`` is True when the
        loop used its full CAPTURE_BUFFER_FLUSH budget without ever seeing a
        blocking (i.e. confirmed-live) grab. One exhausted read is normal
        (a real backlog can be deeper than the flush cap); a long RUN of
        them means the backlog isn't shrinking — see RTSP_DRAIN_STALL_LIMIT.

        _FFmpegRawCapture has no grab()/retrieve() split — its reader thread
        already collapses everything to "latest frame only", so there is no
        drain loop to run and nothing can ever be "exhausted".
        """
        if isinstance(cap, _FFmpegRawCapture):
            ret, frame = cap.read()
            return ret, frame, False
        if not drain:
            ret, frame = cap.read()
            return ret, frame, False
        grabbed = False
        exhausted = True
        for _ in range(max(1, CAPTURE_BUFFER_FLUSH)):
            t0 = time.perf_counter()
            if not cap.grab():
                exhausted = False
                break
            grabbed = True
            if (time.perf_counter() - t0) >= CAPTURE_DRAIN_FRESH_SECS:
                exhausted = False
                break                       # blocked → this frame is live
        if grabbed:
            ret, frame = cap.retrieve()
            if ret and frame is not None:
                return True, frame, exhausted
        ret, frame = cap.read()
        return ret, frame, exhausted

    def _get_draw_boxes(self) -> list:
        with self._boxes_lock:
            return list(self._draw_boxes)

    def _get_trace_annotator(self):
        return self._trace_annotator

    def _publish_stream_jpeg(self, orig: np.ndarray, encode_params: list) -> None:
        """Legacy sync encode — prefer _stream_encoder.submit()."""
        if hasattr(self, "_stream_encoder") and self._stream_encoder.is_alive():
            self._stream_encoder.submit(orig)
            return
        orig_h, orig_w = orig.shape[:2]
        if orig_w > STREAM_MAX_WIDTH:
            disp = cv2.resize(
                orig,
                (STREAM_MAX_WIDTH, int(orig_h * STREAM_MAX_WIDTH / orig_w)),
                interpolation=cv2.INTER_LINEAR,
            )
        else:
            disp = orig.copy()

        with self._boxes_lock:
            boxes = list(self._draw_boxes)
        if boxes:
            disp_h2, disp_w2 = disp.shape[:2]
            _draw_face_boxes(
                disp, boxes,
                disp_w2 / INFER_WIDTH, disp_h2 / INFER_HEIGHT,
                tracer=self._trace_annotator,
            )

        ok, buf = cv2.imencode(".jpg", disp, encode_params)
        if ok:
            latest_jpeg[self.device_id] = buf.tobytes()
            latest_jpeg_gen[self.device_id] = (
                latest_jpeg_gen.get(self.device_id, 0) + 1
            )

    def _augment_authorized(
        self, result, face_states, frame, orig, sx: float, sy: float,
        orig_w: int, orig_h: int, gate: str,
        augment_last: dict, augment_day: dict, now_t: float,
    ) -> None:
        """Phase 2 — harvest high-confidence gate recognitions into new pose bins.

        Gated hard against poisoning (§8.3): strict score+margin, pose novelty +
        per-bin cap, cooldown/daily cap, and a fresh whole-store identity re-check.
        Commits to the review holding area (default) or, in `auto` mode, straight
        to the store on a background thread. Only align+embed touch FACE_MODEL_LOCK.
        """
        rec = state.face_recognizer
        if rec is None:
            return
        day = time.strftime("%Y%m%d")

        for f, st in zip(result.faces, face_states):
            if st != "authorized" or not f.bbox or not f.landmarks:
                continue
            name = f.name

            # --- cheap O(1) gates first (no model, no disk) ---
            if f.match_confidence < AUGMENT_MIN_SCORE:                  continue
            if f.match_margin     < AUGMENT_MIN_MARGIN:                 continue
            if (now_t - augment_last.get(name, 0.0)) < AUGMENT_COOLDOWN:  continue
            d_day, d_cnt = augment_day.get(name, (day, 0))
            if d_day != day:
                d_day, d_cnt = day, 0
            if d_cnt >= AUGMENT_DAILY_MAX:                              continue
            try:
                pose = estimate_pose(f.landmarks, (INFER_WIDTH, INFER_HEIGHT))
            except Exception:
                continue
            if not pose.ok:                                            continue
            have = rec.bin_coverage(name).get(pose.bin, 0) \
                + _augment_bin_pending(name, pose.bin)
            if have >= AUGMENT_MAX_PER_BIN:                             continue   # bin covered

            crop = self._make_crop(orig, f.bbox, sx, sy, orig_w, orig_h)
            if crop is None:                                           continue
            det_conf = float(getattr(f, "detection_confidence", 0.0))

            # --- align + embed under the face-model lock (ArcFace is shared) ---
            try:
                # Align from the undistorted original (true aspect), scaling the
                # detection-space landmarks into original space — same geometry as
                # live recognition so augmented embeddings stay comparable.
                lm = np.array(f.landmarks, dtype=np.float32) * np.array([sx, sy], dtype=np.float32)
                with FACE_MODEL_LOCK:
                    aligned = align_face(orig, lm)
                    emb = rec.get_embedding(aligned) if aligned is not None else None
            except Exception:
                continue
            if aligned is None or emb is None:                         continue

            # Quality gate — a mushy extreme-pose vector would raise false accepts.
            score, _sharp = _enrollment_score(aligned, det_conf)
            if not _passes_registration_quality(f, crop, aligned, score, sx, sy):
                continue

            # Fresh whole-store identity re-check (independent of the live match):
            # the new embedding must still map to this person and be unambiguous.
            own_name, own_score = rec.best_similarity(emb)
            if own_name != name:                                       continue
            _other, other_score = rec.best_similarity(emb, exclude_name=name)
            if other_score >= own_score - AUGMENT_CONFLICT_GAP:        continue

            display = cv2.resize(
                aligned, (CAPTURE_ALIGNED_SIZE, CAPTURE_ALIGNED_SIZE),
                interpolation=cv2.INTER_LANCZOS4,
            )
            if AUGMENT_MODE == "auto":
                # Commit off the lock — add_embedding + reload must not block the door.
                threading.Thread(
                    target=rec.add_embedding, args=(name, emb.copy()),
                    kwargs=dict(pose_bin=pose.bin, score=score, source="gate_augment",
                                camera=gate, display_crop=aligned.copy(),
                                yaw_deg=pose.yaw_deg, pitch_deg=pose.pitch_deg),
                    daemon=True,
                ).start()
                print(f"[Augment] AUTO-added {name} bin={pose.label} "
                      f"conf={f.match_confidence:.2f} score={score:.2f}")
            else:
                _write_augment_capture(name, emb, display, pose, score, gate,
                                       f.match_confidence)
                print(f"[Augment] pending {name} bin={pose.label} "
                      f"conf={f.match_confidence:.2f} score={score:.2f}")

            augment_last[name] = now_t
            augment_day[name]  = (day, d_cnt + 1)

    # -- fire mode ---------------------------------------------------------

    def _fire_loop_tick(self, now_t: float, gate: str) -> None:
        """One fire-mode iteration. Mirrors the face path's structure but runs
        ~1 Hz and never touches the relay."""
        if (now_t - self._fire_last_infer) < _effective_fire_interval():
            time.sleep(0.05)
            return

        with self._frame_lock:
            orig = None if self._latest_orig is None else self._latest_orig.copy()
        if orig is None:
            time.sleep(0.05)
            return

        if not _acquire_global_infer_slot():
            return
        self._fire_last_infer = now_t

        detector = _get_fire_detector()
        try:
            with YOLO_MODEL_LOCK:
                detections = detector.detect(orig)
        except Exception as e:
            print(f"[Fire] inference failed on {self.device_id}: {e}")
            return

        # Detection-area restriction — same drawn region as face/vehicle (see
        # CLAUDE.md "Per-camera detection ROI"). `detections` here are boxes
        # in `orig`'s full-res pixel space.
        _roi = self.camera.get("detection_roi")
        if _roi and detections:
            oh0, ow0 = orig.shape[:2]
            detections = [
                d for d in detections
                if bbox_center_in_roi(d.bbox, ow0, oh0, _roi)
            ]

        # Temporal gate: a lone high-confidence hit (glare, hi-vis, welding) never
        # raises an alert — only a region that persists across ticks does.
        events = self._fire_confirmer.update(detections, now_t)

        # Overlay uses RAW detections so the operator sees what the model sees,
        # in inference-space coords to match _draw_face_boxes' scaling.
        from core.sv_bridge import attach_tracker_ids, from_xywh, update_tracks
        if detections:
            fire_items = [
                {"bbox": d.bbox, "confidence": d.confidence, "label": d.label}
                for d in detections if d.bbox and len(d.bbox) >= 4
            ]
            tracked = update_tracks(
                self._fire_track,
                from_xywh(
                    [it["bbox"] for it in fire_items],
                    scores=[it["confidence"] for it in fire_items],
                ),
            )
            attach_tracker_ids(fire_items, tracked)
        else:
            update_tracks(self._fire_track, from_xywh([]))
            fire_items = []

        oh, ow = orig.shape[:2]
        fx = INFER_WIDTH / ow if ow else 1.0
        fy = INFER_HEIGHT / oh if oh else 1.0
        with self._boxes_lock:
            self._draw_boxes = [
                (
                    int(it["bbox"][0] * fx), int(it["bbox"][1] * fy),
                    int(it["bbox"][2] * fx), int(it["bbox"][3] * fy),
                    "fire" if it["label"] == "fire" else "smoke",
                    _overlay_label(
                        "fire" if it["label"] == "fire" else "smoke",
                        it["label"],
                        it.get("tracker_id"),
                    ),
                    self._overlay_ids.for_fire(
                        it["label"], it["bbox"], now_t, it.get("tracker_id"),
                    ),
                )
                for it in fire_items
            ]

        for ev in events:
            self._record_fire_event(ev, orig, gate, now_t)

        # Merge, not replace — a camera can run fire + vehicle together (only
        # face/fire are mutually exclusive), and both write this same dict
        # every tick. See _publish_vehicle_cards for the mirrored merge.
        existing = latest_results.get(self.device_id)
        if not isinstance(existing, dict):
            existing = {}
        existing.update({
            "device_id": self.device_id,
            "mode": vision_mode.MODE_FIRE,
            "faces": [],
            "detections": [
                {"label": d.label, "confidence": round(d.confidence, 3), "bbox": d.bbox}
                for d in detections
            ],
            "fire_active":  any(d.label == "fire" for d in detections),
            "smoke_active": any(d.label == "smoke" for d in detections),
            "confirmed":    [e.label for e in events],
            "timestamp":    _iso(now_t),
        })
        latest_results[self.device_id] = existing

    def _record_fire_event(self, ev: FireEvent, orig, gate: str, now_t: float) -> None:
        """Log a confirmed fire/smoke event.

        Deliberately uses the SAME access_logs helper, clip recorder and alert
        path as face events — the operator sees one unified timeline, and the
        only difference is access_status.
        """
        label = ev.label
        if (now_t - self._fire_log_ts.get(label, 0.0)) < FIRE_LOG_DEBOUNCE:
            return
        self._fire_log_ts[label] = now_t

        display = label.title()          # "Fire" / "Smoke"
        snapshot = ""
        try:
            self.frame_count += 1
            snapshot = _save_access_snapshot(orig, label, self.frame_count)
        except Exception as e:
            print(f"[Fire] snapshot failed: {e}")

        clip_id = self._clip_recorder.on_event(now_t)

        threading.Thread(
            target=database.log_access_event,
            kwargs={
                "name":          display,
                "authorized":    False,
                "confidence":    ev.confidence,
                "gate":          gate,
                "access_status": label,      # "fire" | "smoke" — new statuses
                "face_image":    snapshot,
                "camera_id":     self.camera_id,
                "zone_name":     self.camera.get("zone_name", "") or "",
                "zone_id":       self.camera.get("zone_id"),
                "employee_key":  label,
                "clip_id":       clip_id,
            },
            daemon=True,
        ).start()

        if (now_t - self._fire_alert_ts.get(label, 0.0)) >= FIRE_ALERT_DEBOUNCE:
            self._fire_alert_ts[label] = now_t
            desc = (f"{display} detected at {gate} "
                    f"(confidence {ev.confidence:.0%}, confirmed over {ev.duration:.0f}s)")
            threading.Thread(
                target=database.create_alert,
                kwargs={"type": label, "severity": "critical",
                        "description": desc, "gate": gate},
                daemon=True,
            ).start()

        print(f"[Fire] {display} CONFIRMED at {gate} "
              f"conf={ev.confidence:.2f} hits={ev.hits} dur={ev.duration:.1f}s")

    # -- vehicle / plate detection ------------------------------------------

    def _vehicle_loop_tick(self, now_t: float, gate: str) -> None:
        """One vehicle-detection iteration: detect plate box(es) -> OCR each
        crop -> feed the per-camera `PlateAggregator` (multi-frame majority
        vote) -> on a newly-stable reading, ask the shared `VehicleAuthorizer`
        for a decision (cooldown-gated, so a lingering vehicle produces one
        event, not one per tick) -> log + alert + cache for the live card.

        Runs on its own throttle inside the main loop regardless of
        face/fire — see the capability gate in `_inference_loop`. The plate
        detector takes `YOLO_MODEL_LOCK` (shared with fire, to bound peak GPU
        activation memory) and the OCR takes `OCR_MODEL_LOCK` (PaddleOCR is
        not thread-safe and stays on CPU). These are DIFFERENT locks from the
        face path's, so a plate read no longer blocks recognition at the gate
        — see CLAUDE.md "Threading & concurrency".
        """
        if (now_t - self._vehicle_last_infer) < _effective_vehicle_interval():
            self._publish_vehicle_cards(now_t)
            return
        self._vehicle_last_infer = now_t

        with self._frame_lock:
            orig = None if self._latest_orig is None else self._latest_orig.copy()
        if orig is None:
            return

        if not _acquire_global_infer_slot():
            return
        try:
            detector = _get_plate_detector()
            with YOLO_MODEL_LOCK:
                plate_boxes = detector.detect(orig)

            # Detection-area restriction — same drawn region as face/fire (see
            # CLAUDE.md "Per-camera detection ROI"). `plate_boxes` are in
            # `orig`'s full-res pixel space.
            _roi = self.camera.get("detection_roi")
            if _roi and plate_boxes:
                oh0, ow0 = orig.shape[:2]
                plate_boxes = [
                    d for d in plate_boxes
                    if bbox_center_in_roi(d.bbox, ow0, oh0, _roi)
                ]

            ocr = _get_plate_ocr()
            triples: list[tuple[list[int], str | None, float]] = []
            for det in plate_boxes:
                crop = crop_plate(orig, det.bbox)
                pre = preprocess_plate(crop) if crop is not None else None
                reading = None
                if pre is not None:
                    with OCR_MODEL_LOCK:
                        reading = ocr.read(pre)
                triples.append((det.bbox, reading.text if reading else None,
                                 reading.confidence if reading else 0.0))
                if _DEBUG_VEHICLE:
                    if reading is not None:
                        print(f"[Vehicle debug] {self.device_id}: box conf={det.confidence:.2f} "
                              f"bbox={det.bbox} crop={'ok' if crop is not None else 'FAIL'} "
                              f"pre={'ok' if pre is not None else 'FAIL(too small/MIN_CROP_WIDTH_PX)'} "
                              f"ocr='{reading.text}' ocr_conf={reading.confidence:.2f}")
                    else:
                        print(f"[Vehicle debug] {self.device_id}: box conf={det.confidence:.2f} "
                              f"bbox={det.bbox} crop={'ok' if crop is not None else 'FAIL'} "
                              f"pre={'ok' if pre is not None else 'FAIL(too small/MIN_CROP_WIDTH_PX)'} "
                              f"ocr=None (unreadable or below VISION_PLATE_OCR_MIN_CONF)")
            if _DEBUG_VEHICLE and not plate_boxes:
                print(f"[Vehicle debug] {self.device_id}: 0 plate boxes this tick "
                      f"(detector conf floor={os.getenv('VISION_PLATE_CONF', '0.45')})")
        except Exception as e:
            print(f"[Vehicle] inference failed on {self.device_id}: {e}")
            return

        # Rewrite each OCR string into PREFIX+SERIAL (year + province
        # watermark stripped). If ANY candidate is already in the vehicle
        # registry, use that key immediately — waiting for 2-3 identical
        # raw strings is what made a clearly-registered Punjab plate
        # (LEB-5700) never authorize: PaddleOCR glued "06" and a
        # misspelled "PUNJAB" differently every frame.
        cleaned: list[tuple[list[int], str | None, float]] = []
        for bbox, text, conf in triples:
            if not text:
                cleaned.append((bbox, None, conf))
                continue
            chosen = None
            for cand in plate_recognition.extract_plate_candidates(text):
                if database.get_vehicle_by_plate(cand) is not None:
                    chosen = plate_recognition.normalize_plate(cand)
                    break
            if chosen is None:
                chosen = plate_recognition.normalize_ocr_reading(text) or None
            cleaned.append((bbox, chosen, conf))
            print(f"[Vehicle] {self.device_id} ocr='{text}' -> '{chosen or ''}'")

        # Registered plate: authorize this tick. Unknown plates still go
        # through the 2-frame voter below so a one-frame OCR hallucination
        # cannot invent an UNAUTHORIZED event.
        for bbox, text, conf in cleaned:
            if text and database.get_vehicle_by_plate(text) is not None:
                self._authorize_and_log(
                    PlateReading(
                        track_id=0,
                        text=text,
                        confidence=conf,
                        agreement=1.0,
                        bbox=list(bbox),
                        hits=1,
                    ),
                    orig, gate, now_t,
                )

        stable_readings = self._plate_aggregator.update(cleaned, now_t)
        if _DEBUG_VEHICLE and cleaned and not stable_readings:
            print(f"[Vehicle debug] {self.device_id}: {len(cleaned)} vote(s) fed to aggregator, "
                  f"no stable reading yet (needs {os.getenv('VISION_PLATE_MIN_CONSISTENT_FRAMES', '2')} "
                  f"consistent frames at >= {os.getenv('VISION_PLATE_AGGREGATE_MIN_AGREEMENT', '0.6')} agreement)")
        for reading in stable_readings:
            self._authorize_and_log(reading, orig, gate, now_t)

        self._publish_vehicle_cards(now_t)

    def _authorize_and_log(self, reading, orig, gate: str, now_t: float) -> None:
        """A plate reading just became stable (majority vote settled) — get
        the (cooldown-gated) authorization decision and, if it's a genuinely
        new event, log it + alert + refresh this vehicle's live-card cache."""
        with _vehicle_auth_lock:
            decision = _vehicle_authorizer.evaluate(reading, now_t)

        if decision is None:
            # Suppressed by cooldown: the same plate produced an event
            # recently, so this vote is the SAME lingering vehicle, not a new
            # one. Still refresh the card's timestamp so it doesn't decay
            # while the vehicle is plainly still there.
            cached = self._vehicle_last_seen.get(reading.text)
            if cached is not None:
                cached["ts"] = now_t
                cached["bbox"] = reading.bbox
            return

        display = plate_recognition.display_plate(reading.text)
        plate_img = ""
        scene_img = ""
        try:
            self.frame_count += 1
            crop = crop_plate(orig, reading.bbox)
            if crop is not None:
                plate_img = _save_access_snapshot(crop, "vehicle_plate", self.frame_count)
            scene_img = _save_access_snapshot(orig, "vehicle", self.frame_count)
        except Exception as e:
            print(f"[Vehicle] snapshot failed: {e}")

        vehicle = decision.vehicle or {}
        clip_id = self._clip_recorder.on_event(now_t)

        threading.Thread(
            target=database.log_vehicle_event,
            kwargs={
                "plate_number":     display,
                "plate_normalized": reading.text,
                "decision":         decision.decision.value,
                "confidence":       reading.confidence,
                "agreement":        reading.agreement,
                "vehicle_id":       vehicle.get("id") if decision.decision != AuthDecision.UNAUTHORIZED else None,
                "owner_name":       vehicle.get("owner_name", "") or "",
                "vehicle_type":     vehicle.get("vehicle_type", "") or "",
                "reason":           decision.reason,
                "plate_image":      plate_img,
                "scene_image":      scene_img,
                "camera_id":        self.camera_id,
                "gate":             gate,
                "zone_name":        self.camera.get("zone_name", "") or "",
                "zone_id":          self.camera.get("zone_id"),
            },
            daemon=True,
        ).start()

        if decision.decision == AuthDecision.AUTHORIZED:
            welcome_announce.enqueue_vehicle(display)

        # Mirrors access_logs: only non-authorized outcomes raise an alert —
        # an authorized vehicle entering is not an incident.
        if decision.decision != AuthDecision.AUTHORIZED:
            severity = "high" if decision.decision == AuthDecision.UNAUTHORIZED else "medium"
            desc = f"Vehicle {display} {decision.decision.value.replace('_', ' ')} at {gate} - {decision.reason}"
            threading.Thread(
                target=database.create_alert,
                kwargs={"type": f"vehicle_{decision.decision.value}", "severity": severity,
                        "description": desc, "gate": gate},
                daemon=True,
            ).start()

        self._vehicle_last_seen[reading.text] = {
            "plate_display":     display,
            "plate_normalized":  reading.text,
            "decision":          decision.decision.value,
            "owner_name":        vehicle.get("owner_name", "") or "",
            "vehicle_type":      vehicle.get("vehicle_type", "") or "",
            "confidence":        reading.confidence,
            "image":             scene_img,
            "bbox":              reading.bbox,
            "ts":                now_t,
            "is_new_event":      True,
        }

        print(f"[Vehicle] {display} {decision.decision.value.upper()} at {gate} "
              f"conf={reading.confidence:.2f} agreement={reading.agreement:.2f} - {decision.reason}")

    def _publish_vehicle_cards(self, now_t: float) -> None:
        """Merge currently-live vehicle cards into `latest_results` WITHOUT
        clobbering whatever the face/fire path already wrote this pass — a
        camera can run face + vehicle together, and both write into the same
        per-device dict every tick (see CLAUDE.md "Per-camera detection
        mode")."""
        expired = [k for k, v in self._vehicle_last_seen.items()
                   if (now_t - v["ts"]) > VEHICLE_CARD_DECAY_SECS]
        for k in expired:
            del self._vehicle_last_seen[k]

        cards = []
        for v in self._vehicle_last_seen.values():
            card = dict(v)
            card.pop("bbox", None)
            cards.append(card)
            v["is_new_event"] = False  # fires (True) for exactly one publish, then decays

        existing = latest_results.get(self.device_id)
        if not isinstance(existing, dict):
            existing = {"device_id": self.device_id}
        existing["vehicles"] = cards
        latest_results[self.device_id] = existing

    # -- lifter (forklift) zone authorization --------------------------------

    def _lifter_body_confirmed(self, bbox: list[int], now_t: float) -> bool:
        """Gate for the security concern in CLAUDE.md "Lifter zone
        authorization" > "The vehicle-body presence gate": a decoded QR/tag
        reading is only trusted if a vehicle-shaped body was ALSO detected
        at roughly the same place, on a reasonably fresh tick — otherwise
        anyone holding a printed copy of the QR up to the camera reads
        identically to the real card bolted to a real lifter.

        Returns True unconditionally when `VISION_LIFTER_REQUIRE_BODY=0`
        (gate turned off). Otherwise fails CLOSED (returns False) when the
        cache is empty or stale — a missing/old confirmation must not be
        treated as "no gate to check", or the security property this exists
        for silently stops applying the moment the body detector lags
        behind. See lifter_detection/body.py's module docstring for why
        this is a weak COCO-class proxy, not a true forklift detector."""
        if not LIFTER_REQUIRE_BODY:
            return True
        # Weights missing / failed to load → Null detector. Do not fail every
        # reading closed (that would brick the whole lifter feature); the
        # factory already logged `[LifterBody] !` once.
        if isinstance(_get_lifter_body_detector(), NullLifterBodyDetector):
            return True
        if not self._lifter_body_boxes:
            return False
        if (now_t - self._lifter_body_boxes_ts) > LIFTER_BODY_CACHE_TTL:
            return False
        center = bbox_center(bbox)
        return any(
            point_in_expanded_bbox(center, body_bbox, LIFTER_BODY_MARGIN_PX)
            for body_bbox in self._lifter_body_boxes
        )

    def _lifter_loop_tick(self, now_t: float, gate: str, cam_zone: str) -> None:
        """One lifter-detection iteration across BOTH channels.

        QR runs every tick, unthrottled — `cv2.QRCodeDetector` is plain
        OpenCV (no model, no lock), so there is nothing here for
        `_effective_lifter_interval()` to protect. A decoded `VAI-LFT:NNN`
        payload is immediate exact identity — authorize same tick, mirroring
        the fast-path trick `_vehicle_loop_tick` already uses for a
        registry-hit plate.

        The tag-number channel (YOLO detect + shared PaddleOCR, digits-only
        post-filter) is throttled independently via
        `_effective_lifter_interval()` and takes the SAME `YOLO_MODEL_LOCK`/
        `OCR_MODEL_LOCK` the vehicle path uses — see CLAUDE.md "Threading &
        concurrency" for why those are shared VRAM/thread-safety bounds, not
        per-detector locks. ⚠️ UNCALIBRATED until a dedicated model exists —
        see lifter_detection/detect.py.

        `cam_zone` is this camera's configured zone (or "" if none) — the
        one thing this pipeline needs that `_vehicle_loop_tick` does not,
        since lifter authorization is zone-scoped and vehicle's isn't yet.

        Every reading from EITHER channel additionally passes
        `_lifter_body_confirmed()` before authorization — a decoded QR/tag
        alone is not trusted; a vehicle-shaped body must also have been
        detected nearby on a fresh tick. See lifter_detection/body.py and
        CLAUDE.md "Lifter zone authorization" for why (closes the "hold a
        printed QR up to any camera" gap) and its accuracy caveat (COCO has
        no forklift class — this is a proxy, not a calibrated detector).
        """
        with self._frame_lock:
            orig = None if self._latest_orig is None else self._latest_orig.copy()
        if orig is None:
            self._publish_lifter_cards(now_t)
            return

        _roi = self.camera.get("detection_roi")

        # ── QR channel — every tick ──────────────────────────────────────
        try:
            qr_readings = self._qr_reader.read(orig)
        except Exception as e:
            print(f"[Lifter] QR decode failed on {self.device_id}: {e}")
            qr_readings = []

        if _roi and qr_readings:
            oh0, ow0 = orig.shape[:2]
            qr_readings = [r for r in qr_readings if bbox_center_in_roi(r.bbox, ow0, oh0, _roi)]

        for reading in qr_readings:
            if not self._lifter_body_confirmed(reading.bbox, now_t):
                continue
            self._authorize_and_log_lifter(
                reading.tag_normalized, "qr", 1.0, 1.0, reading.bbox,
                orig, gate, cam_zone, now_t,
            )

        # ── Tag-number channel — own throttle, shares YOLO/OCR locks ──────
        if (now_t - self._lifter_last_infer) >= _effective_lifter_interval():
            self._lifter_last_infer = now_t
            if _acquire_global_infer_slot():
                try:
                    # Vehicle-body presence gate — refreshed on this SAME
                    # throttle (it's another YOLO forward pass, same cost
                    # class as the tag detector below), cached for the QR
                    # channel's unthrottled checks above/below to read.
                    try:
                        body_detector = _get_lifter_body_detector()
                        with YOLO_MODEL_LOCK:
                            body_dets = body_detector.detect(orig)
                        self._lifter_body_boxes = [d.bbox for d in body_dets]
                        self._lifter_body_boxes_ts = now_t
                    except Exception as e:
                        print(f"[Lifter] body-presence detection failed on {self.device_id}: {e}")

                    detector = _get_lifter_tag_detector()
                    with YOLO_MODEL_LOCK:
                        tag_boxes = detector.detect(orig)

                    if _roi and tag_boxes:
                        oh0, ow0 = orig.shape[:2]
                        tag_boxes = [
                            d for d in tag_boxes
                            if bbox_center_in_roi(d.bbox, ow0, oh0, _roi)
                        ]

                    ocr = _get_plate_ocr()
                    triples: list[tuple[list[int], str | None, float]] = []
                    for det in tag_boxes:
                        crop = crop_plate(orig, det.bbox)
                        pre = preprocess_plate(crop) if crop is not None else None
                        reading = None
                        if pre is not None:
                            with OCR_MODEL_LOCK:
                                reading = ocr.read(pre)
                        # Digits-only post-filter — reuses the shared plate
                        # OCR instance (which returns an alphabet-filtered
                        # letters+digits string meant for plates), never a
                        # second model. A lifter tag is numeric-only, so any
                        # letter PaddleOCR hallucinated onto the crop is
                        # dropped here rather than corrupting the vote.
                        digits = None
                        if reading is not None:
                            digits = "".join(c for c in reading.text if c.isdigit()) or None
                        triples.append((det.bbox, digits, reading.confidence if reading else 0.0))

                    # Registry fast-path: a digits reading that already
                    # matches a registered lifter authorizes immediately,
                    # mirroring the vehicle registry fast-check — waiting
                    # for 2-3 identical raw OCR strings is unnecessary once
                    # the exact identity is already confirmed.
                    for bbox, digits, conf in triples:
                        if digits and database.get_lifter_by_tag(digits) is not None \
                                and self._lifter_body_confirmed(bbox, now_t):
                            self._authorize_and_log_lifter(
                                digits, "tag", conf, 1.0, bbox, orig, gate, cam_zone, now_t,
                            )

                    stable_readings = self._lifter_aggregator.update(triples, now_t)
                    for reading in stable_readings:
                        if not self._lifter_body_confirmed(reading.bbox, now_t):
                            continue
                        self._authorize_and_log_lifter(
                            reading.text, "tag", reading.confidence, reading.agreement,
                            reading.bbox, orig, gate, cam_zone, now_t,
                        )
                except Exception as e:
                    print(f"[Lifter] tag-number inference failed on {self.device_id}: {e}")

        self._publish_lifter_cards(now_t)

    def _authorize_and_log_lifter(
        self, text: str, channel: str, confidence: float, agreement: float,
        bbox: list[int], orig, gate: str, cam_zone: str, now_t: float,
    ) -> None:
        """A lifter identity was just read (QR: immediately; tag-OCR: after
        the aggregator's vote settled) — get the (cooldown-gated, FAIL-
        CLOSED-on-no-zone) authorization decision and, if it's a genuinely
        new event, log it + alert + refresh this lifter's live-card cache.
        Mirrors `_authorize_and_log` for vehicles, with the added `channel`
        field and the zone-aware decision `LifterAuthorizer` makes that
        `VehicleAuthorizer` has no equivalent of."""
        with _lifter_auth_lock:
            decision = _lifter_authorizer.evaluate(
                text, channel, cam_zone, confidence, agreement, bbox, now_t,
            )

        if decision is None:
            # Suppressed by cooldown — the SAME resolved identity produced
            # an event recently, possibly via the OTHER channel (cooldown is
            # keyed by tag_normalized, not by channel, precisely so a QR hit
            # and a tag-OCR hit of one physical lifter collapse into one
            # event). Still refresh the card's timestamp so it doesn't decay
            # while the lifter is plainly still there.
            cached = self._lifter_last_seen.get(text)
            if cached is not None:
                cached["ts"] = now_t
                cached["bbox"] = bbox
            return

        lifter = decision.lifter or {}
        tag_img = ""
        scene_img = ""
        try:
            self.frame_count += 1
            if bbox and any(bbox):
                crop = crop_plate(orig, bbox)
                if crop is not None:
                    tag_img = _save_access_snapshot(crop, "lifter_tag", self.frame_count)
            scene_img = _save_access_snapshot(orig, "lifter", self.frame_count)
        except Exception as e:
            print(f"[Lifter] snapshot failed: {e}")

        self._clip_recorder.on_event(now_t)

        display = lifter.get("name") or ""
        if not display:
            shown_tag = lifter.get("tag_number") or text
            display = f"Lifter {shown_tag}"

        threading.Thread(
            target=database.log_lifter_event,
            kwargs={
                "tag_number":  lifter.get("tag_number") or text,
                "decision":    decision.decision.value,
                "channel":     channel,
                "lifter_id":   lifter.get("id") if decision.decision != LifterDecision.UNAUTHORIZED else None,
                "name":        lifter.get("name", "") or "",
                "lifter_type": lifter.get("lifter_type", "") or "",
                "confidence":  confidence,
                "agreement":   agreement,
                "reason":      decision.reason,
                "tag_image":   tag_img,
                "scene_image": scene_img,
                "camera_id":   self.camera_id,
                "gate":        gate,
                "zone_name":   cam_zone,
                "zone_id":     self.camera.get("zone_id"),
            },
            daemon=True,
        ).start()

        if decision.decision == LifterDecision.AUTHORIZED:
            welcome_announce.enqueue_lifter(display)

        # Mirrors access_logs/vehicle: only non-authorized outcomes raise an
        # alert — an authorized lifter entering its cleared zone is not an
        # incident. zone_violation/unauthorized are the "somewhere it should
        # not be" outcomes and get the higher severity; denied (disabled
        # lifter) and review_required (likely OCR misread) are informational.
        if decision.decision != LifterDecision.AUTHORIZED:
            severity = ("high" if decision.decision in
                        (LifterDecision.ZONE_VIOLATION, LifterDecision.UNAUTHORIZED) else "medium")
            desc = f"Lifter {display} {decision.decision.value.replace('_', ' ')} at {gate} - {decision.reason}"
            threading.Thread(
                target=database.create_alert,
                kwargs={"type": f"lifter_{decision.decision.value}", "severity": severity,
                        "description": desc, "gate": gate},
                daemon=True,
            ).start()

        self._lifter_last_seen[text] = {
            "tag_number":   lifter.get("tag_number") or text,
            "name":         display,
            "lifter_type":  lifter.get("lifter_type", "") or "",
            "decision":     decision.decision.value,
            "channel":      channel,
            "confidence":   confidence,
            "image":        scene_img,
            "bbox":         bbox,
            "ts":           now_t,
            "is_new_event": True,
        }

        print(f"[Lifter] {display} {decision.decision.value.upper()} ({channel}) at {gate} "
              f"conf={confidence:.2f} agreement={agreement:.2f} - {decision.reason}")

    def _publish_lifter_cards(self, now_t: float) -> None:
        """Merge currently-live lifter cards into `latest_results` WITHOUT
        clobbering whatever the face/fire/vehicle path already wrote this
        pass — mirrors `_publish_vehicle_cards` exactly."""
        expired = [k for k, v in self._lifter_last_seen.items()
                   if (now_t - v["ts"]) > LIFTER_CARD_DECAY_SECS]
        for k in expired:
            del self._lifter_last_seen[k]

        cards = []
        for v in self._lifter_last_seen.values():
            card = dict(v)
            card.pop("bbox", None)
            cards.append(card)
            v["is_new_event"] = False  # fires (True) for exactly one publish, then decays

        existing = latest_results.get(self.device_id)
        if not isinstance(existing, dict):
            existing = {"device_id": self.device_id}
        existing["lifters"] = cards
        latest_results[self.device_id] = existing

    def _inference_loop_supervisor(self) -> None:
        """Keep `_inference_loop` running for this camera's whole lifetime.

        `_inference_loop` is one long-lived `while self.running:` loop with
        no top-level try/except of its own (it's ~500 lines covering face,
        fire, vehicle and ROI/relay dispatch — a single uncaught edge case
        anywhere in there, e.g. a malformed zone record or a library
        exception, used to end the `threading.Thread` permanently). The
        capture loop (`run()`) is a SEPARATE thread and keeps decoding and
        streaming video regardless, so the camera looked "live" on the
        monitor while silently never recognising, logging, or unlocking
        anything again — the exact "camera gets stuck, only a full backend
        restart fixes it" symptom. All of `_inference_loop`'s state (zone
        cache, dedup trackers, pose bins, ...) is local to the call, so
        re-entering it after a crash is a clean restart, not a resume — a
        few frames are skipped, not corrupted.
        """
        backoff = 1.0
        while self.running:
            try:
                self._inference_loop()
            except Exception as exc:
                print(f"[{self.device_id}] ! Inference loop crashed: {exc!r} "
                      f"- restarting in {backoff:.0f}s")
                time.sleep(backoff)
                # Cap the backoff so a persistently-failing camera (e.g. a
                # bad detection_roi that trips on every frame) settles into
                # retrying every 30s instead of spinning at 1 Hz forever,
                # while a one-off transient error still recovers in ~1s.
                backoff = min(30.0, backoff * 2.0)
            else:
                break   # _inference_loop only returns when self.running went False

    def _inference_loop(self) -> None:
        """Run face detection on a schedule — never blocks the live capture loop."""
        ZONE_DEBOUNCE_ON = 3
        # The relay is a self-expiring pulse (ON,led,buzzer,relay), not a latch
        # — the ESP turns it back off on its own after relay_sec regardless of
        # whether anyone told it to. Keeping it open for a lingering person
        # (and locking it once they leave) is `relay_arbiter`'s job now; this
        # loop only votes. `zone_esp_on` tracks whether THIS camera is
        # currently voting, not the door's actual state.
        zone_esp_on      = False
        zone_on_frames   = 0

        _emp_zones: dict[str, list[str]] = {}
        _emp_zone_ids: dict[str, list[int]] = {}
        _cam_zone:  str   = self.camera.get("zone_name", "") or ""
        _cam_zone_id = self.camera.get("zone_id")
        _gate:      str   = self.camera.get("gate_label", "") or _cam_zone or "Main Entrance"
        _zone_ts:   float = 0.0
        ZONE_TTL:   float = 30.0

        logged_faces:   dict[str, float] = {}   # recognized employees → last log ts
        alert_debounce: dict[str, float] = {}   # recognized employees → last alert ts
        unknown_tracks: list[dict]       = []   # unknown people, tracked by position

        # Phase-2 passive augmentation state (only used when VISION_AUGMENT_ENABLED)
        augment_last: dict[str, float]        = {}   # name → last augment ts (cooldown)
        augment_day:  dict[str, tuple]        = {}   # name → (yyyymmdd, count) (daily cap)
        last_augment_eval = 0.0

        last_infer = 0.0
        last_face_seen = 0.0   # drives burst mode (see INFERENCE_BURST_WINDOW)
        infer_interval = _effective_infer_interval()
        # Throughput accounting (see the [Perf] report below).
        perf_frames, perf_cost, perf_since = 0, 0.0, time.time()

        while self.running:
            now_t = time.time()

            # ── Capability gate ──────────────────────────────────────────
            # Four independent flags now (see __init__), not a single 'face'
            # | 'fire' | 'off' switch every camera obeyed exclusively. Vehicle
            # detection runs on its own throttle regardless of face/fire —
            # it never blocks either path below. Face and fire stay mutually
            # exclusive (the database layer rejects both being on at once),
            # so fire still `continue`s before ever reaching the face path.
            # Shutter monitoring is not gated here at all — it reads
            # `_latest_orig` from a separate always-on thread and does not
            # care what this loop is doing (see CLAUDE.md "Shutter
            # monitoring").
            #
            # A capability change always restarts this worker with a fresh
            # `camera` dict (PATCH /api/cameras/{id} -> restart_all_workers),
            # so — unlike the old global switch, which could flip under a
            # single long-lived worker mid-loop — there is no live transition
            # to detect or clean up here. `CameraWorker.stop()` already calls
            # `relay.release(self.device_id)` on every restart, which is the
            # multi-camera-safe way to stop voting for the door; a blanket
            # `force_lock()` on a capability change would be WRONG here, since
            # it would drop the door out from under any OTHER camera still
            # legitimately holding it open.
            if not (self._face_enabled or self._fire_enabled or self._vehicle_enabled or self._lifter_enabled):
                time.sleep(0.2)
                continue

            if (now_t - _zone_ts) >= ZONE_TTL:
                _zone_ts = now_t
                _emp_zone_ids = database.get_all_employee_zone_ids()
                _emp_zones = database.get_all_employee_zone_names()
                for cam in database.get_cameras():
                    if cam["id"] == self.camera_id:
                        _cam_zone_id = cam.get("zone_id")
                        _cam_zone = cam.get("zone_name", "") or ""
                        _gate = cam.get("gate_label", "") or _cam_zone or "Main Entrance"
                        self.camera["zone_id"] = _cam_zone_id
                        self.camera["zone_name"] = _cam_zone
                        self.camera["gate_label"] = cam.get("gate_label", "") or ""
                        self._auth_mode = cam.get("auth_mode") or "camera_relay"
                        break

            if self._vehicle_enabled:
                self._vehicle_loop_tick(now_t, _gate)

            if self._lifter_enabled:
                self._lifter_loop_tick(now_t, _gate, _cam_zone)

            if self._fire_enabled:
                self._fire_loop_tick(now_t, _gate)
                continue

            if not self._face_enabled:
                time.sleep(0.05)
                continue

            if (now_t - last_infer) < infer_interval:
                time.sleep(0.01)
                continue

            with self._frame_lock:
                has_frame = self._latest_orig is not None
            if not has_frame:
                time.sleep(0.02)
                continue

            if not _acquire_global_infer_slot():
                time.sleep(0.005)   # yield instead of busy-spinning on the slot
                continue

            last_infer = now_t

            # Skip check BEFORE the full-res copy + resize — skipped ticks
            # used to pay for both anyway, wasting CPU the stream could use.
            # Burst mode: while faces are in view, skip the skip — run every
            # tick so a crowd/fast walker gets maximum recognition passes.
            self.frame_count += 1
            in_burst = (
                INFERENCE_BURST_WINDOW > 0
                and (now_t - last_face_seen) <= INFERENCE_BURST_WINDOW
            )
            if not in_burst and self.frame_count % INFERENCE_FRAME_SKIP != 0:
                continue

            with self._frame_lock:
                orig = None if self._latest_orig is None else self._latest_orig.copy()
            if orig is None:
                continue

            orig_h, orig_w = orig.shape[:2]
            # Optional centre zoom (VISION_INFER_ZOOM) — crops the doorway
            # region before the 640×480 resize so distant heads aren't
            # postage-stamp sized for ArcFace. Refine (inside process_frame)
            # then handles any face that is still small.
            zoom_x0 = zoom_y0 = 0
            zoom_cw, zoom_ch = orig_w, orig_h
            infer_src = orig
            if INFER_ZOOM > 1.0 + 1e-3:
                zoom_cw = max(INFER_WIDTH, int(round(orig_w / INFER_ZOOM)))
                zoom_ch = max(INFER_HEIGHT, int(round(orig_h / INFER_ZOOM)))
                zoom_x0 = max(0, (orig_w - zoom_cw) // 2)
                zoom_y0 = max(0, (orig_h - zoom_ch) // 2)
                infer_src = orig[zoom_y0:zoom_y0 + zoom_ch, zoom_x0:zoom_x0 + zoom_cw]

            if infer_src.shape[1] != INFER_WIDTH or infer_src.shape[0] != INFER_HEIGHT:
                frame = cv2.resize(infer_src, (INFER_WIDTH, INFER_HEIGHT))
            else:
                frame = infer_src
            # sx/sy map infer-space boxes → the *infer_src* crop; crop saves
            # and unknown-track geometry still want full-frame coords, so
            # callers that crop from orig also add zoom_x0/y0 below.
            sx = zoom_cw / INFER_WIDTH
            sy = zoom_ch / INFER_HEIGHT

            with FACE_MODEL_LOCK:
                # Pass infer_src (the post-zoom, pre-resize region — equals `orig`
                # when VISION_INFER_ZOOM is off) so recognition aligns faces at the
                # true camera aspect (no squash) — see VisionPipeline.process_frame.
                _, result = self.pipeline.process_frame(frame, orig=infer_src)

            # Remap zoomed-infer boxes/landmarks into full-frame 640 space so
            # overlays, crops, and unknown tracks all keep working unchanged.
            if INFER_ZOOM > 1.0 + 1e-3 and result.faces:
                for f in result.faces:
                    if f.bbox and len(f.bbox) >= 4:
                        bx, by, bw, bh = f.bbox[:4]
                        ox = zoom_x0 + bx * sx
                        oy = zoom_y0 + by * sy
                        f.bbox = [
                            ox * INFER_WIDTH / orig_w,
                            oy * INFER_HEIGHT / orig_h,
                            bw * sx * INFER_WIDTH / orig_w,
                            bh * sy * INFER_HEIGHT / orig_h,
                        ]
                    if f.landmarks:
                        f.landmarks = [
                            [
                                (zoom_x0 + lx * sx) * INFER_WIDTH / orig_w,
                                (zoom_y0 + ly * sy) * INFER_HEIGHT / orig_h,
                            ]
                            for lx, ly in f.landmarks
                        ]
            sx = orig_w / INFER_WIDTH
            sy = orig_h / INFER_HEIGHT

            # Throughput accounting. Detection cost scales ~1.7x from 640x480 to
            # 960x540 (measured), so a geometry bump and a rate bump multiply.
            # Report what the loop ACTUALLY achieves instead of trusting the
            # configured target: if the pipeline costs more than its slot, the
            # camera silently runs slower than configured and the global
            # FACE_MODEL_LOCK starves streaming, which shows up as feed lag.
            perf_frames += 1
            perf_cost += float(getattr(result, "processing_time_ms", 0.0))
            if (now_t - perf_since) >= PERF_REPORT_SECS:
                achieved = perf_frames / max(1e-6, now_t - perf_since)
                mean_ms  = perf_cost / max(1, perf_frames)
                target   = 1.0 / max(1e-6, infer_interval)
                # Saturated = the work itself no longer fits the slot.
                if mean_ms > (infer_interval * 1000.0):
                    print(
                        f"[Perf] {self.device_id}: SATURATED - {mean_ms:.0f} ms/frame "
                        f"exceeds the {infer_interval * 1000.0:.0f} ms slot; "
                        f"achieved {achieved:.1f} Hz vs {target:.1f} Hz target. "
                        f"Raise INFERENCE_MIN_INTERVAL or lower INFER_WIDTH/HEIGHT."
                    )
                elif _DEBUG_PERF:
                    print(
                        f"[Perf] {self.device_id}: {achieved:.1f} Hz "
                        f"(target {target:.1f}), {mean_ms:.0f} ms/frame"
                    )
                perf_frames, perf_cost, perf_since = 0, 0.0, now_t

            # Evidence floor (see LOG_MIN_DET_CONF). Drop weak/tiny detections
            # here, before anything downstream can act on them — overlay boxes,
            # the relay debounce, the enrolment queue, logs and clips all read
            # result.faces, and a branch that scores 0.6 is not a person.
            if result.faces:
                result.faces = [
                    f for f in result.faces if _detection_is_credible(f)
                ]

            # Detection-area restriction (Add/Edit Camera's drawn region, see
            # CLAUDE.md "Per-camera detection ROI"). f.bbox is in INFER_WIDTH×
            # INFER_HEIGHT space at this point (sx/sy above were computed for
            # the OPPOSITE direction, orig->infer scaling of overlays/crops —
            # this filter runs before any of that, straight off the detector).
            # An unset ROI (the default) is a no-op — every existing camera
            # keeps detecting the whole frame.
            _roi = self.camera.get("detection_roi")
            if _roi and result.faces:
                result.faces = [
                    f for f in result.faces
                    if bbox_center_in_roi(f.bbox, INFER_WIDTH, INFER_HEIGHT, _roi)
                ]

            if result.faces:
                last_face_seen = now_t

            face_states: list[str] = []
            zone_auth_count = 0
            for face in result.faces:
                f_name = face.name
                if not face.is_authorized:
                    face_states.append("missing")
                elif not _cam_zone_id and not _cam_zone:
                    face_states.append("authorized"); zone_auth_count += 1
                elif _cam_zone_id:
                    emp_ids = _emp_zone_ids.get(f_name, None)
                    if emp_ids is None:
                        face_states.append("authorized"); zone_auth_count += 1
                    elif int(_cam_zone_id) in emp_ids:
                        face_states.append("authorized"); zone_auth_count += 1
                    else:
                        face_states.append("unauthorized")
                else:
                    emp_zones = _emp_zones.get(f_name, None)
                    if emp_zones is None:
                        face_states.append("authorized"); zone_auth_count += 1
                    elif _cam_zone in emp_zones:
                        face_states.append("authorized"); zone_auth_count += 1
                    else:
                        face_states.append("unauthorized")

            with self._boxes_lock:
                self._draw_boxes = [
                    (
                        f.bbox[0], f.bbox[1], f.bbox[2], f.bbox[3], st,
                        _overlay_label(st, f.name, f.tracker_id),
                        self._overlay_ids.for_face(f.name, st, f.bbox, now_t),
                    )
                    for f, st in zip(result.faces, face_states)
                    if f.bbox and len(f.bbox) >= 4
                ]

            has_missing = "missing" in face_states
            if not has_missing:
                self._enroll_candidate = {
                    "score": 0.0, "sharpness": 0.0, "aligned": None, "since": 0.0,
                }
                self._last_enroll_eval = 0.0
            else:
                for f, st in zip(result.faces, face_states):
                    if st != "missing" or not f.bbox:
                        continue
                    crop = self._make_crop(orig, f.bbox, sx, sy, orig_w, orig_h)
                    if crop is None:
                        continue
                    if (now_t - self._last_preview["ts"]) >= PREVIEW_CAPTURE_INTERVAL:
                        try:
                            pfn = _save_preview_face(crop)
                            self._last_preview = {"file": pfn, "ts": now_t}
                        except Exception:
                            pass
                        break

                if (now_t - self._last_enroll_eval) >= ENROLL_EVAL_INTERVAL:
                    self._last_enroll_eval = now_t
                    best_score    = self._enroll_candidate["score"]
                    best_sharp    = self._enroll_candidate["sharpness"]
                    best_aligned  = self._enroll_candidate["aligned"]
                    best_det_conf = 0.0
                    for f, st in zip(result.faces, face_states):
                        if st != "missing" or not f.bbox or not f.landmarks:
                            continue
                        crop = self._make_crop(orig, f.bbox, sx, sy, orig_w, orig_h)
                        if crop is None:
                            continue
                        if not _face_quality_ok(f, crop, min_det_conf=CAPTURE_MIN_DET_CONF):
                            continue
                        if not _face_fills_crop(f, crop, sx, sy):
                            continue

                        try:
                            # Align from the undistorted original (true aspect),
                            # scaling detection-space landmarks into original space.
                            # The saved crop feeds the live monitor's "Unknown
                            # person" card, so it must share the live-recognition
                            # geometry (see _save_aligned_face below).
                            lm = np.array(f.landmarks, dtype=np.float32) * np.array([sx, sy], dtype=np.float32)
                            aligned = align_face(orig, lm)
                        except Exception:
                            continue
                        if aligned is None:
                            continue

                        det_conf = float(getattr(f, "detection_confidence", 0.0))
                        score, aligned_sharp = _enrollment_score(aligned, det_conf)
                        if not _passes_registration_quality(f, crop, aligned, score, sx, sy):
                            continue
                        if (score, aligned_sharp) > (best_score, best_sharp):
                            best_score    = score
                            best_sharp    = aligned_sharp
                            best_aligned  = aligned.copy()
                            best_det_conf = det_conf

                    if best_aligned is not None:
                        elapsed     = now_t - self._last_missing["ts"]
                        first_save  = not self._last_missing.get("file")
                        if first_save or elapsed >= MISSING_CAPTURE_INTERVAL:
                            try:
                                fn = _save_aligned_face(
                                    best_aligned, best_score, _gate,
                                    sharpness=best_sharp,
                                    det_conf=best_det_conf,
                                )
                                self._last_missing = {
                                    "file": fn, "ts": now_t, "score": best_score,
                                }
                                print(f"[Capture] Saved enrolment face {fn} "
                                      f"(score={best_score:.2f}, sharp={best_sharp:.0f})")
                            except Exception as cap_err:
                                print(f"[Capture] Save failed: {cap_err}")
                            self._enroll_candidate = {
                                "score": 0.0, "sharpness": 0.0, "aligned": None, "since": 0.0,
                            }
                        else:
                            self._enroll_candidate = {
                                "score":     best_score,
                                "sharpness": best_sharp,
                                "aligned":   best_aligned,
                                "since":     now_t,
                            }

            # Phase 2 — passive self-augmentation of AUTHORIZED faces, on the same
            # throttled tick as the unknown-enrolment evaluator. Fully OFF unless
            # VISION_AUGMENT_ENABLED. Wrapped so it can never disturb the loop.
            if AUGMENT_ENABLED and (now_t - last_augment_eval) >= ENROLL_EVAL_INTERVAL:
                last_augment_eval = now_t
                try:
                    self._augment_authorized(
                        result, face_states, frame, orig, sx, sy, orig_w, orig_h,
                        _gate, augment_last, augment_day, now_t,
                    )
                except Exception as aug_err:
                    print(f"[Augment] eval failed: {aug_err}")

            # ESP door: authorized face (zone-cleared) → ask the arbiter to hold
            # the door open. The pulse cadence, the refresh (the relay
            # self-expires) and the auto-lock all live in relay_arbiter, so
            # several cameras can request at once without fighting each other.
            if zone_auth_count > 0:
                zone_on_frames += 1
            else:
                zone_on_frames = 0

            # A camera with a specific relay assigned (Hardware tab —
            # multi-relay factory deployment) votes on ITS OWN arbiter
            # instead of the single legacy door, so "person at the main
            # gate" never fires a relay wired to a different gate. No
            # assignment = the original single-door behaviour, unchanged.
            assigned_relay_id = self.camera.get("relay_id")
            auth_mode = getattr(self, "_auth_mode", None) or self.camera.get("auth_mode") or "camera_relay"
            may_unlock = auth_mode == "camera_relay"
            if may_unlock:
                try:
                    from hrm.attendance import within_access_hours
                    if not within_access_hours(_cam_zone, zone_id=_cam_zone_id):
                        may_unlock = False
                except Exception:
                    # Fail closed: a broken hours check must not open the door.
                    may_unlock = False
            if auth_mode in ("zkteco", "surveillance"):
                may_unlock = False
            if self.controls_esp and assigned_relay_id:
                if may_unlock and zone_on_frames >= ZONE_DEBOUNCE_ON:
                    relay_manager.manager.request_unlock(int(assigned_relay_id), self.device_id)
                # Deliberately NO release() here — see the comment on the
                # legacy branch below; the same reasoning applies per-relay.
                zone_esp_on = relay_manager.manager.is_unlocked(int(assigned_relay_id))
                state.esp_unlocked = zone_esp_on
            elif self.controls_esp and door_relay.DOOR_ENABLED:
                if may_unlock and zone_on_frames >= ZONE_DEBOUNCE_ON:
                    relay.request_unlock(self.device_id)
                # Deliberately NO release() here: losing the face for a single
                # pass (a turned head mid-walk, one dropped frame) must not
                # drop the door. The arbiter ages a stale request out over
                # hold_secs, which preserves the old auto-lock grace period.
                zone_esp_on = relay.is_unlocked()
                state.esp_unlocked = zone_esp_on

            # Per-pass shared state: a crowd wave can make a dozen faces loggable
            # in ONE pass. They all come from the same frame, so one snapshot per
            # access-state and one clip session cover every row — the old code
            # resized + encoded the full frame once PER FACE and spawned a DB
            # thread per face, which is exactly when the CPU is busiest.
            snap_cache: dict[str, str] = {}
            pass_clip_id: int | None = None
            pending_events: list[dict] = []
            pending_alerts: list[dict] = []

            for face, astate in zip(result.faces, face_states):
                f_name  = face.name
                display = f_name.replace("_", " ").title() if astate != "missing" else "Unknown"

                # Choose a dedup slot. Recognized employees dedup by identity so a
                # lingering/returning person isn't re-logged every pass. Unknown
                # faces all share the name "Unknown", so they instead dedup by a
                # per-position track — otherwise every distinct stranger would
                # collapse into one log entry per window.
                track = None
                if astate == "missing" and face.bbox and len(face.bbox) >= 4:
                    track      = _match_unknown_track(face.bbox, unknown_tracks, now_t)
                    # Confirmation gate: a stranger must persist in one place
                    # across passes before we write anything. A recognized
                    # identity skips this — the match is already the evidence.
                    if track.get("hits", 1) < LOG_CONFIRM_FRAMES and track["last_log"] == 0.0:
                        continue
                    last_log   = track["last_log"]
                    last_alert = track["last_alert"]
                else:
                    last_log   = logged_faces.get(f_name, 0.0)
                    last_alert = alert_debounce.get(f_name, 0.0)

                if (now_t - last_log) >= LOG_DEBOUNCE_SECS:
                    if track is not None:
                        track["last_log"] = now_t
                    else:
                        logged_faces[f_name] = now_t

                    crop_fn = ""
                    if face.bbox:
                        crop_fn = snap_cache.get(astate, "")
                        if not crop_fn:
                            try:
                                fid = getattr(result, "frame_id", 0)
                                crop_fn = _save_access_snapshot(orig, astate, fid)
                                snap_cache[astate] = crop_fn
                            except Exception as crop_err:
                                print(f"[Capture] Snapshot failed: {crop_err}")

                    # Open/extend the per-camera event clip once per pass; every
                    # row logged in this pass shares the same video.
                    if pass_clip_id is None:
                        pass_clip_id = self._clip_recorder.on_event(now_t)

                    pending_events.append({
                        "name":          display,
                        "authorized":    astate == "authorized",
                        "confidence":    face.match_confidence,
                        "gate":          _gate,
                        "access_status": astate,
                        "face_image":    crop_fn,
                        "camera_id":     self.camera_id,
                        "zone_name":     _cam_zone or "",
                        "zone_id":       _cam_zone_id,
                        "employee_key":  "unknown" if astate == "missing" else f_name,
                        "clip_id":       pass_clip_id,
                    })
                    if astate == "authorized":
                        welcome_announce.enqueue(display)

                    if astate in ("unauthorized", "missing") and (now_t - last_alert) >= ALERT_DEBOUNCE_SECS:
                        if track is not None:
                            track["last_alert"] = now_t
                        else:
                            alert_debounce[f_name] = now_t
                        zk_watch = (getattr(self, "_auth_mode", "") or "camera_relay") in ("zkteco", "surveillance")
                        if zk_watch:
                            a_type, sev = "unauthorized_bypass", "high"
                            desc = (
                                f"Bypass at {_gate}: unknown person inside without a ZK punch"
                                if astate == "missing"
                                else f"Bypass at {_gate}: {display} not cleared for this zone"
                            )
                        elif astate == "unauthorized":
                            a_type, sev = "unauthorized", "medium"
                            desc = f"Zone violation: {display} attempted access at {_gate}"
                        else:
                            a_type, sev = "unknown_person", "high"
                            desc = f"Unknown person detected at {_gate}"
                        pending_alerts.append({"type": a_type, "severity": sev,
                                               "description": desc, "gate": _gate})
                    elif (
                        astate == "authorized"
                        and (getattr(self, "_auth_mode", "") or "camera_relay") == "zkteco"
                        and (now_t - last_alert) >= ALERT_DEBOUNCE_SECS
                    ):
                        try:
                            from hrm.store import recent_zk_punch
                            punched = recent_zk_punch(f_name, _cam_zone, zone_id=_cam_zone_id)
                        except Exception:
                            # Fail closed: a broken punch lookup must still alert.
                            punched = False
                        if not punched:
                            alert_debounce[f_name] = now_t
                            pending_alerts.append({
                                "type": "unauthorized_bypass",
                                "severity": "high",
                                "description": f"Bypass at {_gate}: {display} seen on camera without a ZKTeco punch",
                                "gate": _gate,
                            })

            # ONE background thread and ONE transaction for the whole pass —
            # never a thread per face.
            if pending_events or pending_alerts:
                def _flush(events=pending_events, alerts=pending_alerts):
                    try:
                        database.log_access_events(events)
                        for a in alerts:
                            database.create_alert(**a)
                    except Exception as db_err:
                        print(f"[DB] Batched event write failed: {db_err}")
                threading.Thread(target=_flush, daemon=True).start()

            missing_img   = ""
            missing_score = 0.0
            if self._last_missing.get("file"):
                mf = CAPTURED_FACES_DIR / self._last_missing["file"]
                if mf.is_file():
                    missing_img   = self._last_missing["file"]
                    missing_score = float(self._last_missing.get("score", 0.0))
            elif self._last_preview.get("file"):
                pf = CAPTURED_FACES_DIR / self._last_preview["file"]
                if pf.is_file():
                    missing_img = self._last_preview["file"]
            elif self._enroll_candidate.get("score", 0.0) >= CAPTURE_MIN_ENROLL_SCORE:
                missing_score = float(self._enroll_candidate["score"])

            # Merge, not replace — a camera can run face + vehicle together,
            # and both write this same dict every pass (see
            # _publish_vehicle_cards, and the mirrored merge in
            # _fire_loop_tick above).
            existing = latest_results.get(self.device_id)
            if not isinstance(existing, dict):
                existing = {}
            existing.update({
                "device_id": self.device_id,
                "faces": [
                    {
                        "name":             f.name,
                        "access_state":     astate,
                        "authorized":       f.is_authorized,
                        "confidence":       round(f.match_confidence, 3),
                        "capture_score":    round(missing_score, 3) if astate == "missing" else 0.0,
                        "authorized_zones": _emp_zones.get(f.name, []),
                        "camera_zone":      _cam_zone,
                        "from_cache":       f.from_cache,
                        "tracker_id":       f.tracker_id,
                        "bbox":             f.bbox,
                        "face_image":       missing_img if astate == "missing" else "",
                    }
                    for f, astate in zip(result.faces, face_states)
                ],
                "objects": [
                    {"label": o.label, "confidence": round(o.confidence, 3), "bbox": o.bbox}
                    for o in result.objects
                ],
                "authorized_count":   result.authorized_count,
                "unauthorized_count": result.unauthorized_count,
                "processing_ms":      result.processing_time_ms,
                "frame_id":           result.frame_id,
                "relay_on":           (
                    relay_manager.manager.is_unlocked(int(self.camera["relay_id"]))
                    if self.camera.get("relay_id") else relay.is_unlocked()
                ),
            })
            latest_results[self.device_id] = existing

    def stop(self) -> None:
        self.running = False
        # Stop voting for the door, or a removed/restarted camera would keep
        # it open for hold_secs after it is gone. Release BOTH the legacy
        # arbiter and (if assigned) this camera's own relay hardware — a
        # camera's assignment can also have just changed, so releasing only
        # one would leave a stale vote on whichever one it used a moment ago.
        relay.release(self.device_id)
        assigned_relay_id = self.camera.get("relay_id")
        if assigned_relay_id:
            relay_manager.manager.release(int(assigned_relay_id), self.device_id)
        # Clear immediately (synchronously, on the caller's thread) rather
        # than waiting for run()'s own cleanup at the bottom of the loop —
        # restart_all_workers() calls stop() then immediately relaunches, and
        # a device_id can be reused by a different camera row (edited IP,
        # deleted+recreated). Without this a brand-new worker's first
        # /video/frame poll can still return the OLD camera's last frame.
        latest_jpeg.pop(self.device_id, None)
        latest_jpeg_gen.pop(self.device_id, None)
        latest_frames.pop(self.device_id, None)
        latest_results.pop(self.device_id, None)

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        cap = self._open_capture()
        print(f"[{self.device_id}] Worker started — source: {self.source}")

        infer_thread = threading.Thread(target=self._inference_loop_supervisor, daemon=True)
        infer_thread.start()

        self._stream_encoder = _StreamEncoder(
            self.device_id, self._get_draw_boxes, lambda: self.running,
            trace_supplier=self._get_trace_annotator,
            # Shutter monitoring is independent of this camera's capability
            # flags (see CLAUDE.md), so the overlay is supplied unconditionally
            # — a camera with face/fire/vehicle all off still labels its
            # shutters. Reads a 2s cache, not SQLite, per frame.
            shutter_supplier=lambda: shutter_monitor.overlays_for_camera(self.camera_id),
        )
        self._stream_encoder.start()

        HEARTBEAT_INTERVAL = 10.0
        last_heartbeat     = 0.0
        fail_streak        = 0
        stall_streak       = 0
        decode_locked      = False

        while self.running:
            ret, orig, exhausted = self._read_latest_frame(cap, drain=decode_locked)

            # The drain never found a confirmed-live grab, over and over —
            # the backlog isn't shrinking, only the reconnect-on-failure path
            # would ever have caught this, and that path only fires when
            # grab() actually FAILS. Here every grab is succeeding (stale
            # frames decode fine), so nothing else notices. This is the
            # "monitor stuck minutes in the past with no error" bug.
            if ret and exhausted:
                stall_streak += 1
                if RTSP_DRAIN_STALL_LIMIT and stall_streak >= RTSP_DRAIN_STALL_LIMIT:
                    print(
                        f"[{self.device_id}] Live-edge drain stalled "
                        f"({stall_streak} full reads never caught up) - "
                        f"reconnecting to snap back to real time."
                    )
                    cap.release()
                    cap = self._open_capture()
                    stall_streak = 0
                    decode_locked = False
                    continue
            elif ret:
                stall_streak = 0

            if not ret or orig is None:
                fail_streak += 1
                # Stay on this RTSP session through one GOP. Reconnecting
                # here is what turned a missing IDR into a permanent offline.
                if fail_streak < STREAM_FAIL_RECONNECT:
                    if fail_streak == 1:
                        print(
                            f"[{self.device_id}] Waiting for a decodable frame "
                            f"(waiting for the next clean keyframe)..."
                        )
                    time.sleep(0.05)
                    continue
                print(f"[{self.device_id}] Stream lost - retrying in 3s...")
                cap.release()
                latest_frame_ts.pop(self.device_id, None)
                # Also drop the cached JPEG/frame — otherwise /video/frame
                # keeps serving the last-good image forever (it never 404s),
                # LiveFeed's fetch never fails, and the tile silently shows a
                # frozen/stale picture instead of the "Offline" state. This is
                # the "wrong IP shows the previous camera's view" bug: a wrong
                # IP never produces a frame, so the SAME stale bytes (this
                # camera's last-good frame, or another camera's if the
                # device_id was just reassigned) sit in `latest_jpeg` with
                # nothing to clear them until this point.
                latest_jpeg.pop(self.device_id, None)
                latest_jpeg_gen.pop(self.device_id, None)
                latest_frames.pop(self.device_id, None)
                with self._frame_lock:
                    self._latest_orig = None
                threading.Thread(
                    target=database.update_camera,
                    kwargs={"camera_id": self.camera_id, "status": "offline"},
                    daemon=True,
                ).start()
                time.sleep(3)
                if not self.running:
                    break
                cap = self._open_capture()
                fail_streak = 0
                stall_streak = 0
                decode_locked = False
                continue

            fail_streak = 0
            decode_locked = True

            now_t = time.time()
            # Publishing a decoded frame must never be able to kill this
            # thread — an exception here (e.g. a transient encoder hiccup)
            # used to fall straight through the while loop with no handler,
            # permanently ending the capture loop (video freezes, and with
            # it the inference loop's only source of frames) until a full
            # backend restart. One bad frame is now just a skipped publish.
            try:
                with self._frame_lock:
                    self._latest_orig = orig
                latest_frames[self.device_id]   = orig
                latest_frame_ts[self.device_id] = now_t
                # Always hand the newest frame to the encoder. The encoder
                # itself rate-limits (idle vs dashboard vs live-monitor), and
                # gating submits here at STREAM_TARGET_FPS used to cap the
                # kiosk below STREAM_LIVE_FPS and add up to one preview-frame
                # of extra glass-to-glass delay.
                self._stream_encoder.submit(orig)
            except Exception as pub_err:
                print(f"[{self.device_id}] Frame publish error: {pub_err}")

            # Feed the clip recorder from the already-encoded stream frame
            # (~free) and let it close finished sessions. Never allowed to break
            # the capture loop.
            try:
                self._clip_recorder.feed(now_t, latest_jpeg.get(self.device_id))
                self._clip_recorder.tick(now_t)
            except Exception as clip_err:
                print(f"[{self.device_id}] Clip recorder error: {clip_err}")

            if (now_t - last_heartbeat) >= HEARTBEAT_INTERVAL:
                last_heartbeat = now_t
                threading.Thread(
                    target=database.touch_camera_heartbeat,
                    args=(self.camera_id,),
                    daemon=True,
                ).start()

        cap.release()
        try:
            self._clip_recorder.close(time.time())
        except Exception:
            pass
        latest_frame_ts.pop(self.device_id, None)
        # A restart (camera edited/added) reuses device_ids; clear the cached
        # frame so the new worker starts from "no feed" rather than briefly
        # (or, if it never connects, permanently) showing whatever was last
        # decoded under this id.
        latest_jpeg.pop(self.device_id, None)
        latest_jpeg_gen.pop(self.device_id, None)
        latest_frames.pop(self.device_id, None)
        print(f"[{self.device_id}] Worker stopped.")


def _resolve_source(camera: dict, local_used: bool):
    """
    Decide the capture source for a camera row.
    Returns (source, consumes_local).
      • RTSP/HTTP URL in rtsp_url → that URL.
      • A bare integer in rtsp_url (e.g. "1") → that explicit USB device index —
        this is how you point a camera at a plugged-in USB webcam from the UI
        without a code change (a second webcam is usually index 1).
      • Otherwise the first URL-less camera uses LOCAL_CAMERA_INDEX (default 0);
        additional URL-less cameras can't share one webcam → (None, False).
    """
    rtsp = (camera.get("rtsp_url") or "").strip()
    if rtsp:
        if rtsp.isdigit():
            return int(rtsp), False   # explicit USB device index
        return rtsp, False
    if not local_used:
        return LOCAL_CAMERA_INDEX, True
    return None, False


def start_all_cameras() -> None:
    all_cameras = database.get_cameras()
    if not all_cameras:
        print("[Inference] No cameras registered — workers not started")
        return
    # Inactive cameras (see CLAUDE.md "Camera active/inactive") get NO worker
    # at all — not a paused one, not a reconnect-retry loop, nothing. This is
    # the actual resource win: zero capture thread, zero inference thread,
    # zero RTSP/USB handle, zero INFERENCE_LOCK contention. Filtering here
    # (rather than inside CameraWorker) also means an inactive camera never
    # claims the shared local-webcam slot below, so the next active URL-less
    # camera gets it instead.
    inactive = [c for c in all_cameras if not c.get("active", True)]
    cameras = [c for c in all_cameras if c.get("active", True)]
    if inactive:
        print(f"[Inference] {len(inactive)} camera(s) inactive, skipped: "
              f"{[c.get('device_id') or c['id'] for c in inactive]}")
    if not cameras:
        print("[Inference] No ACTIVE cameras — workers not started")
        return
    local_used = False
    launched   = 0
    for cam in cameras:
        source, consumes_local = _resolve_source(cam, local_used)
        if source is None:
            # No usable capture source (second local-only camera). Mark offline.
            database.update_camera(cam["id"], status="offline")
            continue
        if consumes_local:
            local_used = True
        worker = CameraWorker(cam, source)
        worker.start()
        camera_workers.append(worker)
        launched += 1
    print(f"[Inference] Launched {launched} camera worker(s)")


# ── Local webcam pause for guided browser enrolment ───────────────────────────
# The backend and the browser cannot share the same USB webcam. While the guided
# wizard is active we stop workers that use integer device indices (local USB).
_camera_pause_lock = threading.Lock()
_local_cameras_paused = False
_paused_local_cameras: list[tuple[dict, object]] = []   # (camera row, source)


def _worker_uses_local_webcam(worker: "CameraWorker") -> bool:
    return isinstance(worker.source, int)


def _active_enroll_session_count() -> int:
    with _enroll_sessions_lock:
        return len(_enroll_sessions)


def pause_local_cameras_for_enrollment() -> dict:
    """Stop local-USB camera workers so the browser can open the same webcam."""
    global camera_workers, _local_cameras_paused, _paused_local_cameras
    with _camera_pause_lock:
        if _local_cameras_paused:
            return {
                "paused": True,
                "already": True,
                "workers": len(_paused_local_cameras),
            }
        to_stop = [w for w in camera_workers if _worker_uses_local_webcam(w)]
        remaining = [w for w in camera_workers if not _worker_uses_local_webcam(w)]
        stopped_ids: list[str] = []
        for w in to_stop:
            w.stop()
            stopped_ids.append(w.device_id)
            _paused_local_cameras.append((w.camera, w.source))
            latest_jpeg.pop(w.device_id, None)
            latest_jpeg_gen.pop(w.device_id, None)
            latest_frames.pop(w.device_id, None)
            latest_results.pop(w.device_id, None)
            latest_frame_ts.pop(w.device_id, None)
        camera_workers = remaining
        _local_cameras_paused = bool(to_stop)
    if to_stop:
        # Give the OS a moment to release the USB handle before getUserMedia().
        time.sleep(0.7)
    return {
        "paused": True,
        "already": False,
        "workers": len(to_stop),
        "devices": stopped_ids,
    }


def resume_local_cameras_after_enrollment() -> dict:
    """Relaunch paused local-USB workers once enrolment no longer needs the webcam."""
    global camera_workers, _local_cameras_paused, _paused_local_cameras
    with _camera_pause_lock:
        if not _local_cameras_paused:
            return {"resumed": False, "reason": "not_paused"}
        saved = list(_paused_local_cameras)
        _paused_local_cameras = []
        _local_cameras_paused = False
    restarted: list[str] = []
    for cam, source in saved:
        worker = CameraWorker(cam, source)
        worker.start()
        camera_workers.append(worker)
        restarted.append(cam.get("device_id") or f"CAM-{cam['id']}")
    return {"resumed": True, "workers": len(restarted), "devices": restarted}


def _maybe_resume_local_cameras_after_enroll() -> None:
    if _active_enroll_session_count() == 0:
        resume_local_cameras_after_enrollment()


def restart_all_workers() -> None:
    """Stop all workers and relaunch from the current camera registry.
    Called after cameras are added / edited / removed so changes take effect
    without a full server restart."""
    global camera_workers, _local_cameras_paused, _paused_local_cameras
    for w in camera_workers:
        w.stop()
    camera_workers = []
    with _camera_pause_lock:
        _local_cameras_paused = False
        _paused_local_cameras = []
    # Give threads a moment to release their captures (RTSP/USB handles).
    time.sleep(0.4)
    start_all_cameras()


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _DEFAULT_CAM_ID, PRIMARY_DEVICE_ID

    print("[Backend] Initialising database ...")
    database.init_db()
    database.seed_default_zones()
    try:
        from face_recognition.recognize import list_enrolled_names as _enrolled
        from hrm.store import backfill_from_enrolled
        n = backfill_from_enrolled(_enrolled())
        if n:
            print(f"[HRM] Backfilled {n} employee row(s) from existing enrollments")
    except Exception as hrm_bf:
        print(f"[HRM] Employee backfill skipped: {hrm_bf}")
    _prune_old_clips()
    # Filesystem-only; run off the event loop so startup isn't delayed.
    threading.Thread(target=_prune_captured_faces, daemon=True).start()
    gate_auth.init_app_pin()
    gate_auth.init_admin_credentials()
    print(
        f"[Backend] Auth ready - admin={gate_auth.current_admin_username()!r}, "
        f"pin_gate={gate_auth.pin_gate_enabled()}"
    )

    cameras = database.get_cameras()
    if not cameras:
        cam = database.create_camera(
            name="Main Camera",
            location="Main Entrance",
            gate_label="Main Entrance",
            device_id="CAM-01",
            zone_name="Main Entrance",
        )
        _DEFAULT_CAM_ID   = cam["id"]
        PRIMARY_DEVICE_ID = cam["device_id"] or "CAM-01"
    else:
        _DEFAULT_CAM_ID   = cameras[0]["id"]
        PRIMARY_DEVICE_ID = cameras[0].get("device_id") or "CAM-01"
        if not cameras[0].get("zone_name"):
            database.update_camera(_DEFAULT_CAM_ID, zone_name="Main Entrance")

    # Cap PyTorch's slice of the card BEFORE any model touches CUDA — the
    # caching allocator honours the fraction set at the time it first
    # allocates, so this has to run ahead of the first detector load.
    apply_torch_memory_cap()
    log_device_summary()
    print("[Backend] Loading models ...")
    state.face_detector   = FaceDetector()
    state.face_recognizer = FaceRecognizer()
    state.object_detector = create_object_detector()
    state.registrar       = FaceRegistrar(state.face_detector, state.face_recognizer)
    state.recognizer      = state.face_recognizer

    print("[Backend] Starting camera workers ...")
    start_all_cameras()

    # Auto enrollment backup (embeddings + faces + zones) — create/refresh on boot
    print("[Backend] Refreshing enrollment backup ...")
    threading.Thread(target=enrollment_backup.ensure_backup_on_startup, daemon=True).start()

    # Container shutters. Deliberately NOT gated on vision_mode: this runs in
    # face mode and fire mode alike (see backend/shutter_monitor.py). With no
    # shutters configured the pass returns immediately, which is what makes an
    # always-on monitor safe to ship to sites that never use it.
    shutter_monitor.start(SHUTTER_HOOKS)
    from hrm import worker as hrm_worker
    hrm_worker.start()

    relay.start()

    cfg = door_relay.status()
    print(
        f"[Door] backend=hw584 enabled={cfg['enabled']} host={cfg['host']!r}"
    )
    print(f"[HW584] unlock={cfg.get('unlock_command')} lock={cfg.get('lock_command')}")

    # No-op unless VISION_CAPTION_ENABLED=1. Runs entirely out-of-process
    # against Ollama on the GPU; this backend stays CPU-only.
    caption_worker.start()
    welcome_announce.start()

    print("[Backend] Ready.")
    yield

    welcome_announce.stop()
    caption_worker.stop()
    from hrm import worker as hrm_worker
    hrm_worker.stop()
    for w in camera_workers:
        w.stop()
    relay.stop()
    if state.esp_unlocked or relay.is_unlocked():
        try:
            door_relay.lock()
        except Exception:
            pass
    print("[Backend] Shutdown.")


app = FastAPI(title="ZRK Access Authorization API", lifespan=lifespan)

from hrm.routes import staff as hrm_staff
from hrm.adms import adms as hrm_adms
app.include_router(hrm_staff)
app.include_router(hrm_adms)

# Explicit origins only. A wildcard regex + allow_credentials=True lets any
# site make credentialed requests; CSRF alone does not fix that.
# ALLOWED_ORIGINS adds tunnel / production domains without a code change, e.g.:
#   ALLOWED_ORIGINS=https://eye.zypherenterprise.com,http://192.168.1.10:3000
_extra_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
_cors_origins  = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
] + _extra_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["ETag"],
)


@app.middleware("http")
async def session_gate_middleware(request: Request, call_next):
    """Authenticate, then authorize, every API / video / WebSocket HTTP path.

    The authorization half is the real access boundary of this system. Before
    it existed, `path_requires_auth` accepted ANY valid session for EVERY path,
    so a gate tablet holding only the 6-digit kiosk PIN could POST
    /api/door/unlock and open the door, or DELETE an employee's biometric
    gallery. Only 3 of ~73 routes carried a require_admin guard.

    See backend/permissions.py for the map. It fails closed: an unmapped /api/
    path resolves to "admin".
    """
    import csrf as _csrf

    if request.method == "OPTIONS":
        return await call_next(request)

    path = request.url.path
    if not gate_auth.path_requires_auth(path):
        return await call_next(request)
    # Site branding is readable with no session: the login screen and the
    # anonymous kiosk render the logo before anyone has authenticated. Writes
    # to the same paths fall through and require admin.
    if permissions.is_public_read(path, request.method):
        return await call_next(request)

    session = gate_auth.session_from_request(request)
    if session is None:
        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})

    required = permissions.required_bundle(path, request.method)
    if required and not permissions.session_allows_any(session, required):
        return JSONResponse(
            status_code=403,
            content={"detail": "Your access level does not permit this action."},
        )

    if _csrf.requires_check(request.method, path) and not _csrf.check_request(request):
        try:
            import logutil as _log
            _log.warn("csrf_rejected", path=path, method=request.method)
        except Exception:
            pass
        return JSONResponse(
            status_code=403,
            content={"detail": "CSRF validation failed"},
        )

    response = await call_next(request)
    _csrf.ensure_csrf_cookie(request, response)
    return response


# ---------------------------------------------------------------------------
# MJPEG video stream (per-camera)
# ---------------------------------------------------------------------------

def _mjpeg_response(device_id: str) -> StreamingResponse:
    async def generate():
        last_payload: bytes | None = None
        try:
            while True:
                # An open MJPEG connection is a viewer too — without this the
                # encoder would drop this camera to the idle rate while someone
                # is actively watching it (this endpoint never re-enters the
                # /video/frame handler that normally marks it).
                _note_stream_viewer(device_id, live=True)
                frame = latest_jpeg.get(device_id)
                if frame and frame is not last_payload:
                    last_payload = frame
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                        + frame + b"\r\n"
                    )
                await asyncio.sleep(0.016)   # poll for new frames ~60 Hz
        except Exception:
            pass

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/video/stream/{device_id}")
async def mjpeg_stream_device(device_id: str):
    return _mjpeg_response(device_id)


@app.get("/video/stream")
async def mjpeg_stream():
    # DEPRECATED: alias for the primary camera only. Prefer
    # /video/stream/{device_id}. Remove once all clients are migrated.
    return _mjpeg_response(PRIMARY_DEVICE_ID)


@app.get("/video/frame/{device_id}")
async def video_frame(
    device_id: str,
    view: str = "",
    wait: int = 1,
    if_none_match: str | None = Header(None, alias="If-None-Match"),
):
    """Single newest JPEG frame — the client-paced live view.

    The frontend chains these requests (next fetch only after the previous
    frame rendered), so display latency can never accumulate: a slow link or
    a buffering proxy degrades to lower fps, NOT to a growing delay. The
    continuous MJPEG stream above has the opposite failure mode — any
    intermediary that buffers the multipart stream (Next.js rewrite proxy,
    kernel socket buffers on a congested link) queues frames for as long as
    it likes and the monitor drifts minutes behind while access logs stay
    current.

    `view=live` is the kiosk: it lifts this camera to STREAM_LIVE_* encode
    size/fps. Dashboard tiles omit it so they stay on the cheaper preview
    rate. `wait=1` (default) holds briefly for a JPEG newer than the
    client's ETag so the browser does not re-download a duplicate frame;
    a first paint (no ETag) returns immediately. Unchanged frames after
    the wait return 204 (not 304) so a PWA service worker cannot fail
    the fetch looking for a cached body.
    """
    live = view.strip().lower() == "live"
    _note_stream_viewer(device_id, live=live)

    client_tag = _etag_token(if_none_match)
    should_wait = bool(wait) and bool(client_tag)
    if should_wait:
        interval = (1.0 / STREAM_LIVE_FPS) if live else (1.0 / STREAM_TARGET_FPS)
        deadline = time.monotonic() + min(0.080, interval * 0.9)
        while time.monotonic() < deadline:
            gen = latest_jpeg_gen.get(device_id)
            if gen is not None and str(gen) != client_tag:
                break
            await asyncio.sleep(0.004)

    gen = latest_jpeg_gen.get(device_id)
    frame = latest_jpeg.get(device_id)
    if frame is None:
        raise HTTPException(404, "No frame available for this camera")

    etag = f'"{gen}"' if gen is not None else ""
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "X-Accel-Buffering": "no",
    }
    if etag:
        headers["ETag"] = etag
        if client_tag and str(gen) == client_tag:
            # 204, not 304: a PWA service worker has no cached body to
            # rehydrate a 304 from, and would surface it as a failed fetch.
            return Response(status_code=204, headers=headers)
    return Response(content=frame, media_type="image/jpeg", headers=headers)


# ---------------------------------------------------------------------------
# Detection results (polled by the live monitor overlay)
# ---------------------------------------------------------------------------

@app.get("/api/stream/result/{device_id}")
async def stream_result(device_id: str):
    # Shallow copy so the welcome flag never lands in the worker's live dict.
    data = latest_results.get(device_id, {})
    out = dict(data) if isinstance(data, dict) else {}
    out["welcome_announce"] = welcome_announce.is_enabled()
    # When the backend can reach a speaker, the kiosk must not also speak.
    out["welcome_on_backend"] = welcome_announce.host_can_speak()
    return out


# ---------------------------------------------------------------------------
# Metadata WebSocket (primary camera — backwards compatible)
# ---------------------------------------------------------------------------

@app.websocket("/ws/meta")
async def meta_stream(ws: WebSocket):
    admin_tok   = ws.cookies.get(gate_auth.ADMIN_COOKIE)
    monitor_tok = ws.cookies.get(gate_auth.MONITOR_COOKIE)
    legacy_tok  = ws.cookies.get(gate_auth.LEGACY_COOKIE)
    session = (
        gate_auth.decode_session_token(admin_tok) if admin_tok else None
    ) or (
        gate_auth.decode_session_token(monitor_tok, for_monitor=True) if monitor_tok else None
    ) or (
        gate_auth.decode_session_token(legacy_tok, for_monitor=True) if legacy_tok else None
    )
    if session is None:
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        while True:
            meta = latest_results.get(PRIMARY_DEVICE_ID)
            if meta:
                await ws.send_text(json.dumps(meta))
            await asyncio.sleep(0.066)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[WS/meta] {e}")


# ---------------------------------------------------------------------------
# Auth — admin login + monitor PIN gate
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    email: str
    password: str


class VerifyPinRequest(BaseModel):
    pin: str


async def _console_sign_in(identifier: str, password: str, request: Request, response: Response) -> dict:
    """One door for the administrator and for staff accounts.

    The administrator is checked first. A miss falls through to the staff
    table. Both failures share one 401 so the form is not an account oracle.
    A correct staff password on an inactive account is still 403.
    """
    ip = gate_auth.client_ip(request)
    bucket = gate_auth.login_bucket(ip)
    if gate_auth.locked_out(bucket):
        retry = gate_auth.retry_after_seconds(bucket)
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {max(1, retry // 60)} minutes.",
            headers={"Retry-After": str(retry)},
        )

    ident = (identifier or "").strip()
    if gate_auth.verify_admin_login(ident, password):
        email = gate_auth.current_admin_email()
        gate_auth.set_admin_cookie(response, email)
        return {"success": True, "role": "admin", "email": email}

    email = users.normalize_email(ident)
    record = None
    ok = False
    if users.valid_email(email):
        record = await asyncio.to_thread(users.get_by_email, email)
        ok = record is not None and await asyncio.to_thread(
            users.check_password, password, record["password_hash"]
        )
    if not ok:
        gate_auth.record_fail(bucket)
        raise HTTPException(status_code=401, detail="Invalid credentials")

    if record["status"] != users.STATUS_APPROVED:
        raise HTTPException(status_code=403, detail=users.INACTIVE_MESSAGE)

    await asyncio.to_thread(users.touch_login, int(record["id"]))
    gate_auth.set_user_cookie(response, record)
    return {
        "success": True,
        "role":    "user",
        "name":    record["name"],
        "email":   record["email"],
    }


@app.post("/api/auth/login")
async def admin_login(body: LoginRequest, request: Request, response: Response):
    # Credentials are env-seeded then DB-owned (see gate_auth.init_admin_credentials).
    # The same call also signs in a staff account, so the site has one login.
    return await _console_sign_in(body.email, body.password, request, response)


@app.post("/api/auth/verify-pin")
async def verify_pin(body: VerifyPinRequest, request: Request, response: Response):
    if not gate_auth.pin_gate_enabled():
        raise HTTPException(status_code=503, detail="PIN gate is not configured.")

    ip = gate_auth.client_ip(request)
    if gate_auth.pin_locked_out(ip):
        retry = gate_auth.retry_after_seconds(ip)
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {max(1, retry // 60)} minutes.",
            headers={"Retry-After": str(retry)},
        )

    pin = body.pin.strip()
    if not gate_auth.validate_pin_format(pin):
        gate_auth.record_pin_fail(ip)
        raise HTTPException(status_code=401, detail="Incorrect PIN")

    if not gate_auth.verify_pin(pin):
        gate_auth.record_pin_fail(ip)
        raise HTTPException(status_code=401, detail="Incorrect PIN")

    gate_auth.set_monitor_cookie(response)
    return {"success": True, "pin_version": gate_auth.current_pin_version()}


@app.get("/api/auth/pin-version")
async def pin_version():
    """Public — lets monitor kiosks detect PIN rotation without a valid session."""
    return {"version": gate_auth.current_pin_version()}


@app.get("/api/auth/check")
async def auth_check(request: Request):
    """Admin session only (dashboard / settings)."""
    session = gate_auth.admin_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {
        "authenticated": True,
        "role":          "admin",
        "username":      session.get("username", ""),
    }


def _session_role_name(session: dict, role: str) -> str:
    if role == "admin":
        return "Administrator"
    if role != "user" or not session.get("role_id"):
        return ""
    row = database.get_role(int(session["role_id"]))
    return (row or {}).get("name", "")


@app.get("/api/auth/me")
async def auth_me(request: Request):
    """The one identity endpoint — role, bundle, display identity.

    Replaces the pair of duplicate /api/auth/check calls the dashboard shell and
    top bar each used to fire. Also answers the monitor gate's "may this session
    skip the PIN?" question, so AccessGate calls it before prompting.

    Returns 200 for a PIN kiosk too (role="monitor", bundle="viewer") — the
    caller decides what that entitles it to.
    """
    session = gate_auth.session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    role   = session.get("role", "")
    bundle = gate_auth.session_bundle(session)

    if role == "admin":
        name   = (
            database.get_setting("admin_display_name")
            or gate_auth.current_admin_username()
        )
        avatar = "admin" if database.get_setting("admin_avatar_ext") else ""
        email  = ""
    elif role == "user":
        state  = database.get_user_session_state(int(session["user_id"])) or {}
        name   = state.get("name") or session.get("email", "")
        email  = state.get("email", "")
        avatar = f"u{session['user_id']}" if state.get("avatar_ext") else ""
    else:                                   # monitor kiosk
        name, email, avatar = "", "", ""

    # /api/auth/* skips session_gate, so mint CSRF here — dashboard identity
    # is the first call after a refresh and must carry the double-submit cookie
    # before any mutating fetch.
    import csrf as _csrf
    payload = {
        "authenticated": True,
        "role":       role,
        "bundle":     bundle,
        "permissions": (
            list(permissions.PERMISSION_IDS) if role == "admin"
            else list(permissions.MONITOR_PERMS) if role == "monitor"
            else list(session.get("permissions") or [])
        ),
        "role_name": _session_role_name(session, role),
        "name":       name,
        "email":      email,
        "username":   session.get("username", ""),
        "avatar_url": f"/api/profile/avatar/{avatar}" if avatar else "",
    }
    response = JSONResponse(payload)
    _csrf.ensure_csrf_cookie(request, response)
    return response


@app.get("/api/auth/check-monitor")
async def auth_check_monitor(request: Request):
    """Monitor PIN session only (live monitor gate)."""
    session = gate_auth.monitor_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    import csrf as _csrf
    response = JSONResponse({
        "authenticated": True,
        "role":          "monitor",
        "pin_version":   session.get("pin_v"),
    })
    _csrf.ensure_csrf_cookie(request, response)
    return response


# ── User accounts (non-admin console operators) ───────────────────────────────

SIGNUP_ENABLED = env("VISION_SIGNUP_ENABLED", "1") not in ("0", "false", "no")


class UserSignupRequest(BaseModel):
    name:     str
    email:    str
    password: str


class UserLoginRequest(BaseModel):
    email:    str
    password: str


@app.post("/api/auth/user/signup")
async def user_signup(body: UserSignupRequest):
    """Create a PENDING account. An administrator must approve it before it can
    hold a session.

    Responds identically whether or not the email is already registered —
    otherwise signup becomes an oracle for "does this person have an account".
    """
    if not SIGNUP_ENABLED:
        raise HTTPException(status_code=403, detail="Self sign-up is disabled on this system.")

    name  = body.name.strip()
    email = users.normalize_email(body.email)
    if not name:
        raise HTTPException(status_code=400, detail="Please enter your name.")
    if not users.valid_email(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if len(body.password) < users.MIN_PASSWORD_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {users.MIN_PASSWORD_LEN} characters.",
        )

    # bcrypt is deliberately slow; off the event loop so a burst of signups
    # cannot stall the camera API.
    created = await asyncio.to_thread(users.create_signup, name, email, body.password)
    if created is not None:
        database.create_alert(
            type="user_access",
            severity="low",
            description=f"Access request from {name} <{email}> is awaiting review.",
        )
        import notifications as _notifications
        _notifications.notify(
            "account_request",
            "Account request",
            f"{name} ({email}) is waiting for a role.",
            "user",
            str(created.get("id") or ""),
        )
    return {
        "success": True,
        "message": ("Request submitted. An administrator will review your account. "
                    "You'll be able to sign in once it's approved."),
    }


@app.post("/api/auth/user/login")
async def user_login(body: UserLoginRequest, request: Request, response: Response):
    """Same sign-in as /api/auth/login. Kept so older clients still post here."""
    return await _console_sign_in(body.email, body.password, request, response)


@app.post("/api/auth/user/logout")
async def user_logout(response: Response):
    gate_auth.clear_user_cookie(response)
    return {"success": True}


@app.get("/api/auth/signup-enabled")
async def signup_enabled():
    """Public — lets the landing page and login screen hide the sign-up link."""
    return {"enabled": SIGNUP_ENABLED}


# ---------------------------------------------------------------------------
# Profile — display name and picture for the caller's own account
# ---------------------------------------------------------------------------
#
# Avatars are files, not DB blobs: they sit next to the other user-supplied
# media in backend/ and are gitignored for the same reason. The filename comes
# from the row id ("u7.jpg"), never from user input, so traversal is
# structurally impossible rather than merely filtered.

PROFILES_DIR = Path(__file__).parent / "profiles"
PROFILES_DIR.mkdir(exist_ok=True)

AVATAR_MAX_BYTES = int(env("VISION_AVATAR_MAX_BYTES", str(2 * 1024 * 1024)))
AVATAR_PX = 256
ADMIN_NAME_KEY   = "admin_display_name"
ADMIN_AVATAR_KEY = "admin_avatar_ext"


class UpdateProfileRequest(BaseModel):
    name: str


class ChangePasswordRequest(BaseModel):
    current:  str
    new:      str


def _profile_slug(session: dict) -> str:
    """'admin' or 'u<id>' — derived from the session, never from a parameter."""
    if session.get("role") == "admin":
        return "admin"
    return f"u{int(session['user_id'])}"


def _avatar_path(slug: str, ext: str) -> Path:
    return PROFILES_DIR / f"{slug}.{ext}"


def _find_avatar(slug: str) -> Optional[Path]:
    for ext in ("jpg", "png"):
        p = _avatar_path(slug, ext)
        if p.is_file():
            return p
    return None


def _require_console_session(request: Request) -> dict:
    """A dashboard identity. A PIN kiosk has no profile to read or edit."""
    session = gate_auth.console_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=403, detail="Not a dashboard session.")
    return session


@app.get("/api/profile")
async def get_profile(request: Request):
    session = _require_console_session(request)
    slug = _profile_slug(session)
    if session["role"] == "admin":
        name  = database.get_setting(ADMIN_NAME_KEY) or gate_auth.current_admin_username()
        email = ""
        username = gate_auth.current_admin_username()
    else:
        row   = database.get_user_session_state(int(session["user_id"])) or {}
        name  = row.get("name", "")
        email = row.get("email", "")
        username = ""
    return {
        "slug":       slug,
        "role":       session["role"],
        "name":       name,
        "email":      email,
        "username":   username,
        "bundle":     gate_auth.session_bundle(session),
        "avatar_url": f"/api/profile/avatar/{slug}" if _find_avatar(slug) else "",
    }


@app.put("/api/profile")
async def update_profile(body: UpdateProfileRequest, request: Request):
    session = _require_console_session(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Display name cannot be empty.")
    if len(name) > 80:
        raise HTTPException(status_code=400, detail="Display name is too long.")

    if session["role"] == "admin":
        database.set_setting(ADMIN_NAME_KEY, name)
    else:
        # A rename is not an access change, so it deliberately does NOT bump
        # session_version — you should not be signed out of your phone for
        # fixing a typo in your own name.
        await asyncio.to_thread(users.set_name, int(session["user_id"]), name)
    return {"success": True, "name": name}


@app.post("/api/profile/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...)):
    """Validate, normalise and store the caller's profile picture.

    The uploaded bytes are never written through: we decode, square-crop, resize
    and RE-ENCODE. That is what guarantees the stored file is actually an image
    rather than something merely named .jpg.
    """
    session = _require_console_session(request)
    slug = _profile_slug(session)

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(raw) > AVATAR_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"Image is too large (max {AVATAR_MAX_BYTES // (1024 * 1024)} MB).",
        )

    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(status_code=400, detail="That file is not a readable image.")

    h, w = img.shape[:2]
    side = min(h, w)
    top, left = (h - side) // 2, (w - side) // 2
    square = img[top:top + side, left:left + side]
    resized = cv2.resize(square, (AVATAR_PX, AVATAR_PX), interpolation=cv2.INTER_AREA)

    # Drop any previous avatar first so a png->jpg switch cannot leave both.
    for ext in ("jpg", "png"):
        old = _avatar_path(slug, ext)
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass

    target = _avatar_path(slug, "jpg")
    disk_io.submit(cv2.imwrite, str(target), resized,
                   [cv2.IMWRITE_JPEG_QUALITY, 90])

    if session["role"] == "admin":
        database.set_setting(ADMIN_AVATAR_KEY, "jpg")
    else:
        await asyncio.to_thread(users.set_avatar_ext, int(session["user_id"]), "jpg")

    return {"success": True, "avatar_url": f"/api/profile/avatar/{slug}"}


@app.delete("/api/profile/avatar")
async def delete_avatar(request: Request):
    session = _require_console_session(request)
    slug = _profile_slug(session)
    existing = _find_avatar(slug)
    if existing:
        try:
            existing.unlink()
        except OSError:
            pass
    if session["role"] == "admin":
        database.set_setting(ADMIN_AVATAR_KEY, "")
    else:
        await asyncio.to_thread(users.set_avatar_ext, int(session["user_id"]), "")
    return {"success": True}


@app.get("/api/profile/avatar/{slug}")
async def get_avatar(slug: str):
    if not _safe_component(slug):
        raise HTTPException(400, "Invalid path")
    path = _find_avatar(slug)
    if path is None:
        raise HTTPException(404, "No profile picture.")
    # Short cache: this changes on a user action, not on a deploy.
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=60"})


@app.put("/api/profile/password")
async def change_own_password(body: ChangePasswordRequest, request: Request):
    """Change the caller's password (console user or environment administrator).

    Admin credentials are env-seeded into system_settings on first boot, then
    owned by the DB — the same pattern as the monitor PIN. Changing either
    bumps a session version so other devices are signed out.
    """
    session = _require_console_session(request)

    if session["role"] == "admin":
        try:
            await asyncio.to_thread(
                gate_auth.update_admin_password, body.current, body.new
            )
        except ValueError as exc:
            detail = str(exc)
            status = 401 if "incorrect" in detail.lower() else 400
            raise HTTPException(status_code=status, detail=detail) from exc
        response = JSONResponse({"success": True, "message": "Password updated."})
        gate_auth.set_admin_cookie(response)
        return response

    if session["role"] != "user":
        raise HTTPException(status_code=400, detail="Password change is not available.")

    if len(body.new) < users.MIN_PASSWORD_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {users.MIN_PASSWORD_LEN} characters.",
        )
    record = await asyncio.to_thread(users.get_by_email, session["email"])
    if record is None or not await asyncio.to_thread(
        users.check_password, body.current, record["password_hash"]
    ):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")

    # Bumps session_version, so every other device is signed out. Re-issue this
    # caller's cookie or we would sign them out mid-request too.
    await asyncio.to_thread(users.set_password, int(record["id"]), body.new)
    response = JSONResponse({"success": True, "message": "Password updated."})
    full = await asyncio.to_thread(users.get_by_email, session["email"])
    if full:
        gate_auth.set_user_cookie(response, full)
    return response


@app.put("/api/profile/username")
async def change_admin_username(request: Request):
    """Retired. Sign-in is email and password."""
    raise HTTPException(
        status_code=410,
        detail="Sign-in uses an email address. Update it under Your account.",
    )


# ---------------------------------------------------------------------------
# Branding — the site name and logo shown in the sidebar, login and kiosk
# ---------------------------------------------------------------------------
#
# This is the DEPLOYMENT's identity (the facility or company), not a person's.
# It is deliberately separate from /api/profile: one is "who is signed in", this
# is "whose building is this". Only an administrator may change it, but reading
# it is PUBLIC — the login screen, the landing page and the anonymous kiosk all
# render the logo before anyone has a session.

BRANDING_DIR = Path(__file__).parent / "branding"
BRANDING_DIR.mkdir(exist_ok=True)

BRAND_NAME_KEY    = "brand_name"
BRAND_TAGLINE_KEY = "brand_tagline"
BRAND_LOGO_KEY    = "brand_logo_ext"
BRAND_LOGO_PX     = 512          # generous: logos get scaled DOWN in the UI
DEFAULT_BRAND_NAME    = "ZRK Access"
DEFAULT_BRAND_TAGLINE = "Access Control"


class UpdateBrandingRequest(BaseModel):
    name:    Optional[str] = None
    tagline: Optional[str] = None


def _brand_logo_path() -> Optional[Path]:
    for ext in ("png", "jpg"):
        p = BRANDING_DIR / f"logo.{ext}"
        if p.is_file():
            return p
    return None


def _brand_logo_version() -> str:
    """Cache-buster for favicon / PWA icons — the URL path is stable."""
    path = _brand_logo_path()
    if path is None:
        return "0"
    try:
        return str(int(path.stat().st_mtime))
    except OSError:
        return "0"


def _brand_icon_png(size: int) -> Optional[bytes]:
    """Square PNG of the uploaded logo, letterboxed (not cropped) so a
    wide wordmark still reads as a favicon / home-screen icon. None when
    no logo is set — callers then keep the bundled /icons fallback."""
    path = _brand_logo_path()
    if path is None:
        return None
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None or img.size == 0:
        return None
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        b, g, r = cv2.split(img)
        img = cv2.merge([b, g, r, np.full(b.shape, 255, dtype=np.uint8)])
    h, w = img.shape[:2]
    side = max(h, w, 1)
    canvas = np.zeros((side, side, 4), dtype=np.uint8)
    y0 = (side - h) // 2
    x0 = (side - w) // 2
    canvas[y0:y0 + h, x0:x0 + w] = img
    out = cv2.resize(canvas, (size, size), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", out)
    return buf.tobytes() if ok else None


@app.get("/api/branding")
async def get_branding():
    """Public. Rendered by the sidebar, login screens, landing page and kiosk."""
    logo = _brand_logo_path()
    return {
        "name":          database.get_setting(BRAND_NAME_KEY) or DEFAULT_BRAND_NAME,
        "tagline":       database.get_setting(BRAND_TAGLINE_KEY) or DEFAULT_BRAND_TAGLINE,
        "logo_url":      "/api/branding/logo" if logo else "",
        "logo_version":  _brand_logo_version() if logo else "",
        "updated_at":    database.get_setting_updated_at(BRAND_NAME_KEY),
    }


@app.get("/api/branding/logo")
async def get_branding_logo():
    path = _brand_logo_path()
    if path is None:
        raise HTTPException(404, "No logo set.")
    media = "image/png" if path.suffix == ".png" else "image/jpeg"
    return FileResponse(str(path), media_type=media,
                        headers={"Cache-Control": "public, max-age=60"})


@app.get("/api/branding/icon")
async def get_branding_icon(s: int = 192):
    """Public square icon derived from the uploaded logo. Used as the browser
    tab favicon and the PWA / Add-to-Home-Screen mark. 404 when no logo is
    set so the client can keep the bundled fallback."""
    size = s if s in (16, 32, 180, 192, 512) else 192
    data = _brand_icon_png(size)
    if data is None:
        raise HTTPException(404, "No logo set.")
    return Response(
        content=data,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=60"},
    )


@app.get("/api/branding/webmanifest")
async def get_branding_webmanifest():
    """Public Web App Manifest. Same shape as frontend/public/manifest.json,
    but the name and icons follow the administrator's branding so an
    Add-to-Home-Screen / installed kiosk shows the site logo, not the
    bundled ZRK Access mark."""
    name = database.get_setting(BRAND_NAME_KEY) or DEFAULT_BRAND_NAME
    ver = _brand_logo_version()
    if _brand_logo_path() is not None:
        icons = [
            {"src": f"/api/branding/icon?s=192&v={ver}", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": f"/api/branding/icon?s=512&v={ver}", "sizes": "512x512",
             "type": "image/png", "purpose": "any"},
            {"src": f"/api/branding/icon?s=512&v={ver}", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ]
    else:
        icons = [
            {"src": "/icons/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": "/icons/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any"},
            {"src": "/icons/icon-maskable-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ]
    return JSONResponse(
        {
            "name":             f"{name} Gate Monitor",
            "short_name":       name[:20],
            "description":      "Live facial recognition access control — gate kiosk monitor",
            "start_url":        "/monitor",
            "scope":            "/",
            "display":          "standalone",
            "orientation":      "landscape",
            "background_color": "#000000",
            "theme_color":      "#1E3A8A",
            "categories":       ["security", "business"],
            "icons":            icons,
        },
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=60"},
    )


@app.put("/api/branding")
async def update_branding(body: UpdateBrandingRequest,
                          admin: dict = Depends(gate_auth.require_admin)):
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Site name cannot be empty.")
        if len(name) > 60:
            raise HTTPException(status_code=400, detail="Site name is too long (max 60).")
        database.set_setting(BRAND_NAME_KEY, name)
    if body.tagline is not None:
        tagline = body.tagline.strip()
        if len(tagline) > 60:
            raise HTTPException(status_code=400, detail="Tagline is too long (max 60).")
        database.set_setting(BRAND_TAGLINE_KEY, tagline)
    return await get_branding()


@app.post("/api/branding/logo")
async def upload_branding_logo(file: UploadFile = File(...),
                               admin: dict = Depends(gate_auth.require_admin)):
    """Store the site logo. PNG keeps its alpha channel — a logo on the sidebar
    needs transparency, so unlike avatars this is NOT flattened to JPEG, and it
    is fitted inside a box rather than square-cropped (wordmarks are wide)."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(raw) > AVATAR_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"Image is too large (max {AVATAR_MAX_BYTES // (1024 * 1024)} MB).")

    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise HTTPException(status_code=400, detail="That file is not a readable image.")

    h, w = img.shape[:2]
    scale = min(BRAND_LOGO_PX / max(h, w), 1.0)      # only ever downscale
    if scale < 1.0:
        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))),
                         interpolation=cv2.INTER_AREA)

    for ext in ("png", "jpg"):
        old = BRANDING_DIR / f"logo.{ext}"
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass

    # Write here, not through disk_io: the tab/PWA icon endpoints read this
    # file on the next request, and the Settings save refreshes immediately.
    dest = BRANDING_DIR / "logo.png"
    if not cv2.imwrite(str(dest), img):
        raise HTTPException(status_code=500, detail="Could not save the logo.")
    database.set_setting(BRAND_LOGO_KEY, "png")
    return {"success": True, "logo_url": "/api/branding/logo"}


@app.delete("/api/branding/logo")
async def delete_branding_logo(admin: dict = Depends(gate_auth.require_admin)):
    path = _brand_logo_path()
    if path:
        try:
            path.unlink()
        except OSError:
            pass
    database.set_setting(BRAND_LOGO_KEY, "")
    return {"success": True}


# ---------------------------------------------------------------------------
# Roles, in-app notifications (administrator for roles; any console session
# reads its own inbox)
# ---------------------------------------------------------------------------

class RoleBody(BaseModel):
    name: str
    description: str = ""
    permissions: list[str] = []


class NotificationSettingsBody(BaseModel):
    events: list[dict]


class NotificationReadBody(BaseModel):
    ids: Optional[list[int]] = None


@app.get("/api/roles/permissions")
async def list_permission_catalog(_admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    return {"permissions": permissions.PERMISSIONS}


@app.get("/api/roles")
async def list_roles(_admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    return {"roles": await asyncio.to_thread(database.list_roles)}


@app.post("/api/roles")
async def create_role(body: RoleBody, _admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Name is required.")
    try:
        role = await asyncio.to_thread(
            database.save_role, body.name, body.description, body.permissions, None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not save that role.") from exc
    return {"role": role}


@app.patch("/api/roles/{role_id}")
async def update_role(role_id: int, body: RoleBody,
                      _admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    if database.get_role(role_id) is None:
        raise HTTPException(status_code=404, detail="No such role.")
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Name is required.")
    role = await asyncio.to_thread(
        database.save_role, body.name, body.description, body.permissions, role_id,
    )
    return {"role": role}


@app.delete("/api/roles/{role_id}")
async def remove_role(role_id: int, _admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    if database.get_role(role_id) is None:
        raise HTTPException(status_code=404, detail="No such role.")
    await asyncio.to_thread(database.delete_role, role_id)
    return {"success": True}


@app.get("/api/notifications")
async def list_my_notifications(request: Request, limit: int = 20):
    session = gate_auth.console_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return await asyncio.to_thread(notifications.list_for, session, max(1, min(limit, 50)))


@app.post("/api/notifications/read")
async def read_my_notifications(body: NotificationReadBody, request: Request):
    session = gate_auth.console_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return await asyncio.to_thread(notifications.mark_read, session, body.ids)


@app.get("/api/notification-settings")
async def get_notification_settings(_who: dict = Depends(gate_auth.require_bundle("settings.view"))):
    return {"events": notifications.catalog()}


@app.put("/api/notification-settings")
async def put_notification_settings(
    body: NotificationSettingsBody,
    _who: dict = Depends(gate_auth.require_bundle("settings.edit")),
):
    events = await asyncio.to_thread(notifications.save_settings, body.events)
    return {"events": events}


# User management (administrator only)
# ---------------------------------------------------------------------------

class ApproveUserRequest(BaseModel):
    role_id: Optional[int] = None


class PatchUserRequest(BaseModel):
    role_id: Optional[int] = None
    status: Optional[str] = None
    name:   Optional[str] = None


class CreateUserRequest(BaseModel):
    name:     str
    email:    str
    password: str
    role_id:  Optional[int] = None


def _actor(session: dict) -> str:
    return session.get("username") or session.get("email") or "admin"


def _audit(message: str) -> None:
    """Access changes land on the same operator timeline as door events, so
    there is one place to look rather than a separate audit table."""
    database.create_alert(type="user_access", severity="medium", description=message)


@app.get("/api/users")
async def list_console_users(status: str = "",
                             _admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    return {"users": await asyncio.to_thread(users.list_users, status)}


@app.get("/api/users/pending/count")
async def pending_user_count(_admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    return {"count": await asyncio.to_thread(users.count_pending)}


@app.post("/api/users")
async def create_console_user(body: CreateUserRequest,
                              admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    """Create an already-approved account, skipping the signup round-trip."""
    email = users.normalize_email(body.email)
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Name is required.")
    if not users.valid_email(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(body.password) < users.MIN_PASSWORD_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {users.MIN_PASSWORD_LEN} characters.")
    try:
        created = await asyncio.to_thread(
            users.create_approved, body.name, email, body.password,
            body.role_id, _actor(admin))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if created is None:
        raise HTTPException(status_code=409, detail="That email is already registered.")
    _audit(f"{_actor(admin)} created account {email}.")
    return {"success": True, "user": created}


@app.post("/api/users/{user_id}/approve")
async def approve_console_user(user_id: int, body: ApproveUserRequest,
                               admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    try:
        updated = await asyncio.to_thread(users.approve, user_id, body.role_id, _actor(admin))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="No such user.")
    _audit(f"{_actor(admin)} approved {updated['email']}.")
    return {"success": True, "user": updated}


@app.post("/api/users/{user_id}/reject")
async def reject_console_user(user_id: int,
                              admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    try:
        updated = await asyncio.to_thread(users.reject, user_id, _actor(admin))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="No such user.")
    _audit(f"{_actor(admin)} rejected the access request from {updated['email']}.")
    return {"success": True, "user": updated}


@app.patch("/api/users/{user_id}")
async def patch_console_user(user_id: int, body: PatchUserRequest,
                             admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    actor = _actor(admin)
    updated = None

    if "role_id" in body.model_fields_set:
        try:
            updated = await asyncio.to_thread(users.set_role, user_id, body.role_id, actor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="No such user.")
        _audit(f"{actor} changed the role for {updated['email']}.")

    if body.status is not None:
        if body.status not in database.USER_STATUSES:
            raise HTTPException(status_code=400, detail="Invalid status.")
        try:
            updated = await asyncio.to_thread(users.set_status, user_id, body.status, actor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="No such user.")
        _audit(f"{actor} set {updated['email']} to {body.status}.")

    if body.name is not None:
        try:
            updated = await asyncio.to_thread(users.set_name, user_id, body.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="No such user.")

    if updated is None:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    return {"success": True, "user": updated}


@app.delete("/api/users/{user_id}")
async def delete_console_user(user_id: int,
                              admin: dict = Depends(gate_auth.require_bundle("user.manage"))):
    try:
        removed = await asyncio.to_thread(users.delete_user, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if removed is None:
        raise HTTPException(status_code=404, detail="No such user.")
    avatar = _find_avatar(f"u{user_id}")
    if avatar:
        try:
            avatar.unlink()
        except OSError:
            pass
    _audit(f"{_actor(admin)} deleted the account {removed['email']}.")
    return {"success": True}


@app.post("/api/auth/logout")
async def logout(response: Response):
    gate_auth.clear_admin_cookie(response)
    return {"success": True}


@app.post("/api/auth/logout-monitor")
async def logout_monitor(response: Response):
    gate_auth.clear_monitor_cookie(response)
    return {"success": True}


# ---------------------------------------------------------------------------
# Settings — monitor PIN (admin only)
# ---------------------------------------------------------------------------

class UpdateMonitorPinRequest(BaseModel):
    pin:         str
    confirm_pin: str


class UpdateVisionModeRequest(BaseModel):
    mode: str   # "face" | "fire" | "off" — see database.VALID_DETECTION_MODES


class WelcomeAnnounceBody(BaseModel):
    enabled: bool


@app.get("/api/welcome")
async def get_welcome_announce():
    """Settings > Detection and any client that wants the switch without
    waiting on the next stream poll."""
    return {
        "enabled":        welcome_announce.is_enabled(force=True),
        "host_can_speak": welcome_announce.host_can_speak(),
        "updated_at":     database.get_setting_updated_at(welcome_announce.SETTING_KEY),
    }


@app.put("/api/welcome")
async def set_welcome_announce(
    body: WelcomeAnnounceBody,
    _who: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Master switch for 'Welcome <name>' on authorized detections.

    Stored in system_settings. The host speaker worker reads this flag;
    toggling does not itself play audio.
    """
    enabled = welcome_announce.set_enabled(body.enabled)
    return {
        "enabled":         enabled,
        "host_can_speak":  welcome_announce.host_can_speak(),
        "updated_at":      database.get_setting_updated_at(welcome_announce.SETTING_KEY),
    }


@app.post("/api/welcome/test")
async def test_welcome_announce(
    _who: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Speak a short sample on the host speakers (Settings > Detection)."""
    if not welcome_announce.is_enabled(force=True):
        raise HTTPException(status_code=409, detail="Welcome announcement is off.")
    if not welcome_announce.host_can_speak():
        raise HTTPException(
            status_code=409,
            detail="This server has no speaker (Docker). Open Live Monitor to hear speech there.",
        )
    queued = welcome_announce.speak_test()
    if not queued:
        raise HTTPException(status_code=429, detail="Speaker is busy. Try again in a moment.")
    return {"ok": True}


@app.get("/api/mode")
async def get_vision_mode():
    """Fire-mode readiness, plus a per-camera detection-mode breakdown.

    Detection mode is per-camera now (`cameras.detection_mode`, see the
    Cameras page) — `mode`/`modes` below report the legacy global setting
    (last value applied via the bulk PUT, if any) purely for backward
    compatibility, and no longer describe what every camera is doing.
    `by_mode` is the accurate summary.

    Fire detection is enabled by default — the mode toggle is the real switch.
    `fire_ready` is false only when no weights file exists (or an operator set
    the VISION_ENABLE_FIRE=0 kill switch); the UI uses it to explain why
    selecting fire mode on a camera won't detect anything rather than letting
    an operator pick a mode that silently detects nothing.
    """
    from fire_detection.detect import fire_weights_path, fire_enabled

    weights = fire_weights_path()
    enabled = fire_enabled()
    by_mode: dict[str, int] = {m: 0 for m in database.VALID_DETECTION_MODES}
    for cam in database.get_cameras():
        m = cam.get("detection_mode") or database.DEFAULT_DETECTION_MODE
        by_mode[m] = by_mode.get(m, 0) + 1
    return {
        "mode":       vision_mode.get_mode(force=True),
        "modes":      list(database.VALID_DETECTION_MODES),
        "by_mode":    by_mode,
        "fire_ready": bool(enabled and weights is not None),
        "fire_enabled": enabled,
        "fire_weights": weights.name if weights else None,
        "updated_at": database.get_setting_updated_at(vision_mode.SETTING_KEY),
    }


@app.put("/api/mode")
async def update_vision_mode(
    body: UpdateVisionModeRequest,
    _who: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Bulk-apply one detection mode to EVERY camera at once.

    Detection mode moved to a per-camera column (`cameras.detection_mode`,
    set via PATCH /api/cameras/{id} — see the Cameras page); this endpoint is
    now the "switch everything at once" convenience for a single-camera site
    or a facility-wide override, not the only way to change it. It also
    writes the legacy `system_settings.vision_mode` key purely for
    backward-compatible reporting off GET /api/mode.
    """
    mode = _validate_detection_mode(body.mode)
    if mode in vision_mode.VALID_MODES:
        vision_mode.set_mode(mode)   # legacy setting, informational only now
    n = database.bulk_set_camera_detection_mode(mode)

    if mode == vision_mode.MODE_FIRE:
        # Load now (off the inference path) so the first fire tick isn't stalled
        # by a cold model load while holding INFERENCE_LOCK.
        detector = await asyncio.to_thread(_get_fire_detector)
        if isinstance(detector, NullFireDetector):
            print("[Mode] ! fire mode active but detector is inert "
                  "(no weights at models/fire/fire_smoke.onnx, or the "
                  "VISION_ENABLE_FIRE=0 kill switch is set) - nothing will be detected.")

    threading.Thread(target=restart_all_workers, daemon=True).start()
    return {"success": True, "mode": mode, "cameras_updated": n}


@app.get("/api/settings/monitor-pin")
async def get_monitor_pin_settings(_who: dict = Depends(gate_auth.require_bundle("manager"))):
    return {
        "configured": gate_auth.pin_gate_enabled(),
        "updated_at": database.get_setting_updated_at(gate_auth.PIN_SETTING_KEY),
    }


@app.put("/api/settings/monitor-pin")
async def update_monitor_pin_settings(
    body: UpdateMonitorPinRequest,
    _who: dict = Depends(gate_auth.require_bundle("manager")),
):
    pin = body.pin.strip()
    confirm = body.confirm_pin.strip()
    if pin != confirm:
        raise HTTPException(status_code=400, detail="PIN and confirmation do not match.")
    if not gate_auth.validate_pin_format(pin):
        raise HTTPException(status_code=400, detail="PIN must be 4–6 digits.")
    gate_auth.update_monitor_pin(pin)
    return {
        "success": True,
        "message": "Monitor PIN updated.",
        "pin_version": gate_auth.current_pin_version(),
    }


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------

@app.get("/api/stats")
async def get_stats():
    enrolled = count_enrolled_people()
    stats = database.get_stats(enrolled)
    cams  = database.get_cameras()
    online = sum(1 for c in cams if _camera_is_live(c.get("device_id") or f"CAM-{c['id']}"))
    stats["active_cameras"] = online
    stats["total_cameras"]  = len(cams)
    return stats


# ---------------------------------------------------------------------------
# Legacy status
# ---------------------------------------------------------------------------

@app.get("/api/status")
async def get_status():
    registered = list_enrolled_names()
    payload = {
        "status":            "online",
        "registered_count":  len(registered),
        "registered_people": registered,
    }
    # VRAM is whole-card and therefore INCLUDES the captioning VLM's usage —
    # that is the point. This card is shared, so "how much is free" is the only
    # number that predicts whether the next model load succeeds, and it is the
    # first thing to look at when detection has quietly fallen back to CPU.
    # Never allowed to fail the healthcheck: docker-compose.yml polls this
    # endpoint, so a driver hiccup must not mark the backend unhealthy.
    try:
        gpu = gpu_memory_info()
        if gpu:
            payload["gpu"] = gpu
    except Exception:
        pass
    return payload


# ---------------------------------------------------------------------------
# GPU / performance report (Settings > GPU & Performance)
# ---------------------------------------------------------------------------

@app.get("/api/gpu")
async def get_gpu_report():
    """Whole-card VRAM, who is holding it, and the feed rates it pays for.

    Deliberately separate from /api/status, which docker-compose's healthcheck
    polls and must stay minimal. This one shells out to nvidia-smi (cached in
    core.device) for the per-process breakdown, which is the only way to see
    that the captioning VLM - a different process on the same card - is holding
    ~2.3 GB of it.

    The stream block rides along because the two are read together in practice:
    the GPU freed the CPU that the live feed and clip encoder spend, so "can we
    raise the FPS" is answered by the VRAM/placement data next to it. NOTE the
    placement table says plainly that the feed path is CPU - raising these
    numbers spends CPU and link bandwidth, never GPU.
    """
    try:
        report = gpu_status()
    except Exception as e:
        report = {"available": False, "reason": f"{type(e).__name__}: {e}"}

    report["stream"] = {
        "target_fps":         STREAM_TARGET_FPS,
        "live_fps":           STREAM_LIVE_FPS,
        "idle_fps":           _STREAM_IDLE_FPS,
        "idle_after_secs":    STREAM_IDLE_AFTER_SECS,
        "max_width":          STREAM_MAX_WIDTH,
        "live_max_width":     STREAM_LIVE_MAX_WIDTH,
        "jpeg_quality":       STREAM_JPEG_QUALITY,
        "live_jpeg_quality":  STREAM_LIVE_JPEG_QUALITY,
        "clip_fps":           CLIP_FPS,
        "clip_enabled":       CLIP_ENABLED,
        "cameras_running":    len(camera_workers),
    }
    return report


# ---------------------------------------------------------------------------
# Face management
# ---------------------------------------------------------------------------

@app.get("/api/faces")
async def list_faces():
    faces = []
    try:
        designations = database.get_all_employee_designations()
    except Exception:
        designations = {}
    hrm_rows = {}
    try:
        from hrm.store import list_hrm_employees
        for row in list_hrm_employees():
            hrm_rows[row["safe_name"]] = row
    except Exception:
        hrm_rows = {}
    for name in list_enrolled_names():
        face_dir = FACES_DIR / name
        emb_dir  = EMBEDDINGS_DIR / name
        images   = sorted(face_dir.glob("*.jpg")) if face_dir.exists() else []
        emb_count = len(list(emb_dir.glob("*.npy"))) if emb_dir.exists() else 0
        if emb_count == 0 and (EMBEDDINGS_DIR / f"{name}.npy").exists():
            emb_count = 1
        preview  = None
        thumb = face_dir / "profile.jpg"
        if not thumb.exists() and images:
            thumb = images[-1]
        if thumb and thumb.exists():
            with open(thumb, "rb") as f:
                preview = "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()
        zones = database.get_employee_zones(name)
        hrm = hrm_rows.get(name) or {}
        faces.append({
            "name":        name,
            "images":      len(images),
            "embeddings":  emb_count,
            "preview":     preview,
            "zones":       zones,
            "designation": designations.get(name, ""),
            "id":            hrm.get("id"),
            "employee_code": hrm.get("employee_code") or "",
            "has_device_pin": bool(str(hrm.get("device_pin") or "").strip()),
            "hrm_status":    hrm.get("status") or "ACTIVE",
            "fingerprint_enrolled": bool(hrm.get("fingerprint_enrolled")),
            "zk_face_enrolled":     bool(hrm.get("face_enrolled")),
            "camera_enrolled": True,
        })
    # SpeedFace staff with no camera gallery never appear in list_enrolled_names.
    seen = {f["name"] for f in faces}
    for name, hrm in hrm_rows.items():
        if name in seen:
            continue
        faces.append({
            "name":        name,
            "images":      0,
            "embeddings":  0,
            "preview":     None,
            "zones":       database.get_employee_zones(name),
            "designation": designations.get(name, ""),
            "id":            hrm.get("id"),
            "employee_code": hrm.get("employee_code") or "",
            "has_device_pin": bool(str(hrm.get("device_pin") or "").strip()),
            "hrm_status":    hrm.get("status") or "ACTIVE",
            "fingerprint_enrolled": bool(hrm.get("fingerprint_enrolled")),
            "zk_face_enrolled":     bool(hrm.get("face_enrolled")),
            "camera_enrolled": False,
        })
    return {"faces": faces}


# ---------------------------------------------------------------------------
# Enrollment backup / restore / roster export
# ---------------------------------------------------------------------------

@app.get("/api/faces/backup")
async def download_enrollment_backup(version: str = "latest"):
    """Download the auto-maintained full backup (embeddings + faces + zones).

    ``version=previous`` returns the snapshot from before the last auto-update
    (use this after an accidental employee delete).
    """
    if version == "previous":
        path = enrollment_backup.BACKUP_PREV_ZIP
        filename = "enrollments_backup.prev.zip"
        if not path.is_file():
            raise HTTPException(
                404,
                "No previous backup yet. It appears after the next enrollment change.",
            )
    else:
        path = enrollment_backup.BACKUP_ZIP
        filename = "enrollments_backup.zip"
        if not path.is_file():
            await asyncio.to_thread(enrollment_backup.write_enrollment_backup)
        if not path.is_file():
            raise HTTPException(404, "Backup file is not available yet.")
    return FileResponse(
        str(path),
        media_type="application/zip",
        filename=filename,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/faces/backup/status")
async def enrollment_backup_status():
    path = enrollment_backup.BACKUP_ZIP
    prev = enrollment_backup.BACKUP_PREV_ZIP
    out: dict = {
        "exists": path.is_file(),
        "path": str(path),
        "size_bytes": 0,
        "updated_at": None,
        "previous_exists": prev.is_file(),
        "previous_updated_at": None,
    }
    if path.is_file():
        st = path.stat()
        out["size_bytes"] = st.st_size
        out["updated_at"] = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    if prev.is_file():
        st = prev.stat()
        out["previous_updated_at"] = datetime.fromtimestamp(
            st.st_mtime, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return out


def _reload_after_restore() -> None:
    if state.face_recognizer is not None:
        state.face_recognizer.reload_embeddings()
    clear_all_identity_caches()


@app.post("/api/faces/backup/restore")
async def restore_enrollment_backup(file: UploadFile = File(...)):
    """Upload a full enrollment backup ZIP and replace live enrollments."""
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty upload.")

    def _restore() -> dict:
        enrollment_backup.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix="enroll_upload_", suffix=".zip",
            dir=str(enrollment_backup.BACKUP_DIR), delete=False,
        ) as tmp:
            tmp.write(raw)
            tmp_path = Path(tmp.name)
        try:
            return enrollment_backup.restore_from_zip(
                tmp_path, reload_fn=_reload_after_restore
            )
        finally:
            tmp_path.unlink(missing_ok=True)

    try:
        result = await asyncio.wait_for(asyncio.to_thread(_restore), timeout=180.0)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Restore timed out.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"Restore failed: {exc}")
    return result


@app.post("/api/faces/backup/restore-previous")
async def restore_previous_enrollment_backup():
    """Restore from the auto-kept previous snapshot (before last backup update).

    Use after an accidental employee delete: latest backup no longer has them,
    but ``enrollments_backup.prev.zip`` still does.
    """
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    path = enrollment_backup.BACKUP_PREV_ZIP
    if not path.is_file():
        raise HTTPException(
            404,
            "No previous backup available yet. "
            "It is created automatically when enrollments change.",
        )

    def _restore() -> dict:
        return enrollment_backup.restore_from_zip(
            path, reload_fn=_reload_after_restore
        )

    try:
        result = await asyncio.wait_for(asyncio.to_thread(_restore), timeout=180.0)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Restore timed out.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"Restore failed: {exc}")
    return result


@app.get("/api/faces/export")
async def export_employees_roster():
    """Download employee list + centre photos only (no embedding vectors)."""
    data = await asyncio.to_thread(enrollment_backup.build_roster_zip_bytes)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="employees_roster_{stamp}.zip"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/camera/snapshot")
async def camera_snapshot():
    # Encode a fresh high-quality JPEG from the original full-res frame so live
    # enrolment photos are as sharp as possible.
    orig = latest_frames.get(PRIMARY_DEVICE_ID)
    if orig is not None:
        ok, buf = cv2.imencode(".jpg", orig, [cv2.IMWRITE_JPEG_QUALITY, SNAPSHOT_JPEG_QUALITY])
        if ok:
            return {"image": "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()}
    frame = latest_jpeg.get(PRIMARY_DEVICE_ID)
    if not frame:
        raise HTTPException(503, "No frame available yet.")
    return {"image": "data:image/jpeg;base64," + base64.b64encode(frame).decode()}


@app.post("/api/faces/register")
async def register_face(name: str = Form(...), file: UploadFile = File(...)):
    """Photo upload enrolment is disabled — use guided webcam enrolment instead."""
    raise HTTPException(
        403,
        "Photo upload enrolment is disabled. Use Guided Webcam enrolment to capture all poses.",
    )


@app.delete("/api/faces/{name}")
async def delete_face(name: str):
    ok, msg = state.registrar.delete(name)
    if not ok:
        raise HTTPException(404, msg)
    clear_all_identity_caches()
    database.set_employee_zones(name, [])
    database.delete_employee_designation(name)
    try:
        from hrm.enroll import disable_pin_everywhere
        from hrm.store import get_employee_by_name, soft_delete_employee
        emp = get_employee_by_name(name)
        soft_delete_employee(name)
        pin = str((emp or {}).get("device_pin") or "").strip()
        if pin:
            disable_pin_everywhere(pin, reason="employee deleted")
    except Exception as e:
        print(f"[HRM] delete-gap disable failed: {e}")
    enrollment_backup.schedule_backup()
    return {"success": True, "message": msg}


@app.get("/api/faces/{name}/photo")
async def get_face_photo(name: str, w: int = 0):
    """Serve the profile photo for a given face (centre pose from guided enrolment)."""
    face_dir = FACES_DIR / name
    profile  = face_dir / "profile.jpg"
    path = profile if profile.exists() else None
    if path is None:
        images = sorted(face_dir.glob("*.jpg")) if face_dir.exists() else []
        if not images:
            raise HTTPException(404, "No photo found")
        path = images[-1]
    return media_thumbs.file_response(path, width=w or None)


@app.get("/api/captured-faces/{filename}")
async def get_captured_face(filename: str, w: int = 0):
    """Serve an access-log snapshot / unknown-face crop from captured_faces/.

    Consumed by the live monitor's "Unknown person" card and by Access Logs /
    Clips thumbnails — NOT a management page (removed; see CLAUDE.md). There
    is deliberately no LIST/DELETE here: nothing browses this directory, it
    is only ever read by filename, and it self-prunes via CAPTURE_RETENTION_DAYS.
    Pass ``?w=128`` for a list-view preview (disk-cached). Omit ``w`` for the
    full original (lightbox / download).
    """
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(400, "Invalid filename")
    path = CAPTURED_FACES_DIR / filename
    if not path.exists():
        raise HTTPException(404, "Image not found")
    return media_thumbs.file_response(path, width=w or None)


# ---------------------------------------------------------------------------
# Guided multi-pose enrolment (Phase 1 — webcam wizard)
# ---------------------------------------------------------------------------

class EnrollCommit(BaseModel):
    session_id: str
    name:       str
    zone_ids:   list[int] = []
    designation: str = ""   # role label — student/teacher/guard/... or custom text
    employee_code: str = ""


class EnrollCancel(BaseModel):
    session_id: str


def _pose_hint_for_label(label: str, yaw: float, pitch: float,
                         center_pose: dict | None = None) -> str:
    """Human nudge toward the requested pose using ratio windows."""
    spec = _effective_enroll_spec(label, center_pose)
    if spec is None:
        return "Adjust your pose slightly."
    parts: list[str] = []
    if yaw < spec["yaw_min"]:
        parts.append("turn a little more to your left")
    elif yaw > spec["yaw_max"]:
        parts.append("turn a little more to your right")
    if pitch < spec["pitch_min"]:
        parts.append("lower your chin a little")
    elif pitch > spec["pitch_max"]:
        parts.append(
            "raise your chin toward the ceiling" if label.startswith("up")
            else "raise your chin a little"
        )
    if not parts:
        return "Hold still…"
    return parts[0][0].upper() + parts[0][1:] + "."


@app.post("/api/faces/enroll/start")
async def enroll_start():
    """Begin a guided webcam enrolment session."""
    import uuid
    now = time.time()
    _prune_enroll_sessions(now)
    # Free the local USB webcam for the browser before the client calls getUserMedia.
    pause_info = await asyncio.to_thread(pause_local_cameras_for_enrollment)
    with _enroll_sessions_lock:
        if len(_enroll_sessions) >= ENROLL_MAX_SESSIONS:
            oldest = min(_enroll_sessions.items(), key=lambda kv: kv[1]["last_seen"])[0]
            _enroll_sessions.pop(oldest, None)
        sid = uuid.uuid4().hex
        _enroll_sessions[sid] = {
            "id": sid, "created": now, "last_seen": now,
            "last_frame_ts": 0.0, "shots": {},
            "pose_misses": {},
        }
    return {
        "session_id": sid,
        "targets": ENROLL_TARGET_ORDER,
        "min_bins": ENROLL_MIN_BINS,
        "camera_released": pause_info,
        "pose_thresholds": {
            "yaw_turn_min":     ENROLL_YAW_TURN_MIN,
            "pitch_tilt_min":   ENROLL_PITCH_TILT_MIN,
            "yaw_center_max":   ENROLL_YAW_CENTER_MAX,
            "pitch_center_max": ENROLL_PITCH_CENTER_MAX,
        },
        # Per-bin windows for sequential Face-ID-style guidance (client + server).
        "pose_specs": ENROLL_POSE_SPECS,
        # Once the centre shot is accepted, up*/down* pitch bounds are re-based on
        # it (see _effective_enroll_spec); the client applies the same rule.
        "pitch_rel_min": ENROLL_PITCH_REL_MIN,
        "pitch_rel_diag_min": ENROLL_PITCH_REL_DIAG_MIN,
    }


@app.post("/api/faces/enroll/frame")
async def enroll_frame(
    session_id: str = Form(...),
    target_bin: str = Form(...),
    file: UploadFile = File(...),
):
    """Validate one webcam still against the requested pose bin (backend is the
    source of truth). Routes through evaluate_enrollment so geometry matches live
    recognition exactly — never a second alignment path."""
    if state.registrar is None:
        raise HTTPException(503, "Registration service not ready.")

    now = time.time()
    _prune_enroll_sessions(now)
    with _enroll_sessions_lock:
        session = _enroll_sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "Enrolment session expired. Start again.")
        # Rate-limit so a runaway client can't starve the gate's FACE_MODEL_LOCK.
        if (now - session["last_frame_ts"]) < ENROLL_FRAME_MIN_INTERVAL:
            return {"accepted": False, "reason": "One moment…", "reject_code": "rate_limit",
                    "detected_bin": None, "score": 0.0,
                    "captured": _enroll_session_view(session), "target_bin": target_bin}
        session["last_frame_ts"] = now
        session["last_seen"] = now

    # Sweep mode (target_bin="auto"): accept ANY good-quality pose (legacy).
    # Sequential wizard sends an explicit bin and accepts via ENROLL_POSE_SPECS.
    sweep = target_bin.strip().lower() == "auto"
    target_label = None if sweep else target_bin.strip().lower()
    target = None if sweep else _bin_from_label(target_bin)
    if not sweep and (target is None or target_label not in ENROLL_POSE_SPECS):
        raise HTTPException(400, f"Unknown target bin '{target_bin}'.")

    data  = await file.read()
    arr   = np.frombuffer(data, np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(400, "Invalid image.")

    # Safety net: large uploads (e.g. un-capped 4K clients) waste decode/CPU —
    # YuNet immediately works at 640×480 anyway.
    ih, iw = image.shape[:2]
    max_edge = max(iw, ih)
    if max_edge > ENROLL_FRAME_MAX_EDGE:
        scale = ENROLL_FRAME_MAX_EDGE / float(max_edge)
        image = cv2.resize(image, (max(1, int(iw * scale)), max(1, int(ih * scale))),
                           interpolation=cv2.INTER_AREA)

    # Up/down (and leftover diagonals) are harder for YuNet — relax floors there.
    is_hard_bin = bool(
        target_label
        and (target_label.startswith("up") or target_label.startswith("down")
             or "-" in target_label)
    )
    det_floor = ENROLL_WIZARD_UP_MIN_DET_CONF if is_hard_bin else ENROLL_WIZARD_MIN_DET_CONF
    score_floor = ENROLL_WIZARD_UP_MIN_SCORE if is_hard_bin else ENROLL_WIZARD_MIN_SCORE

    def _evaluate():
        t_queued = time.perf_counter()
        with FACE_MODEL_LOCK:
            t_locked = time.perf_counter()
            out = state.registrar.evaluate_enrollment(
                image, min_det_conf=det_floor,
                pick_largest_on_multiple=True,
                min_sharpness=(
                    ENROLL_WIZARD_UP_MIN_SHARPNESS if is_hard_bin
                    else ENROLL_WIZARD_MIN_SHARPNESS
                ),
            )
        t_done = time.perf_counter()
        # The wizard aborts a /frame after ~10 s and shows "taking too long";
        # this line is the server-side half of that story. A large lock wait
        # means the cameras are starving the wizard (see "Threading & concurrency").
        if (t_done - t_queued) > ENROLL_FRAME_SLOW_SECS:
            print(
                f"[Enroll] ! /frame slow: waited {(t_locked - t_queued) * 1000:.0f} ms "
                f"for FACE_MODEL_LOCK, evaluated in {(t_done - t_locked) * 1000:.0f} ms "
                f"(target_bin={target_bin})"
            )
        return out

    try:
        ok, msg, score, emb, aligned, landmarks = await asyncio.wait_for(
            asyncio.to_thread(_evaluate), timeout=ENROLL_FRAME_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        print(f"[Enroll] ! /frame timed out after {ENROLL_FRAME_TIMEOUT_SECS:.0f} s "
              f"(target_bin={target_bin})")
        raise HTTPException(504, "Face evaluation timed out.")

    def _captured() -> list[str]:
        with _enroll_sessions_lock:
            s = _enroll_sessions.get(session_id)
            return _enroll_session_view(s) if s else []

    # Echo YuNet ratios so the client can calibrate its MediaPipe guidance meter.
    def _resp(accepted: bool, detected, reason: str, sc: float, po=None,
              reject_code: str | None = None):
        code = reject_code if reject_code is not None else (
            None if accepted else _enroll_reject_code(reason))
        return {"accepted": accepted, "detected_bin": detected,
                "score": round(float(sc), 3), "reason": reason,
                "reject_code": code,
                "captured": _captured(), "target_bin": target_bin,
                "yaw_ratio": None if po is None else round(float(po.yaw_ratio), 4),
                "pitch_ratio": None if po is None else round(float(po.pitch_ratio), 4)}

    if not ok or emb is None or aligned is None or landmarks is None:
        return _resp(False, None, msg, 0.0)

    # deroll=True: the wizard's bins are yaw/pitch of the head, and a tilted
    # (rolled) head must not read as a yaw turn — the client de-rolls the same way.
    pose = estimate_pose(
        landmarks, (INFER_WIDTH, INFER_HEIGHT),
        yaw_center_max=ENROLL_YAW_CENTER_MAX, yaw_turn_min=ENROLL_YAW_TURN_MIN,
        pitch_center_max=ENROLL_PITCH_CENTER_MAX, pitch_tilt_min=ENROLL_PITCH_TILT_MIN,
        deroll=True,
    )
    detected = bin_label(pose.yaw_bin, pose.pitch_bin)

    # Looking up moves the nose above the eyes — pose.ok (nose between eyes/mouth)
    # is expected to fail. Skip that gate for up* targets so chin-up can enroll.
    needs_up = bool(target_label and "up" in target_label)
    if not pose.ok and not needs_up and not sweep:
        return _resp(False, detected, "Center your face in the oval.", score, pose,
                     "center_face")
    if not pose.ok and sweep and pose.pitch_ratio >= 0:
        # Sweep: still reject implausible downward/side geometry, allow chin-up.
        return _resp(False, detected, "Center your face in the oval.", score, pose,
                     "center_face")
    eye_floor = FACE_MIN_EYE_DIST * (
        0.82 if needs_up or (target_label and (target_label.startswith("down") or "-" in target_label))
        else 1.0
    )
    if pose.eye_dist < eye_floor:
        return _resp(False, detected, "Move a little closer to the camera.", score, pose,
                     "too_small")
    if score < score_floor:
        return _resp(False, detected, "Hold still — that was a bit blurry.", score, pose,
                     "too_blurry")

    if sweep:
        store_bin = pose.bin
    else:
        assert target is not None and target_label is not None
        with _enroll_sessions_lock:
            s_miss = _enroll_sessions.get(session_id)
            center_pose = _session_center_pose(s_miss)
            misses = int((s_miss.get("pose_misses") or {}).get(target_label, 0)) if s_miss else 0
        extra_pitch = (
            min(0.08, misses * 0.02)
            if target_label.startswith("up") or target_label.startswith("down")
            else 0.0
        )
        extra_yaw = min(0.06, misses * 0.015) if "-" in target_label else 0.0
        matched = _ratios_match_enroll_bin(
            pose.yaw_ratio, pose.pitch_ratio, target_label, center_pose,
            extra_yaw_slack=extra_yaw, extra_pitch_slack=extra_pitch,
        )
        if not matched:
            close_after = (
                ENROLL_DIAG_CLOSE_AFTER if "-" in target_label else ENROLL_UP_CLOSE_AFTER
            )
            close_ok = (
                misses >= close_after
                and _tilt_pose_close_enough(
                    pose.yaw_ratio, pose.pitch_ratio, target_label, center_pose)
            )
            if not close_ok:
                with _enroll_sessions_lock:
                    s_miss = _enroll_sessions.get(session_id)
                    if s_miss is not None:
                        pm = s_miss.setdefault("pose_misses", {})
                        pm[target_label] = int(pm.get(target_label, 0)) + 1
                return _resp(False, detected,
                             _pose_hint_for_label(target_label, pose.yaw_ratio, pose.pitch_ratio,
                                                  center_pose),
                             score, pose, "wrong_pose")
        # Store under the requested bin (window-accepted), not global label bins.
        store_bin = target

    with _enroll_sessions_lock:
        s = _enroll_sessions.get(session_id)
        if s is None:
            raise HTTPException(404, "Enrolment session expired. Start again.")
        prev = s["shots"].get(store_bin)
        newly = prev is None
        if prev is None or score > prev["score"]:
            s["shots"][store_bin] = {
                "embedding": emb, "score": float(score), "aligned": aligned,
                "yaw_deg": pose.yaw_deg, "pitch_deg": pose.pitch_deg,
                # Ratios are what the relative pitch bins key off (centre only
                # matters, but storing them for every bin costs nothing).
                "yaw_ratio": float(pose.yaw_ratio), "pitch_ratio": float(pose.pitch_ratio),
            }
        s["last_seen"] = time.time()
        cap = _enroll_session_view(s)
    return {"accepted": True, "newly": newly, "detected_bin": detected,
            "score": round(float(score), 3), "reason": "", "reject_code": None,
            "captured": cap, "target_bin": target_bin,
            "yaw_ratio": round(float(pose.yaw_ratio), 4),
            "pitch_ratio": round(float(pose.pitch_ratio), 4)}


@app.post("/api/faces/enroll/commit")
async def enroll_commit(body: EnrollCommit):
    """Finalize a guided session: conflict-check the centre anchor, then persist
    one pose-tagged embedding per captured bin (source=webcam)."""
    if state.registrar is None or state.face_recognizer is None:
        raise HTTPException(503, "Registration service not ready.")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Name is required.")

    now = time.time()
    _prune_enroll_sessions(now)
    with _enroll_sessions_lock:
        session = _enroll_sessions.get(body.session_id)
        if session is None:
            raise HTTPException(404, "Enrolment session expired. Start again.")
        shots = dict(session["shots"])   # snapshot the accepted poses

    center = shots.get(("center", "center"))
    if center is None:
        raise HTTPException(400, "Capture the centre pose (look straight ahead) first.")
    if len(shots) < ENROLL_MIN_BINS:
        raise HTTPException(400, f"Capture at least {ENROLL_MIN_BINS} poses (including centre).")

    safe_name = _sanitize_name(name)

    def _commit():
        rec = state.face_recognizer
        other, other_score = rec.best_similarity(center["embedding"], exclude_name=safe_name)
        if other is not None and other_score >= ENROLL_CONFLICT_THRESHOLD:
            return False, (f"This face is too similar to existing employee "
                           f"'{other}' ({other_score:.0%}). Remove the duplicate or "
                           f"re-enrol."), 0, []
        # Centre first (identity anchor), then the remaining bins.
        ordered = [(("center", "center"), center)] + \
                  [(b, sh) for b, sh in shots.items() if b != ("center", "center")]
        bins: list[str] = []
        for b, sh in ordered:
            rec.add_embedding(
                safe_name, sh["embedding"], pose_bin=b, score=sh["score"],
                source="webcam",
                # Every bin keeps its own crop — that thumbnail is what the admin
                # sees (and deletes by) in the per-employee gallery. Without it a
                # pose is invisible there and indistinguishable from a legacy vector.
                display_crop=sh["aligned"],
                yaw_deg=sh["yaw_deg"], pitch_deg=sh["pitch_deg"], reload=False,
            )
            bins.append(bin_label(*b))
        # Always use the centre pose for the employee display card.
        from face_recognition.recognize import _to_display_crop
        profile_dir = FACES_DIR / safe_name
        profile_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(
            str(profile_dir / "profile.jpg"),
            _to_display_crop(center["aligned"]),
            [cv2.IMWRITE_JPEG_QUALITY, 92],
        )
        rec.reload_embeddings()
        return True, "ok", len(ordered), bins

    try:
        ok, msg, count, bins = await asyncio.wait_for(
            asyncio.to_thread(_commit), timeout=90.0)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Enrolment commit timed out.")
    if not ok:
        raise HTTPException(400, msg)

    if body.zone_ids:
        try:
            database.set_employee_zones(safe_name, body.zone_ids)
        except Exception:
            pass
    if body.designation.strip():
        try:
            database.set_employee_designation(safe_name, body.designation)
        except Exception:
            pass
    try:
        from hrm.device_ops import schedule_push_employee
        from hrm.store import ensure_employee
        ensure_employee(safe_name, getattr(body, "employee_code", None) or None)
        schedule_push_employee(safe_name)
    except Exception as hrm_err:
        print(f"[HRM] ensure_employee failed: {hrm_err}")
    clear_all_identity_caches()
    with _enroll_sessions_lock:
        _enroll_sessions.pop(body.session_id, None)
    _maybe_resume_local_cameras_after_enroll()
    enrollment_backup.schedule_backup()

    return {"success": True,
            "message": f"'{name}' enrolled from {count} pose(s).",
            "embeddings": count, "bins": bins}


@app.post("/api/faces/enroll/cancel")
async def enroll_cancel(body: EnrollCancel):
    with _enroll_sessions_lock:
        _enroll_sessions.pop(body.session_id, None)
    _maybe_resume_local_cameras_after_enroll()
    return {"success": True}


@app.post("/api/cameras/release-local")
async def release_local_camera():
    """Stop local-USB backend workers so the browser can open the same webcam.
    Used by the guided enrolment wizard (also called automatically on enroll/start)."""
    return await asyncio.to_thread(pause_local_cameras_for_enrollment)


# ---------------------------------------------------------------------------
# Per-employee embedding gallery + augmentation review (§8.5)
# ---------------------------------------------------------------------------

@app.get("/api/faces/{name}/embeddings")
async def list_face_embeddings(name: str):
    """Every stored embedding for a person, as the face that produced it."""
    if not _safe_component(name):
        raise HTTPException(400, "Invalid name")
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    safe = _sanitize_name(name)
    embs = await asyncio.to_thread(state.face_recognizer.list_embeddings, safe)
    for e in embs:
        e["bin"] = bin_label(e["yaw_bin"], e["pitch_bin"])
        e["thumb_url"] = (
            f"/api/faces/{safe}/embeddings/{e['stem']}/thumb" if e["has_thumb"] else None
        )
    coverage = {
        bin_label(y, p): c
        for (y, p), c in state.face_recognizer.bin_coverage(safe).items()
    }
    return {
        "name":       safe,
        "embeddings": embs,
        "coverage":   coverage,
        "pending":    len(_list_augmentations(safe)),
        "grid":       [bin_label(y, p) for (y, p) in all_bins(True)],
    }


@app.get("/api/faces/{name}/embeddings/{stem}/thumb")
async def get_embedding_thumb(name: str, stem: str):
    if not (_safe_component(name) and _safe_component(stem)):
        raise HTTPException(400, "Invalid path")
    safe = _sanitize_name(name)
    path = FACES_DIR / safe / f"{stem}.jpg"
    if not path.is_file():
        raise HTTPException(404, "No thumbnail for this embedding.")
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=3600"})


@app.delete("/api/faces/{name}/embeddings/{stem}")
async def delete_face_embedding(name: str, stem: str, force: int = 0):
    """Prune one embedding (npy + sidecar + thumbnail). Refuses the person's last
    embedding unless force=1."""
    if not (_safe_component(name) and _safe_component(stem)):
        raise HTTPException(400, "Invalid path")
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    safe = _sanitize_name(name)
    ok, msg = await asyncio.to_thread(
        state.face_recognizer.delete_embedding, safe, stem, force=bool(force))
    if not ok:
        raise HTTPException(400, msg)
    clear_all_identity_caches()
    enrollment_backup.schedule_backup()
    return {"success": True, "message": msg}


@app.delete("/api/faces/{name}/embeddings")
async def delete_face_embeddings_by_source(name: str, source: str = "", force: int = 0):
    """Bulk-remove every embedding with a given source (e.g. gate_augment) — drift
    recovery without touching the real enrolment."""
    if not _safe_component(name):
        raise HTTPException(400, "Invalid name")
    if not source:
        raise HTTPException(400, "A 'source' query parameter is required.")
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    safe = _sanitize_name(name)
    ok, msg, count = await asyncio.to_thread(
        state.face_recognizer.delete_embeddings_by_source, safe, source, force=bool(force))
    if not ok:
        raise HTTPException(400, msg)
    clear_all_identity_caches()
    enrollment_backup.schedule_backup()
    return {"success": True, "message": msg, "count": count}


@app.get("/api/faces/{name}/augmentations")
async def list_face_augmentations(name: str):
    if not _safe_component(name):
        raise HTTPException(400, "Invalid name")
    safe = _sanitize_name(name)
    return {"name": safe, "augmentations": await asyncio.to_thread(_list_augmentations, safe)}


@app.get("/api/faces/{name}/augmentations/{stem}/thumb")
async def get_augment_thumb(name: str, stem: str):
    if not (_safe_component(name) and _safe_component(stem)):
        raise HTTPException(400, "Invalid path")
    safe = _sanitize_name(name)
    path = _augment_person_dir(safe) / f"{stem}.jpg"
    if not path.is_file():
        raise HTTPException(404, "No thumbnail.")
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=60"})


@app.post("/api/faces/{name}/augmentations/{stem}/approve")
async def approve_face_augmentation(name: str, stem: str):
    if not (_safe_component(name) and _safe_component(stem)):
        raise HTTPException(400, "Invalid path")
    if state.face_recognizer is None:
        raise HTTPException(503, "Recognizer not ready.")
    safe = _sanitize_name(name)
    ok, msg = await asyncio.to_thread(_approve_augment, safe, stem)
    if not ok:
        raise HTTPException(400, msg)
    clear_all_identity_caches()
    enrollment_backup.schedule_backup()
    return {"success": True, "message": msg}


@app.post("/api/faces/{name}/augmentations/{stem}/reject")
async def reject_face_augmentation(name: str, stem: str):
    if not (_safe_component(name) and _safe_component(stem)):
        raise HTTPException(400, "Invalid path")
    safe = _sanitize_name(name)
    existed = await asyncio.to_thread(_reject_augment, safe, stem)
    if not existed:
        raise HTTPException(404, "Pending capture not found.")
    return {"success": True}


@app.get("/api/augmentations")
async def list_all_augmentations():
    """Aggregate every person's holding area — backs the global pending badge."""
    def _scan() -> list[dict]:
        out: list[dict] = []
        if AUGMENT_DIR.is_dir():
            for pdir in AUGMENT_DIR.iterdir():
                if pdir.is_dir():
                    for it in _list_augmentations(pdir.name):
                        it["name"] = pdir.name
                        out.append(it)
        out.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        return out
    items = await asyncio.to_thread(_scan)
    return {"augmentations": items, "count": len(items)}


# ---------------------------------------------------------------------------
# Access Logs
# ---------------------------------------------------------------------------

@app.get("/api/access-logs")
async def get_access_logs(
    limit:     int = 100,
    offset:    int = 0,
    status:    str = "all",
    search:    str = "",
    camera_id: Optional[int] = None,
    start:     str = "",
    end:       str = "",
    person:    str = "",
    designation: str = "",
    source: str = "",
):
    return database.get_access_logs(
        limit, offset, status, search, camera_id, start, end, person, designation, source
    )


# ── Event clips (video feed for the access-logs page) ─────────────────────────

@app.get("/api/clips")
async def get_clips(
    limit: int = 50,
    offset: int = 0,
    camera_id: Optional[int] = None,
    search: str = "",
    person: str = "",
    start: str = "",
    end: str = "",
    status: str = "all",
    designation: str = "",
    flag: str = "",
):
    """Ready event clips, each aggregated with the identities detected in it.

    `flag` filters on hazard markers: "any" for every flagged clip, or a single
    label ("knife", "fire", a custom watch term). Unlike the other filters this
    one reads a materialized column - see database.recompute_hazard_flags().
    """
    return database.list_clips(
        limit, offset, camera_id, search, person, start, end, status,
        designation, flag,
    )


@app.post("/api/clips/{clip_id}/caption")
async def recaption_clip(
    clip_id: int,
    _session: dict = Depends(gate_auth.require_bundle("operator")),
):
    """Re-run the VLM over one clip's poster and store the result.

    Synchronous so the operator sees the new sentence immediately, but on a
    worker thread: the call takes ~0.3-3s against the GPU and must not park the
    event loop. It shares the caption worker's inference lock, so a manual
    re-caption still never runs concurrently with the background queue.
    """
    if not caption_worker.is_enabled():
        raise HTTPException(503, "Captioning is disabled (VISION_CAPTION_ENABLED=0)")
    if database.get_clip(clip_id) is None:
        raise HTTPException(404, "Clip not found")
    result = await asyncio.to_thread(caption_worker.caption_clip, clip_id, True)
    if result.get("status") == "missing":
        raise HTTPException(404, "Clip not found")
    return result


@app.get("/api/caption/status")
async def get_caption_status(
    _session: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Is captioning enabled, is Ollama reachable, and how deep is the backlog.

    `caption_ms` drift is the first sign the model stopped running on the GPU,
    so latency is reported per row as well as here.
    """
    return await asyncio.to_thread(caption_worker.status)


class CaptionEnabledBody(BaseModel):
    enabled: bool


@app.put("/api/caption/enabled")
async def set_caption_enabled(
    body: CaptionEnabledBody,
    _session: dict = Depends(gate_auth.require_bundle("manager")),
):
    """The master switch for clip captioning (Settings > AI Descriptions).

    Stored in the database, NOT in the environment: whether this can safely be
    on depends on Ollama being reachable and the model being pulled, neither of
    which is knowable when the process starts.

    Turning it ON is REFUSED unless the model actually answers. Allowing it
    would produce a system that looks enabled and silently captions nothing -
    every clip failing for a reason only visible in the backend log.
    """
    if body.enabled:
        status = await asyncio.to_thread(caption_worker.status)
        if not status.get("can_enable"):
            raise HTTPException(
                409,
                f"Cannot enable captioning: {status.get('detail') or 'model unavailable'}",
            )
    await asyncio.to_thread(caption_worker.set_enabled, body.enabled)
    return await asyncio.to_thread(caption_worker.status)


@app.post("/api/caption/probe")
async def probe_caption_model(
    _session: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Load the model, then report whether it landed on the GPU or the CPU.

    Ollama only reports placement for a RESIDENT model, and it decides that
    placement itself at load time from free VRAM. So the honest answer to
    "will this use the GPU" requires actually loading it once - which is what
    this does, without running an inference.
    """
    ok, detail = await asyncio.to_thread(caption_worker.warm)
    status = await asyncio.to_thread(caption_worker.status)
    status["probe_ok"] = ok
    status["probe_detail"] = detail
    return status


# ── Hazard flagging (Settings > AI Descriptions) ──────────────────────────────
#
# Rides the existing "/api/caption" permission prefix (manager read/write), so
# permissions.py needs no new line. Move these anywhere else and the map fails
# CLOSED to admin - see CLAUDE.md, "Adding an API route".

class HazardSettingsBody(BaseModel):
    """Every field optional: the UI saves the whole form, but a script (or a
    later partial control) should be able to change one thing."""
    enabled: Optional[bool]      = None
    watch:   Optional[list[str]] = None
    ignore:  Optional[list[str]] = None


@app.get("/api/caption/hazards")
async def get_hazard_settings(
    _session: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Which words raise a hazard flag on a clip, and which suppress one."""
    return await asyncio.to_thread(hazard_flags.get_settings)


@app.put("/api/caption/hazards")
async def put_hazard_settings(
    body: HazardSettingsBody,
    _session: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Persist the watch/ignore lists.

    No re-captioning and no model call: a change here re-flags the ENTIRE
    retention window instantly and at zero GPU cost, because it only ever
    re-reads text that already exists.

    Two things happen, and they are not the same thing: the rendered chips are
    derived on read (so they update by themselves), while the "flagged only"
    filter reads the materialized clips.hazard_flags column, which
    hazard_flags.set_settings() recomputes synchronously here. That recompute is
    what keeps the instant-re-flag property true now that the column exists -
    see docs/hazard-flagging.md phase 2.

    Terms are normalized server-side. A term saved with stray casing or
    whitespace would simply never match, which looks like a broken feature
    rather than a typo.
    """
    return await asyncio.to_thread(
        lambda: hazard_flags.set_settings(
            enabled=body.enabled, watch=body.watch, ignore=body.ignore,
        )
    )


@app.get("/api/clips/media/{filename}")
async def get_clip_media(filename: str, w: int = 0):
    """Serve a clip's MP4 video, legacy WebP, or poster JPEG from captured_faces/clips/.

    ``?w=`` resizes JPEG/WebP posters for the grid; MP4 is always full file.
    """
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(400, "Invalid filename")
    path = CLIPS_DIR / filename
    if not path.exists():
        raise HTTPException(404, "Clip not found")
    lower = filename.lower()
    if lower.endswith(".mp4"):
        return FileResponse(
            str(path),
            media_type="video/mp4",
            headers={"Cache-Control": media_thumbs.MEDIA_CACHE},
        )
    if lower.endswith(".webp"):
        # Serve webp as jpeg-thumb when w set (decode via OpenCV) else raw
        if w and w > 0:
            return media_thumbs.file_response(path, media_type="image/jpeg", width=w)
        return FileResponse(
            str(path),
            media_type="image/webp",
            headers={"Cache-Control": media_thumbs.MEDIA_CACHE},
        )
    return media_thumbs.file_response(path, width=w or None)


@app.get("/api/access-logs/people")
async def get_access_log_people(
    limit:  int = 50,
    offset: int = 0,
    start:  str = "",
    end:    str = "",
    search: str = "",
):
    return database.get_person_summaries(limit, offset, start, end, search)


@app.get("/api/access-logs/person/{person_key}")
async def get_access_log_person_history(
    person_key: str,
    limit:      int = 100,
    offset:     int = 0,
    start:      str = "",
    end:        str = "",
):
    return database.get_person_history(person_key, limit, offset, start, end)


@app.get("/api/access-logs/chart")
async def get_chart_data(
    days:           int = 30,
    start:          str = "",
    end:            str = "",
    granularity:    str = "day",
    bucket_minutes: Optional[int] = None,
):
    # Explicit range (with granularity/bucket_minutes) takes precedence over
    # the legacy `days` (used only by very old callers with no range picker).
    if start or end:
        return {"data": database.get_chart_range(start, end, granularity, bucket_minutes)}
    return {"data": database.get_daily_chart(days)}


@app.get("/api/access-logs/summary")
async def get_logs_summary(start: str = "", end: str = ""):
    return database.get_range_summary(start, end)


@app.get("/api/access-logs/{log_id}")
async def get_access_log_by_id(log_id: int):
    """Single event, independent of the logs page's active filters/pagination —
    used by the dashboard's Recent Activity cards to deep-link to one event."""
    row = database.get_access_log(log_id)
    if row is None:
        raise HTTPException(404, "Log entry not found")
    return row


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

@app.get("/api/alerts")
async def get_alerts(dismissed: bool = False, limit: int = 200, offset: int = 0):
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    return {
        "alerts": database.get_alerts(
            include_dismissed=dismissed, limit=limit, offset=offset
        ),
        "total": database.count_alerts(include_dismissed=dismissed),
    }


# Multiple dashboard tabs each poll the badge; a short TTL cache collapses
# those into one SQLite hit per window without the badge feeling stale.
_ALERT_COUNT_TTL = 5.0
_alert_count_cache: tuple[float, int] = (0.0, 0)
_alert_count_lock = threading.Lock()


@app.get("/api/alerts/count")
async def get_alerts_count():
    """Lightweight open-alert count for the TopBar badge (cached ~5 s)."""
    global _alert_count_cache
    now = time.time()
    with _alert_count_lock:
        ts, cached = _alert_count_cache
        if (now - ts) < _ALERT_COUNT_TTL:
            return {"count": cached}
    count = database.count_alerts(include_dismissed=False)
    with _alert_count_lock:
        _alert_count_cache = (now, count)
    return {"count": count}


@app.post("/api/alerts/{alert_id}/dismiss")
async def dismiss_alert(alert_id: int):
    database.dismiss_alert(alert_id)
    return {"success": True}


# ---------------------------------------------------------------------------
# Cameras
# ---------------------------------------------------------------------------

def _normalize_rtsp_url(raw: Optional[str]) -> Optional[str]:
    """Validate + normalize a camera source before it ever reaches a worker.

    The Add-Camera form combines IP/username/password into this string
    client-side (see CameraFormDialog.combineRtsp in cameras/page.tsx), but a
    bad value must not silently reach _resolve_source — cv2/ffmpeg fails
    open() with no actionable error, so a typo becomes "camera offline" with
    nothing pointing at the cause. A bare digit (explicit USB device index,
    e.g. "1") is passed through unchanged; empty/None means "local webcam".
    """
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    if s.isdigit():
        return s
    parsed = urlparse(s)
    if parsed.scheme not in ("rtsp", "rtsps", "http", "https"):
        raise HTTPException(
            400,
            f"Stream URL must start with rtsp:// (got {s[:24]!r}). "
            "Use the IP/username/password fields instead of typing a URL by hand.",
        )
    if not parsed.hostname:
        raise HTTPException(400, "Stream URL is missing a camera IP address or hostname.")
    if any(ch.isspace() for ch in s):
        raise HTTPException(400, "Stream URL cannot contain spaces.")
    try:
        if parsed.port is not None and not (1 <= parsed.port <= 65535):
            raise HTTPException(400, f"Invalid port {parsed.port} in stream URL.")
    except ValueError:
        raise HTTPException(400, "Invalid port in stream URL.")
    return s


def _rtsp_userinfo(url: str) -> tuple[str, str | None, str | None, str] | None:
    """Split scheme, username, password, and the host/path remainder.

    The password boundary is the first ':' in the userinfo, and the host
    boundary is the last '@', matching how FFmpeg reads an RTSP URL.
    """
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#]*)(.*)$", (url or "").strip())
    if not m:
        return None
    scheme, authority, tail = m.group(1), m.group(2), m.group(3)
    if "@" not in authority:
        return scheme, None, None, authority + tail
    userinfo, host = authority.rsplit("@", 1)
    if ":" in userinfo:
        user, password = userinfo.split(":", 1)
    else:
        user, password = userinfo, None
    return scheme, user, password, host + tail


def redact_rtsp_password(url: str | None) -> str | None:
    """Drop the password before a camera row is sent to the browser."""
    if not url:
        return url
    parts = _rtsp_userinfo(url)
    if not parts:
        return url
    scheme, user, password, rest = parts
    if not user or not password:
        return url
    return f"{scheme}{user}@{rest}"


def keep_stored_rtsp_password(incoming: str | None, stored: str | None) -> str | None:
    """An edit that omits the password keeps the one already saved."""
    if not incoming or not stored:
        return incoming
    inc = _rtsp_userinfo(incoming)
    sto = _rtsp_userinfo(stored)
    if not inc or not sto:
        return incoming
    scheme, user, password, rest = inc
    stored_password = sto[2]
    if password or not stored_password or user is None:
        return incoming
    return f"{scheme}{user}:{stored_password}@{rest}"


def _camera_for_client(cam: dict) -> dict:
    out = dict(cam)
    if out.get("rtsp_url"):
        out["rtsp_url"] = redact_rtsp_password(out["rtsp_url"])
    return out


class CameraCreate(BaseModel):
    # name/device_id are optional — see database.create_camera(): both are
    # auto-assigned from the new row id so the simplified "Add Camera" form
    # (IP + credentials only) never has to invent either.
    name:           str = ""
    location:       str = ""
    gate_label:     str = "Main Entrance"
    device_id:      str = ""
    zone_name:      str = ""
    zone_id:        Optional[int] = None
    rtsp_url:       Optional[str] = None
    # Legacy tri-state, still accepted for any caller that hasn't moved to
    # the capability grid — see database.create_camera(). Ignored when
    # face_enabled/fire_enabled are given explicitly.
    detection_mode: str = database.DEFAULT_DETECTION_MODE
    # The four independent per-camera capabilities (CLAUDE.md "Per-camera
    # detection mode" / capability grid). face_enabled defaults True and
    # fire_enabled False so a camera added without touching these behaves
    # like every camera used to (face-on). vehicle_enabled/lifter_enabled
    # default off — they're new capabilities, not a behaviour any existing
    # camera ever had.
    face_enabled:    Optional[bool] = None
    fire_enabled:    Optional[bool] = None
    vehicle_enabled: bool = False
    lifter_enabled:  bool = False
    # Detection-area restriction (CLAUDE.md "Per-camera detection ROI") — a
    # polygon of >=3 [x, y] pairs normalized 0..1, same convention as shutter
    # quads. Omitted/empty = detect across the whole frame (unchanged).
    detection_roi:   Optional[list] = None
    # Which relay hardware row (see /api/relays) this camera's authorized
    # detections should unlock. None = the legacy single global door.
    relay_id:        Optional[int] = None
    auth_mode:       str = "camera_relay"
    access_point_id: Optional[int] = None
    # Active by default — see database.create_camera()/"active" migration
    # comment. Not exposed in the simplified Add Camera form (a brand-new
    # camera is always active); it exists here mainly so a scripted/API
    # caller can create one pre-paused.
    active:          bool = True


class CameraUpdate(BaseModel):
    name:            Optional[str] = None
    location:        Optional[str] = None
    gate_label:      Optional[str] = None
    device_id:       Optional[str] = None
    status:          Optional[str] = None
    zone_name:       Optional[str] = None
    zone_id:         Optional[int] = None
    rtsp_url:        Optional[str] = None
    detection_mode:  Optional[str] = None
    face_enabled:    Optional[bool] = None
    fire_enabled:    Optional[bool] = None
    vehicle_enabled: Optional[bool] = None
    lifter_enabled:  Optional[bool] = None
    detection_roi:   Optional[list] = None
    relay_id:        Optional[int] = None
    auth_mode:       Optional[str] = None
    access_point_id: Optional[int] = None
    # Pause/resume a camera without deleting it (CLAUDE.md "Camera active/
    # inactive"). Optional[bool] rather than a plain bool, same reasoning as
    # every other field here — a PATCH that never mentions `active` must not
    # accidentally deactivate the camera by defaulting it to False.
    active:          Optional[bool] = None


def _validate_detection_mode(mode: str) -> str:
    if mode not in database.VALID_DETECTION_MODES:
        raise HTTPException(
            400,
            f"Invalid detection_mode {mode!r}; expected one of {database.VALID_DETECTION_MODES}.",
        )
    return mode


def _check_capability_flags_http(face_enabled: bool, fire_enabled: bool) -> None:
    if face_enabled and fire_enabled:
        raise HTTPException(
            400,
            "Face Recognition and Fire & Smoke cannot both be on for the same camera "
            "— turn one off first.",
        )


def _internal_ok(request: Request) -> bool:
    """Shared secret for Next.js side effects. Not a browser route."""
    import secrets as _secrets
    expected = os.environ.get("SESSION_SECRET") or ""
    got = request.headers.get("x-internal-token") or ""
    if not expected or len(got) != len(expected):
        return False
    return _secrets.compare_digest(got, expected)


@app.get("/internal/cameras/live")
async def internal_camera_live(request: Request):
    if not _internal_ok(request):
        raise HTTPException(401, "Not authenticated")
    live = {}
    for cam in database.get_cameras():
        dev = cam.get("device_id") or f"CAM-{cam['id']}"
        live[dev] = _camera_is_live(dev)
    return {"live": live}


@app.post("/internal/cameras/reload")
async def internal_camera_reload(request: Request):
    if not _internal_ok(request):
        raise HTTPException(401, "Not authenticated")
    restart_all_workers()
    return {"success": True}


@app.get("/api/cameras")
async def get_cameras():
    cameras = database.get_cameras()
    for cam in cameras:
        dev = cam.get("device_id") or f"CAM-{cam['id']}"
        cam["status"] = "online" if _camera_is_live(dev) else "offline"
    return {"cameras": [_camera_for_client(c) for c in cameras]}


# ── LAN camera discovery — the "camera device picker" ───────────────────────
#
# This is deliberately NOT the vendor SADP/ONVIF discovery protocol: those
# rely on a UDP broadcast the camera replies to, which only works on the same
# L2 segment as the camera. A backend running under Docker's default bridge
# network is NOT on that segment (same reason USB/relay passthrough needs a
# Linux host + `network_mode: host` — see CLAUDE.md), so broadcast discovery
# would silently find nothing there and look "broken" for no visible reason.
#
# Instead this does a plain TCP port probe across a /24: anything answering
# on 554 (RTSP) or 80/8000 (web admin / ONVIF) is offered as a candidate. It
# is slower and gives no vendor/model info, but it works over the SAME
# unicast path the RTSP connection itself already uses — including inside a
# bridge container, as long as the container can route to that subnet.
_DISCOVER_PORTS = (554, 80, 8000)
_DISCOVER_TIMEOUT = 0.3


def _local_outbound_ip() -> str | None:
    """The IP this host would use to reach the LAN — also used to exclude
    the scanning machine itself from its own discovery results (it is never
    the camera being added)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def _guess_local_subnet() -> str:
    """Best-effort default network to scan — never sends a packet (UDP
    `connect` on a socket just asks the OS to pick the outbound route), so
    this is safe to run unconditionally. Inside a container this reflects the
    container's own bridge subnet, not the physical LAN; the admin can
    override it in the scan box when that happens."""
    local_ip = _local_outbound_ip()
    if local_ip:
        return str(ipaddress.ip_network(f"{local_ip}/24", strict=False))
    return "192.168.1.0/24"


def _probe_port(ip: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(_DISCOVER_TIMEOUT)
            return sock.connect_ex((ip, port)) == 0
    except OSError:
        return False


@app.get("/api/cameras/discover")
async def discover_cameras(subnet: Optional[str] = None):
    net_str = (subnet or "").strip() or _guess_local_subnet()
    try:
        net = ipaddress.ip_network(net_str, strict=False)
    except ValueError:
        raise HTTPException(400, f"Invalid network: {net_str!r}")
    if not isinstance(net, ipaddress.IPv4Network):
        raise HTTPException(400, "Only IPv4 ranges are supported.")
    if net.num_addresses > 256:
        raise HTTPException(400, "Scan is limited to a /24 (256 addresses) or smaller.")
    # Manager-only endpoint already bounds who can call this, but a network
    # scanner reachable over the API is still worth keeping on a short leash:
    # never let it be pointed at the public internet.
    if not (net.is_private or net.is_loopback):
        raise HTTPException(400, "Only private/local network ranges can be scanned.")

    # The scanning host's own address is never the camera being added — drop
    # it so it can't show up as a false "device" (this backend also answers
    # on 80/8000 for its own API/frontend, which would otherwise self-match).
    self_ip = _local_outbound_ip()
    hosts = [str(h) for h in net.hosts() if str(h) != self_ip]
    loop = asyncio.get_event_loop()
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        tasks = {
            (ip, port): loop.run_in_executor(pool, _probe_port, ip, port)
            for ip in hosts for port in _DISCOVER_PORTS
        }
        await asyncio.gather(*tasks.values())

    by_ip: dict[str, dict] = {}
    for (ip, port), fut in tasks.items():
        if not fut.result():
            continue
        d = by_ip.setdefault(ip, {"ip": ip, "rtsp_open": False, "http_open": False})
        if port == 554:
            d["rtsp_open"] = True
        else:
            d["http_open"] = True

    # Flag IPs already registered as a camera so the operator doesn't add a
    # duplicate — cross-referenced by parsing each stored rtsp_url's host.
    registered_ips: set[str] = set()
    for cam in database.get_cameras():
        host = urlparse((cam.get("rtsp_url") or "").strip()).hostname
        if host:
            registered_ips.add(host)
    for d in by_ip.values():
        d["already_added"] = d["ip"] in registered_ips

    # RTSP-open devices are almost certainly cameras — surface those first,
    # then fall back to IP order within each group so the list is stable.
    devices = sorted(
        by_ip.values(),
        key=lambda d: (not d["rtsp_open"], tuple(int(x) for x in d["ip"].split("."))),
    )
    return {"subnet": str(net), "devices": devices, "scanned": len(hosts)}


@app.post("/api/cameras")
async def create_camera(body: CameraCreate):
    global _DEFAULT_CAM_ID, PRIMARY_DEVICE_ID
    rtsp_url = _normalize_rtsp_url(body.rtsp_url)
    detection_mode = _validate_detection_mode(body.detection_mode)
    if body.face_enabled is not None or body.fire_enabled is not None:
        _check_capability_flags_http(bool(body.face_enabled), bool(body.fire_enabled))
    was_first = _DEFAULT_CAM_ID is None
    cam = database.create_camera(
        body.name, body.location, body.gate_label,
        body.device_id, body.zone_name, rtsp_url,
        detection_mode,
        face_enabled=body.face_enabled,
        fire_enabled=body.fire_enabled,
        vehicle_enabled=body.vehicle_enabled,
        lifter_enabled=body.lifter_enabled,
        detection_roi=body.detection_roi,
        relay_id=body.relay_id,
        active=body.active,
        auth_mode=body.auth_mode or "camera_relay",
        access_point_id=body.access_point_id,
        zone_id=body.zone_id,
    )
    if was_first:
        # The last camera was deleted at some point, so nothing currently
        # holds the "primary" role the legacy no-path /video/stream,
        # /ws/meta, and /api/camera/snapshot endpoints resolve against —
        # elect this new one instead of leaving them permanently dead.
        _DEFAULT_CAM_ID   = cam["id"]
        PRIMARY_DEVICE_ID = cam.get("device_id") or PRIMARY_DEVICE_ID
    threading.Thread(target=restart_all_workers, daemon=True).start()
    return _camera_for_client(cam)


@app.patch("/api/cameras/{camera_id}")
async def update_camera(camera_id: int, body: CameraUpdate):
    global PRIMARY_DEVICE_ID
    # rtsp_url handled specially (nullable/clearable); pass through explicitly.
    fields = body.dict(exclude_unset=True)
    if "rtsp_url" in fields:
        existing_url = next(
            (c.get("rtsp_url") for c in database.get_cameras() if c["id"] == camera_id),
            None,
        )
        merged = keep_stored_rtsp_password(fields["rtsp_url"], existing_url)
        fields["rtsp_url"] = _normalize_rtsp_url(merged)
    if "detection_mode" in fields:
        fields["detection_mode"] = _validate_detection_mode(fields["detection_mode"])
    if "face_enabled" in fields or "fire_enabled" in fields:
        existing = next((c for c in database.get_cameras() if c["id"] == camera_id), None)
        if not existing:
            raise HTTPException(404, "Camera not found")
        new_face = fields.get("face_enabled", bool(existing.get("face_enabled", True)))
        new_fire = fields.get("fire_enabled", bool(existing.get("fire_enabled", False)))
        _check_capability_flags_http(bool(new_face), bool(new_fire))
    try:
        cam = database.update_camera(camera_id, **fields)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not cam:
        raise HTTPException(404, "Camera not found")
    if camera_id == _DEFAULT_CAM_ID:
        PRIMARY_DEVICE_ID = cam.get("device_id") or PRIMARY_DEVICE_ID
    threading.Thread(target=restart_all_workers, daemon=True).start()
    return _camera_for_client(cam)


@app.delete("/api/cameras/{camera_id}")
async def delete_camera_route(camera_id: int):
    """Any camera can be deleted, including the "primary" one — "primary" is
    just whichever surviving camera has the lowest id, elected below, and it
    only matters for a handful of legacy no-path endpoints
    (/video/stream, /ws/meta, /api/camera/snapshot); it was never a reason
    to keep an unused camera around. The only real restriction is that at
    least one camera must remain, since start_all_cameras()/_resolve_source
    assume there's something to elect as primary."""
    global _DEFAULT_CAM_ID, PRIMARY_DEVICE_ID
    cams = database.get_cameras()
    if not any(c["id"] == camera_id for c in cams):
        raise HTTPException(404, "Camera not found")
    if len(cams) <= 1:
        raise HTTPException(400, "Cannot delete the last camera — add a replacement first.")
    database.delete_camera(camera_id)
    remaining = database.get_cameras()
    _DEFAULT_CAM_ID   = remaining[0]["id"]
    PRIMARY_DEVICE_ID = remaining[0].get("device_id") or "CAM-01"
    threading.Thread(target=restart_all_workers, daemon=True).start()
    return {"success": True}


class CameraProbe(BaseModel):
    """Body for POST /api/cameras/probe — a stream URL with no camera row yet."""
    rtsp_url: Optional[str] = None


def _probe_source(source) -> dict:
    """Decode one frame from ``source``. Never echoes the URL (it may carry
    a password). Same 12s deadline as GET /api/cameras/{id}/test."""
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            opened = ex.submit(_check_stream, source).result(timeout=12)
        if opened:
            return {"success": True}
        return {
            "success": False,
            "error": "No video frame. Check the IP, username, password, and camera brand.",
        }
    except concurrent.futures.TimeoutError:
        return {
            "success": False,
            "error": "No video frame within 12s. Check the IP, username, password, and camera brand.",
        }
    except Exception:
        return {
            "success": False,
            "error": "Could not open the stream. Check the IP, username, password, and camera brand.",
        }


@app.post("/api/cameras/probe")
async def probe_camera_stream(body: CameraProbe):
    """Test credentials against a live stream WITHOUT creating a camera.

    Add Camera's Test button posts the combined RTSP URL here so a wrong
    password is caught before a row (and a worker restart) is created.
    """
    rtsp = _normalize_rtsp_url(body.rtsp_url)
    source = rtsp if rtsp else 0
    return await asyncio.to_thread(_probe_source, source)


def _check_stream(source) -> bool:
    """Decode one frame. ``isOpened()`` only means TCP connected — HEVC
    cameras happily open and then fail every retrieve until the next IDR,
    which is why the UI said "Stream reachable" on a dark tile."""
    if isinstance(source, str) and source.startswith("rtsp"):
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = _rtsp_ffmpeg_options()
        cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
    else:
        cap = cv2.VideoCapture(int(source))
    try:
        if not cap.isOpened():
            return False
        deadline = time.time() + 8.0
        while time.time() < deadline:
            ret, frame = cap.read()
            if ret and frame is not None:
                return True
        return False
    finally:
        cap.release()


@app.get("/api/cameras/{camera_id}/test")
async def test_camera(camera_id: int):
    cams = database.get_cameras()
    cam  = next((c for c in cams if c["id"] == camera_id), None)
    if not cam:
        raise HTTPException(404, "Camera not found")

    dev    = cam.get("device_id") or f"CAM-{camera_id}"
    rtsp   = (cam.get("rtsp_url") or "").strip()
    source = rtsp if rtsp else 0

    # If a worker is already streaming this camera, the source is reachable.
    # (Re-opening a busy local USB device would otherwise falsely fail.)
    if _camera_is_live(dev, max_age=8.0):
        return {"success": True, "note": "already streaming"}

    result = await asyncio.to_thread(_probe_source, source)
    if result.get("success"):
        return {"success": True}
    return result


# ---------------------------------------------------------------------------
# Relay hardware — many gates, many boards (see backend/relay_manager.py)
# ---------------------------------------------------------------------------

class RelayCreate(BaseModel):
    name:         str = ""
    backend:      str = "hw584"     # HW-584 only
    host:         str = ""
    port:         int = 80
    path_port:    str = "30000"
    channel:      int = 1           # 1..16
    hold_secs:    int = 5           # how long an unlock holds before auto-relock
    timeout_secs: float = 1.5
    enabled:      bool = True
    notes:        str = ""


class RelayUpdate(BaseModel):
    name:         Optional[str] = None
    backend:      Optional[str] = None
    host:         Optional[str] = None
    port:         Optional[int] = None
    path_port:    Optional[str] = None
    channel:      Optional[int] = None
    hold_secs:    Optional[int] = None
    timeout_secs: Optional[float] = None
    enabled:      Optional[bool] = None
    notes:        Optional[str] = None


class RelayProbe(BaseModel):
    """Body for POST /api/relays/probe — test a config with no row saved yet,
    mirrors POST /api/cameras/probe."""
    backend:      str = "hw584"
    host:         str = ""
    port:         int = 80
    path_port:    str = "30000"
    channel:      int = 1
    timeout_secs: float = 1.5


@app.get("/api/relays")
async def get_relays():
    relays = database.get_relays()
    for r in relays:
        r["unlocked"] = relay_manager.manager.is_unlocked(r["id"])
    return {"relays": relays}


@app.post("/api/relays")
async def create_relay(body: RelayCreate):
    if (body.backend or "hw584").strip().lower() != "hw584":
        raise HTTPException(400, "backend must be 'hw584'")
    row = database.create_relay(
        name=body.name, backend="hw584", host=body.host, port=body.port,
        path_port=body.path_port, channel=body.channel, hold_secs=body.hold_secs,
        timeout_secs=body.timeout_secs, enabled=body.enabled, notes=body.notes,
    )
    return row


@app.patch("/api/relays/{relay_id}")
async def update_relay(relay_id: int, body: RelayUpdate):
    fields = body.dict(exclude_unset=True)
    if "backend" in fields:
        if (fields["backend"] or "hw584").strip().lower() != "hw584":
            raise HTTPException(400, "backend must be 'hw584'")
        fields["backend"] = "hw584"
    row = database.update_relay(relay_id, **fields)
    if not row:
        existing = database.get_relay(relay_id)
        if not existing:
            raise HTTPException(404, "Relay not found")
        return existing
    return row


@app.delete("/api/relays/{relay_id}")
async def delete_relay_route(relay_id: int):
    if not database.get_relay(relay_id):
        raise HTTPException(404, "Relay not found")
    database.delete_relay(relay_id)
    # Cameras pointed at this relay are now unassigned (relay_id cleared by
    # delete_relay) — restart so those workers pick up the fallback path.
    threading.Thread(target=restart_all_workers, daemon=True).start()
    return {"success": True}


@app.post("/api/relays/probe")
async def probe_relay(body: RelayProbe):
    """Test connectivity BEFORE a relay row exists — mirrors
    POST /api/cameras/probe. Never blocks the event loop (a dead/unreachable
    board can take the full timeout to fail)."""
    row = body.dict()
    ok, message = await asyncio.to_thread(relay_manager.test_relay, row)
    return {"success": ok, "message": message}


@app.post("/api/relays/{relay_id}/test")
async def test_relay_route(relay_id: int):
    row = database.get_relay(relay_id)
    if not row:
        raise HTTPException(404, "Relay not found")
    ok, message = await asyncio.to_thread(relay_manager.test_relay, row)
    database.record_relay_test(relay_id, ok, message)
    return {"success": ok, "message": message}


# ---------------------------------------------------------------------------
# Container shutters (docs/shutter-monitoring.md)
#
# Always-on, never a vision_mode: a site watching its shutters still needs the
# door to work. The classifier is model-free (shutter_detection/) and the thread
# that drives it is backend/shutter_monitor.py; this section is configuration,
# calibration and read-back only.
# ---------------------------------------------------------------------------

def _shutter_frame_for(camera_id: int):
    """ShutterHooks.frame_for - newest full-res frame for a camera, plus labels."""
    for w in camera_workers:
        if w.camera_id != camera_id:
            continue
        with w._frame_lock:
            orig = None if w._latest_orig is None else w._latest_orig.copy()
        ts = latest_frame_ts.get(w.device_id)
        age = (time.time() - ts) if ts else float("inf")
        gate = w.camera.get("gate_label", "") or w.camera.get("zone_name", "") or "Main Entrance"
        return orig, gate, (w.camera.get("zone_name", "") or ""), age
    return None, "Main Entrance", "", float("inf")


def _shutter_open_clip(camera_id: int):
    """ShutterHooks.open_clip - join this camera's current clip window."""
    for w in camera_workers:
        if w.camera_id == camera_id:
            return w._clip_recorder.on_event(time.time())
    return None


def _shutter_save_shot(frame, tag: str) -> str:
    """ShutterHooks.save_shot - reuse the access-log snapshot writer (async)."""
    return _save_access_snapshot(frame, tag, int(time.time() * 1000))


SHUTTER_HOOKS = shutter_monitor.ShutterHooks(
    frame_for=_shutter_frame_for,
    open_clip=_shutter_open_clip,
    save_shot=_shutter_save_shot,
)


class ShutterCreate(BaseModel):
    camera_id:           int
    name:                str = ""
    quad:                Optional[list] = None
    open_threshold_secs: int = 0


class ShutterUpdate(BaseModel):
    name:                Optional[str]  = None
    quad:                Optional[list]  = None
    enabled:             Optional[bool] = None
    open_threshold_secs: Optional[int]  = None


class ShutterSettingsUpdate(BaseModel):
    open_alert_secs:    Optional[int] = None
    unclear_alert_secs: Optional[int] = None


def _validate_quad(quad) -> list:
    """Four [x, y] points NORMALIZED to 0..1 of the frame, or reject.

    Normalized rather than pixels so a stored region survives a capture- or
    detection-resolution change (see shutter_detection.classify.warp_quad).
    Rejected here rather than at warp time so a bad ROI surfaces as a 400 the
    operator can act on, instead of a shutter that silently never reads.
    """
    if quad is None:
        return []
    if not isinstance(quad, list) or len(quad) != 4:
        raise HTTPException(400, "quad must be exactly 4 [x, y] points.")
    out: list = []
    for pt in quad:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise HTTPException(400, "each quad point must be [x, y].")
        try:
            x, y = float(pt[0]), float(pt[1])
        except (TypeError, ValueError):
            raise HTTPException(400, "quad coordinates must be numbers.")
        if not (math.isfinite(x) and math.isfinite(y)):
            raise HTTPException(400, "quad coordinates must be finite.")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise HTTPException(
                400, "quad coordinates must be normalized to 0..1 of the frame."
            )
        out.append([round(x, 5), round(y, 5)])

    # A collapsed or hairline quad warps to noise and would classify as
    # whatever reference happens to be flattest. Reject it here with something
    # an operator can act on rather than letting it become a permanently
    # 'unclear' shutter they have to debug.
    xs = [p[0] for p in out]
    ys = [p[1] for p in out]
    if (max(xs) - min(xs)) < 0.02 or (max(ys) - min(ys)) < 0.02:
        raise HTTPException(400, "The region is too small - draw it over the shutter.")
    return out


def _shutter_payload(row: dict) -> dict:
    """One shutter as the UI needs it: config + persisted state + live diagnostics."""
    sid = int(row["id"])
    mon = shutter_monitor.current()
    live = mon.live_state(sid) if mon else {}
    settings = shutter_monitor.get_settings()
    return {
        **row,
        "effective_threshold_secs": int(row.get("open_threshold_secs") or 0)
        or int(settings["open_alert_secs"]),
        "references": shutter_monitor.reference_summary(sid),
        "live": live,
    }


class CameraShuttersEnabledBody(BaseModel):
    enabled: bool


@app.patch("/api/cameras/{camera_id}/shutters-enabled")
async def set_camera_shutters_enabled(camera_id: int, body: CameraShuttersEnabledBody,
                                       _: dict = Depends(gate_auth.require_bundle("manager"))):
    """The capability-grid "Shutter" toggle — bulk pause/resume every shutter
    row already configured for this camera, without touching the calibrated
    ROI/references (see database.set_camera_shutters_enabled). Returns
    touched=0 when the camera has no shutter configured yet, so the frontend
    can open the Shutters dialog instead of expecting this to do anything."""
    if not any(c["id"] == camera_id for c in database.get_cameras()):
        raise HTTPException(404, "Camera not found")
    touched = database.set_camera_shutters_enabled(camera_id, body.enabled)
    shutter_monitor.invalidate_overlays()   # the feed's ROI labels follow at once
    return {"success": True, "touched": touched}


@app.get("/api/shutters")
async def list_shutters(camera_id: Optional[int] = None):
    rows = database.get_shutters(camera_id)
    return {
        "shutters": [_shutter_payload(r) for r in rows],
        "settings": shutter_monitor.get_settings(),
    }


@app.post("/api/shutters")
async def create_shutter(body: ShutterCreate,
                         _: dict = Depends(gate_auth.require_bundle("manager"))):
    cams = database.get_cameras()
    if not any(c["id"] == body.camera_id for c in cams):
        raise HTTPException(404, "Camera not found")
    quad = _validate_quad(body.quad)
    row = database.create_shutter(
        camera_id=body.camera_id,
        name=body.name,
        quad=quad,
        open_threshold_secs=body.open_threshold_secs,
    )
    shutter_monitor.invalidate_overlays()
    return _shutter_payload(row)


@app.patch("/api/shutters/{shutter_id}")
async def update_shutter(shutter_id: int, body: ShutterUpdate,
                         _: dict = Depends(gate_auth.require_bundle("manager"))):
    if database.get_shutter(shutter_id) is None:
        raise HTTPException(404, "Shutter not found")
    fields = body.model_dump(exclude_unset=True)
    if "quad" in fields and fields["quad"] is not None:
        fields["quad"] = _validate_quad(fields["quad"])
    row = database.update_shutter(shutter_id, **fields)
    # Moving the ROI means the stored references describe a region that is no
    # longer being watched, so the monitor must rebuild rather than carry a
    # stale confirmer forward.
    if "quad" in fields:
        mon = shutter_monitor.current()
        if mon:
            mon.forget(shutter_id)
    shutter_monitor.invalidate_overlays()
    return _shutter_payload(row)


@app.delete("/api/shutters/{shutter_id}")
async def delete_shutter(shutter_id: int,
                         _: dict = Depends(gate_auth.require_bundle("manager"))):
    if database.get_shutter(shutter_id) is None:
        raise HTTPException(404, "Shutter not found")
    database.delete_shutter(shutter_id)
    shutter_monitor.delete_all_references(shutter_id)
    mon = shutter_monitor.current()
    if mon:
        mon.forget(shutter_id)
    shutter_monitor.invalidate_overlays()
    return {"success": True}


@app.get("/api/shutters/{shutter_id}/preview")
async def preview_shutter(shutter_id: int,
                          _: dict = Depends(gate_auth.require_bundle("manager"))):
    """Live ROI crop + the raw distances behind the current verdict.

    This is the calibration instrument. CLAUDE.md is explicit that this system
    has no test suite and that detection changes are verified by watching a real
    camera, so the numbers that decide open-vs-closed have to be visible before
    an operator is asked to trust them.
    """
    row = database.get_shutter(shutter_id)
    if row is None:
        raise HTTPException(404, "Shutter not found")
    frame, _gate, _zone, age = _shutter_frame_for(int(row["camera_id"]))
    if frame is None:
        raise HTTPException(503, "That camera is not producing frames yet.")

    quad = row.get("quad") or []
    if len(quad) != 4:
        raise HTTPException(400, "This shutter has no region defined yet.")

    from shutter_detection.classify import classify, extract_features, warp_quad
    crop = warp_quad(frame, quad)
    if crop is None:
        raise HTTPException(400, "The region could not be read from this frame.")
    verdict = classify(extract_features(crop), shutter_monitor.load_references(shutter_id))

    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return {
        "crop": ("data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode())
        if ok else "",
        "verdict": verdict.as_dict(),
        "frame_age": round(age, 2),
        "references": shutter_monitor.reference_summary(shutter_id),
    }


@app.post("/api/shutters/{shutter_id}/reference")
async def capture_shutter_reference(
    shutter_id: int,
    label: str = Form(...),
    _: dict = Depends(gate_auth.require_bundle("manager")),
):
    """Capture the CURRENT live view as a labelled reference for this shutter.

    Calibration is the whole model: two of these (one open, one closed) is all
    the classifier ever gets. Adding more over time - dusk, overcast, IR night -
    is also how an operator corrects a misread, rather than by editing a
    threshold they have no way to reason about.
    """
    from shutter_detection.classify import STATE_CLOSED, STATE_OPEN
    label = (label or "").strip().lower()
    if label not in (STATE_OPEN, STATE_CLOSED):
        raise HTTPException(400, "label must be 'open' or 'closed'.")

    row = database.get_shutter(shutter_id)
    if row is None:
        raise HTTPException(404, "Shutter not found")
    quad = row.get("quad") or []
    if len(quad) != 4:
        raise HTTPException(400, "Define the shutter region before capturing.")

    frame, _gate, _zone, _age = _shutter_frame_for(int(row["camera_id"]))
    if frame is None:
        raise HTTPException(503, "That camera is not producing frames yet.")

    from shutter_detection.classify import warp_quad
    crop = warp_quad(frame, quad)
    if crop is None:
        raise HTTPException(400, "The region could not be read from this frame.")

    stem = await asyncio.to_thread(
        shutter_monitor.save_reference, shutter_id, label, crop
    )
    return {
        "success": True,
        "stem": stem,
        "references": shutter_monitor.reference_summary(shutter_id),
    }


@app.delete("/api/shutters/{shutter_id}/reference/{stem}")
async def delete_shutter_reference(
    shutter_id: int, stem: str,
    _: dict = Depends(gate_auth.require_bundle("manager")),
):
    if database.get_shutter(shutter_id) is None:
        raise HTTPException(404, "Shutter not found")
    if not shutter_monitor.delete_reference(shutter_id, stem):
        raise HTTPException(404, "Reference not found")
    return {"success": True, "references": shutter_monitor.reference_summary(shutter_id)}


@app.get("/api/shutters/settings")
async def get_shutter_settings():
    return shutter_monitor.get_settings()


@app.put("/api/shutters/settings")
async def update_shutter_settings(
    body: ShutterSettingsUpdate,
    _: dict = Depends(gate_auth.require_bundle("manager")),
):
    return shutter_monitor.set_settings(
        open_alert_secs=body.open_alert_secs,
        unclear_alert_secs=body.unclear_alert_secs,
    )


# ---------------------------------------------------------------------------
# Zones
# ---------------------------------------------------------------------------

class ZoneCreate(BaseModel):
    name:        str
    description: str = ""


class ZoneUpdate(BaseModel):
    name:        Optional[str] = None
    description: Optional[str] = None


@app.get("/api/zones")
async def get_zones():
    return {"zones": database.get_zones()}


@app.get("/api/designations")
async def get_designations():
    """Distinct role labels currently in use — populates the Access Logs /
    Clips designation filter and the enrollment dropdown's recent-custom list."""
    return {"designations": database.get_distinct_designations()}


@app.post("/api/zones")
async def create_zone(body: ZoneCreate):
    try:
        return database.create_zone(body.name, body.description)
    except Exception as e:
        raise HTTPException(400, f"Could not create zone: {e}")


@app.patch("/api/zones/{zone_id}")
async def update_zone(zone_id: int, body: ZoneUpdate):
    updates = {k: v for k, v in body.dict().items() if v is not None}
    zone = database.update_zone(zone_id, **updates)
    if not zone:
        raise HTTPException(404, "Zone not found")
    return zone


@app.delete("/api/zones/{zone_id}")
async def delete_zone(zone_id: int):
    database.delete_zone(zone_id)
    return {"success": True}


# ---------------------------------------------------------------------------
# Employee → Zone assignments
# ---------------------------------------------------------------------------

class EmployeeZones(BaseModel):
    zone_ids: list[int]


class EmployeeDesignation(BaseModel):
    designation: str = ""


@app.get("/api/employees/{name}/zones")
async def get_employee_zones(name: str):
    return {"zones": database.get_employee_zones(name)}


@app.put("/api/employees/{name}/zones")
async def set_employee_zones(name: str, body: EmployeeZones):
    database.set_employee_zones(name, body.zone_ids)
    enrollment_backup.schedule_backup()
    try:
        from hrm.device_ops import schedule_push_employee
        schedule_push_employee(name)
    except Exception as e:
        print(f"[HRM] zone-change push failed: {e}")
    return {"success": True}


@app.put("/api/employees/{name}/designation")
async def set_employee_designation(name: str, body: EmployeeDesignation):
    if name not in list_enrolled_names():
        raise HTTPException(404, "Person not found.")
    database.set_employee_designation(name, body.designation)
    enrollment_backup.schedule_backup()
    return {"success": True}


class EmployeeRename(BaseModel):
    new_name: str


@app.put("/api/employees/{name}/rename")
async def rename_employee(name: str, body: EmployeeRename):
    new_name = (body.new_name or "").strip()
    if not new_name:
        raise HTTPException(400, "New name cannot be empty.")

    old_safe = _sanitize_name(name)
    ok, msg, new_safe = state.registrar.rename(name, new_name)
    if not ok:
        raise HTTPException(409 if "already exists" in msg else 404, msg)

    if new_safe and new_safe != old_safe:
        # The registrar only moved the biometric files — cascade the same
        # key everywhere else it's the join column (see database.rename_employee).
        database.rename_employee(old_safe, new_safe)
        old_aug = _augment_person_dir(old_safe)
        new_aug = _augment_person_dir(new_safe)
        if old_aug.exists() and not new_aug.exists():
            old_aug.rename(new_aug)
        clear_all_identity_caches()

    enrollment_backup.schedule_backup()
    return {"success": True, "message": msg, "name": new_safe or old_safe}


# ---------------------------------------------------------------------------
# Vehicles (ANPR / gate-entry authorization — Phase 1: registry CRUD only)
#
# See CLAUDE.md "Vehicle authorization". No detection/OCR/camera integration
# yet — this is deliberately just the registered-vehicle database an admin
# maintains by hand, the same shape as Employees. Later phases (plate
# detection, OCR, multi-frame aggregation, authorization) read this table;
# none of them replace it.
# ---------------------------------------------------------------------------

VEHICLE_PHOTOS_DIR = Path(__file__).parent / "vehicle_photos"
VEHICLE_PHOTOS_DIR.mkdir(exist_ok=True)
VEHICLE_PHOTO_MAX_BYTES = int(env("VISION_VEHICLE_PHOTO_MAX_BYTES", str(4 * 1024 * 1024)))
VEHICLE_PHOTO_PX = 640  # reference photo, not a recognition input — generous for a clear look


class VehicleCreate(BaseModel):
    plate_number: str
    owner_name:   str = ""
    vehicle_type: str = ""
    color:        str = ""
    status:       str = database.DEFAULT_VEHICLE_STATUS
    notes:        str = ""


class VehicleUpdate(BaseModel):
    plate_number: Optional[str] = None
    owner_name:   Optional[str] = None
    vehicle_type: Optional[str] = None
    color:        Optional[str] = None
    status:       Optional[str] = None
    notes:        Optional[str] = None


def _vehicle_photo_path(vehicle_id: int, ext: str) -> Path:
    return VEHICLE_PHOTOS_DIR / f"{vehicle_id}.{ext}"


def _find_vehicle_photo(vehicle_id: int) -> Optional[Path]:
    for ext in ("jpg", "png"):
        p = _vehicle_photo_path(vehicle_id, ext)
        if p.is_file():
            return p
    return None


@app.get("/api/vehicles")
async def get_vehicles(search: str = "", status: str = "", vehicle_type: str = ""):
    vehicles = database.get_vehicles(search=search, status=status, vehicle_type=vehicle_type)
    for v in vehicles:
        v["photo_url"] = f"/api/vehicles/{v['id']}/photo" if v.get("photo_ext") else ""
    return {"vehicles": vehicles}


@app.get("/api/vehicles/types")
async def get_vehicle_types():
    """Distinct vehicle types already in use — feeds the Add/Edit dropdown's
    recent-custom list, same idea as GET /api/designations for employees."""
    return {"types": database.get_distinct_vehicle_types()}


@app.get("/api/vehicles/lookup")
async def lookup_vehicle(plate: str):
    """Normalized-plate lookup — "does this plate exist, and is it active".
    Exists now (Phase 1) so the plate-format module and the DB layer are
    exercised end to end before any detector calls this; the future
    authorization engine (Phase 5) calls the same database.get_vehicle_by_plate,
    not this HTTP route, since it runs in-process."""
    plate = (plate or "").strip()
    if not plate:
        raise HTTPException(400, "plate is required")
    vehicle = database.get_vehicle_by_plate(plate)
    validation = plate_recognition.validate_plate(plate)
    return {
        "found": vehicle is not None,
        "vehicle": vehicle,
        "normalized": validation.normalized,
        "recognized_format": validation.recognized,
    }


@app.get("/api/vehicles/events")
async def get_vehicle_events(
    limit: int = 50,
    offset: int = 0,
    decision: str = "",
    search: str = "",
    camera_id: Optional[int] = None,
    start: str = "",
    end: str = "",
):
    """Event history for the Vehicles page's Activity tab (Phase 6/7) —
    registered ABOVE the `/{vehicle_id}` route below so "events" is never
    swallowed as a vehicle id."""
    limit = max(1, min(limit, 200))
    result = database.list_vehicle_events(
        limit=limit, offset=offset, decision=decision, search=search,
        camera_id=camera_id, start=start, end=end,
    )
    for item in result["items"]:
        item["plate_image_url"] = f"/api/vehicles/events/{item['id']}/plate-image" if item.get("plate_image") else ""
        item["scene_image_url"] = f"/api/vehicles/events/{item['id']}/scene-image" if item.get("scene_image") else ""
    return result


@app.get("/api/vehicles/events/summary")
async def get_vehicle_events_summary(hours: int = 24):
    return database.get_vehicle_event_summary(hours=max(1, min(hours, 24 * 30)))


@app.get("/api/vehicles/events/{event_id}")
async def get_vehicle_event(event_id: int):
    event = database.get_vehicle_event(event_id)
    if not event:
        raise HTTPException(404, "Vehicle event not found")
    event["plate_image_url"] = f"/api/vehicles/events/{event_id}/plate-image" if event.get("plate_image") else ""
    event["scene_image_url"] = f"/api/vehicles/events/{event_id}/scene-image" if event.get("scene_image") else ""
    return event


@app.get("/api/vehicles/events/{event_id}/plate-image")
async def get_vehicle_event_plate_image(event_id: int, w: int = 0):
    event = database.get_vehicle_event(event_id)
    if not event or not event.get("plate_image"):
        raise HTTPException(404, "No plate image for this event")
    path = CAPTURED_FACES_DIR / event["plate_image"]
    if not path.is_file():
        raise HTTPException(404, "Image file missing")
    return media_thumbs.file_response(path, width=w)


@app.get("/api/vehicles/events/{event_id}/scene-image")
async def get_vehicle_event_scene_image(event_id: int, w: int = 0):
    event = database.get_vehicle_event(event_id)
    if not event or not event.get("scene_image"):
        raise HTTPException(404, "No scene image for this event")
    path = CAPTURED_FACES_DIR / event["scene_image"]
    if not path.is_file():
        raise HTTPException(404, "Image file missing")
    return media_thumbs.file_response(path, width=w)


@app.get("/api/vehicles/{vehicle_id}")
async def get_vehicle(vehicle_id: int):
    vehicle = database.get_vehicle(vehicle_id)
    if not vehicle:
        raise HTTPException(404, "Vehicle not found")
    vehicle["photo_url"] = f"/api/vehicles/{vehicle_id}/photo" if vehicle.get("photo_ext") else ""
    return vehicle


@app.post("/api/vehicles")
async def create_vehicle(body: VehicleCreate):
    if body.status not in database.VALID_VEHICLE_STATUSES:
        raise HTTPException(400, f"Invalid status {body.status!r}; expected one of {database.VALID_VEHICLE_STATUSES}.")
    try:
        return database.create_vehicle(
            body.plate_number, body.owner_name, body.vehicle_type,
            body.color, body.status, body.notes,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.patch("/api/vehicles/{vehicle_id}")
async def update_vehicle(vehicle_id: int, body: VehicleUpdate):
    fields = body.dict(exclude_unset=True)
    try:
        vehicle = database.update_vehicle(vehicle_id, **fields)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not vehicle:
        raise HTTPException(404, "Vehicle not found")
    return vehicle


@app.delete("/api/vehicles/{vehicle_id}")
async def delete_vehicle_route(vehicle_id: int):
    if not database.get_vehicle(vehicle_id):
        raise HTTPException(404, "Vehicle not found")
    database.delete_vehicle(vehicle_id)
    for ext in ("jpg", "png"):
        p = _vehicle_photo_path(vehicle_id, ext)
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    return {"success": True}


@app.get("/api/vehicles/{vehicle_id}/photo")
async def get_vehicle_photo(vehicle_id: int, w: Optional[int] = None):
    path = _find_vehicle_photo(vehicle_id)
    if path is None:
        raise HTTPException(404, "No photo for this vehicle.")
    if w:
        return media_thumbs.file_response(path, width=w)
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=300"})


@app.post("/api/vehicles/{vehicle_id}/photo")
async def upload_vehicle_photo(vehicle_id: int, file: UploadFile = File(...)):
    """Same decode/crop/resize/re-encode discipline as the profile-avatar
    upload above: the stored file is guaranteed to be a real image, never a
    pass-through of whatever bytes were posted."""
    if not database.get_vehicle(vehicle_id):
        raise HTTPException(404, "Vehicle not found")

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    if len(raw) > VEHICLE_PHOTO_MAX_BYTES:
        raise HTTPException(400, f"Image is too large (max {VEHICLE_PHOTO_MAX_BYTES // (1024 * 1024)} MB).")

    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "That file is not a readable image.")

    h, w = img.shape[:2]
    scale = VEHICLE_PHOTO_PX / max(h, w) if max(h, w) > VEHICLE_PHOTO_PX else 1.0
    resized = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale != 1.0 else img

    for ext in ("jpg", "png"):
        old = _vehicle_photo_path(vehicle_id, ext)
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass

    target = _vehicle_photo_path(vehicle_id, "jpg")
    disk_io.submit(cv2.imwrite, str(target), resized, [cv2.IMWRITE_JPEG_QUALITY, 90])
    database.set_vehicle_photo_ext(vehicle_id, "jpg")
    return {"success": True, "photo_url": f"/api/vehicles/{vehicle_id}/photo"}


@app.delete("/api/vehicles/{vehicle_id}/photo")
async def delete_vehicle_photo(vehicle_id: int):
    if not database.get_vehicle(vehicle_id):
        raise HTTPException(404, "Vehicle not found")
    for ext in ("jpg", "png"):
        p = _vehicle_photo_path(vehicle_id, ext)
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    database.set_vehicle_photo_ext(vehicle_id, "")
    return {"success": True}


# ---------------------------------------------------------------------------
# Lifter (forklift) zone authorization — registry, zone assignment, events
# ---------------------------------------------------------------------------
# See CLAUDE.md "Lifter zone authorization". Mirrors /api/vehicles' CRUD/
# event/photo shape, with two load-bearing differences: `tag_number`/
# `qr_payload` are SYSTEM-GENERATED (database.create_lifter — never accepted
# as input, unlike a vehicle's admin-typed plate_number), and zone assignment
# rides this same prefix as a `zone_ids` list on create/update, mirroring
# employee_zones' PUT-list shape rather than Vehicles' (currently zone-less)
# Phase 1.

LIFTER_PHOTOS_DIR = Path(__file__).parent / "lifter_photos"
LIFTER_PHOTOS_DIR.mkdir(exist_ok=True)
LIFTER_PHOTO_MAX_BYTES = int(env("VISION_LIFTER_PHOTO_MAX_BYTES", str(4 * 1024 * 1024)))
LIFTER_PHOTO_PX = 640  # reference photo, not a recognition input — generous for a clear look


class LifterCreate(BaseModel):
    name:        str = ""
    lifter_type: str = ""
    status:      str = database.DEFAULT_LIFTER_STATUS
    notes:       str = ""
    # Optional at create — an admin can register the physical tag first and
    # assign zones a moment later from the Edit dialog. Until zones are
    # assigned this lifter is DENIED EVERYWHERE (fail-closed — see
    # database.get_all_lifter_zone_names), never "authorized everywhere"
    # the way a brand-new employee with no zone row would read.
    zone_ids:    list[int] = []


class LifterUpdate(BaseModel):
    name:        Optional[str] = None
    lifter_type: Optional[str] = None
    status:      Optional[str] = None
    notes:       Optional[str] = None
    # None = leave zone assignment untouched (field omitted from the PATCH
    # body); [] = explicitly clear every zone, which is a live "deny
    # everywhere" edit, not a no-op — same Optional[list] discipline
    # CameraUpdate.detection_roi already uses for the same reason.
    zone_ids:    Optional[list[int]] = None


def _lifter_photo_path(lifter_id: int, ext: str) -> Path:
    return LIFTER_PHOTOS_DIR / f"{lifter_id}.{ext}"


def _find_lifter_photo(lifter_id: int) -> Optional[Path]:
    for ext in ("jpg", "png"):
        p = _lifter_photo_path(lifter_id, ext)
        if p.is_file():
            return p
    return None


def _lifter_with_zones(lifter: dict) -> dict:
    """Attach the fields the frontend needs but that don't live on the bare
    row: assigned zone names (for the card/registry list), and the two
    derived image URLs (photo may not exist; the QR code always does, it's
    generated on the fly from the immutable qr_payload)."""
    out = dict(lifter)
    out["zones"] = database.get_lifter_zones(lifter["id"])
    out["photo_url"] = f"/api/lifters/{lifter['id']}/photo" if lifter.get("photo_ext") else ""
    out["qrcode_url"] = f"/api/lifters/{lifter['id']}/qrcode.png"
    return out


@app.get("/api/lifters")
async def get_lifters_route(search: str = "", status: str = "", lifter_type: str = ""):
    lifters = database.get_lifters(search=search, status=status, lifter_type=lifter_type)
    return {"lifters": [_lifter_with_zones(l) for l in lifters]}


@app.get("/api/lifters/types")
async def get_lifter_types_route():
    """Distinct lifter types already in use — feeds the Add/Edit dropdown's
    recent-custom list, same idea as GET /api/vehicles/types."""
    return {"types": database.get_distinct_lifter_types()}


# ── Lifter events — registered ABOVE /{lifter_id} below, same ordering trap
# GET /api/vehicles/events avoids relative to /{vehicle_id}: "events" must
# never be swallowed as a lifter id.

@app.get("/api/lifters/events")
async def get_lifter_events(
    limit: int = 50,
    offset: int = 0,
    decision: str = "",
    search: str = "",
    camera_id: Optional[int] = None,
    start: str = "",
    end: str = "",
):
    """Event history for the Lifters page's Activity tab, mirroring
    GET /api/vehicles/events."""
    limit = max(1, min(limit, 200))
    result = database.list_lifter_events(
        limit=limit, offset=offset, decision=decision, search=search,
        camera_id=camera_id, start=start, end=end,
    )
    for item in result["items"]:
        item["tag_image_url"] = f"/api/lifters/events/{item['id']}/tag-image" if item.get("tag_image") else ""
        item["scene_image_url"] = f"/api/lifters/events/{item['id']}/scene-image" if item.get("scene_image") else ""
    return result


@app.get("/api/lifters/events/summary")
async def get_lifter_events_summary(hours: int = 24):
    return database.get_lifter_event_summary(hours=max(1, min(hours, 24 * 30)))


@app.get("/api/lifters/events/{event_id}")
async def get_lifter_event_route(event_id: int):
    event = database.get_lifter_event(event_id)
    if not event:
        raise HTTPException(404, "Lifter event not found")
    event["tag_image_url"] = f"/api/lifters/events/{event_id}/tag-image" if event.get("tag_image") else ""
    event["scene_image_url"] = f"/api/lifters/events/{event_id}/scene-image" if event.get("scene_image") else ""
    return event


@app.get("/api/lifters/events/{event_id}/tag-image")
async def get_lifter_event_tag_image(event_id: int, w: int = 0):
    event = database.get_lifter_event(event_id)
    if not event or not event.get("tag_image"):
        raise HTTPException(404, "No tag image for this event")
    path = CAPTURED_FACES_DIR / event["tag_image"]
    if not path.is_file():
        raise HTTPException(404, "Image file missing")
    return media_thumbs.file_response(path, width=w)


@app.get("/api/lifters/events/{event_id}/scene-image")
async def get_lifter_event_scene_image(event_id: int, w: int = 0):
    event = database.get_lifter_event(event_id)
    if not event or not event.get("scene_image"):
        raise HTTPException(404, "No scene image for this event")
    path = CAPTURED_FACES_DIR / event["scene_image"]
    if not path.is_file():
        raise HTTPException(404, "Image file missing")
    return media_thumbs.file_response(path, width=w)


@app.get("/api/lifters/{lifter_id}")
async def get_lifter_route(lifter_id: int):
    lifter = database.get_lifter(lifter_id)
    if not lifter:
        raise HTTPException(404, "Lifter not found")
    return _lifter_with_zones(lifter)


@app.post("/api/lifters")
async def create_lifter_route(body: LifterCreate):
    if body.status not in database.VALID_LIFTER_STATUSES:
        raise HTTPException(400, f"Invalid status {body.status!r}; expected one of {database.VALID_LIFTER_STATUSES}.")
    lifter = database.create_lifter(
        body.name, body.lifter_type, body.status, body.notes, zone_ids=body.zone_ids,
    )
    return _lifter_with_zones(lifter)


@app.patch("/api/lifters/{lifter_id}")
async def update_lifter_route(lifter_id: int, body: LifterUpdate):
    fields = body.dict(exclude_unset=True)
    zone_ids = fields.pop("zone_ids", None)
    try:
        lifter = database.update_lifter(lifter_id, **fields)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not lifter:
        raise HTTPException(404, "Lifter not found")
    if zone_ids is not None:
        database.set_lifter_zones(lifter_id, zone_ids)
        lifter = database.get_lifter(lifter_id)
    return _lifter_with_zones(lifter)


@app.delete("/api/lifters/{lifter_id}")
async def delete_lifter_route(lifter_id: int):
    if not database.get_lifter(lifter_id):
        raise HTTPException(404, "Lifter not found")
    database.delete_lifter(lifter_id)
    for ext in ("jpg", "png"):
        p = _lifter_photo_path(lifter_id, ext)
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    return {"success": True}


@app.get("/api/lifters/{lifter_id}/photo")
async def get_lifter_photo(lifter_id: int, w: Optional[int] = None):
    path = _find_lifter_photo(lifter_id)
    if path is None:
        raise HTTPException(404, "No photo for this lifter.")
    if w:
        return media_thumbs.file_response(path, width=w)
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=300"})


@app.post("/api/lifters/{lifter_id}/photo")
async def upload_lifter_photo(lifter_id: int, file: UploadFile = File(...)):
    """Same decode/crop/resize/re-encode discipline as the vehicle-photo
    upload above — the stored file is guaranteed to be a real image, never a
    pass-through of whatever bytes were posted."""
    if not database.get_lifter(lifter_id):
        raise HTTPException(404, "Lifter not found")

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    if len(raw) > LIFTER_PHOTO_MAX_BYTES:
        raise HTTPException(400, f"Image is too large (max {LIFTER_PHOTO_MAX_BYTES // (1024 * 1024)} MB).")

    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "That file is not a readable image.")

    h, w = img.shape[:2]
    scale = LIFTER_PHOTO_PX / max(h, w) if max(h, w) > LIFTER_PHOTO_PX else 1.0
    resized = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale != 1.0 else img

    for ext in ("jpg", "png"):
        old = _lifter_photo_path(lifter_id, ext)
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass

    target = _lifter_photo_path(lifter_id, "jpg")
    disk_io.submit(cv2.imwrite, str(target), resized, [cv2.IMWRITE_JPEG_QUALITY, 90])
    database.set_lifter_photo_ext(lifter_id, "jpg")
    return {"success": True, "photo_url": f"/api/lifters/{lifter_id}/photo"}


@app.delete("/api/lifters/{lifter_id}/photo")
async def delete_lifter_photo(lifter_id: int):
    if not database.get_lifter(lifter_id):
        raise HTTPException(404, "Lifter not found")
    for ext in ("jpg", "png"):
        p = _lifter_photo_path(lifter_id, ext)
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    database.set_lifter_photo_ext(lifter_id, "")
    return {"success": True}


@app.get("/api/lifters/{lifter_id}/qrcode.png")
async def get_lifter_qrcode(lifter_id: int):
    """The printed tag — a QR encoding this lifter's immutable `qr_payload`
    ("VAI-LFT:007"), generated on the fly every request rather than stored:
    it is a pure function of `tag_number`, which never changes once
    assigned (see database._next_free_lifter_number), so caching a copy on
    disk would only be a second place for the two to drift apart. An admin
    prints this and bolts/laminates it to the physical machine — see
    CLAUDE.md "Lifter zone authorization" for why the payload itself is
    never admin-editable."""
    lifter = database.get_lifter(lifter_id)
    if not lifter:
        raise HTTPException(404, "Lifter not found")
    img = qrcode.make(lifter["qr_payload"], box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ---------------------------------------------------------------------------
# Legacy single door (HW-584 via door_relay — Settings ▸ Hardware)
# ---------------------------------------------------------------------------

@app.get("/api/door")
async def get_door_status():
    return {
        **door_relay.status(),
        "unlocked": relay.is_unlocked(),
        "door":     relay.status(),
    }


@app.post("/api/door/unlock")
async def door_unlock_test():
    """Manual test — same unlock used on an authorized face."""
    ok = await asyncio.to_thread(door_relay.unlock)
    if ok:
        state.esp_unlocked = True
    cmd = door_relay.status().get("unlock_command") or door_relay.status().get("cmd_on")
    return {
        "success": ok,
        "message": f"{cmd} sent" if ok else "door command failed",
    }


@app.post("/api/door/lock")
async def door_lock_test():
    """Manual test — immediate close on the HW-584."""
    ok = await asyncio.to_thread(door_relay.lock)
    if ok:
        state.esp_unlocked = False
    cmd = door_relay.status().get("lock_command") or door_relay.status().get("cmd_off")
    return {
        "success": ok,
        "message": f"{cmd} sent" if ok else "door command failed",
    }
