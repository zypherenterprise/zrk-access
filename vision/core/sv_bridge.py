from __future__ import annotations
"""Shared Supervision adapters for every camera worker.

Models stay where they are (YuNet / Ultralytics / ArcFace). This module is the
one place we convert their output to ``sv.Detections``, slice filters, run
ByteTrack, and draw boxes. Business logic (recognition, zone clearance, relay)
never lives here.
"""

from typing import Any, Iterable

import cv2
import numpy as np

import supervision as sv

# sv.ByteTrack is deprecated in Supervision 0.28+ in favour of
# trackers.ByteTrackTracker. We stay on the in-tree class (see requirements.txt)
# so the door stack does not pick up a second tracker package.


def empty_detections() -> sv.Detections:
    return sv.Detections.empty()


def xywh_to_xyxy(bbox: Iterable[float]) -> list[float]:
    x, y, w, h = [float(v) for v in list(bbox)[:4]]
    return [x, y, x + w, y + h]


def xyxy_to_xywh(xyxy: Iterable[float]) -> list[int]:
    x1, y1, x2, y2 = [float(v) for v in list(xyxy)[:4]]
    return [int(x1), int(y1), int(max(0.0, x2 - x1)), int(max(0.0, y2 - y1))]


def from_xywh(
    boxes_xywh: list,
    scores: list[float] | None = None,
    class_ids: list[int] | None = None,
    tracker_ids: list[int] | None = None,
) -> sv.Detections:
    """Custom / ONNX path: YuNet and our [x, y, w, h] dataclasses."""
    if not boxes_xywh:
        return empty_detections()
    xyxy = np.array([xywh_to_xyxy(b) for b in boxes_xywh], dtype=np.float32)
    n = len(xyxy)
    confidence = (
        np.array(scores, dtype=np.float32)
        if scores is not None
        else np.ones(n, dtype=np.float32)
    )
    class_id = (
        np.array(class_ids, dtype=int)
        if class_ids is not None
        else np.zeros(n, dtype=int)
    )
    dets = sv.Detections(xyxy=xyxy, confidence=confidence, class_id=class_id)
    if tracker_ids is not None:
        dets.tracker_id = np.array(
            [int(t) if t is not None else -1 for t in tracker_ids],
            dtype=int,
        )
    return dets


def from_ultralytics_result(result: Any) -> sv.Detections:
    if result is None:
        return empty_detections()
    return sv.Detections.from_ultralytics(result)


def filter_confidence(detections: sv.Detections, threshold: float) -> sv.Detections:
    if detections.confidence is None or len(detections) == 0:
        return detections
    return detections[detections.confidence > float(threshold)]


def filter_class_ids(detections: sv.Detections, keep: Iterable[int]) -> sv.Detections:
    if detections.class_id is None or len(detections) == 0:
        return detections
    allowed = np.array(list(keep), dtype=int)
    return detections[np.isin(detections.class_id, allowed)]


def make_byte_track() -> sv.ByteTrack:
    """Per-camera tracker. Do not share one instance across CameraWorkers.

    Stock ByteTrack is tuned for ~30 fps pedestrians and a 0.8 IoU match.
    This pipeline updates on the inference tick (~6-12 Hz) and YuNet boxes
    jitter / grow (small-face refine), so 0.8 IoU mint a new id every few
    frames — the '#1 ... #5' climb on a stationary face. Loose match + a
    long lost buffer keep one id while the person stays in view.
    """
    return sv.ByteTrack(
        track_activation_threshold=0.25,
        lost_track_buffer=90,
        minimum_matching_threshold=0.35,
        frame_rate=30,
        minimum_consecutive_frames=1,
    )


def update_tracks(tracker: sv.ByteTrack, detections: sv.Detections) -> sv.Detections:
    if len(detections) == 0:
        return tracker.update_with_detections(empty_detections())
    return tracker.update_with_detections(detections)


def attach_tracker_ids(
    items: list[dict],
    tracked: sv.Detections,
    *,
    iou_min: float = 0.30,
) -> list[dict]:
    """Copy ByteTrack ids onto existing dicts. Does not drop or invent faces.

    Recognition still owns identity; this is only a stable overlay / assoc key.
    """
    for item in items:
        item.setdefault("tracker_id", None)
    if tracked.tracker_id is None or len(tracked) == 0:
        return items

    used: set[int] = set()
    for i, tid in enumerate(tracked.tracker_id):
        best_j, best_iou = -1, 0.0
        xyxy = tracked.xyxy[i]
        for j, item in enumerate(items):
            if j in used:
                continue
            bbox = item.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            iou = _iou_xywh_xyxy(bbox, xyxy)
            if iou > best_iou:
                best_iou, best_j = iou, j
        if best_j >= 0 and best_iou >= iou_min:
            items[best_j]["tracker_id"] = int(tid)
            used.add(best_j)
    return items


def _iou_xywh_xyxy(xywh, xyxy) -> float:
    ax1, ay1, aw, ah = [float(v) for v in xywh[:4]]
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx1, by1, bx2, by2 = [float(v) for v in xyxy[:4]]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    union = aw * ah + max(0.0, bx2 - bx1) * max(0.0, by2 - by1) - inter
    return inter / union if union > 0.0 else 0.0


# Overlay states → class_id so BoxAnnotator can use a fixed palette.
STATE_CLASS = {
    "authorized": 0,
    "unauthorized": 1,
    "missing": 2,
    "fire": 3,
    "smoke": 4,
}

# BOX_COLORS in backend/main.py are BGR; Supervision Color is RGB.
_STATE_RGB = {
    "authorized": (80, 200, 80),
    "unauthorized": (240, 170, 0),
    "missing": (230, 60, 60),
    "fire": (255, 90, 40),
    "smoke": (200, 200, 200),
}

_PALETTE = sv.ColorPalette(
    colors=[
        sv.Color(*_STATE_RGB["authorized"]),
        sv.Color(*_STATE_RGB["unauthorized"]),
        sv.Color(*_STATE_RGB["missing"]),
        sv.Color(*_STATE_RGB["fire"]),
        sv.Color(*_STATE_RGB["smoke"]),
    ]
)

_box_annotator = sv.BoxAnnotator(
    color=_PALETTE,
    thickness=2,
    color_lookup=sv.ColorLookup.CLASS,
)
_label_annotator = sv.LabelAnnotator(
    color=_PALETTE,
    text_thickness=1,
    text_scale=0.45,
    color_lookup=sv.ColorLookup.CLASS,
)


class OverlayIdMap:
    """Stable integer ids for TraceAnnotator.

    ByteTrack ids churn on this pipeline (YuNet jitter, ~6-12 Hz), so a trail
    keyed on those is one point and never draws. Recognized faces stay on
    their name; unknowns associate by center distance.
    """

    def __init__(self) -> None:
        self._named: dict[str, int] = {}
        self._unknown: list[dict] = []
        self._next = 1

    def reset(self) -> None:
        self._named.clear()
        self._unknown.clear()
        self._next = 1

    def for_face(self, name: str, state: str, bbox, now: float) -> int:
        if state != "missing" and name and name != "Unknown":
            return self._alloc(f"p:{name}")
        return self._unknown_id(bbox, now)

    def for_fire(self, label: str, bbox, now: float, tracker_id=None) -> int:
        if tracker_id is not None:
            return self._alloc(f"f:{int(tracker_id)}")
        return self._unknown_id(bbox, now, prefix=f"f:{label}:")

    def _alloc(self, key: str) -> int:
        tid = self._named.get(key)
        if tid is None:
            tid = self._next
            self._next += 1
            self._named[key] = tid
        return tid

    def _unknown_id(self, bbox, now: float, prefix: str = "u:") -> int:
        x, y, w, h = [float(v) for v in bbox[:4]]
        cx, cy = x + w / 2.0, y + h / 2.0
        reach = max(w, h, 24.0) * 1.4
        best, best_d = None, reach
        for u in self._unknown:
            if not u["key"].startswith(prefix):
                continue
            d = ((u["cx"] - cx) ** 2 + (u["cy"] - cy) ** 2) ** 0.5
            if d < best_d:
                best, best_d = u, d
        if best is not None:
            best["cx"], best["cy"], best["last"] = cx, cy, now
            return best["tid"]
        tid = self._alloc(f"{prefix}{self._next}")
        self._unknown.append(
            {"key": f"{prefix}{tid}", "cx": cx, "cy": cy, "tid": tid, "last": now}
        )
        self._unknown = [u for u in self._unknown if (now - u["last"]) < 4.0]
        return tid


# Adult stature is ~7 heads. YuNet's box is the face, so the feet sit
# about this many extra face-heights below the chin. Clamped to the frame
# so a close doorway shot still lands on the floor of the image.
_TRACE_FACE_TO_FEET = 6.0


def _trace_ground_xywh(
    x: float, y: float, w: float, h: float, state: str, frame_h: int,
) -> list[float]:
    """Box whose bottom-center is the ground point for TraceAnnotator.

    Face detections are heads only — using the face box itself would draw
    the trail at chin height. Fire/smoke already sit on the region.
    """
    if state in ("fire", "smoke"):
        return [x, y, w, h]
    feet_y = min(float(frame_h - 2), y + h * (1.0 + _TRACE_FACE_TO_FEET))
    cx = x + w / 2.0
    tw = max(w * 0.35, 8.0)
    th = 4.0
    return [cx - tw / 2.0, feet_y - th, tw, th]


def make_trace_annotator() -> sv.TraceAnnotator:
    """Per-camera motion trail along the ground (traffic-demo style).

    Stateful — do not share one instance across CameraWorkers. Color follows
    access status (CLASS), same palette as the boxes. Samples
    ``BOTTOM_CENTER`` of the ground-projected box, not the face.
    """
    return sv.TraceAnnotator(
        color=_PALETTE,
        color_lookup=sv.ColorLookup.CLASS,
        thickness=4,
        trace_length=80,
        position=sv.Position.BOTTOM_CENTER,
    )


def annotate_overlay(
    disp: np.ndarray,
    boxes: list,
    scale_x: float,
    scale_y: float,
    tracer: sv.TraceAnnotator | None = None,
) -> None:
    """Draw ``(x, y, w, h, state[, label[, tracker_id]])`` onto ``disp``.

    Mutates ``disp``. Traces (if ``tracer`` is set) need ByteTrack ids and
    are drawn first so the box/label sit on top.
    """
    if not boxes:
        return
    xywh: list = []
    ground_xywh: list = []
    class_ids: list[int] = []
    labels: list[str] = []
    tracker_ids: list[int | None] = []
    frame_h = int(disp.shape[0])
    for item in boxes:
        x, y, w, h, state = item[0], item[1], item[2], item[3], item[4]
        label = item[5] if len(item) > 5 else str(state)
        tid = item[6] if len(item) > 6 else None
        sx = float(x) * scale_x
        sy = float(y) * scale_y
        sw = float(w) * scale_x
        sh = float(h) * scale_y
        xywh.append([sx, sy, sw, sh])
        ground_xywh.append(
            _trace_ground_xywh(sx, sy, sw, sh, str(state), frame_h)
        )
        class_ids.append(STATE_CLASS.get(str(state), 2))
        labels.append(str(label))
        tracker_ids.append(tid)

    detections = from_xywh(xywh, class_ids=class_ids, tracker_ids=tracker_ids)
    if len(detections) == 0:
        return
    if tracer is not None and detections.tracker_id is not None:
        has_id = detections.tracker_id >= 0
        if bool(np.any(has_id)):
            ground = from_xywh(
                [b for b, keep in zip(ground_xywh, has_id) if keep],
                class_ids=[c for c, keep in zip(class_ids, has_id) if keep],
                tracker_ids=[t for t, keep in zip(tracker_ids, has_id) if keep],
            )
            drawn = tracer.annotate(scene=disp, detections=ground)
            # TraceAnnotator may return a copy (ensure_cv2 decorator / polylines).
            if drawn is not None and drawn is not disp:
                np.copyto(disp, drawn)
    _box_annotator.annotate(scene=disp, detections=detections)
    _label_annotator.annotate(scene=disp, detections=detections, labels=labels)


# ── Shutter ROI overlay ──────────────────────────────────────────────────────
#
# Shutters are a QUAD, not a box: the ROI is a trapezoid because the camera is
# never square to the container (see shutter_detection/classify.py::warp_quad),
# so it is drawn as a polygon rather than pushed through the axis-aligned
# BoxAnnotator above. Colour says what the state IS, not whether it is good:
# "open" is the state that raises an alert, so it reads as the warm colour.

_SHUTTER_RGB = {
    "open":    (240, 170, 0),      # amber — the state that alerts
    "closed":  (80, 200, 80),      # green — at rest
    "unclear": (190, 190, 190),    # grey  — view unreadable
    "unknown": (150, 150, 150),    # grey  — not confirmed yet
}
_SHUTTER_TEXT = {
    "open":    "OPEN",
    "closed":  "CLOSED",
    "unclear": "UNCLEAR",
    "unknown": "CHECKING",
}


def annotate_shutters(disp: np.ndarray, shutters: list[dict]) -> None:
    """Draw one labelled polygon per configured shutter onto ``disp``.

    Each item is ``{"label": str, "quad": [[x, y] * 4], "state": str}`` with the
    quad NORMALIZED to 0..1 (the storage format — it must survive a capture- or
    stream-resolution change), so this scales into whatever size ``disp`` is.
    Mutates ``disp``.
    """
    if not shutters:
        return
    h, w = disp.shape[:2]
    for item in shutters:
        quad = item.get("quad") or []
        if len(quad) != 4:
            continue
        try:
            pts = np.array(quad, dtype=np.float32).reshape(4, 2)
        except Exception:
            continue
        if not np.all(np.isfinite(pts)):
            continue
        pts[:, 0] = np.clip(pts[:, 0], 0.0, 1.0) * max(1, w - 1)
        pts[:, 1] = np.clip(pts[:, 1], 0.0, 1.0) * max(1, h - 1)
        poly = pts.astype(np.int32)

        state = str(item.get("state") or "unknown")
        r, g, b = _SHUTTER_RGB.get(state, _SHUTTER_RGB["unknown"])
        bgr = (int(b), int(g), int(r))

        cv2.polylines(disp, [poly], isClosed=True, color=bgr, thickness=2)

        text = f"{item.get('label') or 'Shutter'}: {_SHUTTER_TEXT.get(state, state.upper())}"
        _draw_chip(disp, text, int(poly[:, 0].min()), int(poly[:, 1].min()), bgr)


def _draw_chip(disp: np.ndarray, text: str, x: int, y: int, bgr: tuple) -> None:
    """Filled label chip above (x, y), nudged inside the frame so it is never
    clipped when the ROI touches an edge."""
    h, w = disp.shape[:2]
    font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    pad = 4
    box_w, box_h = tw + pad * 2, th + base + pad * 2
    x1 = max(0, min(x, w - box_w))
    y1 = y - box_h
    if y1 < 0:
        y1 = min(y, max(0, h - box_h))      # no room above — sit inside the ROI
    y2 = min(h, y1 + box_h)
    cv2.rectangle(disp, (x1, y1), (x1 + box_w, y2), bgr, thickness=-1)
    cv2.putText(
        disp, text, (x1 + pad, y1 + th + pad),
        font, scale, (255, 255, 255), thick, cv2.LINE_AA,
    )
