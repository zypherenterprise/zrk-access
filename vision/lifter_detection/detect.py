from __future__ import annotations
"""
Lifter painted-tag detection — the YOLO half of the tag-number channel.

Structurally a copy of plate_detection/detect.py's pattern (weights-agnostic
loader, ONNX preferred with a .pt fallback, GPU-failure degrades to CPU,
lazy factory that never crashes the backend on a missing weights file), but
with one deliberate addition: `create_lifter_tag_detector(fallback=...)`
falls back to the ALREADY-LOADED shared `PlateDetector` instance when no
dedicated lifter model exists — see CLAUDE.md "Lifter zone authorization"
and "GPU inference & the VRAM budget" ("adding a camera/feature adds zero
VRAM"). There is no pretrained "number card on a forklift windshield" model
to ship, so reusing the vehicle plate detector (also a generic single-class
YOLO box detector) is a pragmatic zero-cost placeholder, not a calibrated
solution — flagged loudly here and in CLAUDE.md.

⚠️  UNCALIBRATED. Validate real recall/precision with
    scripts/test_lifter_pipeline.py against your own camera and printed
    tags before trusting this channel for authorization. Treat it as a
    redundant backup to the QR channel (which is exact from day one) until
    proven, not the primary signal.
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core.device import get_yolo_device
from core.utils import LIFTER_TAG_MODEL_ONNX, LIFTER_TAG_MODEL_PT
from .config import LIFTER_CONF_THRESHOLD, LIFTER_TAG_INPUT_SIZE

LIFTER_TAG_CLASSES: dict[int, str] = {0: "lifter_tag"}


@dataclass
class LifterTagDetection:
    confidence: float
    bbox: list[int]  # [x, y, w, h] in the coordinate space of the frame passed in


class LifterTagDetector:
    """YOLO lifter-tag detector. Prefers ONNX, falls back to a .pt
    checkpoint. Only ever instantiated when a DEDICATED weights file exists
    at models/lifter/ — the zero-VRAM fallback path (below) never touches
    this class at all, it just reuses the caller's existing PlateDetector."""

    def __init__(self, weights: Path) -> None:
        from ultralytics import YOLO

        self._weights = weights
        self._model = YOLO(str(weights))
        if weights.suffix == ".pt":
            try:
                self._model.fuse()
            except Exception:
                pass
        self._device = get_yolo_device()

        label = "GPU:0" if self._device == 0 else str(self._device)
        print(f"[LifterTag] Loaded {weights.name} | device={label} | imgsz={LIFTER_TAG_INPUT_SIZE} "
              f"| conf={LIFTER_CONF_THRESHOLD}")

    def detect(self, frame: np.ndarray) -> list[LifterTagDetection]:
        if frame is None or frame.size == 0:
            return []

        try:
            results = self._model(
                frame,
                verbose=False,
                conf=LIFTER_CONF_THRESHOLD,
                imgsz=LIFTER_TAG_INPUT_SIZE,
                device=self._device,
            )
        except Exception as e:
            # Mirrors PlateDetector/FireDetector: a GPU that fails mid-run
            # degrades to CPU rather than taking the camera worker down.
            if self._device != "cpu":
                print(f"[LifterTag] GPU inference failed ({type(e).__name__}); switching to CPU")
                self._device = "cpu"
                results = self._model(
                    frame,
                    verbose=False,
                    conf=LIFTER_CONF_THRESHOLD,
                    imgsz=LIFTER_TAG_INPUT_SIZE,
                    device="cpu",
                )
            else:
                raise

        from core.sv_bridge import filter_confidence, from_ultralytics_result, xyxy_to_xywh

        dets = from_ultralytics_result(results[0])
        dets = filter_confidence(dets, LIFTER_CONF_THRESHOLD)

        detections: list[LifterTagDetection] = []
        if dets.class_id is None or len(dets) == 0:
            return detections
        for i in range(len(dets)):
            conf = float(dets.confidence[i]) if dets.confidence is not None else 0.0
            detections.append(
                LifterTagDetection(
                    confidence=round(conf, 4),
                    bbox=xyxy_to_xywh(dets.xyxy[i]),
                )
            )
        return detections


class NullLifterTagDetector:
    """No-op detector — used when no weights file exists AND no fallback
    detector was given (e.g. vehicle detection is unavailable too)."""

    def detect(self, frame: np.ndarray) -> list[LifterTagDetection]:
        return []


def lifter_tag_weights_path() -> Path | None:
    """Dedicated lifter-tag weights, or None if nothing has been trained
    yet (the expected state on a fresh install)."""
    if LIFTER_TAG_MODEL_ONNX.is_file():
        return LIFTER_TAG_MODEL_ONNX
    if LIFTER_TAG_MODEL_PT.is_file():
        return LIFTER_TAG_MODEL_PT
    return None


def lifter_tag_detector_ready() -> bool:
    return lifter_tag_weights_path() is not None


_FALLBACK_WARNED = False
_MISSING_WARNED = False


def create_lifter_tag_detector(fallback=None):
    """Factory mirroring create_plate_detector(), with the fallback-reuse
    behaviour described at the top of this module.

    `fallback` is expected to be the process-wide shared `PlateDetector`
    (or `NullPlateDetector`) instance already constructed for vehicle
    detection — passing it in here (rather than constructing a second one)
    is what keeps this feature at zero extra VRAM until a dedicated model
    is trained. Detections from the fallback path are `PlateDetection`
    objects (bbox + confidence) rather than `LifterTagDetection` — both
    dataclasses have identical fields, and every caller in
    `backend/main.py` only ever reads `.bbox`/`.confidence`, so this is
    safe duck-typing, not a real type mismatch to paper over.
    """
    global _FALLBACK_WARNED, _MISSING_WARNED
    weights = lifter_tag_weights_path()
    if weights is None:
        if fallback is not None:
            if not _FALLBACK_WARNED:
                print(f"[LifterTag] No dedicated weights at {LIFTER_TAG_MODEL_ONNX} (or .pt) - "
                      f"reusing the shared vehicle-plate detector as an UNCALIBRATED placeholder. "
                      f"Validate with scripts/test_lifter_pipeline.py before trusting this channel; "
                      f"treat QR as the primary channel until then.")
                _FALLBACK_WARNED = True
            return fallback
        if not _MISSING_WARNED:
            print(f"[LifterTag] ! No weights found at {LIFTER_TAG_MODEL_ONNX} (or .pt) and no "
                  f"fallback detector given - lifter tag-number detection is inert (QR channel "
                  f"is unaffected).")
            _MISSING_WARNED = True
        return NullLifterTagDetector()

    try:
        return LifterTagDetector(weights)
    except Exception as e:
        print(f"[LifterTag] ! Failed to load {weights.name}: {type(e).__name__}: {e} - "
              f"falling back to {'the shared plate detector' if fallback is not None else 'inert'}.")
        return fallback if fallback is not None else NullLifterTagDetector()
