from __future__ import annotations
"""
Vehicle authorization decision — Phase 5 of the ANPR pipeline
═══════════════════════════════════════════════════════════════════════════════

`PlateAggregator` (Phase 4) answers "what does this tracked plate most
likely say, and how sure are we". This module answers the separate question
"what should happen about it" — and does so entirely by comparing the voted
text against the vehicle registry, never against the OCR engine's own
reported confidence. That split matters: OCR confidence measures how sure
PaddleOCR is about its own pixels, which says nothing about whether the
*text* it settled on is a real registered plate or a real plate with one
character wrong. The registry, not the model, is the source of truth here.

Four outcomes, deliberately not just two:

  - AUTHORIZED       exact `plate_normalized` match, status == active
  - DENIED            exact match, but the vehicle is registered inactive
                       (suspended access, not "unknown")
  - REVIEW_REQUIRED   no exact match, but exactly one *active* vehicle is a
                       single edit away (`database.find_vehicle_near_miss`)
                       — almost certainly the same real plate with one
                       OCR-misread character, not a different vehicle. This
                       is a database-driven decision (nearest registered
                       string), not a confidence threshold, and it never
                       auto-authorizes: a misread is exactly the case where
                       acting automatically is most dangerous.
  - UNAUTHORIZED       no exact or unique-near match at all — plate not in
                       the registry.

`VehicleAuthorizer` is deliberately decoupled from `backend.database` (no
import of it here) — the caller injects two lookup callables. This keeps
the package importable and testable (see scripts/test_plate_pipeline.py)
without backend's sys.path bootstrap, the same reasoning `plate_recognition`
already applies to keeping model code out of pure string logic.

Cooldown lives HERE, not in `PlateAggregator`, because a cooldown is about
"don't repeat the same decision for a lingering vehicle" — a policy concern
— while the aggregator only ever answers "is this text stable". Keyed by the
voted plate TEXT (not the aggregator's track_id): the same real vehicle
crossing two cameras seconds apart, or losing and regaining its track on one
camera behind a pillar, must still count as one entry, not two.
"""

import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from .aggregate import PlateReading
from .config import PLATE_EVENT_COOLDOWN_SECS

VehicleLookup = Callable[[str], Optional[dict]]


class AuthDecision(str, Enum):
    AUTHORIZED = "authorized"
    DENIED = "denied"
    UNAUTHORIZED = "unauthorized"
    REVIEW_REQUIRED = "review_required"


@dataclass
class VehicleAuthorization:
    decision: AuthDecision
    reading: PlateReading
    vehicle: Optional[dict]  # exact match (AUTHORIZED/DENIED) or the near-miss candidate (REVIEW_REQUIRED)
    reason: str


class VehicleAuthorizer:
    """Cooldown-gated authorization decision. Shared process-wide is fine —
    state keys off plate text, not camera — but is NOT thread-safe; callers
    on multiple camera threads must hold their own lock or share only from
    one thread, mirroring `FireConfirmer`'s "one instance, not shared across
    unsynchronized threads" contract."""

    def __init__(
        self,
        lookup_exact: VehicleLookup,
        lookup_near_miss: Optional[VehicleLookup] = None,
        cooldown_secs: float = PLATE_EVENT_COOLDOWN_SECS,
    ) -> None:
        self._lookup_exact = lookup_exact
        self._lookup_near_miss = lookup_near_miss
        self._cooldown = cooldown_secs
        self._last_event: dict[str, float] = {}

    def evaluate(self, reading: PlateReading, now: float | None = None) -> Optional[VehicleAuthorization]:
        """Returns None when the decision is suppressed by cooldown (the
        vehicle is still the same one that already produced an event
        recently) — that is the expected, common case for a lingering
        vehicle, not an error."""
        now = time.time() if now is None else now
        last = self._last_event.get(reading.text)
        if last is not None and (now - last) < self._cooldown:
            return None

        decision, vehicle, reason = self._decide(reading.text)
        self._last_event[reading.text] = now
        self._prune(now)
        return VehicleAuthorization(decision=decision, reading=reading, vehicle=vehicle, reason=reason)

    def reset(self) -> None:
        """Drop all cooldown state — called when vehicle detection is disabled
        for the camera(s) sharing this authorizer."""
        self._last_event.clear()

    # ------------------------------------------------------------------

    def _decide(self, text: str) -> tuple[AuthDecision, Optional[dict], str]:
        vehicle = self._lookup_exact(text)
        if vehicle is not None:
            if vehicle.get("status") == "active":
                return AuthDecision.AUTHORIZED, vehicle, "registered and active"
            return (
                AuthDecision.DENIED,
                vehicle,
                f"registered but status={vehicle.get('status')!r}",
            )

        if self._lookup_near_miss is not None:
            candidate = self._lookup_near_miss(text)
            if candidate is not None:
                return (
                    AuthDecision.REVIEW_REQUIRED,
                    candidate,
                    f"no exact match for '{text}'; one edit from registered "
                    f"'{candidate.get('plate_normalized')}' - likely an OCR misread, needs manual review",
                )

        return AuthDecision.UNAUTHORIZED, None, "plate not found in registry"

    def _prune(self, now: float) -> None:
        # Bound memory on a long-running process without needing an explicit
        # sweep thread — cheap since cooldowns are short and this only runs
        # once the map has grown past a generous size.
        if len(self._last_event) <= 256:
            return
        cutoff = now - max(self._cooldown * 4, 60.0)
        self._last_event = {k: v for k, v in self._last_event.items() if v >= cutoff}
