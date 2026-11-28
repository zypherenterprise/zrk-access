from __future__ import annotations
"""
Plate crop preprocessing — cleans up a raw YOLO crop before it reaches OCR.

Deliberately classical CV (no model), same reasoning as shutter_detection's
model-free classifier: this only has to make PaddleOCR's job easier on a
crop that is often small, low-contrast, or slightly skewed — it doesn't need
to be perfect, and a second model here would just be more latency for a
step that's inherently self-limiting (garbage crop in -> garbage OCR out,
which the temporal voter in aggregate.py is what actually protects against).
"""

import cv2
import numpy as np

# Below this, upsampling introduces more artefact than signal — OCR is
# skipped and the caller should just wait for a closer frame.
MIN_CROP_WIDTH_PX = 40

# Plates are wide rectangles; OCR reads more reliably at a consistent height.
TARGET_HEIGHT_PX = 64

# Many Pakistani plates (new-format Punjab private plates among them) are
# genuinely two-row — series letters + a small sub-code on top, the main
# number below — and are close to square rather than a wide rectangle.
# Resizing one of those to TARGET_HEIGHT_PX squashes BOTH rows of text into
# the same 64px a single-row plate's ONE row gets, roughly halving effective
# character height and degrading OCR badly. A crop below this width:height
# ratio is treated as two-row and gets a taller target instead.
TWO_ROW_ASPECT_MAX = 2.2
TWO_ROW_TARGET_HEIGHT_PX = 128

# Most Pakistani plates carry a solid-coloured province strip along one edge
# (Punjab's green being the most common) printed with the province name —
# decorative, never part of the registration number. It is stripped by
# COLOUR/POSITION here, before OCR ever sees it, rather than by matching its
# text afterward: PaddleOCR reads that small stamped word inconsistently at
# plate-crop resolution (confirmed on real footage — "PUNJAB" came back as
# "PUNJAS"/"CUNJAS"/"RUNIAB"/"UNUAB" across consecutive frames of the SAME
# plate), so a text denylist can never catch every misspelling and the
# temporal voter never sees the same string twice. A colour/position cut is
# spelling-proof.
STRIP_MAX_FRAC = 0.30       # never cut away more than this much of the width
STRIP_SAT_MIN = 40.0        # absolute floor so a washed-out photo isn't over-cut


def crop_plate(frame: np.ndarray, bbox_xywh: list[int], pad_frac: float = 0.08) -> np.ndarray | None:
    """Extract the plate region with a small margin (a tight YOLO box often
    clips the outer character strokes)."""
    if frame is None or frame.size == 0:
        return None
    h, w = frame.shape[:2]
    x, y, bw, bh = bbox_xywh
    pad_x = int(bw * pad_frac)
    pad_y = int(bh * pad_frac)
    x0 = max(0, x - pad_x)
    y0 = max(0, y - pad_y)
    x1 = min(w, x + bw + pad_x)
    y1 = min(h, y + bh + pad_y)
    if x1 <= x0 or y1 <= y0:
        return None
    return frame[y0:y1, x0:x1].copy()


def _deskew_angle(gray: np.ndarray) -> float:
    """Estimate small rotation via the dominant line angle of Canny edges.
    Plates photographed off-axis (not a full perspective warp — this repo has
    no 4-point quad for a plate the way shutters do) benefit most from this
    small-angle correction; anything beyond ~15 degrees is left alone rather
    than risking a wrong correction on a false edge."""
    edges = cv2.Canny(gray, 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=30, minLineLength=gray.shape[1] // 3, maxLineGap=5)
    if lines is None:
        return 0.0
    angles = []
    for x1, y1, x2, y2 in lines[:, 0]:
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if abs(angle) <= 15:
            angles.append(angle)
    if not angles:
        return 0.0
    return float(np.median(angles))


def _strip_colored_edge_band(crop: np.ndarray) -> np.ndarray:
    """Crop away a contiguous high-saturation band touching the left and/or
    right edge — the province-name strip (see STRIP_MAX_FRAC above). The
    plate's actual number is printed black-on-white, i.e. LOW saturation, so
    a per-column mean-saturation profile cleanly separates the two: the
    number region sits near the floor, the coloured strip spikes well above
    it in a contiguous run from the edge inward.

    Deliberately edge-anchored (not "any high-saturation column") — a stray
    saturated pixel in the middle from glare must never cut the plate in
    half, and the province strip is architecturally always at an edge."""
    if crop.ndim != 3:
        return crop
    h, w = crop.shape[:2]
    if w < MIN_CROP_WIDTH_PX * 2:
        return crop  # too small to safely lose more width

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    col_sat = hsv[:, :, 1].astype(np.float32).mean(axis=0)
    thresh = max(STRIP_SAT_MIN, float(col_sat.mean() + col_sat.std() * 0.5))
    max_cols = max(1, int(w * STRIP_MAX_FRAC))

    left_cut = 0
    for x in range(max_cols):
        if col_sat[x] >= thresh:
            left_cut = x + 1
        else:
            break

    right_cut = w
    for x in range(w - 1, w - max_cols - 1, -1):
        if col_sat[x] >= thresh:
            right_cut = x
        else:
            break

    if left_cut == 0 and right_cut == w:
        return crop
    if (right_cut - left_cut) < w * (1.0 - STRIP_MAX_FRAC):
        return crop  # guard: never let this eat more than STRIP_MAX_FRAC total
    return crop[:, left_cut:right_cut]


def preprocess_plate(crop: np.ndarray, deskew: bool = True) -> np.ndarray | None:
    """Resize to a consistent height, optionally deskew, and boost contrast.
    Returns None when the crop is too small to be worth OCR-ing at all."""
    if crop is None or crop.size == 0:
        return None
    crop = _strip_colored_edge_band(crop)
    h, w = crop.shape[:2]
    if w < MIN_CROP_WIDTH_PX:
        return None

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop.copy()

    if deskew:
        angle = _deskew_angle(gray)
        if abs(angle) > 0.5:
            center = (w / 2, h / 2)
            m = cv2.getRotationMatrix2D(center, angle, 1.0)
            gray = cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    target_h = TWO_ROW_TARGET_HEIGHT_PX if (w / h) < TWO_ROW_ASPECT_MAX else TARGET_HEIGHT_PX
    scale = target_h / h
    resized = cv2.resize(gray, (max(1, int(w * scale)), target_h), interpolation=cv2.INTER_CUBIC)

    # CLAHE: local contrast boost that survives uneven gate lighting (glare on
    # one half of the plate, shadow on the other) far better than a global
    # histogram equalization would.
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(resized)

    # Mild unsharp mask — PaddleOCR's own recognizer already does a lot of
    # its own normalization, so this stays gentle rather than over-processing
    # into ringing artefacts that look worse to the model than the original.
    blurred = cv2.GaussianBlur(enhanced, (0, 0), 1.0)
    sharpened = cv2.addWeighted(enhanced, 1.5, blurred, -0.5, 0)

    return cv2.cvtColor(sharpened, cv2.COLOR_GRAY2BGR)
