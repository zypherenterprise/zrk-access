"""Daily attendance classification and relay access-hour checks."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from hrm import store
from hrm.timezone import (
    compare_hhmm,
    iso_utc,
    local_day_bounds,
    parse_iso,
    to_local_date_string,
    to_local_time_string,
)


def _mins(hhmm: str) -> int:
    h, m = [int(x) for x in hhmm.split(":")[:2]]
    return h * 60 + m


def _in_span(t: int, start: int, end: int) -> bool:
    """True when t is in [start, end) on a 24h clock (wraps if start > end)."""
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def classify_punch(time_hhmm: str, shift: dict) -> str:
    """Map a local HH:mm to in / out / outside using one shift's windows.

    IN is the bounded arrival window [in_start, in_end) so Morning and Afternoon
    do not both claim every early-morning punch. OUT is [out_start, in_start)
    wrapping past midnight — leave-time until the next cycle's arrive window.
    """
    t = _mins(time_hhmm)
    in_s = _mins(shift["in_window_start"])
    in_e = _mins(shift["in_window_end"])
    out_s = _mins(shift["out_window_start"])
    if _in_span(t, in_s, in_e):
        return "in"
    if out_s != in_s and _in_span(t, out_s, in_s):
        return "out"
    return "outside"


def pick_shift_for_time(time_hhmm: str, shifts: list[dict]) -> dict:
    """Best shift for a single clock time (prefer IN match, then OUT)."""
    if not shifts:
        return {"name": "Day", "in_window_start": "09:00", "in_window_end": "14:00", "out_window_start": "14:00"}
    scored: list[tuple[int, dict]] = []
    for s in shifts:
        kind = classify_punch(time_hhmm, s)
        score = 2 if kind == "in" else (1 if kind == "out" else 0)
        scored.append((score, s))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1] if scored[0][0] > 0 else shifts[0]


def pick_shift_for_punches(punch_hhmms: list[str], shifts: list[dict]) -> dict:
    """Shift that best explains a day's punches (most non-outside, prefer IN)."""
    if not shifts:
        return {"in_window_start": "09:00", "in_window_end": "14:00", "out_window_start": "14:00"}
    if not punch_hhmms:
        return shifts[0]
    best = shifts[0]
    best_score = -1
    for s in shifts:
        score = 0
        for h in punch_hhmms:
            kind = classify_punch(h, s)
            if kind == "in":
                score += 3
            elif kind == "out":
                score += 1
        if score > best_score:
            best, best_score = s, score
    return best


def within_access_hours(
    zone_name: str = "",
    when: Optional[datetime] = None,
    zone_id: Optional[int] = None,
) -> bool:
    """True when a camera_relay door may unlock (any shift IN or OUT window)."""
    if zone_id:
        shifts = store.list_shifts_for_zone(int(zone_id))
    else:
        shifts = store.list_shifts_for_zone_name(zone_name or "")
    now = when or datetime.now(timezone.utc)
    hhmm = to_local_time_string(now)
    return any(classify_punch(hhmm, s) in ("in", "out") for s in shifts)


def recompute_attendance_record(employee_id: int, date_str: str) -> None:
    """Build one day row from shift-window punches (Zypher §3.5).

    With multiple shifts per location, the day is scored against the shift that
    best matches the punches (Morning vs Afternoon vs Night).

    - Earliest punch in the chosen shift's IN window → check-in
    - Latest punch in that shift's OUT window → check-out
    - ABSENT / INCOMPLETE / PRESENT / LATE
      INCOMPLETE = check-out with no check-in only.
      Check-in without check-out (day still open) → PRESENT or LATE.
    """
    emp = store.get_employee(employee_id)
    if not emp or emp.get("deleted_at"):
        return
    zids = store.employee_zone_ids(emp["safe_name"])
    shifts = store.list_shifts_for_zone(zids[0] if zids else None)
    start, end = local_day_bounds(date_str)
    punches = store.punches_for_employee_day(employee_id, iso_utc(start), iso_utc(end))

    punch_times: list[tuple[datetime, str]] = []
    for p in punches:
        dt = parse_iso(p["punched_at"])
        if dt is None:
            continue
        punch_times.append((dt, to_local_time_string(dt)))

    shift = pick_shift_for_punches([h for _, h in punch_times], shifts)

    in_candidates: list[datetime] = []
    out_candidates: list[datetime] = []
    for dt, hhmm in punch_times:
        kind = classify_punch(hhmm, shift)
        if kind == "in":
            in_candidates.append(dt)
        elif kind == "out":
            out_candidates.append(dt)

    in_candidates.sort()
    out_candidates.sort()
    check_in_dt = in_candidates[0] if in_candidates else None
    check_out_dt = out_candidates[-1] if out_candidates else None
    check_in = iso_utc(check_in_dt) if check_in_dt else None
    check_out = iso_utc(check_out_dt) if check_out_dt else None

    if not check_in and not check_out:
        status = "ABSENT"
    elif check_out and not check_in:
        status = "INCOMPLETE"
    else:
        in_time = to_local_time_string(check_in_dt)  # type: ignore[arg-type]
        status = "PRESENT" if compare_hhmm(in_time, shift["in_window_start"]) <= 0 else "LATE"

    store.upsert_attendance_record(employee_id, date_str, check_in, check_out, status)


def recompute_for_punch(employee_id: int, punched_at: datetime) -> None:
    recompute_attendance_record(employee_id, to_local_date_string(punched_at))


def ensure_absent_records(zone_id: int, date_str: str) -> None:
    shifts = store.list_shifts_for_zone(zone_id)
    now = datetime.now(timezone.utc)
    today = to_local_date_string(now)
    now_hhmm = to_local_time_string(now)
    t = _mins(now_hhmm)
    same_day = [
        s for s in shifts
        if _mins(s["in_window_start"]) <= _mins(s["in_window_end"])
    ]
    overnight = [
        s for s in shifts
        if _mins(s["in_window_start"]) > _mins(s["in_window_end"])
    ]
    past_same = True
    if same_day:
        past_same = t >= max(_mins(s["in_window_end"]) for s in same_day)
    # Overnight IN still open → wait (night crew still checking in).
    overnight_open = any(
        _in_span(t, _mins(s["in_window_start"]), _mins(s["in_window_end"]))
        for s in overnight
    )
    is_past = date_str < today
    is_today_closed = date_str == today and past_same and not overnight_open
    if not is_past and not is_today_closed:
        return
    rows = store.list_attendance_for_zone(zone_id, date_str)
    for row in rows:
        if row["status"] == "ABSENT" and not row.get("check_in_at"):
            store.upsert_attendance_record(row["employee_id"], date_str, None, None, "ABSENT")
