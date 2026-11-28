from __future__ import annotations
"""
Lifter BODY presence gate — "is there actually a forklift here", checked
BEFORE a decoded QR/tag reading is trusted for authorization.

Why this exists: without it, `_lifter_loop_tick` authorizes on nothing more
than "a `VAI-LFT:NNN` QR code (or a digits tag) was visible somewhere in
frame" — a printed copy of that QR held up to any camera reads identically
to the real card bolted to a real forklift. This module adds a second,
independent signal that must ALSO be true: a forklift-shaped body was
detected at roughly the same place as the code, on the same tick.

Target machines (this factory): Caterpillar counterbalance forklifts —
the yellow CAT diesel/LPG sit-down trucks with a mast and overhead guard,
not pallet jacks or reach trucks. COCO has no "forklift" class, but those
machines match YOLO11n's **truck** class reliably enough to use as a
presence gate. `car`/`bus` are kept as a secondary match for odd angles.

Drop a dedicated forklift checkpoint at
`models/lifter/lifter_body_detector.{onnx,pt}` to replace the COCO proxy
without any other code change (same drop-in pattern as the tag detector).

Deliberately a SEPARATE loaded model from `object_detection/detect.py`'s
`ObjectDetector`, even though both may wrap the same `yolo11n.pt` weights:
that detector is normally disabled (`VISION_ENABLE_YOLO=0`) and filtered
to office/desk classes. Piggy-backing on it would tie this security gate
to an unrelated toggle. See CLAUDE.md "GPU inference & the VRAM budget".
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core.device import get_yolo_device
from core.utils import LIFTER_BODY_MODEL_ONNX, LIFTER_BODY_MODEL_PT, YOLO_MODEL_PATH
from .config import (
    LIFTER_BODY_CONF_THRESHOLD,
    LIFTER_BODY_INPUT_SIZE,
    LIFTER_REQUIRE_BODY,
)

#: COCO class ids used when no dedicated forklift-body weights exist.
#: Truck is the working proxy for a Caterpillar counterbalance forklift;
#: car/bus cover odd angles. Motorcycle is omitted — it fires on bikes,
#: not on these machines, and would only add false positives.
LIFTER_BODY_CLASSES: dict[int, str] = {
    2: "car",
    5: "bus",
    7: "truck",
}
_LIFTER_BODY_CLASS_IDS = list(LIFTER_BODY_CLASSES.keys())


@dataclass
class LifterBodyDetection:
    label: str
    confidence: float
    bbox: list[int]  # [x, y, w, h] in the coordinate space of the frame passed in


class LifterBodyDetector:
    """YOLO body detector. Dedicated forklift weights if present, otherwise
    COCO yolo11n filtered to truck/car/bus (the CAT-forklift proxy)."""

    def __init__(self, weights: Path, dedicated: bool) -> None:
        from ultralytics import YOLO

        self._weights = weights
        self._dedicated = dedicated
        self._model = YOLO(str(weights))
        if weights.suffix == ".pt":
            try:
                self._model.fuse()
            except Exception:
                pass
        self._device = get_yolo_device()
        self._class_filter = None if dedicated else _LIFTER_BODY_CLASS_IDS

        kind = "dedicated forklift" if dedicated else "COCO truck/car/bus proxy (CAT counterbalance)"
        label = "GPU:0" if self._device == 0 else str(self._device)
        print(f"[LifterBody] Loaded {weights.name} ({kind}) "
              f"| device={label} | imgsz={LIFTER_BODY_INPUT_SIZE} "
              f"| conf={LIFTER_BODY_CONF_THRESHOLD}")

    def detect(self, frame: np.ndarray) -> list[LifterBodyDetection]:
        if frame is None or frame.size == 0:
            return []

        kw = dict(
            verbose=False,
            conf=LIFTER_BODY_CONF_THRESHOLD,
            imgsz=LIFTER_BODY_INPUT_SIZE,
            device=self._device,
        )
        if self._class_filter is not None:
            kw["classes"] = self._class_filter

        try:
            results = self._model(frame, **kw)
        except Exception as e:
            if self._device != "cpu":
                print(f"[LifterBody] GPU inference failed ({type(e).__name__}); switching to CPU")
                self._device = "cpu"
                kw["device"] = "cpu"
                results = self._model(frame, **kw)
            else:
                raise

        from core.sv_bridge import filter_class_ids, filter_confidence, from_ultralytics_result, xyxy_to_xywh

        dets = from_ultralytics_result(results[0])
        dets = filter_confidence(dets, LIFTER_BODY_CONF_THRESHOLD)
        if self._class_filter is not None:
            dets = filter_class_ids(dets, self._class_filter)

        out: list[LifterBodyDetection] = []
        if dets.class_id is None or len(dets) == 0:
            return out
        names = getattr(self._model, "names", None) or {}
        for i in range(len(dets)):
            cls_id = int(dets.class_id[i])
            conf = float(dets.confidence[i]) if dets.confidence is not None else 0.0
            if self._dedicated:
                label = names.get(cls_id, "forklift") if isinstance(names, dict) else "forklift"
            else:
                label = LIFTER_BODY_CLASSES.get(cls_id, "vehicle")
            out.append(
                LifterBodyDetection(
                    label=label,
                    confidence=round(conf, 4),
                    bbox=xyxy_to_xywh(dets.xyxy[i]),
                )
            )
        return out


class NullLifterBodyDetector:
    """No-op — used when `VISION_LIFTER_REQUIRE_BODY=0` or the weights
    failed to load. Callers must treat this as "gate disabled" (see
    `backend/main.py::CameraWorker._lifter_body_confirmed`), NOT as
    "nothing ever detected"."""

    def detect(self, frame: np.ndarray) -> list[LifterBodyDetection]:
        return []


_LOAD_WARNED = False


def lifter_body_weights_path() -> tuple[Path, bool] | None:
    """(path, dedicated). Dedicated forklift weights win; otherwise the
    shared COCO yolo11n.pt. None only if even that file is missing."""
    if LIFTER_BODY_MODEL_ONNX.is_file():
        return LIFTER_BODY_MODEL_ONNX, True
    if LIFTER_BODY_MODEL_PT.is_file():
        return LIFTER_BODY_MODEL_PT, True
    if YOLO_MODEL_PATH.is_file():
        return YOLO_MODEL_PATH, False
    return None


def create_lifter_body_detector():
    """Factory. Returns NullLifterBodyDetector() (never raises) when the
    gate is off or no weights can be loaded — a missing model must degrade
    the SECURITY GATE to "not enforced", not crash the backend."""
    global _LOAD_WARNED
    if not LIFTER_REQUIRE_BODY:
        return NullLifterBodyDetector()
    found = lifter_body_weights_path()
    if found is None:
        if not _LOAD_WARNED:
            print(f"[LifterBody] ! No weights at {LIFTER_BODY_MODEL_ONNX} / {YOLO_MODEL_PATH} - "
                  f"the body presence gate is DISABLED (QR/tag readings will authorize "
                  f"without a body check).")
            _LOAD_WARNED = True
        return NullLifterBodyDetector()
    weights, dedicated = found
    try:
        return LifterBodyDetector(weights, dedicated=dedicated)
    except Exception as e:
        if not _LOAD_WARNED:
            print(f"[LifterBody] ! Failed to load {weights.name}: {type(e).__name__}: {e} - "
                  f"the vehicle-body presence gate is DISABLED (QR/tag readings will authorize "
                  f"without a body check) until this is fixed. Set VISION_LIFTER_REQUIRE_BODY=0 "
                  f"to silence this warning if that's intentional.")
            _LOAD_WARNED = True
        return NullLifterBodyDetector()


def bbox_center(bbox: list[int]) -> tuple[float, float]:
    x, y, w, h = bbox
    return x + w / 2.0, y + h / 2.0


def point_in_expanded_bbox(point: tuple[float, float], bbox: list[int], margin_px: float) -> bool:
    """True if `point` falls inside `bbox` grown by `margin_px` on every
    side. The QR on a CAT forklift sits on the overhead guard or mast,
    which YOLO often clips off the truck box — the margin covers that."""
    px, py = point
    x, y, w, h = bbox
    return (x - margin_px) <= px <= (x + w + margin_px) and (y - margin_px) <= py <= (y + h + margin_px)
