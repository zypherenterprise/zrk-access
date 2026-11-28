"""Parse ZK punch text (ADMS ATTLOG + SpeedFace access transaction).

Stdlib only — no FastAPI. SpeedFace-V5L access events live in the Push
``transaction`` table (Time/PIN/Name/Event), not the classic ATTLOG.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from hrm.timezone import iso_utc, site_tzinfo

_PIN_TIME = re.compile(
    r"^(?P<pin>[^\t=]+)\t(?P<time>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})"
)
_TIME_PIN = re.compile(
    r"^(?P<time>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\t(?P<pin>[^\t]+)"
)
_KV = re.compile(r"(?P<k>[A-Za-z0-9_]+)=(?P<v>[^\t]+)")

# Door-sensor / power / TCP rows from the access log — not a person punch.
# Do NOT include 3 (verify open / face) or 23 (fingerprint verify) — those are user punches.
_SYSTEM_EVENT_CODES = frozenset({
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 18, 19, 20, 21, 22, 24, 25,
    26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
    100, 102, 200, 201, 202, 206, 220, 221, 222, 239, 240, 255,
})
_SYSTEM_EVENT_WORDS = (
    "power", "restart", "reboot", "connect", "disconnect", "tcp",
    "alarm", "tamper", "aux", "button",
)


def _parse_time(raw: str) -> datetime | None:
    s = (raw or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            ts = datetime.strptime(s, fmt)
        except ValueError:
            continue
        now = datetime.now()
        if 2020 <= ts.year <= 2036 and ts < now + timedelta(days=2):
            return ts
    return None


def is_user_punch(pin: str, event: str = "") -> bool:
    """Keep Verify-open / fingerprint rows; drop power/restart/TCP noise."""
    pin = (pin or "").strip()
    if not pin or pin in ("0", "00", "000") or pin.upper() in ("PIN", "PIN2", "USERID"):
        return False
    ev = (event or "").strip().lower()
    if ev in ("time", "event", "name", "status"):
        return False
    if any(word in ev for word in _SYSTEM_EVENT_WORDS):
        return False
    if ev.isdigit() and int(ev) in _SYSTEM_EVENT_CODES:
        return False
    return True


def _parse_zk_time_second(raw: str) -> datetime | None:
    """Acc Push ``time_second`` — ZK packed int (same codec as Pull attlog)."""
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    # Import locally to keep attlog free of zkproto socket deps at module load.
    from hrm.zkproto import decode_zk_time
    return decode_zk_time(n)


def _parse_log_line(line: str) -> dict | None:
    line = (line or "").strip()
    if not line or line.upper() in ("OK", "OK:"):
        return None
    # Acc querydata rows: "transaction index=…\tpin=…\ttime_second=…"
    for prefix in ("transaction ", "attlog ", "operlog "):
        if line.lower().startswith(prefix):
            line = line[len(prefix):].strip()
            break
    pin = ""
    when = None
    verify = ""
    event = ""
    kv = {m.group("k").upper(): m.group("v").strip() for m in _KV.finditer(line)}
    if kv:
        pin = str(kv.get("PIN") or kv.get("PIN2") or kv.get("USERID") or "").strip()
        when = _parse_time(str(kv.get("TIME") or kv.get("DATETIME") or ""))
        if when is None and kv.get("TIME_SECOND"):
            when = _parse_zk_time_second(kv["TIME_SECOND"])
        verify = str(
            kv.get("VERIFY") or kv.get("VERIFIED") or kv.get("STATUS") or ""
        ).strip()
        event = str(kv.get("EVENT") or kv.get("EVENTTYPE") or "").strip()
    parts = line.split("\t")
    if (not pin or when is None) and parts:
        m_time = _TIME_PIN.match(line)
        m_pin = _PIN_TIME.match(line)
        if m_time and (m_time.start() == 0):
            when = _parse_time(m_time.group("time"))
            pin = m_time.group("pin").strip()
            if len(parts) >= 4:
                event = parts[3].strip()
                verify = event
            elif len(parts) >= 3:
                event = parts[2].strip()
                verify = event
        elif m_pin:
            pin = m_pin.group("pin").strip()
            when = _parse_time(m_pin.group("time"))
            if len(parts) >= 4:
                verify = parts[3].strip()
                event = parts[2].strip() if parts[2].strip() else verify
            elif len(parts) >= 3:
                verify = parts[2].strip()
                event = verify
    if not pin or when is None:
        return None
    if pin.startswith("PIN="):
        pin = pin.split("=", 1)[-1].strip()
    return {"pin": pin, "when": when, "verify": verify, "event": event}


def _to_ingest(parsed: dict) -> dict:
    when = parsed["when"]
    # Device/ADMS lines are site wall clocks (no zone). Do not use compose TZ=UTC.
    if when.tzinfo is None:
        when = when.replace(tzinfo=site_tzinfo())
    return {
        "pin": parsed["pin"],
        "punchedAt": iso_utc(when),
        "verifyMode": parsed.get("verify") or parsed.get("event") or "",
        "event": parsed.get("event") or "",
    }


def parse_attlog_body(body: str) -> list[dict]:
    """Classic ADMS ATTLOG (PIN first). Same shape as before."""
    return parse_transaction_body(body, user_only=False)


def parse_transaction_body(body: str, user_only: bool = True) -> list[dict]:
    """Access transaction / ATTLOG text → ingest rows (pin, punchedAt, verifyMode)."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    rows: list[dict] = []
    for line in text.splitlines():
        parsed = _parse_log_line(line)
        if parsed is None:
            continue
        if user_only and not is_user_punch(parsed["pin"], parsed.get("event") or ""):
            continue
        rows.append(_to_ingest(parsed))
    return rows


def looks_like_text_log(raw: bytes) -> bool:
    if not raw:
        return False
    sample = raw[:400]
    if b"\t" not in sample and b"\n" not in sample:
        return False
    printable = sum(1 for b in sample if 32 <= b <= 126 or b in (9, 10, 13))
    return printable >= max(8, int(len(sample) * 0.75))


def parse_transaction_records(raw: bytes) -> list[dict]:
    """TCP-downloaded transaction blob → SDK rows with naive ``timestamp``."""
    if not raw:
        return []
    if not looks_like_text_log(raw):
        return []
    text = raw.decode("utf-8", errors="replace")
    out: list[dict] = []
    for line in text.splitlines():
        parsed = _parse_log_line(line)
        if parsed is None:
            continue
        if not is_user_punch(parsed["pin"], parsed.get("event") or ""):
            continue
        out.append({
            "pin": parsed["pin"],
            "timestamp": parsed["when"],
            "status": parsed.get("verify") or parsed.get("event") or "",
            "punch": 0,
            "event": parsed.get("event") or "",
            "source": "transaction",
        })
    return out
