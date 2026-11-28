from __future__ import annotations
"""
Multi-frame temporal aggregation for plate OCR readings
═══════════════════════════════════════════════════════════════════════════════

A single OCR read of a single frame is not trustworthy enough to authorize a
vehicle against: motion blur, glare and perspective skew make PaddleOCR
misread one character often enough that acting on frame 1 alone would open
the gate for the wrong plate (or, just as bad, wrongly deny a real one).

So, mirroring `fire_detection/confirm.py`'s track-then-confirm shape:
`PlateAggregator` keeps one `_Track` per plate-shaped region (associated
frame-to-frame by IoU, same idea as the fire tracker and the unknown-person
position tracker in backend/main.py), collects every OCR reading that lands
on that track, and only emits a `PlateReading` once a **majority** of the
recent readings agree on the exact same normalized string. A track that
never reaches agreement (a plate that's too blurry/angled to read reliably)
never emits anything — that is the intended failure mode, not a bug.

    detect → crop → OCR (per frame) ──► PlateAggregator.update(...) ──► [PlateReading, ...]

Deliberately NOT the authorization decision — this module only answers
"what does this tracked plate most likely say, and how sure are we", never
"should the gate open". That split lives in `plate_detection/authorize.py`
(Phase 5), which normalizes further against the registry and applies the
per-track cooldown. Keeping them separate mirrors how `FireConfirmer` decides
*that* an event is real while `_inference_loop` decides what to do about it.
"""

import time
from collections import Counter
from dataclasses import dataclass, field

from .config import (
    PLATE_AGGREGATE_MIN_AGREEMENT,
    PLATE_MIN_CONSISTENT_FRAMES,
    PLATE_TRACK_IOU,
    PLATE_TRACK_TTL,
)
from plate_recognition.normalize import normalize_ocr_reading


@dataclass
class PlateReading:
    """A tracked plate whose OCR votes just reached a stable majority."""

    track_id: int
    text: str  # normalized plate text (match key), the winning vote
    confidence: float  # mean OCR confidence of the agreeing votes
    agreement: float  # fraction of recent votes that matched `text`
    bbox: list[int]
    hits: int  # number of votes considered for this decision


@dataclass
class _Vote:
    text: str
    confidence: float
    ts: float


@dataclass
class _Track:
    track_id: int
    bbox: list[int]
    first_ts: float
    last_ts: float
    votes: list[_Vote] = field(default_factory=list)
    last_emitted_text: str | None = None

    def votes_in_window(self, now: float) -> list[_Vote]:
        return [v for v in self.votes if (now - v.ts) <= PLATE_TRACK_TTL]


class PlateAggregator:
    """Per-camera temporal vote. Not thread-safe — one instance per CameraWorker."""

    def __init__(self) -> None:
        self._tracks: list[_Track] = []
        self._next_id = 1

    def update(
        self,
        detections: list[tuple[list[int], str | None, float]],
        now: float | None = None,
    ) -> list[PlateReading]:
        """Feed one tick of (bbox_xywh, ocr_text_or_None, ocr_confidence) triples.

        `ocr_text` may be None (detected but unreadable this frame) — the box
        still updates its track's position so association survives a stretch
        of unreadable frames, it just contributes no vote.
        """
        now = time.time() if now is None else now
        self._expire(now)

        for bbox, text, conf in detections:
            track = self._associate(bbox, now)
            if track is None:
                track = _Track(
                    track_id=self._next_id,
                    bbox=list(bbox),
                    first_ts=now,
                    last_ts=now,
                )
                self._next_id += 1
                self._tracks.append(track)
            track.bbox = list(bbox)
            track.last_ts = now

            if text:
                normalized = normalize_ocr_reading(text)
                if normalized:
                    track.votes.append(_Vote(text=normalized, confidence=conf, ts=now))
                    # Bound history so a lingering vehicle can't grow this unbounded.
                    if len(track.votes) > 32:
                        del track.votes[:-32]

        readings: list[PlateReading] = []
        for track in self._tracks:
            if track.last_ts != now:
                continue  # not seen this tick — nothing new to decide
            recent = track.votes_in_window(now)
            if len(recent) < PLATE_MIN_CONSISTENT_FRAMES:
                continue

            best_text, agreement, mean_conf = _majority_vote(recent)
            if best_text is None or agreement < PLATE_AGGREGATE_MIN_AGREEMENT:
                continue
            if track.last_emitted_text == best_text:
                continue  # already reported this exact stable reading for this track

            track.last_emitted_text = best_text
            readings.append(
                PlateReading(
                    track_id=track.track_id,
                    text=best_text,
                    confidence=round(mean_conf, 4),
                    agreement=round(agreement, 4),
                    bbox=list(track.bbox),
                    hits=len(recent),
                )
            )
        return readings

    def reset(self) -> None:
        """Drop all state — called when the camera's vehicle detection is disabled."""
        self._tracks.clear()

    # ------------------------------------------------------------------

    def _associate(self, bbox: list[int], now: float) -> _Track | None:
        best: _Track | None = None
        best_iou = PLATE_TRACK_IOU
        for track in self._tracks:
            iou = _iou(bbox, track.bbox)
            if iou >= best_iou:
                best_iou = iou
                best = track
        return best

    def _expire(self, now: float) -> None:
        self._tracks = [t for t in self._tracks if (now - t.last_ts) <= PLATE_TRACK_TTL]


def _majority_vote(votes: list[_Vote]) -> tuple[str | None, float, float]:
    if not votes:
        return None, 0.0, 0.0
    counts = Counter(v.text for v in votes)
    best_text, best_count = counts.most_common(1)[0]
    agreement = best_count / len(votes)
    confs = [v.confidence for v in votes if v.text == best_text]
    mean_conf = sum(confs) / len(confs) if confs else 0.0
    return best_text, agreement, mean_conf


def _iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax1 + aw, bx1 + bw)
    iy2 = min(ay1 + ah, by1 + bh)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0
