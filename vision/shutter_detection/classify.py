from __future__ import annotations
"""
Shutter ROI state classification - open vs closed, without a model
===============================================================================

The two existing pipelines (face, fire) both solve LOCALIZATION: the thing they
look for can be anywhere in frame, so both need a model to find it. A shutter
cannot move and neither can the camera, so its location is configuration, not
inference. What remains is a binary state decision over a fixed region, which is
arithmetic on a small crop - about a millisecond, no dataset, no GPU.

  warp_quad()        4 operator-placed corners -> a rectangular, front-on crop
  extract_features() that crop -> (normalized image, edge ratio, periodicity)
  classify()         nearest stored reference, with a MARGIN

! CLASSIFY BY NEAREST REFERENCE, NEVER BY AN ABSOLUTE THRESHOLD. A cutoff like
  "edge energy below X means open" has to be retuned per site, per camera, per
  shutter colour, and it drifts with the seasons. Nearest-reference only has to
  answer "does this look more like the closed picture or the open picture of
  THIS shutter", which is self-calibrating and explainable to an operator.

! THE MARGIN IS THE SAME IDEA AS VISION_SIMILARITY_MARGIN IN FACE RECOGNITION.
  A decision needs not merely a best match but a CLEAR one. When the two states
  score within the margin the view is ambiguous - somebody standing in the ROI,
  a truck parked across it, headlights - and the correct answer is to decide
  nothing (STATE_UNCLEAR) rather than to invent a transition. The caller holds
  the previous state; see shutter_detection/confirm.py.

WHY THESE THREE FEATURES. Raw pixel difference is a trap: a passing cloud, a
shadow or the camera's day/night IR switch changes every pixel while the shutter
has not moved. All three below are invariant to overall brightness/contrast, and
they fail in different ways, so a lighting artefact that fools one rarely fools
the other two.

Nothing here touches the database, a model session, or INFERENCE_LOCK - it is
pure numpy/OpenCV on an independent array and is safe to call from any thread.
"""

import os
from dataclasses import dataclass

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# States. STATE_UNKNOWN means "never observed" (fresh shutter, or the camera has
# not produced a frame yet) and is distinct from STATE_UNCLEAR, which means
# "observed, but the view does not clearly match either reference".
# ---------------------------------------------------------------------------
STATE_OPEN = "open"
STATE_CLOSED = "closed"
STATE_UNCLEAR = "unclear"
STATE_UNKNOWN = "unknown"

# Canonical crop size every ROI is warped to, so comparison is independent of
# how large the shutter appears in frame (a camera 4 m away and one 20 m away
# produce the same size crop here).
CROP_W = int(os.getenv("VISION_SHUTTER_CROP_W", "128"))
CROP_H = int(os.getenv("VISION_SHUTTER_CROP_H", "128"))

# Feature weights. NCC carries most of the decision because it is the only one
# that compares actual structure; the two scalars are tie-breakers that stay
# meaningful when NCC is degraded by noise or a partial occlusion.
W_NCC = float(os.getenv("VISION_SHUTTER_W_NCC", "0.60"))
W_EDGE = float(os.getenv("VISION_SHUTTER_W_EDGE", "0.20"))
W_PERIOD = float(os.getenv("VISION_SHUTTER_W_PERIOD", "0.20"))

# Minimum separation between the two states' distances for a decision to count.
DEFAULT_MARGIN = float(os.getenv("VISION_SHUTTER_MARGIN", "0.06"))

# ! A MARGIN ALONE IS NOT ENOUGH, and this was found by measurement rather than
#   by reasoning. A totally occluded ROI - a lorry parked across it, a lens cap,
#   a flat wall after the camera was knocked - is FEATURELESS, and a featureless
#   crop is "closer to" whichever reference happens to be flatter. It scored a
#   0.10 margin and confidently reported OPEN, which is the worst possible
#   failure here: a false open starts a dwell clock and alerts on a shutter
#   nobody can even see.
#
#   So nearest-reference also has to be NEAR. Measured on synthetic slats vs
#   clutter: genuine matches land at 0.00-0.21, occlusions at 0.35-0.45, with
#   contrast 0.17-0.29 against 0.00-0.05. Two independent gates, because they
#   catch different things - the ceiling catches "matches nothing we know", the
#   contrast floor catches "there is nothing here to match".
#
#   These two and DEFAULT_MARGIN are the first things to calibrate against real
#   site footage; GET /api/shutters/{id}/preview reports the live numbers so an
#   operator can see where their camera actually sits before trusting them.
MAX_DISTANCE = float(os.getenv("VISION_SHUTTER_MAX_DISTANCE", "0.32"))
MIN_CONTRAST = float(os.getenv("VISION_SHUTTER_MIN_CONTRAST", "0.02"))

_EPS = 1e-6


@dataclass
class RoiFeatures:
    """Everything needed to compare one crop against another.

    `norm` is the crop already zero-meaned and scaled to unit standard
    deviation. Storing it in that form means the correlation below is a plain
    dot product - no per-comparison normalization, which matters when one tick
    compares a live crop against a dozen accumulated references.
    """
    norm: np.ndarray        # float32 (CROP_H, CROP_W), zero-mean unit-std
    edge_h_ratio: float     # 0..1 - how horizontal the gradient energy is
    periodicity: float      # 0..1 - strength of a repeating horizontal pattern
    mean: float             # 0..1 - raw brightness, diagnostics only
    contrast: float         # 0..1 - raw std, diagnostics only

    def to_meta(self) -> dict:
        """Scalar sidecar for a stored reference (the image goes to a .jpg)."""
        return {
            "edge_h_ratio": round(float(self.edge_h_ratio), 6),
            "periodicity": round(float(self.periodicity), 6),
            "mean": round(float(self.mean), 6),
            "contrast": round(float(self.contrast), 6),
        }


@dataclass
class ShutterReference:
    """One calibration capture: a labelled crop of this shutter."""
    label: str              # STATE_OPEN | STATE_CLOSED
    stem: str               # filename stem linking .jpg and .json
    features: RoiFeatures


@dataclass
class Verdict:
    """The result of one classification pass, including why."""
    state: str              # STATE_OPEN | STATE_CLOSED | STATE_UNCLEAR
    d_open: float           # best (lowest) distance to an open reference
    d_closed: float         # best distance to a closed reference
    margin: float           # |d_open - d_closed| - how clear the decision was
    features: RoiFeatures | None = None

    def as_dict(self) -> dict:
        """Diagnostics for the calibration UI. Operators tune by watching these."""
        d = {
            "state": self.state,
            "d_open": round(self.d_open, 4) if np.isfinite(self.d_open) else None,
            "d_closed": round(self.d_closed, 4) if np.isfinite(self.d_closed) else None,
            "margin": round(self.margin, 4),
        }
        if self.features is not None:
            d.update(self.features.to_meta())
        return d


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def _order_quad(pts: np.ndarray) -> np.ndarray:
    """Sort 4 points into top-left, top-right, bottom-right, bottom-left.

    The operator drags corners in whatever order feels natural; without this a
    quad clicked anticlockwise warps to a mirrored or bow-tied crop that would
    never match its own reference.
    """
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).ravel()
    return np.array(
        [
            pts[np.argmin(s)],      # top-left      - smallest x+y
            pts[np.argmin(diff)],   # top-right     - smallest y-x
            pts[np.argmax(s)],      # bottom-right  - largest x+y
            pts[np.argmax(diff)],   # bottom-left   - largest y-x
        ],
        dtype=np.float32,
    )


def warp_quad(
    frame: np.ndarray,
    quad,
    width: int = CROP_W,
    height: int = CROP_H,
) -> np.ndarray | None:
    """Perspective-warp an operator-placed quad to a front-on rectangle.

    A camera is almost never mounted square to a container, so the shutter
    appears as a trapezoid. A plain bounding rectangle around it would drag in
    ground, sky and neighbouring containers - exactly the parts of the scene
    that DO change through the day - so the background would drive the decision
    instead of the shutter.

    ! `quad` is 4 (x, y) points NORMALIZED to 0..1 of the frame's width/height,
      NOT pixels. Pixels would bind the ROI to whatever CAPTURE_WIDTH/HEIGHT was
      set when the operator drew it: bump the capture resolution later and every
      stored region silently points at the wrong part of the scene, with no
      error and no symptom beyond "detection got worse". Normalized coordinates
      survive a capture-resolution change, a detection-size change, and being
      drawn on a downscaled preview in the browser - the client never has to
      know the true frame size at all.

    Returns None when the frame or the quad is unusable; callers must treat that
    as "no observation this tick", never as a state.
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    try:
        pts = np.array(quad, dtype=np.float32).reshape(4, 2)
    except Exception:
        return None
    if not np.all(np.isfinite(pts)):
        return None

    h, w = frame.shape[:2]
    pts[:, 0] = np.clip(pts[:, 0], 0.0, 1.0) * max(1, w - 1)
    pts[:, 1] = np.clip(pts[:, 1], 0.0, 1.0) * max(1, h - 1)

    src = _order_quad(pts)
    # Degenerate quad (all points collapsed, or a zero-area sliver).
    if cv2.contourArea(src) < 16.0:
        return None

    dst = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype=np.float32,
    )
    try:
        m = cv2.getPerspectiveTransform(src, dst)
        return cv2.warpPerspective(
            frame, m, (width, height), flags=cv2.INTER_AREA,
        )
    except cv2.error:
        return None


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------

def extract_features(crop: np.ndarray) -> RoiFeatures | None:
    """Reduce a warped crop to the three comparable signals.

    Every one of them is deliberately invariant to overall illumination, so a
    cloud or the IR cut filter switching at dusk does not read as movement.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    try:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        gray = gray.astype(np.float32)

        mean = float(gray.mean())
        std = float(gray.std())

        # 1. Structure. Zero-mean / unit-std makes the later dot product a true
        #    normalized cross-correlation, which is what buys invariance to a
        #    global brightness or contrast shift.
        norm = (gray - mean) / (std + _EPS)

        # 2. Edge orientation. A closed roller shutter is corrugated: its
        #    gradient energy is overwhelmingly vertical-direction (horizontal
        #    slat lines). An open one shows a dark cavity or cluttered contents,
        #    whose edges have no such bias. Expressed as a RATIO so it does not
        #    move with contrast.
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        ex = float(np.abs(gx).mean())
        ey = float(np.abs(gy).mean())
        edge_h_ratio = ey / (ex + ey + _EPS)

        # 3. Periodicity. Slats repeat at a fixed pitch; container contents
        #    never do. Take the row-mean profile, remove its trend (so a simple
        #    top-to-bottom lighting gradient is not read as signal), and measure
        #    how concentrated its spectrum is outside DC.
        profile = gray.mean(axis=1)
        profile = profile - profile.mean()
        if profile.size >= 8:
            spec = np.abs(np.fft.rfft(profile))
            spec[0] = 0.0                      # drop DC
            total = float(spec.sum())
            periodicity = float(spec.max() / (total + _EPS)) if total > _EPS else 0.0
        else:
            periodicity = 0.0

        return RoiFeatures(
            norm=norm,
            edge_h_ratio=float(np.clip(edge_h_ratio, 0.0, 1.0)),
            periodicity=float(np.clip(periodicity, 0.0, 1.0)),
            mean=float(np.clip(mean / 255.0, 0.0, 1.0)),
            contrast=float(np.clip(std / 128.0, 0.0, 1.0)),
        )
    except Exception:
        # A feature failure must never propagate into the monitor thread.
        return None


def distance(a: RoiFeatures, b: RoiFeatures) -> float:
    """Weighted distance in [0, 1]. Lower means more alike."""
    if a.norm.shape != b.norm.shape:
        return float("inf")
    n = float(a.norm.size)
    # Both sides are already zero-mean unit-std, so this dot product IS the
    # normalized cross-correlation (equivalent to TM_CCOEFF_NORMED for
    # equal-sized images, without the matchTemplate call).
    ncc = float(np.dot(a.norm.ravel(), b.norm.ravel()) / (n + _EPS))
    ncc = float(np.clip(ncc, -1.0, 1.0))

    d_ncc = (1.0 - ncc) / 2.0
    d_edge = abs(a.edge_h_ratio - b.edge_h_ratio)
    d_period = abs(a.periodicity - b.periodicity)
    return W_NCC * d_ncc + W_EDGE * d_edge + W_PERIOD * d_period


def classify(
    features: RoiFeatures | None,
    references: list[ShutterReference],
    margin: float = DEFAULT_MARGIN,
) -> Verdict:
    """Nearest-reference decision with a required margin.

    Returns STATE_UNCLEAR when either state has no reference at all (an
    uncalibrated shutter must not guess) or when the two are too close to
    separate. The caller holds the previous confirmed state in that case.
    """
    inf = float("inf")
    if features is None:
        return Verdict(STATE_UNCLEAR, inf, inf, 0.0, None)

    # Gate 1: is there anything in this crop at all? A near-flat region (lens
    # obscured, total darkness, a vehicle panel filling the ROI) carries no
    # information, and letting it through would have it match whichever
    # reference is flattest.
    if features.contrast < MIN_CONTRAST:
        return Verdict(STATE_UNCLEAR, inf, inf, 0.0, features)

    d_open, d_closed = inf, inf
    for ref in references:
        d = distance(features, ref.features)
        if ref.label == STATE_OPEN:
            d_open = min(d_open, d)
        elif ref.label == STATE_CLOSED:
            d_closed = min(d_closed, d)

    # An uncalibrated side means there is nothing to compare against. Guessing
    # from one reference alone would turn every lighting change into a state
    # flip, so this stays unclear until the operator captures both.
    if not np.isfinite(d_open) or not np.isfinite(d_closed):
        return Verdict(STATE_UNCLEAR, d_open, d_closed, 0.0, features)

    gap = abs(d_open - d_closed)

    # Gate 2: the winner must actually resemble something we were shown. Without
    # this, "nearest" is satisfied by a view that looks like neither.
    if min(d_open, d_closed) > MAX_DISTANCE:
        return Verdict(STATE_UNCLEAR, d_open, d_closed, gap, features)

    if gap < margin:
        return Verdict(STATE_UNCLEAR, d_open, d_closed, gap, features)

    state = STATE_CLOSED if d_closed < d_open else STATE_OPEN
    return Verdict(state, d_open, d_closed, gap, features)
