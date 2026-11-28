from __future__ import annotations
import os
from pathlib import Path
import cv2
import numpy as np
from core.utils import (
    YUNET_MODEL_PATH, YUNET_URL, download_if_missing,
    INFER_WIDTH, INFER_HEIGHT,
)
from core.sv_bridge import filter_confidence, from_xywh

# Detection input size. Aliased from the single source in core.utils so all
# paths (pipeline, main, register) resize to the identical geometry. register.py
# imports INPUT_WIDTH/INPUT_HEIGHT from here — keep these names.
INPUT_WIDTH      = INFER_WIDTH
INPUT_HEIGHT     = INFER_HEIGHT
# 0.65 is tuned for close indoor faces. Outdoor gates (high/far cameras) want
# it lower (0.50 recovers soft detections on small heads) — set via
# YUNET_SCORE_THRESHOLD in docker-compose.yml rather than here, so a bare-metal
# run without that env stays on the same value the pull shipped with.
SCORE_THRESHOLD  = float(os.getenv("YUNET_SCORE_THRESHOLD", "0.65"))
NMS_THRESHOLD    = float(os.getenv("YUNET_NMS_THRESHOLD", "0.3"))
TOP_K            = 5000


class FaceDetector:
    """
    YuNet face detector wrapping cv2.FaceDetectorYN.

    Returns face bounding boxes and 5-point landmarks in the coordinate
    space of the (resized) 640x480 input image.

    Usage:
        detector = FaceDetector()
        faces = detector.detect(bgr_frame)
        # Each face: {'bbox': [x,y,w,h], 'landmarks': [[x,y]x5], 'confidence': float}
    """

    def __init__(
        self,
        model_path: Path = YUNET_MODEL_PATH,
        score_threshold: float = SCORE_THRESHOLD,
        nms_threshold: float   = NMS_THRESHOLD,
        top_k: int             = TOP_K,
    ) -> None:
        download_if_missing(YUNET_URL, model_path)
        self._score_threshold = float(score_threshold)
        self._detector = cv2.FaceDetectorYN.create(
            model          = str(model_path),
            config         = "",
            input_size     = (INPUT_WIDTH, INPUT_HEIGHT),
            score_threshold= score_threshold,
            nms_threshold  = nms_threshold,
            top_k          = top_k,
        )
        # Set once at init — calling setInputSize per-frame wastes ~3ms each call
        self._detector.setInputSize((INPUT_WIDTH, INPUT_HEIGHT))

    def detect(self, frame: np.ndarray) -> list[dict]:
        """
        Detect faces in a BGR frame.

        The frame is resized to 640x480 internally. Returned coordinates
        are in that 640x480 space.

        Returns:
            List of dicts with keys: bbox [x,y,w,h], landmarks [[x,y]x5], confidence
        """
        if frame is None or frame.size == 0:
            return []

        h, w = frame.shape[:2]
        if (w, h) != (INPUT_WIDTH, INPUT_HEIGHT):
            frame = cv2.resize(frame, (INPUT_WIDTH, INPUT_HEIGHT))

        _, faces = self._detector.detect(frame)

        if faces is None:
            return []

        results = []
        for face in faces:
            x, y, bw, bh = int(face[0]), int(face[1]), int(face[2]), int(face[3])
            landmarks = [
                [face[4],  face[5]],   # right eye
                [face[6],  face[7]],   # left eye
                [face[8],  face[9]],   # nose tip
                [face[10], face[11]],  # right mouth corner
                [face[12], face[13]],  # left mouth corner
            ]
            results.append(
                {
                    "bbox":       [x, y, bw, bh],
                    "landmarks":  landmarks,
                    "confidence": float(face[14]),
                }
            )
        # Normalize + slice through Supervision so every consumer of YuNet
        # (live pipeline, enroll) shares one filter path. Landmarks stay on
        # the dicts — sv.Detections is used for boxes/scores only.
        dets = from_xywh(
            [r["bbox"] for r in results],
            scores=[r["confidence"] for r in results],
        )
        dets = filter_confidence(dets, self._score_threshold)
        if len(dets) == 0:
            return []
        kept = []
        used = set()
        for i in range(len(dets)):
            x1, y1, x2, y2 = dets.xyxy[i]
            best_j, best = -1, 1e9
            for j, r in enumerate(results):
                if j in used:
                    continue
                bx, by, bw, bh = r["bbox"]
                dist = abs(bx - x1) + abs(by - y1) + abs(bx + bw - x2) + abs(by + bh - y2)
                if dist < best:
                    best, best_j = dist, j
            if best_j >= 0:
                used.add(best_j)
                kept.append(results[best_j])
        return kept
