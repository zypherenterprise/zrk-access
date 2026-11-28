"""Idempotent ZK punch ingest → attendance + access_logs + live card."""
from __future__ import annotations

from typing import Optional

import database
from hrm import attendance, live_events, store
from hrm.timezone import iso_utc, parse_iso, to_local_date_string


def ingest_punches(device_id: int, rows: list[dict], device_sn: str = "") -> dict:
    inserted = 0
    skipped = 0
    recompute: set[tuple[int, str]] = set()
    device = store.get_device(device_id)
    zone_name = ""
    gate = device_sn or (device or {}).get("serial_number") or "ZKTeco"
    if device and device.get("zone_id"):
        import database as db
        conn = db._conn()
        try:
            z = conn.execute(
                "SELECT name FROM zones WHERE id = ?", (device["zone_id"],)
            ).fetchone()
            if z:
                zone_name = z["name"]
                gate = z["name"]
        finally:
            conn.close()

    for row in rows:
        pin = str(row.get("pin") or "").strip()
        dt = parse_iso(row.get("punchedAt") or row.get("punched_at"))
        if not pin or dt is None:
            skipped += 1
            continue
        emp = store.get_employee_by_pin(pin)
        punched_iso = iso_utc(dt)
        ok = store.insert_punch(
            device_id,
            pin,
            punched_iso,
            row.get("verifyMode") or row.get("verify_mode"),
            emp["id"] if emp else None,
        )
        if not ok:
            skipped += 1
            continue
        inserted += 1
        if emp:
            recompute.add((emp["id"], to_local_date_string(dt)))
            display = emp["safe_name"].replace("_", " ").title()
            database.log_access_event(
                name=display,
                authorized=True,
                confidence=1.0,
                gate=gate,
                access_status="authorized",
                zone_name=zone_name,
                employee_key=emp["safe_name"],
                source="zkteco",
            )
            live_events.publish({
                "source": "zkteco",
                "state": "authorized",
                "name": display,
                "safe_name": emp["safe_name"],
                "employee_code": emp["employee_code"],
                "zone": zone_name or gate,
                "method": _method_label(row.get("verifyMode") or row.get("verify_mode")),
                "punched_at": punched_iso,
                "photo_url": f"/api/faces/{emp['safe_name']}/photo",
            })
        else:
            database.log_access_event(
                name="Unknown",
                authorized=False,
                confidence=0.0,
                gate=gate,
                access_status="missing",
                zone_name=zone_name,
                employee_key="unknown",
                source="zkteco",
            )
            live_events.publish({
                "source": "zkteco",
                "state": "missing",
                "name": "Unknown",
                "safe_name": "",
                "employee_code": "",
                "zone": zone_name or gate,
                "method": _method_label(row.get("verifyMode") or row.get("verify_mode")),
                "punched_at": punched_iso,
                "photo_url": "",
            })
            database.create_alert(
                "zk_unknown_pin",
                "high",
                f"Unknown person punched at {gate}",
                gate,
            )

    for emp_id, date_str in recompute:
        attendance.recompute_attendance_record(emp_id, date_str)

    store.touch_device(device_sn or (device or {}).get("serial_number") or "")
    return {"inserted": inserted, "skipped": skipped}


def _method_label(verify_mode: Optional[str]) -> str:
    raw = str(verify_mode or "").strip().lower()
    # SpeedFace access-transaction event types (lab): 23 = fingerprint, 3 = face/verify open.
    # Classic ATTLOG status "1" is fingerprint; "15" on some firmwares is face — prefer face.
    if raw in ("1", "23", "fp", "fingerprint"):
        return "ZK fingerprint"
    if raw in ("3", "15", "face"):
        return "ZK face"
    if raw:
        return f"ZK verify {raw}"
    return "ZKTeco"
