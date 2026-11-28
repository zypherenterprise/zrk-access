from __future__ import annotations
"""
Lifter zone-authorization decision.

Structurally mirrors plate_detection/authorize.py::VehicleAuthorizer (same
injected-lookup-callables design, same cooldown-lives-here-not-in-the-
aggregator reasoning, same decoupling from `backend.database` so this stays
importable by scripts/test_lifter_pipeline.py without backend's sys.path
bootstrap) — but answers a strictly harder question. A vehicle only asks "is
this plate registered and active"; a lifter also asks "...AND cleared for
THIS camera's zone", and — the one deliberately different rule from every
other authorization surface in this codebase — a lifter with NO zone
assignment is DENIED everywhere, not allowed everywhere. See CLAUDE.md
"Lifter zone authorization" for the full rationale ("no lifter allowed in
another zone" was the literal requirement this was built for).

Five outcomes:

  - AUTHORIZED       exact tag_normalized match, status == active, AND
                     (camera has no configured zone to enforce, OR the
                     lifter is explicitly cleared for this camera's zone).
  - ZONE_VIOLATION   exact match, active, but NOT cleared for this zone —
                     including a lifter with ZERO zone assignments at all
                     (fails closed, the opposite of an employee with no
                     zone rows).
  - DENIED           exact match, but the lifter is registered INACTIVE
                     (disabled, not "unknown").
  - REVIEW_REQUIRED  no exact match, but exactly one *active* lifter's tag
                     is a single edit away (`database.find_lifter_near_miss`)
                     — almost certainly the same physical tag with one
                     OCR-misread digit. TAG CHANNEL ONLY: a QR code either
                     decodes to an exact "VAI-LFT:NNN" payload or it
                     doesn't — there is no "near miss" for an exact decode,
                     so the QR channel never reaches this branch.
  - UNAUTHORIZED     no exact or unique-near match at all — tag not in the
                     registry (or, for QR, not our namespace at all — see
                     lifter_detection/qr.py, which filters those out before
                     they ever reach this module).

Cooldown is keyed by the resolved `tag_normalized` identity, not by
detection channel or track id — a QR read and a tag-OCR read of the SAME
physical lifter within one cooldown window collapse into ONE event, per
the explicit design decision in CLAUDE.md.
"""

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from .config import LIFTER_EVENT_COOLDOWN_SECS

LifterLookup = Callable[[str], Optional[dict]]
ZonesLookup = Callable[[str], list[str]]


class LifterDecision(str, Enum):
    AUTHORIZED = "authorized"
    ZONE_VIOLATION = "zone_violation"
    DENIED = "denied"
    UNAUTHORIZED = "unauthorized"
    REVIEW_REQUIRED = "review_required"


@dataclass
class LifterAuthorization:
    decision: LifterDecision
    text: str                    # resolved tag_normalized identity
    channel: str                 # "qr" | "tag" — which detector produced this event
    confidence: float = 0.0
    agreement: float = 0.0
    bbox: list[int] = field(default_factory=list)
    lifter: Optional[dict] = None  # exact match, or the near-miss candidate for REVIEW_REQUIRED
    reason: str = ""


class LifterAuthorizer:
    """Cooldown-gated authorization decision. Shared process-wide is fine —
    state keys off tag_normalized text, not camera — but is NOT thread-safe;
    every call site in backend/main.py holds the same model lock the
    detection pass itself needed, mirroring VehicleAuthorizer/FireConfirmer's
    "one instance, not shared across unsynchronized threads" contract."""

    def __init__(
        self,
        lookup_exact: LifterLookup,
        lookup_near_miss: Optional[LifterLookup] = None,
        lifter_zones_of: Optional[ZonesLookup] = None,
        cooldown_secs: float = LIFTER_EVENT_COOLDOWN_SECS,
    ) -> None:
        self._lookup_exact = lookup_exact
        self._lookup_near_miss = lookup_near_miss
        self._lifter_zones_of = lifter_zones_of or (lambda _tag: [])
        self._cooldown = cooldown_secs
        self._last_event: dict[str, float] = {}

    def evaluate(
        self,
        text: str,
        channel: str,
        camera_zone: str,
        confidence: float = 0.0,
        agreement: float = 0.0,
        bbox: Optional[list[int]] = None,
        now: Optional[float] = None,
    ) -> Optional[LifterAuthorization]:
        """Returns None when the decision is suppressed by cooldown (the
        lifter is still the same one that already produced an event
        recently) — the expected, common case for a lifter parked or
        working within camera view, not an error."""
        now = time.time() if now is None else now
        last = self._last_event.get(text)
        if last is not None and (now - last) < self._cooldown:
            return None

        decision, lifter, reason = self._decide(text, channel, camera_zone)
        self._last_event[text] = now
        self._prune(now)
        return LifterAuthorization(
            decision=decision,
            text=text,
            channel=channel,
            confidence=confidence,
            agreement=agreement,
            bbox=list(bbox) if bbox else [],
            lifter=lifter,
            reason=reason,
        )

    def reset(self) -> None:
        """Drop all cooldown state — called when lifter detection is
        disabled for the camera(s) sharing this authorizer."""
        self._last_event.clear()

    # ------------------------------------------------------------------

    def _decide(self, text: str, channel: str, camera_zone: str) -> tuple[LifterDecision, Optional[dict], str]:
        lifter = self._lookup_exact(text)
        if lifter is None:
            # Near-miss fuzzy match only makes sense for a noisy OCR read —
            # a QR code decodes exactly or not at all, so `channel == "qr"`
            # never gets a fuzzy second chance here.
            if channel == "tag" and self._lookup_near_miss is not None:
                candidate = self._lookup_near_miss(text)
                if candidate is not None:
                    return (
                        LifterDecision.REVIEW_REQUIRED,
                        candidate,
                        f"no exact match for tag '{text}'; one edit from registered "
                        f"'{candidate.get('tag_normalized')}' - likely an OCR misread, needs manual review",
                    )
            return LifterDecision.UNAUTHORIZED, None, "tag not found in registry"

        if lifter.get("status") != "active":
            return (
                LifterDecision.DENIED,
                lifter,
                f"registered but status={lifter.get('status')!r}",
            )

        if not camera_zone:
            # Camera has no zone configured at all — nothing to enforce.
            # This is NOT the same as "lifter has no zones" below: an
            # unconfigured camera can't check zone clearance for anyone.
            return LifterDecision.AUTHORIZED, lifter, "registered and active; camera has no zone to enforce"

        zones = self._lifter_zones_of(lifter["tag_normalized"])
        if camera_zone in zones:
            return LifterDecision.AUTHORIZED, lifter, f"registered, active, and cleared for zone {camera_zone!r}"

        # Fails CLOSED: an empty `zones` list (never assigned) reads
        # identically to "assigned, but not to this one" — both deny. This
        # is the deliberate inversion of the employee zone model.
        cleared = ", ".join(zones) if zones else "no zones assigned (fails closed)"
        return (
            LifterDecision.ZONE_VIOLATION,
            lifter,
            f"registered and active but not cleared for zone {camera_zone!r} (cleared for: {cleared})",
        )

    def _prune(self, now: float) -> None:
        # Bound memory on a long-running process without needing an explicit
        # sweep thread — mirrors VehicleAuthorizer._prune exactly.
        if len(self._last_event) <= 256:
            return
        cutoff = now - max(self._cooldown * 4, 60.0)
        self._last_event = {k: v for k, v in self._last_event.items() if v >= cutoff}
