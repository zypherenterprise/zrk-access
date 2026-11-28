"""SpeedFace Acc access hours (Time Periods) — managed from the app.

Attendance ``hrm_shift_windows`` only classifies Present/Late/Absent.
Door unlock is gated by the reader's own Time Period table. This module
builds Acc ``DATA UPDATE timezone`` / ``userauthorize`` Push commands
(and a classic TCP CMD_TZ fallback) so operators never open the device menu.

Acc period packing (Pull SDK / plcommpro)::

    period = (start_hhmm << 16) | end_hhmm   # hhmm = hour*100 + minute
    entire day → 2359  (= 00:00–23:59), extra segments 0
"""
from __future__ import annotations

import re
from struct import pack
from typing import Any

_HHMM = re.compile(r"^\d{2}:\d{2}$")
_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_DAY_LABEL = {
    "sun": "Sun", "mon": "Mon", "tue": "Tue", "wed": "Wed",
    "thu": "Thu", "fri": "Fri", "sat": "Sat",
}

# Acc unlock bit for physical door 1 (SpeedFace single-door).
_DOOR1 = 1


def always_open_days() -> dict[str, list[str]]:
    return {d: ["00:00", "23:59"] for d in _DAYS}


def validate_days(days: dict[str, Any] | None, *, always_open: bool) -> dict[str, list[str]]:
    if always_open:
        return always_open_days()
    if not isinstance(days, dict):
        raise ValueError("days must be an object with sun..sat windows")
    out: dict[str, list[str]] = {}
    for key in _DAYS:
        raw = days.get(key)
        if raw is None or raw == "" or raw is False:
            # Closed that day — Acc: start > end.
            out[key] = ["01:00", "00:00"]
            continue
        if isinstance(raw, dict):
            start, end = raw.get("start"), raw.get("end")
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            start, end = raw[0], raw[1]
        else:
            raise ValueError(f"Invalid window for {key}")
        start, end = str(start).strip(), str(end).strip()
        if not _HHMM.match(start) or not _HHMM.match(end):
            raise ValueError(f"{key} times must be HH:mm")
        out[key] = [start, end]
    return out


def pack_period(start_hhmm: str, end_hhmm: str) -> int:
    sh, sm = (int(x) for x in start_hhmm.split(":"))
    eh, em = (int(x) for x in end_hhmm.split(":"))
    return ((sh * 100 + sm) << 16) | (eh * 100 + em)


def timezone_push_command(tz_id: int, days: dict[str, list[str]]) -> str:
    """Acc ADMS: DATA UPDATE timezone … (one Time Period definition)."""
    fields = [f"TimezoneId={int(tz_id)}"]
    for key in _DAYS:
        start, end = days[key]
        t1 = pack_period(start, end)
        label = _DAY_LABEL[key]
        fields.append(f"{label}Time1={t1}")
        fields.append(f"{label}Time2=0")
        fields.append(f"{label}Time3=0")
    # Holidays: leave open so a holiday calendar does not silently deny.
    for h in (1, 2, 3):
        fields.append(f"Hol{h}Time1=2359")
        fields.append(f"Hol{h}Time2=0")
        fields.append(f"Hol{h}Time3=0")
    return "DATA UPDATE timezone " + "\t".join(fields)


def userauthorize_push_command(pin: str, tz_id: int, door_bits: int = _DOOR1) -> str:
    pin = str(pin).strip()
    return (
        f"DATA UPDATE userauthorize Pin={pin}"
        f"\tAuthorizeTimezoneId={int(tz_id)}"
        f"\tAuthorizeDoorId={int(door_bits)}"
    )


def classic_tz_payload(tz_id: int, days: dict[str, list[str]]) -> bytes:
    """CMD_TZ_WRQ body: 4-byte index + 7× Acc-packed day periods (Sun…Sat)."""
    body = pack("<I", int(tz_id))
    for key in _DAYS:
        start, end = days[key]
        body += pack("<I", pack_period(start, end))
    return body


def explain_days(days: dict[str, list[str]], *, always_open: bool) -> str:
    if always_open:
        return "Door unlock allowed every day, all day (00:00–23:59)."
    bits = []
    for key in _DAYS:
        start, end = days[key]
        if start > end:
            continue
        bits.append(f"{_DAY_LABEL[key]} {start}–{end}")
    if not bits:
        return "No open days configured (door stays locked)."
    return "Door unlock: " + ", ".join(bits) + "."
