from __future__ import annotations
import os
from pathlib import Path
import urllib.request
import numpy as np
import cv2

# vision/core/utils.py → repo root is two levels up from this file's parent.
ROOT_DIR = Path(__file__).resolve().parents[2]

# ── Inference geometry — SINGLE SOURCE OF TRUTH ──────────────────────────────
# The width/height every path resizes to before detection. Historically this
# was hardcoded as 640×480 in THREE separate places (face_detection/yunet.py,
# core/pipeline.py, backend/main.py) which had to be kept in lockstep by hand.
# They now all import from here so the detection resolution is one knob.
#
# Default 960×540: aspect-correct 16:9 (matches the camera; no 4:3 squash) at
# ~1.5× the face pixels of the old 640×480 for more range at the gate.
#
# IMPORTANT: this is the geometry employees are ENROLLED at. YuNet produces
# slightly different landmarks at different input sizes, so changing this value
# shifts stored embeddings (~0.12 cosine, measured) — you must RE-ENROL everyone
# if you change it. It is the system baseline precisely so a bare-metal launch
# (which doesn't read docker-compose env) can't silently run a mismatched size.
# Reverting to 640×480 is supported but likewise requires a full re-enrol.
INFER_WIDTH  = int(os.getenv("INFER_WIDTH", "960"))
INFER_HEIGHT = int(os.getenv("INFER_HEIGHT", "540"))

# Model paths
YUNET_MODEL_PATH  = ROOT_DIR / "models" / "yunet" / "face_detection_yunet_2023mar.onnx"
INSIGHTFACE_ROOT  = str(ROOT_DIR / "models" / "insightface")
YOLO_MODEL_PATH   = ROOT_DIR / "models" / "yolo" / "yolo11n.pt"

# Fire/smoke detector weights. ONNX is preferred (no torch in the hot path);
# the .pt fallback exists so a raw training checkpoint can be tested without
# exporting first. Neither is required unless VISION_ENABLE_FIRE=1.
FIRE_MODEL_DIR    = ROOT_DIR / "models" / "fire"
FIRE_MODEL_ONNX   = FIRE_MODEL_DIR / "fire_smoke.onnx"
FIRE_MODEL_PT     = FIRE_MODEL_DIR / "fire_smoke.pt"

# License-plate detector weights. Same ONNX-preferred / .pt-fallback pattern
# as fire above. Ships a generic pretrained model (NOT fine-tuned on
# Pakistani plates — see CLAUDE.md "Vehicle authorization (ANPR)"); replacing
# either file with a fine-tuned checkpoint of the same name is a drop-in.
PLATE_MODEL_DIR   = ROOT_DIR / "models" / "plate"
PLATE_MODEL_ONNX  = PLATE_MODEL_DIR / "plate_detector.onnx"
PLATE_MODEL_PT    = PLATE_MODEL_DIR / "plate_detector.pt"

# Lifter (forklift) painted-number-tag detector weights. Same ONNX-preferred
# / .pt-fallback pattern as fire/plate above. No dedicated model has been
# trained yet — see CLAUDE.md "Lifter zone authorization" — so
# lifter_detection.detect.create_lifter_tag_detector() falls back to the
# already-loaded shared PlateDetector instance (zero extra VRAM) whenever
# neither file below exists. Dropping a fine-tuned checkpoint at either path
# is a drop-in upgrade, exactly like the plate/fire models.
LIFTER_TAG_MODEL_DIR  = ROOT_DIR / "models" / "lifter"
LIFTER_TAG_MODEL_ONNX = LIFTER_TAG_MODEL_DIR / "lifter_tag_detector.onnx"
LIFTER_TAG_MODEL_PT   = LIFTER_TAG_MODEL_DIR / "lifter_tag_detector.pt"
# Dedicated forklift-BODY detector (the machine itself, not the number card).
# Optional drop-in: when absent, lifter_detection/body.py uses the shared
# COCO yolo11n.pt filtered to vehicle classes (truck is the working proxy
# for a Caterpillar counterbalance forklift). Dropping a fine-tuned
# forklift checkpoint here is a drop-in upgrade, same as the tag detector.
LIFTER_BODY_MODEL_ONNX = LIFTER_TAG_MODEL_DIR / "lifter_body_detector.onnx"
LIFTER_BODY_MODEL_PT   = LIFTER_TAG_MODEL_DIR / "lifter_body_detector.pt"

# Data directories (created at runtime). Biometric store, not source.
EMBEDDINGS_DIR = ROOT_DIR / "data" / "embeddings"
FACES_DIR      = ROOT_DIR / "data" / "faces"

YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)

# ArcFace 5-point reference landmarks for 112x112 aligned output
# Order: right_eye, left_eye, nose_tip, right_mouth, left_mouth
ARCFACE_DST = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


def point_in_polygon(x: float, y: float, polygon: list) -> bool:
    """Ray-casting point-in-polygon test. `polygon` is a list of (x, y) pairs
    in the SAME coordinate space as (x, y) — caller's job to normalize both
    consistently (see `bbox_center_in_roi` below, which does this for the
    normalized-0..1 ROI convention this codebase already uses for shutter
    quads). An empty/degenerate polygon (<3 points) is treated by the caller,
    never here — this function assumes a real polygon."""
    n = len(polygon)
    inside = False
    x1, y1 = polygon[-1]
    for i in range(n):
        x2, y2 = polygon[i]
        if (y1 > y) != (y2 > y):
            x_intersect = x1 + (y - y1) * (x2 - x1) / ((y2 - y1) or 1e-9)
            if x < x_intersect:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def bbox_center_in_roi(bbox: list, frame_w: float, frame_h: float, roi: list | None) -> bool:
    """True if the CENTER of `bbox` ([x, y, w, h], in the same pixel space as
    frame_w/frame_h) falls inside `roi` (a list of [x, y] pairs NORMALIZED to
    0..1 of that same frame — the same convention `shutters.quad` already
    uses, chosen so the region survives a resolution change).

    `roi` of None/empty/<3 points means "no restriction" — every camera is
    unrestricted by default (this is a backward-compatible opt-in, not a
    behavior change for cameras that never draw a region). A degenerate ROI
    fails OPEN (returns True) for the same reason: a mis-saved region should
    never silently blind detection with no visible symptom.
    """
    if not roi or len(roi) < 3:
        return True
    if frame_w <= 0 or frame_h <= 0:
        return True
    try:
        cx = (bbox[0] + bbox[2] / 2.0) / frame_w
        cy = (bbox[1] + bbox[3] / 2.0) / frame_h
        return point_in_polygon(cx, cy, roi)
    except Exception:
        return True


def download_if_missing(url: str, path: Path) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        print(f"[Download] Downloading {path.name} ...")
        urllib.request.urlretrieve(url, str(path))
        print(f"[Download] {path.name} saved to {path.parent}")


def align_face(image: np.ndarray, landmarks: np.ndarray) -> np.ndarray | None:
    """
    Align a face crop to 112x112 using 5 landmark points.

    Args:
        image:     BGR frame (any size)
        landmarks: shape (5, 2) float32 — [right_eye, left_eye, nose, r_mouth, l_mouth]
    Returns:
        aligned BGR image (112, 112, 3), or None when no valid transform can be
        estimated. Callers MUST skip the face on None — never fall back to a
        plain resize of the frame, which feeds ArcFace a non-face crop and yields
        a meaningless embedding that can then falsely match an enrolled person.
    """
    M, _ = cv2.estimateAffinePartial2D(landmarks, ARCFACE_DST, method=cv2.LMEDS)
    if M is None:
        return None
    return cv2.warpAffine(image, M, (112, 112), borderValue=0)
