from __future__ import annotations
"""
Vision mode — face recognition OR fire/smoke detection, never both
═══════════════════════════════════════════════════════════════════════════════

The system does one job at a time. A camera either runs the face pipeline (and
gates the door) or the fire pipeline (and raises alerts) — switching is an
operator decision, persisted in system_settings so it survives a restart.

Everything downstream is unchanged: fire events write to `access_logs` with the
same helper, the same clip recorder, and the same alert path as face events.
Only the detector differs.

Reads are cached for MODE_CACHE_TTL because `_inference_loop` would otherwise
hit SQLite several times a second for a value that changes maybe twice a day.
The TTL is short enough that a toggle in the UI takes visible effect almost
immediately.
"""

import threading
import time

from backend import database

MODE_FACE = "face"
MODE_FIRE = "fire"
VALID_MODES = (MODE_FACE, MODE_FIRE)

SETTING_KEY = "vision_mode"
MODE_CACHE_TTL = 2.0   # seconds

_lock = threading.Lock()
_cached: tuple[str, float] = ("", 0.0)   # (mode, read_at)


def get_mode(force: bool = False) -> str:
    """Current mode, cached. Falls back to face mode on any read failure —
    the door must keep working even if the settings table is unavailable."""
    global _cached
    now = time.time()
    with _lock:
        mode, read_at = _cached
        if not force and mode and (now - read_at) < MODE_CACHE_TTL:
            return mode

    try:
        raw = (database.get_setting(SETTING_KEY) or "").strip().lower()
    except Exception:
        raw = ""
    mode = raw if raw in VALID_MODES else MODE_FACE

    with _lock:
        _cached = (mode, now)
    return mode


def set_mode(mode: str) -> str:
    """Persist the mode and invalidate the cache. Returns the stored value."""
    mode = (mode or "").strip().lower()
    if mode not in VALID_MODES:
        raise ValueError(f"invalid mode {mode!r}; expected one of {VALID_MODES}")

    database.set_setting(SETTING_KEY, mode)
    global _cached
    with _lock:
        _cached = (mode, time.time())
    return mode


def is_fire_mode() -> bool:
    return get_mode() == MODE_FIRE
