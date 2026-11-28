from __future__ import annotations
"""
Central, env-driven thresholds for the lifter (forklift) zone-authorization
pipeline — mirrors plate_detection/config.py's shape and rationale exactly;
see CLAUDE.md "Lifter zone authorization".
"""

import os

# ── Tag-number detection (YOLO channel) ──────────────────────────────────────
# Deliberately above Ultralytics' 0.25 default, same reasoning as fire/plate:
# that default maximizes COCO-style mAP, not operator trust at a real gate.
# ⚠️ UNCALIBRATED — this pipeline initially reuses the vehicle plate
# detector's weights (trained on car license plates, not a windshield-
# mounted number card) as a placeholder. Calibrate against real footage
# with scripts/test_lifter_pipeline.py before trusting it for authorization.
LIFTER_CONF_THRESHOLD = float(os.getenv("VISION_LIFTER_CONF", "0.45"))

# Train/infer resolution passed to the tag detector. 640 matches the plate
# detector's own default (see plate_detection/config.py) since that is what
# actually runs until a dedicated model exists.
LIFTER_TAG_INPUT_SIZE = int(os.getenv("VISION_LIFTER_TAG_IMGSZ", "640"))

# A tag box smaller than this (either dimension) is too small to OCR
# reliably — skip it before it reaches preprocessing/OCR.
LIFTER_MIN_BOX_PX = int(os.getenv("VISION_LIFTER_MIN_BOX_PX", "40"))

# ── OCR ───────────────────────────────────────────────────────────────────
# Per-character-read confidence floor from the shared PaddleOCR instance
# before a reading is even considered for voting.
LIFTER_OCR_MIN_CONF = float(os.getenv("VISION_LIFTER_OCR_MIN_CONF", "0.55"))

# ── Temporal aggregation / voting (tag-OCR channel only — QR decodes exact) ──
# A tag reading is only trusted once the SAME normalized number has been
# read this many times across a track's recent frames — mirrors
# VISION_LOG_CONFIRM_FRAMES' "evidence floor" reasoning: a single noisy OCR
# pass must never authorize a lifter into a zone.
LIFTER_MIN_CONSISTENT_FRAMES = int(os.getenv("VISION_LIFTER_MIN_CONSISTENT_FRAMES", "2"))
# Fraction of a track's recent votes that must agree on the winning reading
# before it is "trusted" rather than left for REVIEW_REQUIRED via near-miss.
LIFTER_AGGREGATE_MIN_AGREEMENT = float(os.getenv("VISION_LIFTER_AGGREGATE_MIN_AGREEMENT", "0.6"))
# IoU association radius for linking tag detections into one lifter track
# across frames.
LIFTER_TRACK_IOU = float(os.getenv("VISION_LIFTER_TRACK_IOU", "0.3"))
# A track with no matching detection for this long is considered gone.
LIFTER_TRACK_TTL = float(os.getenv("VISION_LIFTER_TRACK_TTL", "3.0"))

# ── Authorization + cooldown ─────────────────────────────────────────────────
# Minimum seconds between authorization EVENTS for the same resolved
# tag_normalized identity — prevents a lifter lingering at a zone boundary
# from generating a fresh event every aggregation cycle, and collapses a QR
# hit and a tag-OCR hit of the SAME physical lifter into one event.
LIFTER_EVENT_COOLDOWN_SECS = float(os.getenv("VISION_LIFTER_EVENT_COOLDOWN", "15.0"))

# ── Tick throttle (backend/main.py::_lifter_loop_tick) ───────────────────────
# Own throttle, independent of face/fire/vehicle — scaled by
# _effective_lifter_interval() the same way vehicle/fire already scale by
# their own enabled-camera counts (CLAUDE.md: "If you add a fourth detector
# to the capability grid, give it this same treatment"). QR decoding runs
# every tick regardless (cheap, no model) — this interval only throttles the
# YOLO+OCR tag-number pass.
LIFTER_INFER_INTERVAL = float(os.getenv("VISION_LIFTER_INTERVAL", "0.5"))

# How long a lifter stays on the live-monitor card with no fresh detection
# from either channel.
LIFTER_CARD_DECAY_SECS = float(os.getenv("VISION_LIFTER_CARD_DECAY", "4.0"))

# ── Vehicle-body presence gate (lifter_detection/body.py) ────────────────────
# ⚠️ Read lifter_detection/body.py's module docstring before tuning any of
# these — this is a WEAK PROXY (COCO has no "forklift" class; the closest
# available classes are car/motorcycle/bus/truck), added specifically to
# close the "anyone can print the QR and hold it up to any camera" gap a
# bare QR/tag decode leaves open. It trades some false-negative risk (a
# real lifter that never matches one of those classes gets denied) for
# closing that much larger hole.
#
# Default ON: a QR/tag reading is authorized only if a vehicle-shaped body
# was ALSO detected at roughly the same place on the same tick. Set to 0 to
# fall back to the old "decode == identity" behaviour (e.g. while proving
# out the feature, or if the proxy's false-negative rate is unacceptable
# for your actual lifters before a dedicated model exists).
LIFTER_REQUIRE_BODY = os.getenv("VISION_LIFTER_REQUIRE_BODY", "1").strip().lower() in ("1", "true", "yes")
# Confidence floor for the body detector. Kept BELOW the tag-OCR floor on
# purpose: a Caterpillar counterbalance forklift is not a COCO class, so
# the yolo11n "truck" proxy often scores 0.25-0.45 on a real machine.
# 0.22 catches those without opening the door to random furniture.
LIFTER_BODY_CONF_THRESHOLD = float(os.getenv("VISION_LIFTER_BODY_CONF", "0.22"))
LIFTER_BODY_INPUT_SIZE = int(os.getenv("VISION_LIFTER_BODY_IMGSZ", "640"))
# How far (pixels) a QR/tag centre may sit outside the body box. The QR
# on a CAT forklift is usually on the overhead guard or mast, which YOLO
# often clips off the truck box — 80 px covers that without accepting a
# code held up on the far side of the frame.
LIFTER_BODY_MARGIN_PX = float(os.getenv("VISION_LIFTER_BODY_MARGIN_PX", "80"))
# The body detector runs on the SAME throttle as the tag-number YOLO pass
# (_effective_lifter_interval), not every tick like QR decoding — this is
# how stale the cached body boxes are allowed to be before a reading is
# treated as unconfirmed (fail-closed) rather than checked against a
# too-old snapshot of the scene. Should stay a small multiple of
# LIFTER_INFER_INTERVAL; too tight and normal throttling jitter starts
# failing readings that would otherwise pass.
LIFTER_BODY_CACHE_TTL = float(os.getenv("VISION_LIFTER_BODY_CACHE_TTL", "2.0"))
