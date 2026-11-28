from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np

from core.device import get_yolo_device
from core.utils import YOLO_MODEL_PATH

# COCO class IDs — expanded to cover common desk/office/indoor objects.
TARGET_CLASSES = {
    0:  "person",
    24: "backpack",
    25: "umbrella",
    26: "handbag",
    28: "suitcase",
    39: "bottle",
    41: "cup",
    56: "chair",
    57: "couch",
    58: "plant",
    62: "tv",
    63: "laptop",
    64: "mouse",
    65: "remote",
    66: "keyboard",
    67: "cell phone",
    73: "book",
    74: "clock",
    76: "scissors",
}
TARGET_CLASS_IDS = list(TARGET_CLASSES.keys())

YOLO_CONF_THRESHOLD = 0.25
YOLO_INPUT_SIZE     = 640


@dataclass
class ObjectDetection:
    label: str
    confidence: float
    bbox: list[int]  # [x, y, w, h] in original frame coordinates


class ObjectDetector:
    """YOLO11n object detector, filtered to target classes."""

    def __init__(self) -> None:
        from ultralytics import YOLO

        YOLO_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._model = YOLO(str(YOLO_MODEL_PATH))
        self._model.fuse()
        self._device = get_yolo_device()
        label = "GPU:0" if self._device == 0 else str(self._device)
        print(f"[YOLO] Device: {label}")

    def detect(self, frame: np.ndarray) -> list[ObjectDetection]:
        try:
            results = self._model(
                frame,
                verbose=False,
                classes=TARGET_CLASS_IDS,
                conf=YOLO_CONF_THRESHOLD,
                imgsz=YOLO_INPUT_SIZE,
                device=self._device,
            )
        except Exception as e:
            if self._device != "cpu":
                print(f"[YOLO] GPU inference failed ({type(e).__name__}); switching to CPU")
                self._device = "cpu"
                results = self._model(
                    frame,
                    verbose=False,
                    classes=TARGET_CLASS_IDS,
                    conf=YOLO_CONF_THRESHOLD,
                    imgsz=YOLO_INPUT_SIZE,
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
        dets = filter_confidence(dets, YOLO_CONF_THRESHOLD)
        dets = filter_class_ids(dets, TARGET_CLASS_IDS)

        detections: list[ObjectDetection] = []
        if dets.class_id is None:
            return detections
        for i in range(len(dets)):
            cls_id = int(dets.class_id[i])
            label = TARGET_CLASSES.get(cls_id, "unknown")
            conf = float(dets.confidence[i]) if dets.confidence is not None else 0.0
            detections.append(
                ObjectDetection(
                    label=label,
                    confidence=round(conf, 4),
                    bbox=xyxy_to_xywh(dets.xyxy[i]),
                )
            )
        return detections


class NullObjectDetector:
    """No-op detector used when VISION_ENABLE_YOLO=0 — avoids loading the model."""

    def detect(self, frame: np.ndarray) -> list[ObjectDetection]:
        return []


def create_object_detector() -> ObjectDetector | NullObjectDetector:
    enabled = os.getenv("VISION_ENABLE_YOLO", "0").strip().lower() in ("1", "true", "yes")
    if enabled:
        return ObjectDetector()
    print("[YOLO] Disabled — model not loaded.")
    return NullObjectDetector()
