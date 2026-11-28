"""One door, many cameras — a single owner of the relay state.

Before this module, `CameraWorker.controls_esp` was hard-wired to
`camera["id"] == _DEFAULT_CAM_ID`, so **only the first camera row could ever
open the door**. Every other camera recognised faces, checked zones and wrote
access logs normally, and then silently did nothing with the relay.

Simply flipping that flag on for all cameras would be worse than the bug:
each `CameraWorker._inference_loop` kept its own `zone_esp_on` / `auto_lock_at`
state, so two cameras would fight — camera B, seeing nobody, would fire its
auto-`lock()` straight into camera A's still-authorized person and slam the
door on them. The pulse traffic would also multiply by the camera count.

So relay ownership moves here instead. Cameras don't command the door; they
just report "someone authorized is in front of me *right now*" and this
module decides:

- **unlock** on the first request after being locked — sent immediately, on a
  background thread, so recognition latency isn't paid twice.
- **refresh** the latch every `refresh_secs` while ANY camera keeps
  requesting (HW-584 does not self-expire; refresh is a no-op ON for safety).
- **lock** only once EVERY camera has stopped requesting for `hold_secs`.

Net effect: any camera can open the door, they can't fight over it, and the
board sees one command stream no matter how many cameras are running.
"""
from __future__ import annotations

import threading
import time

import door_relay


class RelayArbiter:
    def __init__(
        self, hold_secs: float = 5.0,
        unlock_fn=None, lock_fn=None, enabled_fn=None,
    ) -> None:
        self.hold_secs = hold_secs
        # Refresh well inside the hold window so a missed lock still gets a
        # second ON while someone is standing at the gate.
        self.refresh_secs = max(1.0, hold_secs / 2.0)
        # Injectable so ONE class can arbitrate the legacy single HW-584
        # door (the default) AND, per relay_manager.py, N independent pieces
        # of factory relay hardware, each with its own instance talking to
        # its own IP/channel.
        self._unlock_fn = unlock_fn or door_relay.unlock
        self._lock_fn = lock_fn or door_relay.lock
        self._enabled_fn = enabled_fn or (lambda: door_relay.DOOR_ENABLED)
        self._lock = threading.Lock()
        self._requests: dict[str, float] = {}   # camera device_id -> last request ts
        self._unlocked = False
        self._last_pulse = 0.0
        self._thread: threading.Thread | None = None
        self._running = False

    # -- camera-facing API -------------------------------------------------

    def request_unlock(self, source: str) -> None:
        """'An authorized, zone-cleared person is in front of camera `source`.'

        Safe to call on every qualifying inference pass from every camera —
        the arbiter collapses them into one command stream.
        """
        if not self._enabled_fn():
            return
        now = time.time()
        fire = False
        with self._lock:
            self._requests[source] = now
            if not self._unlocked:
                self._unlocked = True
                self._last_pulse = now
                fire = True
        if fire:
            # Inline dispatch (not on the next tick) so the door starts opening
            # the moment recognition succeeds.
            self._dispatch(self._unlock_fn, relay_sec=self.hold_secs)

    def release(self, source: str) -> None:
        """Camera is no longer a reason to hold the door (stopping, mode switch)."""
        with self._lock:
            self._requests.pop(source, None)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run, name="relay-arbiter", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def force_lock(self) -> None:
        """Drop the door now and forget all requests (mode switch / shutdown)."""
        with self._lock:
            self._requests.clear()
            was_unlocked = self._unlocked
            self._unlocked = False
        if was_unlocked and self._enabled_fn():
            self._dispatch(self._lock_fn)

    # -- state -------------------------------------------------------------

    def is_unlocked(self) -> bool:
        with self._lock:
            return self._unlocked

    def status(self) -> dict:
        now = time.time()
        with self._lock:
            return {
                "unlocked":   self._unlocked,
                "hold_secs":  self.hold_secs,
                "requesters": sorted(
                    s for s, ts in self._requests.items() if now - ts <= self.hold_secs
                ),
            }

    # -- internals ---------------------------------------------------------

    def _dispatch(self, fn, **kwargs) -> None:
        """Never let a board round-trip run on a caller's thread — a camera's
        inference loop and this arbiter's tick both need to stay responsive."""
        threading.Thread(target=fn, kwargs=kwargs, daemon=True).start()

    def _run(self) -> None:
        while self._running:
            time.sleep(0.25)
            now = time.time()
            refresh = False
            relock = False
            with self._lock:
                if not self._unlocked:
                    continue
                active = any(now - ts <= self.hold_secs for ts in self._requests.values())
                if active:
                    if (now - self._last_pulse) >= self.refresh_secs:
                        self._last_pulse = now
                        refresh = True
                else:
                    self._unlocked = False
                    self._requests.clear()
                    relock = True
            if refresh:
                self._dispatch(self._unlock_fn, relay_sec=self.hold_secs)
            elif relock:
                self._dispatch(self._lock_fn)
