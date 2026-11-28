from __future__ import annotations
"""
QR-code detection for the lifter identity channel.

Zero new pip dependency — OpenCV's own `cv2.QRCodeDetector` (built into
every `opencv-python`/`opencv-python-headless` wheel this project already
depends on) decodes QR codes without any additional model file. This is
deliberately the SIMPLER of the two lifter detection channels (see
CLAUDE.md "Lifter zone authorization"): a QR either decodes to an exact
string or it doesn't — there is no confidence score to threshold, no
temporal voting needed, and no training/calibration gap the way the
tag-number YOLO+OCR channel has. `CameraWorker._lifter_loop_tick` treats a
decoded reading as immediate high-confidence identity and authorizes on the
SAME tick, mirroring the fast-path a registry-hit plate already gets in
`_vehicle_loop_tick`.

`QrReader` filters to payloads that start with `lifter_detection.normalize
.QR_PAYLOAD_PREFIX` — every other QR code that might wander into frame (a
pallet barcode label, a poster, a phone screen) is silently ignored rather
than fed to the authorizer as an unreadable/garbage identity.
"""

import cv2
import numpy as np

from .normalize import QR_PAYLOAD_PREFIX, normalize_lifter_tag


class QrReading:
    """One decoded QR code recognized as a lifter tag."""

    __slots__ = ("payload", "tag_normalized", "bbox")

    def __init__(self, payload: str, tag_normalized: str, bbox: list[int]) -> None:
        self.payload = payload
        self.tag_normalized = tag_normalized
        self.bbox = bbox  # [x, y, w, h]


class QrReader:
    """Thin wrapper around `cv2.QRCodeDetector`. Not thread-safe by the same
    convention as every other detector in this backend — callers hold
    `INFERENCE_LOCK`/the relevant model lock, same as the tag-number YOLO
    pass, so this is never entered from two threads at once. In practice the
    detector object itself holds no mutable state between calls, but keeping
    the same discipline avoids a footgun if that ever changes upstream."""

    def __init__(self) -> None:
        self._detector = cv2.QRCodeDetector()

    def read(self, frame: np.ndarray) -> list[QrReading]:
        """Decode every QR code in `frame` (full-resolution, BGR), returning
        only the ones that are recognizably OUR namespace. A code that
        decodes but isn't `VAI-LFT:...` (someone's phone, a shipping label)
        is silently dropped — it is not a lifter identity."""
        if frame is None or frame.size == 0:
            return []
        try:
            ok, decoded_info, points, _ = self._detector.detectAndDecodeMulti(frame)
        except Exception as e:
            print(f"[LifterQR] decode failed: {type(e).__name__}: {e}")
            return []
        if not ok or not decoded_info:
            return []

        readings: list[QrReading] = []
        for i, payload in enumerate(decoded_info):
            if not payload or not payload.upper().startswith(QR_PAYLOAD_PREFIX):
                continue
            tag_normalized = normalize_lifter_tag(payload)
            if not tag_normalized:
                continue
            bbox = [0, 0, 0, 0]
            if points is not None and i < len(points):
                quad = points[i]
                xs = quad[:, 0]
                ys = quad[:, 1]
                x0, y0 = float(np.min(xs)), float(np.min(ys))
                x1, y1 = float(np.max(xs)), float(np.max(ys))
                bbox = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
            readings.append(QrReading(payload=payload, tag_normalized=tag_normalized, bbox=bbox))
        return readings


_qr_reader: QrReader | None = None


def get_qr_reader() -> QrReader:
    """Process-wide singleton, same "adding a camera adds zero extra model
    instances" rule as every other detector (see CLAUDE.md "GPU inference &
    the VRAM budget" — this one is CPU-only and effectively free, but the
    singleton pattern is kept consistent regardless)."""
    global _qr_reader
    if _qr_reader is None:
        _qr_reader = QrReader()
    return _qr_reader
