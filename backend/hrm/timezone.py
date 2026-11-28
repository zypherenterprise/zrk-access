"""Site-local calendar helpers for HRM attendance (TZ env, not hard-coded)."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore


# Pakistan Standard Time, no DST. Do not use os.environ TZ — compose pins
# TZ=UTC for log timestamps, which is what stored 22:00 as 22:00Z (03:00 AM).
_PKT = timezone(timedelta(hours=5))


def site_tzinfo():
    """SpeedFace / attendance wall clock. Always PKT unless VISION_HRM_TZ is set."""
    name = (os.environ.get("VISION_HRM_TZ") or "").strip()
    if name and name.upper() not in ("UTC", "ETC/UTC", "GMT", "ETC/GMT"):
        if ZoneInfo is not None:
            try:
                return ZoneInfo(name)
            except Exception:
                pass
        if name in ("Asia/Karachi", "PKT"):
            return _PKT
    return _PKT


def site_now_naive() -> datetime:
    """Site wall clock with tzinfo stripped — what SpeedFace stores."""
    return datetime.now(site_tzinfo()).replace(tzinfo=None)


def to_local_date_string(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(site_tzinfo())
    return local.strftime("%Y-%m-%d")


def to_local_time_string(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(site_tzinfo())
    return local.strftime("%H:%M")


def compare_hhmm(a: str, b: str) -> int:
    ah, am = [int(x) for x in a.split(":")[:2]]
    bh, bm = [int(x) for x in b.split(":")[:2]]
    return ah * 60 + am - (bh * 60 + bm)


def local_day_bounds(date_str: str) -> tuple[datetime, datetime]:
    """UTC instants covering a local calendar day YYYY-MM-DD."""
    tz = site_tzinfo()
    y, m, d = [int(x) for x in date_str.split("-")]
    start_local = datetime(y, m, d, 0, 0, 0, tzinfo=tz)
    end_local = datetime(y, m, d, 23, 59, 59, 999000, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def parse_iso(raw) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, (int, float)):
        dt = datetime.fromtimestamp(float(raw) / (1000 if raw > 1e12 else 1), tz=timezone.utc)
    else:
        s = str(raw).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
