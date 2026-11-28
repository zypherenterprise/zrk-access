"""In-memory ZK punch events for the kiosk identity card."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Optional

_LOCK = threading.Lock()
_EVENTS: deque[dict] = deque(maxlen=80)


def publish(event: dict) -> dict:
    row = {
        **event,
        "id": f"{time.time_ns()}",
        "ts": time.time(),
    }
    with _LOCK:
        _EVENTS.appendleft(row)
    return row


def recent(since: Optional[float] = None, limit: int = 12) -> list[dict]:
    cutoff = since if since is not None else (time.time() - 30)
    with _LOCK:
        out = [e for e in _EVENTS if e["ts"] >= cutoff]
    return out[:limit]
