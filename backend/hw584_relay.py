"""HW-584 ENC28J60 Ethernet I/O — stock firmware door driver.

The board is a 16-channel 5 V relay controller (STM8 + ENC28J60). Stock
firmware is always at 192.168.1.4; ``30000`` is a URL *path*, not a TCP
port (HTTP is port 80). Commands are HTTP GET:

    http://192.168.1.4/30000/01   relay 1 ON
    http://192.168.1.4/30000/00   relay 1 OFF
    http://192.168.1.4/30000/99   16-char ASCII bitmask (MSB = relay 1)

This firmware does **not** self-expire. ``unlock()`` latches ON; ``lock()``
is a real OFF. The RelayArbiter still owns the hold window (refresh = ON
again, idle = lock). Do not put a sleep-then-off inside ``unlock()`` —
that would slam the door mid-stand when the arbiter refreshes.

IP changes via command 41 often vanish after power-loss. Keep the board at
192.168.1.4 and add 192.168.1.3/24 on the school PC (see
``scripts/add-hw584-subnet.sh``).

Used by ``door_relay`` (legacy single site door) and ``relay_manager``
(per-gate rows in the ``relays`` table).
"""
from __future__ import annotations

import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HOST      = os.getenv("HW584_HOST", "192.168.1.4").strip() or "192.168.1.4"
PATH_PORT = os.getenv("HW584_PATH_PORT", "30000").strip() or "30000"
HTTP_PORT = int(os.getenv("HW584_HTTP_PORT", "80"))
CHANNEL   = max(1, min(16, int(os.getenv("HW584_RELAY", "1"))))
TIMEOUT   = float(os.getenv("HW584_TIMEOUT", "1.5"))

_stats_lock = threading.Lock()
_last_ok: bool | None = None
_last_error: str = ""
_last_ts: float = 0.0
_last_bits: str = ""
_consecutive_failures: int = 0


def channel_code(channel: int, on: bool) -> str:
    """Stock firmware: channel N uses codes (N-1)*2 (OFF) and (N-1)*2+1 (ON)."""
    ch = int(channel)
    if ch < 1 or ch > 16:
        raise ValueError(f"channel must be 1..16, got {ch}")
    base = (ch - 1) * 2
    return f"{base + (1 if on else 0):02d}"


def command_url(
    code: str,
    *,
    host: str = HOST,
    path_port: str = PATH_PORT,
    http_port: int = HTTP_PORT,
) -> str:
    port = int(http_port)
    base = f"http://{host}" if port == 80 else f"http://{host}:{port}"
    return f"{base}/{path_port}/{code}"


def parse_bits(raw: str) -> str:
    m = re.search(r"[01]{16}", raw or "")
    return m.group(0) if m else ""


def _record(ok: bool, err: str = "", bits: str = "") -> None:
    global _last_ok, _last_error, _last_ts, _last_bits, _consecutive_failures
    with _stats_lock:
        _last_ok = ok
        _last_ts = time.time()
        if ok:
            _last_error = ""
            _consecutive_failures = 0
            if bits:
                _last_bits = bits
        else:
            _last_error = err
            _consecutive_failures += 1


def send(code: str, **kw) -> str:
    """HTTP GET one command. Retries once on timeout/connection error."""
    url = command_url(code, **{k: kw[k] for k in ("host", "path_port", "http_port") if k in kw})
    timeout = float(kw.get("timeout", TIMEOUT))
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = Request(url, method="GET")
            with urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("ascii", errors="ignore")
            _record(True, bits=parse_bits(body) if code == "99" else "")
            return body
        except HTTPError as exc:
            _record(False, str(exc))
            raise
        except (URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt == 0:
                continue
            _record(False, str(exc))
            raise
    assert last_exc is not None
    raise last_exc


def relay_on(channel: int = CHANNEL, **kw) -> str:
    return send(channel_code(channel, True), **kw)


def relay_off(channel: int = CHANNEL, **kw) -> str:
    return send(channel_code(channel, False), **kw)


def read_status(**kw) -> str:
    return parse_bits(send("99", **kw))


def unlock(channel: int = CHANNEL, **kw) -> bool:
    """Latch the configured relay ON. The arbiter calls lock() to drop it."""
    url = command_url(
        channel_code(channel, True),
        host=kw.get("host", HOST),
        path_port=kw.get("path_port", PATH_PORT),
        http_port=kw.get("http_port", HTTP_PORT),
    )
    try:
        relay_on(channel, **kw)
        print(f"[HW584] UNLOCK {url}")
        return True
    except Exception as exc:
        print(f"[HW584] unlock failed: {exc}")
        return False


def lock(channel: int = CHANNEL, **kw) -> bool:
    """Real OFF."""
    url = command_url(
        channel_code(channel, False),
        host=kw.get("host", HOST),
        path_port=kw.get("path_port", PATH_PORT),
        http_port=kw.get("http_port", HTTP_PORT),
    )
    try:
        relay_off(channel, **kw)
        print(f"[HW584] LOCK {url}")
        return True
    except Exception as exc:
        print(f"[HW584] lock failed: {exc}")
        return False


def status() -> dict:
    with _stats_lock:
        last_ok, last_error, last_ts, bits, fails = (
            _last_ok, _last_error, _last_ts, _last_bits, _consecutive_failures,
        )
    on_cmd = channel_code(CHANNEL, True)
    off_cmd = channel_code(CHANNEL, False)
    return {
        "backend":                    "hw584",
        "enabled":                    True,
        "host":                       HOST,
        "hw584_host":                 HOST,
        "hw584_path_port":            PATH_PORT,
        "hw584_http_port":            HTTP_PORT,
        "hw584_relay":                CHANNEL,
        "hw584_bits":                 bits,
        "cmd_on":                     f"GET /{PATH_PORT}/{on_cmd}",
        "cmd_off":                    f"GET /{PATH_PORT}/{off_cmd}",
        "unlock_command":             command_url(on_cmd),
        "lock_command":               command_url(off_cmd),
        "http_timeout":               TIMEOUT,
        "local_last_ok":              last_ok,
        "local_last_error":           last_error,
        "local_last_ago":             round(time.time() - last_ts, 1) if last_ts else None,
        "local_consecutive_failures": fails,
    }
