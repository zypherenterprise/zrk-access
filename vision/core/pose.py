from __future__ import annotations
"""
Shared head-pose estimator — single source of truth for pose across the codebase.
═══════════════════════════════════════════════════════════════════════════════

Used by:
  • the enrolment-queue frontal gate (backend/main.py::_face_is_frontal),
  • the guided webcam wizard (Phase 1 — per-shot bin feedback),
  • passive gate self-augmentation (Phase 2 — which pose bins to fill),
  • (optionally) the frontend, via the /frame endpoint's `detected_bin`.

Everything works off the SAME 5 YuNet landmarks in the SAME 640×480 inference
space, so "which bin is this face" is computed identically everywhere.

Pose bins (3×3 grid) — v1 uses the full 9-bin grid (center + 4 cardinals + 4
diagonals). The grid is intentionally stored as yaw_bin × pitch_bin so a caller
can ask for the 5-pose "star" subset or all 9 without any data migration.

    yaw \\ pitch   up            center        down
    left          (left,up)     (left,center)  (left,down)
    center        (center,up)   (center,center)(center,down)
    right         (right,up)    (right,center) (right,down)

CALIBRATION CAVEAT (see docs/multi-pose-enrollment.md §5): pitch from 5 landmarks
is noisier than yaw. The thresholds below are starting points — log raw
yaw/pitch with VISION_DEBUG_POSE=1 and tune the *_CENTER_MAX / *_TURN_MIN cutoffs
against the actual gate before trusting pitch bins in Phase 2.
"""

import os
from dataclasses import dataclass

import numpy as np

try:                      # cv2 is always present in the running backend; guard so
    import cv2            # pure-logic imports (tests) still work without it.
except Exception:         # pragma: no cover
    cv2 = None            # type: ignore


# ── Bin thresholds (env-overridable for gate calibration) ─────────────────────
# A face is "center" on an axis while |ratio| ≤ *_CENTER_MAX. It only counts as a
# turn/tilt once |ratio| ≥ *_TURN_MIN. The gap in between is a dead-band: an
# ambiguous mid-pose is treated as center rather than flip-flopping into a turn
# bin (which would pollute the wrong gallery bin).
def _envf(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


YAW_CENTER_MAX   = _envf("VISION_POSE_YAW_CENTER_MAX",   0.13)
YAW_TURN_MIN     = _envf("VISION_POSE_YAW_TURN_MIN",     0.20)
PITCH_CENTER_MAX = _envf("VISION_POSE_PITCH_CENTER_MAX", 0.12)
PITCH_TILT_MIN   = _envf("VISION_POSE_PITCH_TILT_MIN",   0.18)

_DEBUG_POSE = os.getenv("VISION_DEBUG_POSE", "").strip() in ("1", "true", "True")

# Bin vocabularies. Order is fixed so callers can build stable coverage maps.
YAW_BINS:   tuple[str, ...] = ("left", "center", "right")
PITCH_BINS: tuple[str, ...] = ("up", "center", "down")

# Canonical 3D model points for solvePnP (arbitrary mm scale), same 5-point order
# as YuNet/ArcFace: right_eye, left_eye, nose_tip, right_mouth, left_mouth.
_MODEL_3D = np.array([
    [-30.0, -30.0, -30.0],   # right eye
    [ 30.0, -30.0, -30.0],   # left eye
    [  0.0,   0.0,   0.0],   # nose tip
    [-25.0,  35.0, -30.0],   # right mouth
    [ 25.0,  35.0, -30.0],   # left mouth
], dtype=np.float32)


@dataclass(frozen=True)
class Pose:
    yaw_deg:    float
    pitch_deg:  float
    roll_deg:   float
    yaw_ratio:  float          # raw landmark ratio (drives the yaw bin)
    pitch_ratio: float         # raw landmark ratio (drives the pitch bin)
    roll_ratio: float          # |eye_dy| / eye_dist proxy (signed; in-plane tilt)
    eye_dist:   float          # inter-eye distance in inference px (size proxy)
    yaw_bin:    str            # left | center | right
    pitch_bin:  str            # up   | center | down
    ok:         bool           # geometry plausible (nose between eyes and mouth)

    @property
    def bin(self) -> tuple[str, str]:
        return (self.yaw_bin, self.pitch_bin)

    @property
    def is_center(self) -> bool:
        return self.yaw_bin == "center" and self.pitch_bin == "center"

    @property
    def label(self) -> str:
        return bin_label(self.yaw_bin, self.pitch_bin)


def bin_label(yaw_bin: str, pitch_bin: str) -> str:
    """Human/URL-friendly single label for a (yaw, pitch) bin.

    center/center → "center"; a single off-axis → that axis' word
    ("up"/"left"/…); a diagonal → "pitch-yaw" (e.g. "up-left", "down-right").
    """
    y = "" if yaw_bin == "center" else yaw_bin
    p = "" if pitch_bin == "center" else pitch_bin
    if not y and not p:
        return "center"
    if p and y:
        return f"{p}-{y}"
    return p or y


def all_bins(diagonals: bool = True) -> list[tuple[str, str]]:
    """Enumerate pose bins. diagonals=False → the 5-pose star; True → full 9."""
    bins: list[tuple[str, str]] = []
    for yb in YAW_BINS:
        for pb in PITCH_BINS:
            off = int(yb != "center") + int(pb != "center")
            if not diagonals and off == 2:
                continue           # skip diagonals for the 5-pose star
            bins.append((yb, pb))
    return bins


def _bin_axis(ratio: float, center_max: float, turn_min: float,
              neg: str, pos: str) -> str:
    """Map a signed ratio to {neg, center, pos} with a center dead-band."""
    if ratio <= -turn_min:
        return neg
    if ratio >= turn_min:
        return pos
    # |ratio| ≤ center_max → confidently center; the dead-band between
    # center_max and turn_min is also treated as center (ambiguity guard).
    return "center"


def estimate_pose(
    landmarks, frame_wh: tuple[int, int] | None = None, *,
    yaw_center_max: float | None = None, yaw_turn_min: float | None = None,
    pitch_center_max: float | None = None, pitch_tilt_min: float | None = None,
    deroll: bool = False,
) -> Pose:
    """Estimate head pose from the 5 landmarks (in 640×480 inference space).

    Bins are derived from landmark ratios (stable, well-understood). When
    frame_wh is supplied and cv2 is available, solvePnP refines the reported
    yaw/pitch *degrees* for diagnostics/logging only — it never changes the bin,
    so a degenerate PnP solve can't move a face into the wrong gallery bin.

    The bin thresholds default to the module globals but can be overridden per
    call — the guided webcam wizard passes looser values so up/down/diagonals
    register from a near-eye-level camera, without affecting gate/Phase-2 binning.

    deroll=True measures the nose/mouth ratios in the eye-line frame, i.e. after
    removing in-plane roll. The raw ratios are NOT roll-invariant: the nose sits
    below the eye line, so a head tilted ear-to-shoulder swings it sideways and
    reads as a yaw turn the other way. Alignment (a similarity warp) removes roll
    anyway, so the bin of the *stored crop* is the de-rolled one. The wizard uses
    it; the gate path keeps the raw ratios its thresholds were calibrated on.
    """
    ycm = YAW_CENTER_MAX   if yaw_center_max   is None else yaw_center_max
    ytm = YAW_TURN_MIN     if yaw_turn_min     is None else yaw_turn_min
    pcm = PITCH_CENTER_MAX if pitch_center_max is None else pitch_center_max
    ptm = PITCH_TILT_MIN   if pitch_tilt_min   is None else pitch_tilt_min
    lm = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
    (rex, rey), (lex, ley), (nx, ny), (rmx, rmy), (lmx, lmy) = lm

    eye_dx, eye_dy = lex - rex, ley - rey
    eye_dist = float((eye_dx ** 2 + eye_dy ** 2) ** 0.5)
    if eye_dist < 1e-3:
        return Pose(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "center", "center", ok=False)

    roll_deg = float(np.degrees(np.arctan2(eye_dy, eye_dx)))
    roll_ratio = float(eye_dy / eye_dist)

    # ── Landmark-ratio heuristics (always computed; drive the bins) ───────────
    eye_cx, eye_cy = (rex + lex) / 2.0, (rey + ley) / 2.0
    if deroll:
        # Rotate nose + mouth about the eye centre by -roll so the eye line is
        # horizontal; the ratios below are then in-plane-rotation invariant.
        c, s = eye_dx / eye_dist, eye_dy / eye_dist
        def _dr(px: float, py: float) -> tuple[float, float]:
            dx, dy = px - eye_cx, py - eye_cy
            return eye_cx + dx * c + dy * s, eye_cy - dx * s + dy * c
        nx, ny = _dr(nx, ny)
        _, rmy = _dr(rmx, rmy)
        _, lmy = _dr(lmx, lmy)
    mouth_cy = (rmy + lmy) / 2.0
    yaw_ratio = float((nx - eye_cx) / eye_dist)          # + = turned toward left-eye side
    span = max(mouth_cy - eye_cy, 1e-3)
    pitch_ratio = float(((ny - eye_cy) / span) - 0.5)    # ~0 frontal; + looking down

    yaw_deg   = yaw_ratio * 90.0                          # rough; refined by PnP below
    pitch_deg = pitch_ratio * 90.0

    if frame_wh is not None and cv2 is not None:
        try:
            f = float(max(frame_wh))
            cam = np.array([[f, 0, frame_wh[0] / 2.0],
                            [0, f, frame_wh[1] / 2.0],
                            [0, 0, 1]], dtype=np.float32)
            ok_pnp, rvec, _ = cv2.solvePnP(
                _MODEL_3D, lm, cam, np.zeros((4, 1), np.float32),
                flags=cv2.SOLVEPNP_ITERATIVE,
            )
            if ok_pnp:
                R, _ = cv2.Rodrigues(rvec)
                sy = float((R[0, 0] ** 2 + R[1, 0] ** 2) ** 0.5)
                pitch_deg = float(np.degrees(np.arctan2(-R[2, 0], sy)))
                yaw_deg   = float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))
        except Exception:
            pass                                          # keep heuristic degrees

    yaw_bin   = _bin_axis(yaw_ratio,   ycm, ytm, "right", "left")
    pitch_bin = _bin_axis(pitch_ratio, pcm, ptm, "up",    "down")
    geom_ok = (ny > eye_cy) and (mouth_cy > ny)

    if _DEBUG_POSE:
        print(f"[Pose] yaw={yaw_deg:+.1f}° pitch={pitch_deg:+.1f}° roll={roll_deg:+.1f}° "
              f"yr={yaw_ratio:+.3f} pr={pitch_ratio:+.3f} eye={eye_dist:.0f} "
              f"bin=({yaw_bin},{pitch_bin}) ok={geom_ok}")

    return Pose(
        yaw_deg=yaw_deg, pitch_deg=pitch_deg, roll_deg=roll_deg,
        yaw_ratio=yaw_ratio, pitch_ratio=pitch_ratio, roll_ratio=roll_ratio,
        eye_dist=eye_dist, yaw_bin=yaw_bin, pitch_bin=pitch_bin, ok=geom_ok,
    )
