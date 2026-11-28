from __future__ import annotations
"""
Temporal confirmation for shutter state transitions
===============================================================================

Mirrors fire_detection/confirm.py in spirit: a single observation never changes
a recorded state. A forklift crossing the ROI, a person standing in front of the
shutter, or a headlight sweeping across it must not register as "the shutter
opened".

Where FireConfirmer uses k-of-n inside a sliding window, this uses k CONSECUTIVE
agreeing observations - and that difference is deliberate. Fire flickers, drifts
and changes shape, so demanding consecutive hits would miss real fires. A shutter
does not flicker: it is metal, it is either up or down, and a disagreeing read is
therefore evidence of interference rather than of a genuine intermittent signal.
Consecutive is the stricter rule and this is the place that can afford it.

  update(observation) -> StateChange | None

STATE_UNCLEAR resets the pending run but NEVER changes the confirmed state (see
`update`). It is also counted separately: a shutter whose view stays unreadable
is its own failure - camera bumped, ROI now pointing at a wall, pallet parked in
front - and monitoring that silently does nothing is exactly the failure mode
CLAUDE.md records for fire mode ("can look healthy while detecting nothing").
`unclear_for()` is what the monitor turns into an operator-visible alert.

Not thread-safe: one instance per shutter, owned by the single monitor thread.
"""

import os
import time
from dataclasses import dataclass

from shutter_detection.classify import (
    STATE_CLOSED,
    STATE_OPEN,
    STATE_UNCLEAR,
    STATE_UNKNOWN,
)

#: Consecutive agreeing observations required to move the confirmed state. At
#: the monitor's ~1 Hz tick this is ~5 s of agreement, which is far below the
#: minutes-scale dwell threshold it feeds and well above any transient.
CONFIRM_K = max(1, int(os.getenv("VISION_SHUTTER_CONFIRM_K", "5")))


@dataclass
class StateChange:
    """A transition that survived confirmation."""
    previous: str           # state before this change
    current: str            # STATE_OPEN | STATE_CLOSED
    at: float               # wall-clock time of the confirming observation
    duration: float         # seconds the previous state had been held, 0 if unknown


class ShutterConfirmer:
    """Per-shutter consecutive-k gate over raw per-tick observations."""

    def __init__(
        self,
        state: str = STATE_UNKNOWN,
        state_since: float = 0.0,
        k: int = CONFIRM_K,
    ) -> None:
        # `state`/`state_since` are seeded from SQLite on boot so a restart does
        # not reset the dwell clock - see docs/shutter-monitoring.md section 5.2.
        self.state = state or STATE_UNKNOWN
        self.state_since = float(state_since or 0.0)
        self.k = max(1, int(k))

        self._pending: str = ""        # candidate state being accumulated
        self._pending_hits: int = 0
        self._unclear_since: float = 0.0
        self._confirmed_once: bool = False

    # ------------------------------------------------------------------

    def update(self, observation: str, now: float | None = None) -> StateChange | None:
        """Feed one tick. Returns a StateChange only on a confirmed transition."""
        now = time.time() if now is None else now

        if observation == STATE_UNCLEAR or observation not in (STATE_OPEN, STATE_CLOSED):
            # Ambiguous: hold the confirmed state, but drop any run in progress.
            # A half-accumulated run interrupted by interference is not evidence
            # of anything, and letting it survive would allow a flickering view
            # to creep across the threshold over minutes.
            if self._unclear_since == 0.0:
                self._unclear_since = now
            self._pending = ""
            self._pending_hits = 0
            return None

        self._unclear_since = 0.0

        if observation == self.state:
            # Already there. Clear any run toward the other state.
            self._pending = ""
            self._pending_hits = 0
            # A live read matching the persisted state is what unblocks
            # alerting after a restart (see `confirmed_once`).
            self._confirmed_once = True
            return None

        if observation != self._pending:
            self._pending = observation
            self._pending_hits = 1
        else:
            self._pending_hits += 1

        if self._pending_hits < self.k:
            return None

        previous = self.state
        duration = (now - self.state_since) if self.state_since else 0.0
        self.state = observation
        self.state_since = now
        self._pending = ""
        self._pending_hits = 0
        self._confirmed_once = True
        return StateChange(
            previous=previous,
            current=observation,
            at=now,
            duration=max(0.0, duration),
        )

    # ------------------------------------------------------------------

    def unclear_for(self, now: float | None = None) -> float:
        """Seconds of continuous unreadable view, 0 when the last read was clear."""
        if self._unclear_since == 0.0:
            return 0.0
        now = time.time() if now is None else now
        return max(0.0, now - self._unclear_since)

    def held_for(self, now: float | None = None) -> float:
        """Seconds the current confirmed state has been held."""
        if not self.state_since:
            return 0.0
        now = time.time() if now is None else now
        return max(0.0, now - self.state_since)

    @property
    def confirmed_once(self) -> bool:
        """True once a live observation has agreed with the current state.

        The dwell alert is gated on this. A state reloaded from SQLite is a
        claim about a frame nobody has looked at since the process died - the
        shutter may well have been closed during the outage - so alerting
        straight off the persisted value would fire a burst of stale alerts on
        every restart. The clock keeps running; only the ALERT waits for one
        fresh agreeing read (~k ticks after the worker starts).
        """
        return self._confirmed_once

    def reset_view(self) -> None:
        """Drop the in-progress run without touching the confirmed state.

        Used when the camera stops producing frames: there is no evidence
        either way, so a partial run must not survive to be completed minutes
        later by observations from a different scene.
        """
        self._pending = ""
        self._pending_hits = 0
