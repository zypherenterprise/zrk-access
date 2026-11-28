from __future__ import annotations
"""
Fire / smoke detection
═══════════════════════════════════════════════════════════════════════════════

A single YOLO detector with TWO classes — class 0 = fire, class 1 = smoke.
Fire and smoke co-occur and the co-occurrence is signal, so they share one
model; separate models would double inference cost and throw that away.

  ⚠️  CLASS ORDER IS A CONTRACT.  The weights file MUST be trained with
      names: [fire, smoke] in that order.  Getting it backwards does not
      crash — it silently mislabels every detection forever.  Public
      datasets disagree on the ordering (D-Fire ships smoke first), so
      remap at training time, not here.

This module is deliberately **weights-agnostic**: it loads whatever sits at
models/fire/fire_smoke.{onnx,pt} and knows nothing about how it was trained.
That keeps the scaffold and the fine-tuning workstream fully decoupled.

Runtime notes
─────────────
• ONNX is preferred (keeps torch off the hot path, matches the ArcFace stack).
  The .pt fallback exists so a raw `runs/detect/train/weights/best.pt` can be
  smoke-tested without exporting first.
• Detection runs at ~1-2 Hz, not per-frame — fire develops over seconds. The
  throttle lives in the caller; this class is a plain synchronous detector.
• Everything is lazy: nothing is imported or loaded until the operator actually
  switches into fire mode AND a weights file exists. Because loading is lazy,
  a face-only deployment pays nothing for the detector being enabled — which is
  why the flag defaults ON: the frontend mode toggle is the real switch, and an
  operator selecting "Fire & Smoke" should get fire detection, not silence.
  VISION_ENABLE_FIRE=0 remains an explicit kill switch.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core.device import get_yolo_device
from core.utils import FIRE_MODEL_ONNX, FIRE_MODEL_PT

# ── Class contract ───────────────────────────────────────────────────────────
# Index == class id emitted by the model. Do not reorder.
#
# This matches the D-Fire dataset's native ordering (0=smoke, 1=fire). We adopt
# the dataset's order rather than rewriting 21.5k label files — the contract only
# has to be *consistent*, and a bulk relabel is all risk for no benefit. If you
# ever retrain on a dataset with the opposite order, change it HERE and nowhere
# else; FireDetector warns at load time if the weights disagree.
FIRE_CLASSES: dict[int, str] = {0: "smoke", 1: "fire"}

# ── Tunables ─────────────────────────────────────────────────────────────────
# Confidence default is intentionally HIGHER than Ultralytics' 0.25. That
# default is tuned for COCO mAP, not for a guard who stops trusting the system
# after the third false alarm. Calibrate properly with scripts/eval_fire.py
# against real site footage before trusting this number.
FIRE_CONF_THRESHOLD = float(os.getenv("VISION_FIRE_CONF", "0.45"))

# Train and infer at the SAME resolution. 960 (not 640) because thin, diffuse
# smoke is a contrast/texture signal that downscaling destroys — resolution
# buys more here than a bigger model does.
FIRE_INPUT_SIZE = int(os.getenv("VISION_FIRE_IMGSZ", "960"))


@dataclass
class FireDetection:
    label: str          # "fire" | "smoke"
    confidence: float
    bbox: list[int]     # [x, y, w, h] in the coordinate space of the frame passed in


class FireDetector:
    """YOLO fire/smoke detector. Prefers ONNX, falls back to a .pt checkpoint."""

    def __init__(self, weights: Path) -> None:
        from ultralytics import YOLO

        self._weights = weights
        self._model = YOLO(str(weights))
        # .fuse() is a no-op / unsupported on an ONNX session — only fuse torch.
        if weights.suffix == ".pt":
            try:
                self._model.fuse()
            except Exception:
                pass
        self._device = get_yolo_device()

        label = "GPU:0" if self._device == 0 else str(self._device)
        print(f"[Fire] Loaded {weights.name} | device={label} | imgsz={FIRE_INPUT_SIZE} "
              f"| conf={FIRE_CONF_THRESHOLD}")
        self._warn_if_class_names_disagree()

    def _warn_if_class_names_disagree(self) -> None:
        """Loud warning if the weights were trained with a different class order.

        This is the one failure mode that produces no exception and no visibly
        broken behaviour — just permanently swapped labels — so it is worth
        checking at load time rather than discovering it in an incident review.
        """
        try:
            names = getattr(self._model, "names", None)
            if not names:
                return
            actual = {int(k): str(v).strip().lower() for k, v in dict(names).items()}
        except Exception:
            return

        if actual != FIRE_CLASSES:
            print(f"[Fire] ! CLASS ORDER MISMATCH - weights report {actual}, "
                  f"expected {FIRE_CLASSES}. Labels will be wrong. Retrain or "
                  f"remap the dataset so class 0 = fire, class 1 = smoke.")

    def detect(self, frame: np.ndarray) -> list[FireDetection]:
        if frame is None or frame.size == 0:
            return []

        try:
            results = self._model(
                frame,
                verbose=False,
                conf=FIRE_CONF_THRESHOLD,
                imgsz=FIRE_INPUT_SIZE,
                device=self._device,
            )
        except Exception as e:
            # Mirrors ObjectDetector: a GPU that fails mid-run degrades to CPU
            # rather than taking the camera worker down with it.
            if self._device != "cpu":
                print(f"[Fire] GPU inference failed ({type(e).__name__}); switching to CPU")
                self._device = "cpu"
                results = self._model(
                    frame,
                    verbose=False,
                    conf=FIRE_CONF_THRESHOLD,
                    imgsz=FIRE_INPUT_SIZE,
                    device="cpu",
                )
            else:
                raise

        from core.sv_bridge import (
            filter_class_ids,
            filter_confidence,
            from_ultralytics_result,
            xyxy_to_xywh,
        )

        dets = from_ultralytics_result(results[0])
        dets = filter_confidence(dets, FIRE_CONF_THRESHOLD)
        dets = filter_class_ids(dets, FIRE_CLASSES.keys())

        detections: list[FireDetection] = []
        if dets.class_id is None:
            return detections
        for i in range(len(dets)):
            cls_id = int(dets.class_id[i])
            label = FIRE_CLASSES.get(cls_id)
            if label is None:
                continue
            conf = float(dets.confidence[i]) if dets.confidence is not None else 0.0
            detections.append(
                FireDetection(
                    label=label,
                    confidence=round(conf, 4),
                    bbox=xyxy_to_xywh(dets.xyxy[i]),
                )
            )
        return detections


class NullFireDetector:
    """No-op detector — used when fire mode is disabled or weights are absent."""

    def detect(self, frame: np.ndarray) -> list[FireDetection]:
        return []


def fire_weights_path() -> Path | None:
    """Return the weights file to load, or None if the operator hasn't supplied one."""
    if FIRE_MODEL_ONNX.is_file():
        return FIRE_MODEL_ONNX
    if FIRE_MODEL_PT.is_file():
        return FIRE_MODEL_PT
    return None


def fire_enabled() -> bool:
    """Is the fire detector allowed to load?

    Defaults to ON. Detection mode is chosen in the UI (`vision_mode`), and the
    detector is loaded lazily on the first switch into fire mode — so leaving
    this on costs a face-only deployment nothing, while switching the toggle
    actually detects something. Set VISION_ENABLE_FIRE=0 to hard-disable.
    """
    return os.getenv("VISION_ENABLE_FIRE", "1").strip().lower() not in ("0", "false", "no", "off")


def create_fire_detector() -> FireDetector | NullFireDetector:
    """Factory mirroring create_object_detector().

    Returns a working detector when the feature isn't hard-disabled and a
    weights file exists. A missing model is not an error — it just means fire
    mode is inert, which is the correct behaviour on a fresh checkout.
    """
    if not fire_enabled():
        print("[Fire] Disabled (VISION_ENABLE_FIRE=0) - model not loaded.")
        return NullFireDetector()

    weights = fire_weights_path()
    if weights is None:
        print(f"[Fire] ! Enabled but no weights found at {FIRE_MODEL_ONNX} "
              f"(or .pt) - fire detection is inert.")
        return NullFireDetector()

    try:
        return FireDetector(weights)
    except Exception as e:
        # Never let a bad weights file stop the backend from booting; the door
        # still needs to work.
        print(f"[Fire] ! Failed to load {weights.name}: {type(e).__name__}: {e} "
              f"- fire detection is inert.")
        return NullFireDetector()
