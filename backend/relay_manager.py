"""Multi-relay hardware — many gates, many HW-584 boards, one arbiter each.

The original door stack (`door_relay.py` + `relay_arbiter.py`) assumes exactly
ONE relay for the whole site: every camera votes on the same door. A factory
with many gates needs the opposite shape — each gate has its OWN HW-584 board
(at its own LAN IP / channel), and a camera assigned to gate 3 must never fire
the relay wired to gate 7's door.

Rather than rewrite `relay_arbiter.RelayArbiter` (many-cameras-one-door, the
race/refresh/hold logic that already works and is documented there), this
module runs ONE INSTANCE OF IT PER RELAY ROW — many-cameras-one-door,
multiplied across doors. `RelayArbiter` was made to accept injected
unlock/lock/enabled callables for exactly this reuse; the legacy single-door
singleton in `main.py` keeps using its own defaults (door_relay.unlock/lock,
DOOR_ENABLED) completely unchanged.

Each relay row (`database.relays`) is plain LAN HTTP to an HW-584 board —
`hw584_relay.py`'s send()/unlock()/lock() already accept host/path_port/
http_port/channel as per-call overrides, so no new HTTP code is needed.
"""
from __future__ import annotations

import threading
import time

import database
import hw584_relay
from relay_arbiter import RelayArbiter

DEFAULT_TIMEOUT = 1.5


def _timeout(row: dict) -> float:
    try:
        return float(row.get("timeout_secs") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT


def _hw584_kwargs(row: dict) -> dict:
    return dict(
        host=(row.get("host") or "").strip(),
        path_port=str(row.get("path_port") or "30000"),
        http_port=int(row.get("port") or 80),
        timeout=_timeout(row),
    )


def _fire_hw584(row: dict, on: bool) -> bool:
    kw = _hw584_kwargs(row)
    if not kw["host"]:
        return False
    channel = max(1, min(16, int(row.get("channel") or 1)))
    try:
        return hw584_relay.unlock(channel, **kw) if on else hw584_relay.lock(channel, **kw)
    except Exception as exc:
        print(f"[Relay:{row.get('id')}] HW-584 command failed: {exc}")
        return False


def _dispatch_unlock(relay_id: int, _relay_sec: float = 0) -> bool:
    row = database.get_relay(relay_id)
    if not row:
        return False
    return _fire_hw584(row, True)


def _dispatch_lock(relay_id: int) -> bool:
    row = database.get_relay(relay_id)
    if not row:
        return False
    return _fire_hw584(row, False)


def _is_enabled(relay_id: int) -> bool:
    row = database.get_relay(relay_id)
    return bool(row and row.get("enabled", 1))


class RelayHardwareManager:
    """Lazily creates and caches one `RelayArbiter` per relay_id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._arbiters: dict[int, RelayArbiter] = {}

    def _arbiter_for(self, relay_id: int) -> RelayArbiter | None:
        row = database.get_relay(relay_id)
        if not row:
            return None
        hold = float(row.get("hold_secs") or 5.0)
        with self._lock:
            arb = self._arbiters.get(relay_id)
            if arb is None:
                arb = RelayArbiter(
                    hold_secs=hold,
                    unlock_fn=lambda relay_sec=0, _rid=relay_id: _dispatch_unlock(_rid, relay_sec),
                    lock_fn=lambda _rid=relay_id: _dispatch_lock(_rid),
                    enabled_fn=lambda _rid=relay_id: _is_enabled(_rid),
                )
                arb.start()
                self._arbiters[relay_id] = arb
            elif abs(arb.hold_secs - hold) > 1e-6:
                # Hold duration was edited on the Hardware tab — pick it up
                # without needing a backend restart or camera-worker restart.
                arb.hold_secs = hold
                arb.refresh_secs = max(1.0, hold / 2.0)
            return arb

    def request_unlock(self, relay_id: int, source: str) -> None:
        arb = self._arbiter_for(relay_id)
        if arb is not None:
            arb.request_unlock(source)

    def release(self, relay_id: int, source: str) -> None:
        with self._lock:
            arb = self._arbiters.get(relay_id)
        if arb is not None:
            arb.release(source)

    def is_unlocked(self, relay_id: int) -> bool:
        with self._lock:
            arb = self._arbiters.get(relay_id)
        return bool(arb and arb.is_unlocked())

    def status(self, relay_id: int) -> dict | None:
        with self._lock:
            arb = self._arbiters.get(relay_id)
        return arb.status() if arb is not None else None

    def force_lock(self, relay_id: int) -> None:
        with self._lock:
            arb = self._arbiters.get(relay_id)
        if arb is not None:
            arb.force_lock()


manager = RelayHardwareManager()


def test_relay(row: dict) -> tuple[bool, str]:
    """Connectivity probe — used both pre-save (`POST /api/relays/probe`) and
    post-save (`POST /api/relays/{id}/test`). Deliberately non-destructive:
    only reads the HW-584 status page (no relay motion).
    """
    host = (row.get("host") or "").strip()
    if not host:
        return False, "No IP address given"
    t0 = time.time()
    try:
        bits = hw584_relay.read_status(**_hw584_kwargs(row))
        if bits:
            return True, f"Board answered in {time.time() - t0:.2f}s (status {bits})"
        return False, "Board answered but the status page could not be parsed"
    except Exception as exc:
        msg = str(exc)
        if "timed out" in msg.lower() or "timeout" in msg.lower():
            return False, (
                f"No response within {_timeout(row):.1f}s (timed out). Check that this "
                f"backend's host has a route to {host} (see scripts/add-hw584-subnet.sh — "
                f"the board's subnet must be added on the machine running the backend, not "
                f"just the machine you tested curl/ping from), that the board is powered, "
                f"and that nothing else is hammering it at the same time."
            )
        return False, msg
