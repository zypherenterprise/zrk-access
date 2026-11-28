from __future__ import annotations
"""
ZRK Access — Optimized pipeline
═══════════════════════════════════════════════════════════════════════════════

Architecture
────────────
  CaptureThread  ──►  frame_queue (maxsize=1, drop-on-full)
                               │
                               ▼
  InferenceThread  ──►  result_store  ──►  callers via get_result()

Key design decisions
────────────────────
• Capture and inference are fully decoupled threads.  The camera never stalls
  waiting for inference; inference never re-processes the same frame twice.

• Frame-skip gate: inference runs at most every INFERENCE_EVERY_N_FRAMES
  capture frames (default 2 = ~15 fps inference on a 30 fps camera), keeping
  CPU usage low without visible lag in the bbox overlay.

• Identity cache (IoU + TTL): recognized faces are cached so ArcFace runs at
  most once per CACHE_TTL_SECONDS per face region.  On a cache hit the full
  pipeline cost is just YuNet (~8 ms) with no ArcFace call.

• YOLO throttle: object detection runs every YOLO_EVERY_N_FRAMES inference
  frames, result is cached between runs.

Performance on MX130 / CPU-only
────────────────────────────────
  YuNet detection   ~4–8 ms
  ArcFace (CPU)     ~25–40 ms  (runs only on cache miss)
  YOLO11n (CPU)     ~60–80 ms  (runs every 10th inference frame → ~7 ms avg)
  Total hot path    ~35–50 ms  → effective ~20 fps inference
"""

import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from face_detection.yunet import FaceDetector
from face_recognition.recognize import (
    FaceRecognizer,
    AuthorizationResult,
    SIMILARITY_THRESHOLD,
)
from object_detection.detect import ObjectDetector, NullObjectDetector, ObjectDetection
from core.utils import align_face, INFER_WIDTH, INFER_HEIGHT
from core.sv_bridge import attach_tracker_ids, from_xywh, make_byte_track, update_tracks

# ── Tunable constants ───────────────────────────────────────────────────────

# Detection geometry — single source of truth in core.utils (env INFER_WIDTH/
# INFER_HEIGHT). Every path resizes to this identical size before detection.
FRAME_WIDTH  = INFER_WIDTH
FRAME_HEIGHT = INFER_HEIGHT

# Inference throttle: run the full pipeline every N capture frames.
# At 30 fps camera → N=2 gives ~15 fps inference with minimal latency.
INFERENCE_EVERY_N_FRAMES = 2

# YOLO is disabled by default on CPU-only dual-camera deployments (saves ~60ms/frame).
VISION_ENABLE_YOLO = os.getenv("VISION_ENABLE_YOLO", "0").strip().lower() in ("1", "true", "yes")
YOLO_EVERY_N_FRAMES = int(os.getenv(
    "YOLO_EVERY_N_FRAMES",
    "10" if VISION_ENABLE_YOLO else "999999",
))

# Identity cache: re-use recognition result if same face (IoU ≥ threshold)
# seen within TTL seconds. Keep TTL short to avoid sticky wrong-ID matches.
CACHE_TTL_SECONDS   = float(os.getenv("VISION_CACHE_TTL", "0.8"))
CACHE_IOU_THRESHOLD = float(os.getenv("VISION_CACHE_IOU", "0.45"))
# Only cache confident authorized matches — borderline scores always re-run.
CACHE_MIN_CONFIDENCE = float(os.getenv("VISION_CACHE_MIN_CONF", "0.48"))
# Unknown faces: only *clear strangers* are cached (see NEAR_MISS below).
# TTL is measured from first cache time and is NOT refreshed on IoU hits —
# refreshing last_seen made Unknown sticky for as long as the person stood
# in frame, so an enrolled employee who failed while far away stayed
# "Unknown" after walking up clear to the camera. 0 disables unknown caching.
CACHE_UNKNOWN_TTL = float(os.getenv("VISION_CACHE_UNKNOWN_TTL", "0.35"))
# Scores in [NEAR_MISS_FLOOR, threshold) are treated as "maybe enrolled,
# approaching" — never cached, re-embedded every pass until they clear the
# threshold or drop back to a clear stranger.
CACHE_NEAR_MISS_GAP = float(os.getenv("VISION_CACHE_NEAR_MISS_GAP", "0.12"))

# Distant outdoor gates (high camera, wide FOV) produce YuNet boxes as small
# as ~12×16 px in the infer frame — ArcFace landmarks on those are noise and
# recognition silently fails even for enrolled employees. When the short side
# of a detection is below this, we crop around the face from the full-
# resolution original, resize that crop to FRAME_WIDTH×FRAME_HEIGHT (aspect-
# correct by construction — see _refine_small_face), re-detect, and align
# from the refined landmarks. 0 disables.
SMALL_FACE_SIDE = max(0, int(os.getenv("VISION_SMALL_FACE_SIDE", "48")))
# Target face fraction of the refine crop's short side (~30% ⇒ comfortable
# margin for ArcFace).
SMALL_FACE_FILL = float(os.getenv("VISION_SMALL_FACE_FILL", "0.30"))
# Hard cap on refines per frame. Each one is a FULL extra YuNet detect, run
# under the shared FACE_MODEL_LOCK — a wave of distant students would otherwise
# add N detects to a single tick and stall every camera at once. The budget
# goes to the LARGEST small faces (nearest the camera, most likely to yield a
# usable refinement); the rest fall back to normal alignment rather than being
# dropped, so this degrades gracefully instead of failing.
SMALL_FACE_MAX_REFINES = max(0, int(os.getenv("VISION_SMALL_FACE_MAX_REFINES", "2")))


# ── Data classes ─────────────────────────────────────────────────────────────

@dataclass
class FaceResult:
    bbox:                 list[int]
    landmarks:            list[list[float]]
    detection_confidence: float
    name:                 str   = "Unknown"
    match_confidence:     float = 0.0
    match_margin:         float = 0.0   # best − second-best cosine (Phase-2 gate)
    is_authorized:        bool  = False
    from_cache:           bool  = False
    tracker_id:           int | None = None  # ByteTrack id for overlay; not identity


@dataclass
class FrameResult:
    faces:               list[FaceResult]        = field(default_factory=list)
    objects:             list[ObjectDetection]   = field(default_factory=list)
    authorized_count:    int                     = 0
    unauthorized_count:  int                     = 0
    frame_id:            int                     = 0
    processing_time_ms:  float                   = 0.0


# ── Core synchronous pipeline ─────────────────────────────────────────────────

class VisionPipeline:
    """
    Processes one BGR frame at a time (synchronous, single-threaded).
    Owns the identity cache and YOLO cache.
    Wrapped by AsyncVisionPipeline for non-blocking use.
    """

    def __init__(
        self,
        face_detector:   FaceDetector,
        face_recognizer: FaceRecognizer,
        object_detector: ObjectDetector | NullObjectDetector,
    ) -> None:
        self._face_detector   = face_detector
        self._face_recognizer = face_recognizer
        self._object_detector = object_detector

        self._frame_counter: int                = 0   # inference frames (not capture)
        self._yolo_cache: list[ObjectDetection] = []
        self._identity_cache: dict[str, dict]   = {}
        self._lock = threading.Lock()
        # Per-pipeline ByteTrack (one CameraWorker → one VisionPipeline).
        # Overlay / association only — ArcFace still owns the name.
        self._byte_track = make_byte_track()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def process_frame(
        self,
        frame: np.ndarray,
        orig: np.ndarray | None = None,
    ) -> tuple[np.ndarray, FrameResult]:
        """Run detect → align (+ small-face refine) → recognize.

        `orig` is the full-resolution camera frame. Two things depend on it:
          - Normal-sized faces align from `orig` at the TRUE camera aspect
            ratio (detection-space landmarks scaled into `orig`'s space)
            instead of the anisotropically squashed `frame` — a similarity
            transform (4-DOF) absorbs a uniform scale but not a squash, so
            this is the only way to get an aspect-correct aligned crop.
          - Detections whose short side is below VISION_SMALL_FACE_SIDE are
            instead re-detected on a zoomed FRAME_WIDTH×FRAME_HEIGHT crop cut
            from `orig` (aspect-correct by construction — see
            _refine_small_face) — this is what recovers enrolled employees
            whose heads are only ~12 px in the downscaled infer frame on a
            high/wide outdoor gate camera.
        When `orig` is absent (legacy callers/tests) both paths fall back to
        aligning the squashed `frame` directly.
        """
        t_start = time.perf_counter()

        if frame is None or frame.size == 0:
            return frame, FrameResult()

        if frame.shape[1] != FRAME_WIDTH or frame.shape[0] != FRAME_HEIGHT:
            frame = cv2.resize(frame, (FRAME_WIDTH, FRAME_HEIGHT))

        # Alignment source & landmark scale. YuNet detects on `frame` (FRAME_WIDTH×
        # FRAME_HEIGHT, anisotropically squashed from the 16:9 camera). To feed
        # ArcFace a face at the TRUE camera aspect ratio, we warp from the
        # undistorted original when the caller supplies it, scaling the
        # detection-space landmarks into the original's coordinate space. A
        # similarity transform absorbs the uniform scale, so the aligned 112×112
        # crop carries the real face aspect (no ~25% horizontal squash). When
        # `orig` is absent (legacy callers/tests) we fall back to aligning the
        # squashed detection frame — the historical behaviour.
        if orig is not None and orig.size:
            align_src = orig
            align_sx  = orig.shape[1] / float(FRAME_WIDTH)
            align_sy  = orig.shape[0] / float(FRAME_HEIGHT)
        else:
            align_src = frame
            align_sx  = align_sy = 1.0
        _lm_scale = np.array([align_sx, align_sy], dtype=np.float32)

        with self._lock:
            self._frame_counter += 1
            frame_id  = self._frame_counter
            run_yolo  = VISION_ENABLE_YOLO and (frame_id % YOLO_EVERY_N_FRAMES == 0)

        # ── Object detection (optional — off by default on CPU) ───────
        if run_yolo:
            new_objects = self._object_detector.detect(frame)
            with self._lock:
                self._yolo_cache = new_objects
        with self._lock:
            current_objects = list(self._yolo_cache)

        # ── Face detection ────────────────────────────────────────────
        raw_faces = self._face_detector.detect(frame)
        if raw_faces:
            tracked = update_tracks(
                self._byte_track,
                from_xywh(
                    [f["bbox"] for f in raw_faces],
                    scores=[f["confidence"] for f in raw_faces],
                ),
            )
            raw_faces = attach_tracker_ids(raw_faces, tracked)
        else:
            update_tracks(self._byte_track, from_xywh([]))

        # ── Face recognition with identity cache ──────────────────────
        now          = time.time()
        # Two-pass so every face in the frame is embedded in ONE batched model
        # call (see FaceRecognizer.recognize_batch). Pass 1: resolve cache hits
        # and align cache-miss faces; Pass 2: batch-recognize the misses. This is
        # the main crowd-efficiency win — N faces cost one embed call, not N.
        face_results: list[FaceResult | None] = [None] * len(raw_faces)
        pending: list[tuple] = []   # (idx, bbox, landmarks, det_conf, aligned, tracker_id)

        # Spend the per-frame refine budget on the largest small faces before
        # walking the list, so a crowd can't turn one tick into N extra detects
        # (see SMALL_FACE_MAX_REFINES).
        refine_allowed = self._pick_refine_candidates(raw_faces, orig)

        for idx, raw in enumerate(raw_faces):
            bbox      = raw["bbox"]
            landmarks = raw["landmarks"]
            det_conf  = raw["confidence"]

            tracker_id = raw.get("tracker_id")
            cached = self._find_cached(bbox, now)
            if cached is not None:
                face_results[idx] = FaceResult(
                    bbox=bbox, landmarks=landmarks,
                    detection_confidence=det_conf,
                    name=cached["name"],
                    match_confidence=cached["confidence"],
                    match_margin=cached.get("margin", 0.0),
                    is_authorized=cached["is_authorized"],
                    from_cache=True,
                    tracker_id=tracker_id,
                )
                continue

            aligned = self._align_for_recognize(
                align_src, _lm_scale, orig, bbox, landmarks,
                allow_refine=idx in refine_allowed,
            )
            if aligned is None:
                # Alignment failed — never embed a non-aligned crop. Fail closed:
                # treat as Unknown so the door stays locked.
                auth = AuthorizationResult.unknown()
                self._update_cache(bbox, auth, now)
                face_results[idx] = FaceResult(
                    bbox=bbox, landmarks=landmarks,
                    detection_confidence=det_conf,
                    name=auth.name,
                    match_confidence=auth.confidence,
                    match_margin=auth.margin,
                    is_authorized=auth.is_authorized,
                    tracker_id=tracker_id,
                )
                continue

            pending.append((idx, bbox, landmarks, det_conf, aligned, tracker_id))

        if pending:
            auths = self._face_recognizer.recognize_batch([p[4] for p in pending])
            for (idx, bbox, landmarks, det_conf, _, tracker_id), auth in zip(pending, auths):
                self._update_cache(bbox, auth, now)
                face_results[idx] = FaceResult(
                    bbox=bbox, landmarks=landmarks,
                    detection_confidence=det_conf,
                    name=auth.name,
                    match_confidence=auth.confidence,
                    match_margin=auth.margin,
                    is_authorized=auth.is_authorized,
                    tracker_id=tracker_id,
                )

        # Drop any slot left unfilled (e.g. a truncated batch) — fail-safe.
        face_results = [f for f in face_results if f is not None]

        self._evict_stale(now)

        elapsed_ms = (time.perf_counter() - t_start) * 1000
        result = FrameResult(
            faces=face_results,
            objects=current_objects,
            authorized_count=sum(1 for f in face_results if f.is_authorized),
            unauthorized_count=sum(1 for f in face_results if not f.is_authorized),
            frame_id=frame_id,
            processing_time_ms=round(elapsed_ms, 1),
        )
        return frame, result

    @staticmethod
    def _pick_refine_candidates(
        raw_faces: list[dict], orig: np.ndarray | None,
    ) -> set[int]:
        """Indices of the small faces allowed to spend a refine this frame.

        Largest-first: those are the closest to the camera and the most likely
        to produce a usable re-detection, so a fixed budget buys the most
        recognition. Returns an empty set when refining is off or impossible.
        """
        if (
            SMALL_FACE_SIDE <= 0
            or SMALL_FACE_MAX_REFINES <= 0
            or orig is None
            or orig.size == 0
        ):
            return set()
        small: list[tuple[float, int]] = []
        for idx, raw in enumerate(raw_faces):
            bbox = raw.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            short = min(float(bbox[2]), float(bbox[3]))
            if short < SMALL_FACE_SIDE:
                small.append((short, idx))
        small.sort(reverse=True)
        return {idx for _, idx in small[:SMALL_FACE_MAX_REFINES]}

    def _align_for_recognize(
        self,
        align_src: np.ndarray,
        lm_scale: np.ndarray,
        orig: np.ndarray | None,
        bbox: list[int],
        landmarks: list[list[float]],
        allow_refine: bool = True,
    ) -> np.ndarray | None:
        """Align a face at the true camera aspect; for tiny boxes, refine
        landmarks on a zoomed orig crop instead (see process_frame docstring)."""
        x, y, w, h = [int(v) for v in bbox[:4]]
        short = min(w, h)

        # Fast path — face large enough, or this frame's refine budget is spent.
        if (
            not allow_refine
            or SMALL_FACE_SIDE <= 0
            or short >= SMALL_FACE_SIDE
            or orig is None
            or orig.size == 0
        ):
            lm = np.array(landmarks, dtype=np.float32) * lm_scale
            return align_face(align_src, lm)

        refined = self._refine_small_face(orig, bbox)
        if refined is not None:
            return refined
        # Refine found nothing (occlusion / looking away) — fall back to the
        # coarse landmarks so we still try a match rather than drop the face.
        lm = np.array(landmarks, dtype=np.float32) * lm_scale
        return align_face(align_src, lm)

    def _refine_small_face(
        self, orig: np.ndarray, bbox: list[int],
    ) -> np.ndarray | None:
        """Zoom around a tiny detection, re-detect, align on the resized patch.

        The crop is cut with the same aspect ratio as FRAME_WIDTH×FRAME_HEIGHT
        (see crop_w below), so resizing it to that size introduces no squash —
        this path is aspect-correct by construction, independent of the
        align-from-original trick `_align_for_recognize` uses for normal faces.
        """
        oh, ow = orig.shape[:2]
        if oh < 16 or ow < 16:
            return None

        x, y, w, h = [float(v) for v in bbox[:4]]
        sx = ow / FRAME_WIDTH
        sy = oh / FRAME_HEIGHT
        cx = (x + w / 2.0) * sx
        cy = (y + h / 2.0) * sy
        face_side = max(w * sx, h * sy, 1.0)

        # Size the crop so the face fills ~SMALL_FACE_FILL of the short side
        # after resize to FRAME_WIDTH×FRAME_HEIGHT. Clamp so we don't ask for
        # a crop larger than the whole frame (wide FOV / very distant person).
        fill = max(0.15, min(0.55, SMALL_FACE_FILL))
        crop_h = face_side / fill
        crop_w = crop_h * (FRAME_WIDTH / FRAME_HEIGHT)
        crop_h = min(crop_h, float(oh))
        crop_w = min(crop_w, float(ow))

        x1 = int(max(0, round(cx - crop_w / 2.0)))
        y1 = int(max(0, round(cy - crop_h / 2.0)))
        x2 = int(min(ow, round(x1 + crop_w)))
        y2 = int(min(oh, round(y1 + crop_h)))
        # Re-anchor if we hit an edge so the crop keeps its intended size.
        if x2 - x1 < int(crop_w):
            x1 = max(0, x2 - int(crop_w))
        if y2 - y1 < int(crop_h):
            y1 = max(0, y2 - int(crop_h))
        if x2 <= x1 or y2 <= y1:
            return None

        patch = orig[y1:y2, x1:x2]
        if patch.size == 0:
            return None
        patch_640 = cv2.resize(patch, (FRAME_WIDTH, FRAME_HEIGHT))
        faces = self._face_detector.detect(patch_640)
        if not faces:
            return None

        # Prefer the detection nearest the crop centre (the face we zoomed on).
        best = min(
            faces,
            key=lambda f: (
                (f["bbox"][0] + f["bbox"][2] / 2.0 - FRAME_WIDTH / 2.0) ** 2
                + (f["bbox"][1] + f["bbox"][3] / 2.0 - FRAME_HEIGHT / 2.0) ** 2
            ),
        )
        # Refined box must itself be usable — otherwise we'd re-embed garbage.
        if min(best["bbox"][2], best["bbox"][3]) < max(24, SMALL_FACE_SIDE // 2):
            return None
        return align_face(
            patch_640, np.array(best["landmarks"], dtype=np.float32),
        )

    def clear_identity_cache(self) -> None:
        with self._lock:
            self._identity_cache.clear()
            self._byte_track = make_byte_track()

    # ------------------------------------------------------------------
    # Identity cache helpers
    # ------------------------------------------------------------------

    def _find_cached(self, bbox: list[int], now: float) -> Optional[dict]:
        with self._lock:
            for entry in self._identity_cache.values():
                # Authorized entries extend their life while the face stays put
                # (refresh last_seen). Unknown entries expire from cached_at so
                # a bad early match can't pin the person as Unknown forever.
                if entry.get("sticky", True):
                    age = now - entry["last_seen"]
                else:
                    age = now - entry.get("cached_at", entry["last_seen"])
                if age > entry.get("ttl", CACHE_TTL_SECONDS):
                    continue
                if _iou(bbox, entry["bbox"]) >= CACHE_IOU_THRESHOLD:
                    # Never serve a cached wrong-ID: re-recognize borderline matches.
                    if (
                        entry["is_authorized"]
                        and entry["confidence"] < CACHE_MIN_CONFIDENCE
                    ):
                        continue
                    entry["last_seen"] = now
                    entry["bbox"] = bbox
                    return entry
        return None

    def _update_cache(self, bbox: list[int], auth: AuthorizationResult, now: float) -> None:
        # Confident authorized → sticky TTL. Clear strangers → short non-sticky
        # TTL. Near-miss unknowns (score close to threshold) → never cache;
        # those are usually enrolled people still approaching the gate.
        if auth.is_authorized and auth.confidence >= SIMILARITY_THRESHOLD:
            ttl = CACHE_TTL_SECONDS
            sticky = True
        elif not auth.is_authorized and CACHE_UNKNOWN_TTL > 0:
            near_miss_floor = SIMILARITY_THRESHOLD - max(0.0, CACHE_NEAR_MISS_GAP)
            if auth.confidence >= near_miss_floor:
                return
            ttl = CACHE_UNKNOWN_TTL
            sticky = False
        else:
            return
        key = f"{bbox[0]}_{bbox[1]}"
        with self._lock:
            self._identity_cache[key] = {
                "name":          auth.name,
                "confidence":    auth.confidence,
                "margin":        auth.margin,
                "is_authorized": auth.is_authorized,
                "bbox":          bbox,
                "last_seen":     now,
                "cached_at":     now,
                "ttl":           ttl,
                "sticky":        sticky,
            }

    def _evict_stale(self, now: float) -> None:
        with self._lock:
            stale = []
            for k, v in self._identity_cache.items():
                if v.get("sticky", True):
                    age = now - v["last_seen"]
                else:
                    age = now - v.get("cached_at", v["last_seen"])
                if age > v.get("ttl", CACHE_TTL_SECONDS):
                    stale.append(k)
            for k in stale:
                del self._identity_cache[k]


# ── IoU helper ────────────────────────────────────────────────────────────────

def _iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1 = max(ax1, bx1);  iy1 = max(ay1, by1)
    ix2 = min(ax1+aw, bx1+bw); iy2 = min(ay1+ah, by1+bh)
    inter = max(0, ix2-ix1) * max(0, iy2-iy1)
    if inter == 0:
        return 0.0
    return inter / (aw*ah + bw*bh - inter)


# ── Async (two-thread) pipeline ───────────────────────────────────────────────

class AsyncVisionPipeline:
    """
    Decouples capture from inference using two threads and a drop-on-full queue.

    ┌─────────────────┐    queue(1)    ┌──────────────────┐
    │  capture thread │ ──────────────► │ inference thread │
    │  (30 fps)       │  drops old if  │  (≤15 fps)       │
    └─────────────────┘  full          └──────────────────┘
                                               │
                                        result_store  ◄── get_result()

    Callers submit a frame via process_frame() which:
      - drops the frame into the queue (non-blocking, drops if full so
        capture never stalls on slow inference)
      - returns the most recent completed result immediately

    The inference thread also applies INFERENCE_EVERY_N_FRAMES throttle:
    it pulls from the queue but only runs the pipeline every N frames,
    discarding intermediate frames.  This further halves CPU usage.
    """

    def __init__(self, pipeline: VisionPipeline) -> None:
        self._pipeline = pipeline

        # Single-slot queue: only the newest unprocessed frame is kept
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=1)

        self._result_lock  = threading.Lock()
        self._latest_result: FrameResult        = FrameResult()
        self._latest_frame: Optional[np.ndarray] = None

        # Capture-side frame counter for INFERENCE_EVERY_N_FRAMES gate
        self._capture_counter = 0
        self._capture_lock    = threading.Lock()

        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _worker(self) -> None:
        while True:
            frame = self._q.get()          # blocks until a frame arrives
            _, result = self._pipeline.process_frame(frame)
            with self._result_lock:
                self._latest_result = result
                self._latest_frame  = frame

    def process_frame(self, frame: np.ndarray) -> tuple[Optional[np.ndarray], FrameResult]:
        """
        Submit frame (subject to INFERENCE_EVERY_N_FRAMES gate) and return
        the last completed result immediately — never blocks.
        """
        with self._capture_lock:
            self._capture_counter += 1
            run = (self._capture_counter % INFERENCE_EVERY_N_FRAMES == 0)

        if run:
            # Non-blocking put: if queue is full, discard old frame and replace
            try:
                self._q.put_nowait(frame.copy())
            except queue.Full:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._q.put_nowait(frame.copy())
                except queue.Full:
                    pass

        with self._result_lock:
            return self._latest_frame, self._latest_result

    def get_result(self) -> FrameResult:
        with self._result_lock:
            return self._latest_result

    def clear_identity_cache(self) -> None:
        self._pipeline.clear_identity_cache()
