from __future__ import annotations
"""
Central, env-driven thresholds for the vehicle/plate pipeline — mirrors how
fire_detection keeps VISION_FIRE_* constants in one place rather than
scattered across detector/OCR/aggregator files (see CLAUDE.md's "No
AUTHORIZATION_THRESHOLD/MIN_CONSISTENT_FRAMES config exists yet" note, which
this module resolves now that there IS something to threshold).
"""

import os

# ── Detection (Phase 2) ──────────────────────────────────────────────────────
# Deliberately above Ultralytics' 0.25 default for the same reason as fire:
# that default maximizes COCO-style mAP, not operator trust at a real gate.
# Calibrate against real footage before trusting this number on site.
PLATE_CONF_THRESHOLD = float(os.getenv("VISION_PLATE_CONF", "0.45"))

# Train/infer resolution. 640 matches the generic pretrained model shipped in
# models/plate/ — change only together with a re-trained/fine-tuned model.
PLATE_INPUT_SIZE = int(os.getenv("VISION_PLATE_IMGSZ", "640"))

# A plate box smaller than this (either dimension, in the frame passed to the
# detector) is too small to OCR reliably — skip it before it ever reaches
# preprocessing/OCR rather than spending CPU on a crop that can't be read.
PLATE_MIN_BOX_PX = int(os.getenv("VISION_PLATE_MIN_BOX_PX", "40"))

# ── OCR (Phase 3) ─────────────────────────────────────────────────────────────
# Per-character-read confidence floor from PaddleOCR before a reading is
# even considered for voting. Below this, the crop is treated as unreadable
# for that frame rather than feeding a low-confidence guess into the voter.
PLATE_OCR_MIN_CONF = float(os.getenv("VISION_PLATE_OCR_MIN_CONF", "0.55"))

# ── Temporal aggregation / voting (Phase 4) ──────────────────────────────────
# A plate reading is only trusted once the SAME normalized string has been
# read this many times across a track's recent frames — mirrors
# VISION_LOG_CONFIRM_FRAMES' "evidence floor" reasoning for faces: a single
# noisy OCR pass must never authorize a vehicle.
PLATE_MIN_CONSISTENT_FRAMES = int(os.getenv("VISION_PLATE_MIN_CONSISTENT_FRAMES", "2"))
# Multi-frame confidence the aggregator requires (fraction of the track's
# votes that agree on the winning reading) before it is "trusted" rather than
# "REVIEW_REQUIRED".
PLATE_AGGREGATE_MIN_AGREEMENT = float(os.getenv("VISION_PLATE_AGGREGATE_MIN_AGREEMENT", "0.6"))
# IoU association radius for linking plate detections into one vehicle track
# across frames — same idea as fire_detection.confirm's per-label tracks.
PLATE_TRACK_IOU = float(os.getenv("VISION_PLATE_TRACK_IOU", "0.3"))
# A track with no matching detection for this long is considered gone (the
# vehicle left, or the plate stopped being readable) and is voted/finalized.
PLATE_TRACK_TTL = float(os.getenv("VISION_PLATE_TRACK_TTL", "3.0"))

# ── Authorization + cooldown (Phase 5) ───────────────────────────────────────
# Minimum seconds between authorization EVENTS for the same physical track —
# prevents a vehicle lingering at the gate from generating a fresh
# AUTHORIZED/DENIED/UNAUTHORIZED event every aggregation cycle.
PLATE_EVENT_COOLDOWN_SECS = float(os.getenv("VISION_PLATE_EVENT_COOLDOWN", "15.0"))
