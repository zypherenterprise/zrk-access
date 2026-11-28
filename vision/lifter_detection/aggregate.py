from __future__ import annotations
"""
Multi-frame temporal aggregation for the tag-number OCR channel — a
near-copy of plate_detection/aggregate.py's PlateAggregator, generalized
with a `channel` tag per vote so a QR read and a tag-OCR read of the same
physical lifter can be told apart in the emitted reading (the QR channel
itself never needs voting — see lifter_detection/qr.py — but sharing one
`LifterReading` shape with the tag channel keeps `_authorize_and_log_lifter`
in backend/main.py from needing two parallel code paths downstream of
detection).

See plate_detection/aggregate.py's module docstring for the full rationale
of why a single frame's OCR read is never trusted outright; it applies here
unchanged, including the "a track that never reaches agreement never emits
anything — that is the intended failure mode" point.
"""

import time
from collections import Counter
from dataclasses import dataclass, field

from .config import (
    LIFTER_AGGREGATE_MIN_AGREEMENT,
    LIFTER_MIN_CONSISTENT_FRAMES,
    LIFTER_TRACK_IOU,
    LIFTER_TRACK_TTL,
)
from .normalize import normalize_lifter_tag


@dataclass
class LifterTagReading:
    """A tracked tag-number region whose OCR votes just reached a stable
    majority. `channel` is always "tag" here — kept as a field (rather than
    implied) so callers can log it alongside the QR fast-path's events
    without a second reading type."""

    track_id: int
    text: str          # normalized tag number (match key), the winning vote
    confidence: float  # mean OCR confidence of the agreeing votes
    agreement: float   # fraction of recent votes that matched `text`
    bbox: list[int]
    hits: int           # number of votes considered for this decision
    channel: str = "tag"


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
        return [v for v in self.votes if (now - v.ts) <= LIFTER_TRACK_TTL]


class LifterAggregator:
    """Per-camera temporal vote for the tag-OCR channel. Not thread-safe —
    one instance per CameraWorker, mirroring PlateAggregator's contract."""

    def __init__(self) -> None:
        self._tracks: list[_Track] = []
        self._next_id = 1

    def update(
        self,
        detections: list[tuple[list[int], str | None, float]],
        now: float | None = None,
    ) -> list[LifterTagReading]:
        """Feed one tick of (bbox_xywh, digits_text_or_None, ocr_confidence)
        triples. `digits_text` should already be filtered to digits-only by
        the caller (backend/main.py applies the digits-only post-filter on
        top of the shared PlateOCR reading) — this module only normalizes
        (zero-pad) via normalize_lifter_tag, it does not strip characters."""
        now = time.time() if now is None else now
        self._expire(now)

        for bbox, text, conf in detections:
            track = self._associate(bbox)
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
                normalized = normalize_lifter_tag(text)
                if normalized:
                    track.votes.append(_Vote(text=normalized, confidence=conf, ts=now))
                    if len(track.votes) > 32:
                        del track.votes[:-32]

        readings: list[LifterTagReading] = []
        for track in self._tracks:
            if track.last_ts != now:
                continue  # not seen this tick — nothing new to decide
            recent = track.votes_in_window(now)
            if len(recent) < LIFTER_MIN_CONSISTENT_FRAMES:
                continue

            best_text, agreement, mean_conf = _majority_vote(recent)
            if best_text is None or agreement < LIFTER_AGGREGATE_MIN_AGREEMENT:
                continue
            if track.last_emitted_text == best_text:
                continue  # already reported this exact stable reading for this track

            track.last_emitted_text = best_text
            readings.append(
                LifterTagReading(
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
        """Drop all state — called when the camera's lifter detection is
        disabled."""
        self._tracks.clear()

    # ------------------------------------------------------------------

    def _associate(self, bbox: list[int]) -> _Track | None:
        best: _Track | None = None
        best_iou = LIFTER_TRACK_IOU
        for track in self._tracks:
            iou = _iou(bbox, track.bbox)
            if iou >= best_iou:
                best_iou = iou
                best = track
        return best

    def _expire(self, now: float) -> None:
        self._tracks = [t for t in self._tracks if (now - t.last_ts) <= LIFTER_TRACK_TTL]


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
