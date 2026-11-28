from __future__ import annotations
"""
Temporal confirmation for fire / smoke detections
═══════════════════════════════════════════════════════════════════════════════

A single-frame detection is never enough to raise a fire alert. Glare, steam,
dust, welding flash, a hi-vis vest and an orange forklift all produce isolated
high-confidence hits. What they do NOT do is *persist in one place and grow*.

So a detection is only promoted to an event when a spatially-linked track has
accumulated CONFIRM_K observations inside CONFIRM_WINDOW seconds. This costs
essentially nothing and suppresses false alarms harder than a larger model
would — which matters because every false alarm the guard dismisses trains
them to ignore the next one.

  detect() ──► FireConfirmer.update(dets, now) ──► [confirmed FireEvent, ...]

Tracks are per-label (fire and smoke confirm independently) and associate by
IoU against the previous observation, in the same spirit as the unknown-person
position tracker in backend/main.py.

Optional growth gate (VISION_FIRE_REQUIRE_GROWTH=1) additionally requires the
region's area to trend upward. It's a strong smoke discriminator — a grey wall
does not expand — but it will suppress a steady, contained flame, so it is OFF
by default. Turn it on only if site footage shows you need it.
"""

import os
import time
from dataclasses import dataclass, field

from fire_detection.detect import FireDetection

# ── Tunables ─────────────────────────────────────────────────────────────────
CONFIRM_K = int(os.getenv("VISION_FIRE_CONFIRM_K", "3"))
CONFIRM_WINDOW = float(os.getenv("VISION_FIRE_CONFIRM_WINDOW", "10.0"))
# IoU needed to treat a detection as "the same region" as an existing track.
# Deliberately loose — smoke drifts and changes shape between ticks.
TRACK_IOU = float(os.getenv("VISION_FIRE_TRACK_IOU", "0.15"))
# Drop a track that hasn't been seen for this long.
TRACK_TTL = float(os.getenv("VISION_FIRE_TRACK_TTL", "12.0"))
# Require the region to be growing (see module docstring). Off by default.
REQUIRE_GROWTH = os.getenv("VISION_FIRE_REQUIRE_GROWTH", "0").strip().lower() in ("1", "true", "yes")
# Minimum seconds between repeat events for the same track once confirmed —
# an ongoing fire must not spam one row per tick.
REEMIT_INTERVAL = float(os.getenv("VISION_FIRE_REEMIT", "60.0"))


@dataclass
class FireEvent:
    """A detection that survived temporal confirmation."""
    label: str              # "fire" | "smoke"
    confidence: float       # best confidence observed on this track
    bbox: list[int]         # most recent [x, y, w, h]
    hits: int               # observations that confirmed it
    duration: float         # seconds from first observation to now


@dataclass
class _Track:
    label: str
    bbox: list[int]
    first_ts: float
    last_ts: float
    best_conf: float
    areas: list[float] = field(default_factory=list)
    ts_hits: list[float] = field(default_factory=list)
    last_emit: float = 0.0

    def hits_in_window(self, now: float) -> int:
        return sum(1 for t in self.ts_hits if (now - t) <= CONFIRM_WINDOW)

    def is_growing(self) -> bool:
        """Area trending up: compare the mean of the last third vs the first third."""
        if len(self.areas) < 3:
            return False
        n = max(1, len(self.areas) // 3)
        early = sum(self.areas[:n]) / n
        late = sum(self.areas[-n:]) / n
        return late > early * 1.05


class FireConfirmer:
    """Per-camera temporal gate. Not thread-safe — one instance per CameraWorker."""

    def __init__(self) -> None:
        self._tracks: list[_Track] = []

    def update(self, detections: list[FireDetection], now: float | None = None) -> list[FireEvent]:
        """Feed one tick of raw detections; return any events that just confirmed."""
        now = time.time() if now is None else now
        self._expire(now)

        for det in detections:
            track = self._associate(det, now)
            if track is None:
                track = _Track(
                    label=det.label,
                    bbox=list(det.bbox),
                    first_ts=now,
                    last_ts=now,
                    best_conf=det.confidence,
                )
                self._tracks.append(track)
            else:
                track.bbox = list(det.bbox)
                track.last_ts = now
                track.best_conf = max(track.best_conf, det.confidence)

            track.ts_hits.append(now)
            track.areas.append(float(max(0, det.bbox[2]) * max(0, det.bbox[3])))
            # Bound the history so a long-running track can't grow without limit.
            if len(track.ts_hits) > 64:
                del track.ts_hits[:-64]
                del track.areas[:-64]

        events: list[FireEvent] = []
        for track in self._tracks:
            if track.last_ts != now:
                continue  # not seen this tick — can't confirm on stale evidence
            if track.hits_in_window(now) < CONFIRM_K:
                continue
            if REQUIRE_GROWTH and not track.is_growing():
                continue
            if track.last_emit and (now - track.last_emit) < REEMIT_INTERVAL:
                continue

            track.last_emit = now
            events.append(
                FireEvent(
                    label=track.label,
                    confidence=round(track.best_conf, 4),
                    bbox=list(track.bbox),
                    hits=track.hits_in_window(now),
                    duration=round(now - track.first_ts, 2),
                )
            )
        return events

    def reset(self) -> None:
        """Drop all state — called when the camera switches out of fire mode."""
        self._tracks.clear()

    # ------------------------------------------------------------------

    def _associate(self, det: FireDetection, now: float) -> _Track | None:
        """Find the best-overlapping live track with the same label."""
        best: _Track | None = None
        best_iou = TRACK_IOU
        for track in self._tracks:
            if track.label != det.label:
                continue
            iou = _iou(det.bbox, track.bbox)
            if iou >= best_iou:
                best_iou = iou
                best = track
        return best

    def _expire(self, now: float) -> None:
        self._tracks = [t for t in self._tracks if (now - t.last_ts) <= TRACK_TTL]


def _iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1 = max(ax1, bx1); iy1 = max(ay1, by1)
    ix2 = min(ax1 + aw, bx1 + bw); iy2 = min(ay1 + ah, by1 + bh)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0
