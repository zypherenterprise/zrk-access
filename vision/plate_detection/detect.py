from __future__ import annotations
"""
License-plate detection
═══════════════════════════════════════════════════════════════════════════════

A single-class YOLO detector (class 0 = "license_plate"). Structurally a
copy of fire_detection/detect.py's pattern — weights-agnostic loader, ONNX
preferred with a .pt fallback, GPU-failure degrades to CPU, lazy factory that
never crashes the backend on a missing/broken weights file.

⚠️  This ships a GENERIC pretrained model (joker5914/yolov8n-license-plate,
    trained on the keremberke/license-plate-object-detection dataset — NOT
    fine-tuned on Pakistani plates). It is a pragmatic Phase-2 starting point,
    not the final accuracy target — see CLAUDE.md "Vehicle authorization
    (ANPR)" for the fine-tuning roadmap. Validate real recall/precision with
    scripts/test_plate_pipeline.py against your own camera before trusting it
    for authorization.

Runtime notes
─────────────
• ONNX is preferred (keeps torch off the hot path). The .pt fallback exists
  so a fresh training checkpoint can be tested without exporting first.
• Detection runs on its own throttle (VEHICLE_INFER_INTERVAL in
  backend/main.py), not per-frame — a plate is stationary for at least a
  couple of seconds at a gate, unlike a fast-walking face.
• Loading is lazy: nothing is imported until a camera with vehicle_enabled=1
  actually starts, so a face-only deployment pays nothing for this existing.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core.device import get_yolo_device
from core.utils import PLATE_MODEL_ONNX, PLATE_MODEL_PT
from .config import PLATE_CONF_THRESHOLD, PLATE_INPUT_SIZE

PLATE_CLASSES: dict[int, str] = {0: "license_plate"}


@dataclass
class PlateDetection:
    confidence: float
    bbox: list[int]     # [x, y, w, h] in the coordinate space of the frame passed in


class PlateDetector:
    """YOLO license-plate detector. Prefers ONNX, falls back to a .pt checkpoint."""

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
        print(f"[Plate] Loaded {weights.name} | device={label} | imgsz={PLATE_INPUT_SIZE} "
              f"| conf={PLATE_CONF_THRESHOLD}")

    def detect(self, frame: np.ndarray) -> list[PlateDetection]:
        if frame is None or frame.size == 0:
            return []

        try:
            results = self._model(
                frame,
                verbose=False,
                conf=PLATE_CONF_THRESHOLD,
                imgsz=PLATE_INPUT_SIZE,
                device=self._device,
            )
        except Exception as e:
            # Mirrors FireDetector: a GPU that fails mid-run degrades to CPU
            # rather than taking the camera worker down with it.
            if self._device != "cpu":
                print(f"[Plate] GPU inference failed ({type(e).__name__}); switching to CPU")
                self._device = "cpu"
                results = self._model(
                    frame,
                    verbose=False,
                    conf=PLATE_CONF_THRESHOLD,
                    imgsz=PLATE_INPUT_SIZE,
                    device="cpu",
                )
            else:
                raise

        from core.sv_bridge import filter_confidence, from_ultralytics_result, xyxy_to_xywh

        dets = from_ultralytics_result(results[0])
        dets = filter_confidence(dets, PLATE_CONF_THRESHOLD)

        detections: list[PlateDetection] = []
        if dets.class_id is None or len(dets) == 0:
            return detections
        for i in range(len(dets)):
            conf = float(dets.confidence[i]) if dets.confidence is not None else 0.0
            detections.append(
                PlateDetection(
                    confidence=round(conf, 4),
                    bbox=xyxy_to_xywh(dets.xyxy[i]),
                )
            )
        return detections


class NullPlateDetector:
    """No-op detector — used when no weights file exists yet."""

    def detect(self, frame: np.ndarray) -> list[PlateDetection]:
        return []


def plate_weights_path() -> Path | None:
    """Return the weights file to load, or None if nothing has been supplied."""
    if PLATE_MODEL_ONNX.is_file():
        return PLATE_MODEL_ONNX
    if PLATE_MODEL_PT.is_file():
        return PLATE_MODEL_PT
    return None


def plate_detector_ready() -> bool:
    return plate_weights_path() is not None


def create_plate_detector() -> PlateDetector | NullPlateDetector:
    """Factory mirroring create_fire_detector(). A missing model is not an
    error — a camera with vehicle_enabled=1 just detects nothing until
    weights are placed at models/plate/."""
    weights = plate_weights_path()
    if weights is None:
        print(f"[Plate] ! No weights found at {PLATE_MODEL_ONNX} (or .pt) "
              f"- vehicle detection is inert.")
        return NullPlateDetector()

    try:
        return PlateDetector(weights)
    except Exception as e:
        print(f"[Plate] ! Failed to load {weights.name}: {type(e).__name__}: {e} "
              f"- vehicle detection is inert.")
        return NullPlateDetector()
