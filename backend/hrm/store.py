"""PostgreSQL CRUD for HRM tables. Identity remains on disk; these rows are metadata."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import database
from database import _conn, _now
from db.conn import IntegrityError

from hrm.timezone import parse_iso


def _row(r) -> dict:
    return dict(r) if r is not None else {}


# ── PIN / employee ───────────────────────────────────────────────────────────

def allocate_next_device_pin() -> str:
    conn = _conn()
    try:
        rows = conn.execute("SELECT device_pin FROM hrm_employees").fetchall()
        max_n = 0
        for r in rows:
            try:
                n = int(str(r["device_pin"]).strip())
            except (TypeError, ValueError):
                continue
            if n > max_n:
                max_n = n
        return str(max_n + 1)
    finally:
        conn.close()


def _next_employee_code(pin: str) -> str:
    return f"EMP-{pin.zfill(4)}"


def _reader_safe_name(display: str, pin: str) -> str:
    raw = re.sub(r"[^a-z0-9]+", "_", (display or "").strip().lower()).strip("_")
    base = (raw[:40] or f"reader_{pin}")
    return base


def import_reader_user(pin: str, display_name: str, zone_id: Optional[int] = None) -> str:
    """Copy one reader user into the app. An existing PIN is left unchanged.

    Returns ``created`` or ``kept``. The app stays the source of truth:
    this never overwrites a person who is already registered.
    """
    pin = (pin or "").strip()
    if not pin:
        raise ValueError("PIN required")
    existing = get_employee_by_pin(pin)
    if existing is None:
        want = pin_key(pin)
        conn = _conn()
        try:
            for row in conn.execute("SELECT * FROM hrm_employees").fetchall():
                if pin_key(str(row["device_pin"] or "")) == want:
                    existing = _row(row)
                    break
        finally:
            conn.close()
    if existing and not existing.get("deleted_at"):
        return "kept"
    safe = _reader_safe_name(display_name, pin)
    conn = _conn()
    try:
        taken = conn.execute(
            "SELECT device_pin FROM hrm_employees WHERE safe_name = ?", (safe,)
        ).fetchone()
        if taken and pin_key(str(taken["device_pin"] or "")) != pin_key(pin):
            safe = f"{safe}_{pin_key(pin)}"[:48]
        code = _next_employee_code(pin)
        base = code
        n = 1
        while conn.execute(
            "SELECT 1 FROM hrm_employees WHERE employee_code = ?", (code,)
        ).fetchone():
            n += 1
            code = f"{base}-{n}"
        now = _now()
        with conn:
            if existing and existing.get("deleted_at"):
                conn.execute(
                    "UPDATE hrm_employees SET deleted_at = NULL, status = 'ACTIVE',"
                    " updated_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
                safe = existing["safe_name"]
            else:
                conn.execute(
                    "INSERT INTO hrm_employees"
                    " (safe_name, employee_code, device_pin, status, created_at, updated_at)"
                    " VALUES (?, ?, ?, 'ACTIVE', ?, ?)",
                    (safe, code, pin, now, now),
                )
    finally:
        conn.close()
    if zone_id:
        zones = database.get_employee_zones(safe)
        if not zones:
            database.set_employee_zones(safe, [int(zone_id)])
    return "created"


def ensure_employee(safe_name: str, employee_code: Optional[str] = None) -> dict:
    """Create or revive the HRM row for an enrolled person. PIN is stable."""
    safe_name = (safe_name or "").strip()
    if not safe_name:
        raise ValueError("safe_name required")
    conn = _conn()
    try:
        existing = conn.execute(
            "SELECT * FROM hrm_employees WHERE safe_name = ?", (safe_name,)
        ).fetchone()
        now = _now()
        if existing:
            if existing["deleted_at"]:
                with conn:
                    conn.execute(
                        "UPDATE hrm_employees SET deleted_at = NULL, status = 'ACTIVE',"
                        " updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                existing = conn.execute(
                    "SELECT * FROM hrm_employees WHERE id = ?", (existing["id"],)
                ).fetchone()
            return _row(existing)
        pin = allocate_next_device_pin()
        code = (employee_code or "").strip() or _next_employee_code(pin)
        # Unique collisions on code: suffix until free.
        base = code
        n = 1
        while conn.execute(
            "SELECT 1 FROM hrm_employees WHERE employee_code = ?", (code,)
        ).fetchone():
            n += 1
            code = f"{base}-{n}"
        with conn:
            cur = conn.execute(
                "INSERT INTO hrm_employees"
                " (safe_name, employee_code, device_pin, status, created_at, updated_at)"
                " VALUES (?, ?, ?, 'ACTIVE', ?, ?)",
                (safe_name, code, pin, now, now),
            )
            eid = cur.lastrowid
        return _row(conn.execute("SELECT * FROM hrm_employees WHERE id = ?", (eid,)).fetchone())
    finally:
        conn.close()


def backfill_from_enrolled(names: list[str]) -> int:
    created = 0
    for name in names:
        before = get_employee_by_name(name)
        row = ensure_employee(name)
        if before is None and row:
            created += 1
    return created


def get_employee_by_name(safe_name: str) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute(
            "SELECT * FROM hrm_employees WHERE safe_name = ?", (safe_name,)
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def pin_key(pin: str) -> str:
    """Match key so '1', '01' and '001' are the same PIN."""
    s = (pin or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return str(int(s))
    return s


def get_employee_by_pin(pin: str) -> Optional[dict]:
    pin = (pin or "").strip()
    if not pin:
        return None
    conn = _conn()
    try:
        r = conn.execute(
            "SELECT * FROM hrm_employees WHERE device_pin = ? AND deleted_at IS NULL",
            (pin,),
        ).fetchone()
        if r:
            return _row(r)
        want = pin_key(pin)
        if not want or want == pin:
            return None
        for row in conn.execute(
            "SELECT * FROM hrm_employees WHERE deleted_at IS NULL"
        ).fetchall():
            if pin_key(str(row["device_pin"] or "")) == want:
                return _row(row)
        return None
    finally:
        conn.close()


def get_employee(emp_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM hrm_employees WHERE id = ?", (emp_id,)).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def list_hrm_employees(include_deleted: bool = False) -> list[dict]:
    conn = _conn()
    try:
        sql = "SELECT * FROM hrm_employees"
        if not include_deleted:
            sql += " WHERE deleted_at IS NULL"
        sql += " ORDER BY safe_name"
        return [_row(r) for r in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def update_employee(safe_name: str, **kwargs) -> Optional[dict]:
    allowed = {"employee_code", "status"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if "status" in updates:
        st = str(updates["status"]).upper()
        updates["status"] = "INACTIVE" if st == "INACTIVE" else "ACTIVE"
    if "employee_code" in updates:
        updates["employee_code"] = str(updates["employee_code"]).strip()
        if not updates["employee_code"]:
            updates.pop("employee_code")
    if not updates:
        return get_employee_by_name(safe_name)
    updates["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE hrm_employees SET {set_clause} WHERE safe_name = ?",
                list(updates.values()) + [safe_name],
            )
        return get_employee_by_name(safe_name)
    finally:
        conn.close()


def soft_delete_employee(safe_name: str) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_employees SET deleted_at = ?, status = 'INACTIVE', updated_at = ?"
                " WHERE safe_name = ?",
                (_now(), _now(), safe_name),
            )
    finally:
        conn.close()


_FP_STAMP_KEYS = ("fp_version", "source", "quality", "enrolled_at", "enrolled_on")


def parse_fingerprint_template(raw: Optional[str]) -> list[dict]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            out = []
            for x in parsed:
                if isinstance(x, dict) and "tmp" in x:
                    rec = {"fid": int(x.get("fid") or 0), "tmp": str(x["tmp"])}
                    for k in _FP_STAMP_KEYS:
                        if x.get(k) is not None and x.get(k) != "":
                            rec[k] = x[k]
                    out.append(rec)
            return out
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    return [{"fid": 0, "tmp": raw}]


def parse_face_template(raw: Optional[str]) -> list[dict]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            out = []
            for x in parsed:
                if isinstance(x, dict) and "tmp" in x:
                    rec = {
                        "faceId": int(x.get("faceId") or x.get("face_id") or 0),
                        "tmp": str(x["tmp"]),
                    }
                    # SpeedFace visible-light (Type=9) stamps — never push these via CMD 150/151.
                    for k in ("type", "majorver", "minorver", "format", "source", "enrolled_on"):
                        if x.get(k) is not None and x.get(k) != "":
                            rec[k] = x[k]
                    out.append(rec)
            return out
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    return [{"faceId": 0, "tmp": raw}]


def store_fingerprint(pin: str, fid: int, tmp: str) -> bool:
    emp = get_employee_by_pin(pin)
    if not emp:
        return False
    return add_fingerprint(emp["safe_name"], fid, tmp, source="harvest")


def add_fingerprint(
    safe_name: str,
    fid: int,
    tmp: str,
    *,
    fp_version: Optional[str] = None,
    source: str = "reader_remote",
    quality: Optional[int] = None,
    enrolled_on: Optional[str] = None,
) -> bool:
    emp = get_employee_by_name(safe_name)
    if not emp:
        return False
    fid = int(fid)
    existing = [t for t in parse_fingerprint_template(emp.get("fingerprint_template")) if t["fid"] != fid]
    rec: dict = {"fid": fid, "tmp": tmp, "source": source or "reader_remote", "enrolled_at": _now()}
    if fp_version:
        rec["fp_version"] = str(fp_version)
    if quality is not None:
        rec["quality"] = int(quality)
    if enrolled_on:
        rec["enrolled_on"] = str(enrolled_on)
    existing.append(rec)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_employees SET fingerprint_enrolled = 1, fingerprint_template = ?,"
                " updated_at = ? WHERE id = ?",
                (json.dumps(existing), _now(), emp["id"]),
            )
        return True
    finally:
        conn.close()


def remove_fingerprint(safe_name: str, fid: int) -> bool:
    emp = get_employee_by_name(safe_name)
    if not emp:
        return False
    existing = parse_fingerprint_template(emp.get("fingerprint_template"))
    kept = [t for t in existing if int(t.get("fid") or 0) != int(fid)]
    if len(kept) == len(existing):
        return False
    enrolled = 1 if kept else 0
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_employees SET fingerprint_enrolled = ?, fingerprint_template = ?,"
                " updated_at = ? WHERE id = ?",
                (enrolled, json.dumps(kept) if kept else None, _now(), emp["id"]),
            )
        return True
    finally:
        conn.close()


def list_fingerprints(safe_name: str, *, include_tmp: bool = False) -> list[dict]:
    emp = get_employee_by_name(safe_name)
    if not emp:
        return []
    out = []
    for rec in parse_fingerprint_template(emp.get("fingerprint_template")):
        item = {k: rec[k] for k in rec if include_tmp or k != "tmp"}
        out.append(item)
    return out


def fingerprint_version_conflicts(safe_name: str, device: dict) -> list[dict]:
    """Target readers whose stored fp_version differs from the enroll reader."""
    enroll_ver = str(device.get("fp_version") or device.get("fpVersion") or "").strip()
    conflicts = []
    for tid in get_target_device_ids(safe_name):
        if tid == device.get("id"):
            continue
        target = get_device(tid)
        if not target:
            continue
        tver = str(target.get("fp_version") or "").strip()
        if enroll_ver and tver and enroll_ver != tver:
            conflicts.append({
                "id": target["id"],
                "serial": target["serial_number"],
                "fp_version": tver,
                "enroll_fp_version": enroll_ver,
            })
    return conflicts


def employees_without_fingerprint() -> list[dict]:
    return [e for e in list_hrm_employees() if not e.get("fingerprint_enrolled")]


def store_face_template(
    pin: str,
    face_id: int,
    tmp: str,
    *,
    face_type: int = 9,
    majorver: int = 39,
    minorver: int = 3,
    format: int = 0,
    source: str = "device_harvest",
    enrolled_on: Optional[str] = None,
) -> bool:
    emp = get_employee_by_pin(pin)
    if not emp:
        return False
    existing = parse_face_template(emp.get("face_template"))
    existing = [t for t in existing if t["faceId"] != face_id]
    rec: dict = {
        "faceId": int(face_id),
        "tmp": tmp,
        "type": int(face_type),
        "majorver": int(majorver),
        "minorver": int(minorver),
        "format": int(format),
        "source": source or "device_harvest",
    }
    if enrolled_on:
        rec["enrolled_on"] = str(enrolled_on)
    existing.append(rec)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_employees SET face_enrolled = 1, face_template = ?,"
                " updated_at = ? WHERE id = ?",
                (json.dumps(existing), _now(), emp["id"]),
            )
        return True
    finally:
        conn.close()


def employee_zone_ids(safe_name: str) -> list[int]:
    zones = database.get_employee_zones(safe_name)
    return [z["id"] for z in zones]


def employee_pins() -> set[str]:
    """Every PIN this app has ever assigned, including inactive and deleted people."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT device_pin FROM hrm_employees"
            " WHERE device_pin IS NOT NULL AND TRIM(device_pin) != ''"
        ).fetchall()
        return {str(r["device_pin"]).strip() for r in rows if str(r["device_pin"]).strip()}
    finally:
        conn.close()


def get_target_device_ids(safe_name: str) -> list[int]:
    """ZK devices this person should live on. Empty zone list → none (fail-closed)."""
    zids = employee_zone_ids(safe_name)
    if not zids:
        return []
    conn = _conn()
    try:
        q = ",".join("?" * len(zids))
        rows = conn.execute(
            f"SELECT id FROM hrm_devices WHERE zone_id IN ({q})", zids
        ).fetchall()
        return [r["id"] for r in rows]
    finally:
        conn.close()


def employees_for_device(device_id: int) -> dict:
    """Active ZRK Access users for this reader's zone + inactive/deleted PINs."""
    conn = _conn()
    try:
        device = conn.execute("SELECT * FROM hrm_devices WHERE id = ?", (device_id,)).fetchone()
        if not device:
            return {}
        active = conn.execute(
            "SELECT * FROM hrm_employees WHERE deleted_at IS NULL AND status = 'ACTIVE'"
        ).fetchall()
        inactive = conn.execute(
            "SELECT * FROM hrm_employees WHERE deleted_at IS NULL AND status = 'INACTIVE'"
        ).fetchall()
        deleted = conn.execute(
            "SELECT device_pin FROM hrm_employees WHERE deleted_at IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()

    employees = []
    for emp in active:
        d = _row(emp)
        if device_id in get_target_device_ids(d["safe_name"]):
            employees.append({
                "id": d["id"],
                "name": d["safe_name"].replace("_", " ").title(),
                "devicePin": d["device_pin"],
                "employeeCode": d["employee_code"],
                "fingerprintEnrolled": bool(d["fingerprint_enrolled"]),
                "faceEnrolled": bool(d["face_enrolled"]),
                "fingers": parse_fingerprint_template(d.get("fingerprint_template")),
                "faces": parse_face_template(d.get("face_template")),
            })

    disable_pins = []
    for emp in inactive:
        d = _row(emp)
        if device_id in get_target_device_ids(d["safe_name"]):
            disable_pins.append(str(d["device_pin"]).strip())

    purge_pins = list({str(r["device_pin"]).strip() for r in deleted if r["device_pin"]})
    return {
        "deviceId": device_id,
        "employees": employees,
        "disablePins": disable_pins,
        "purgePins": purge_pins,
    }


# ── Devices ──────────────────────────────────────────────────────────────────

def _parse_health_json(raw) -> Optional[dict]:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _count_from_sizes(sizes: dict, key: str) -> Optional[int]:
    v = sizes.get(key)
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, dict):
        for nested in ("used", "count", "value"):
            n = v.get(nested)
            if isinstance(n, int) and not isinstance(n, bool):
                return n
    return None


def _health_summary(sizes: Optional[dict]) -> Optional[dict]:
    if not sizes:
        return None
    out = {
        "users": _count_from_sizes(sizes, "users"),
        "faces": _count_from_sizes(sizes, "faces"),
        "fingers": _count_from_sizes(sizes, "fingers"),
        "records": _count_from_sizes(sizes, "records"),
    }
    if all(v is None for v in out.values()):
        return None
    return out


def _device_public(r: dict, online: bool = False) -> dict:
    zone = None
    if r.get("zone_id"):
        z = database.get_zone(int(r["zone_id"])) if hasattr(database, "get_zone") else None
        if z is None:
            conn = _conn()
            try:
                zr = conn.execute("SELECT id, name FROM zones WHERE id = ?", (r["zone_id"],)).fetchone()
                zone = {"id": zr["id"], "name": zr["name"]} if zr else None
            finally:
                conn.close()
        else:
            zone = {"id": z["id"], "name": z["name"]}
    sizes = _parse_health_json(r.get("health_json"))
    summary = _health_summary(sizes)
    return {
        "id": r["id"],
        "serial_number": r["serial_number"],
        "serialNumber": r["serial_number"],
        "model": r.get("model") or "SpeedFace-V5L",
        "zone_id": r.get("zone_id"),
        "locationId": r.get("zone_id"),
        "lan_ip": r.get("lan_ip"),
        "lanIp": r.get("lan_ip"),
        "zk_port": r.get("zk_port") or 4370,
        "zkPort": r.get("zk_port") or 4370,
        "has_comm_key": True,
        "last_seen_at": r.get("last_seen_at"),
        "lastSeenAt": r.get("last_seen_at"),
        "status": r.get("status") or "OFFLINE",
        "firmware": r.get("firmware"),
        "platform": r.get("platform"),
        "fp_version": r.get("fp_version"),
        "fpVersion": r.get("fp_version"),
        "device_time_at": r.get("device_time_at"),
        "deviceTimeAt": r.get("device_time_at"),
        "health_json": r.get("health_json"),
        "healthSizes": sizes,
        "health_sizes": sizes,
        "healthSummary": summary,
        "last_health_at": r.get("last_health_at"),
        "lastHealthAt": r.get("last_health_at"),
        "last_punch_at": r.get("last_punch_at"),
        "lastPunchAt": r.get("last_punch_at"),
        "created_at": r.get("created_at"),
        "location": zone,
        "online": online,
    }


def get_device_public(device_id: int) -> Optional[dict]:
    raw = get_device(device_id)
    if not raw:
        return None
    return _device_public(raw, is_device_online(raw.get("last_seen_at")))


def is_device_online(last_seen_at: Optional[str]) -> bool:
    if not last_seen_at:
        return False
    dt = parse_iso(last_seen_at.replace(" ", "T") + "Z" if "T" not in last_seen_at else last_seen_at)
    if dt is None:
        try:
            from datetime import datetime, timezone as tz
            dt = datetime.strptime(last_seen_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz.utc)
        except ValueError:
            return False
    from datetime import datetime, timezone as tz
    return (datetime.now(tz.utc) - dt).total_seconds() < 300


def list_devices(with_lan: bool = False) -> list[dict]:
    conn = _conn()
    try:
        sql = "SELECT * FROM hrm_devices"
        if with_lan:
            sql += " WHERE lan_ip IS NOT NULL AND TRIM(lan_ip) != ''"
        sql += " ORDER BY serial_number"
        rows = [_row(r) for r in conn.execute(sql).fetchall()]
        return [_device_public(r, is_device_online(r.get("last_seen_at"))) for r in rows]
    finally:
        conn.close()


def get_device(device_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM hrm_devices WHERE id = ?", (device_id,)).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def get_device_by_sn(serial: str) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute(
            "SELECT * FROM hrm_devices WHERE serial_number = ?", (serial.strip(),)
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def get_device_by_lan_ip(lan_ip: str) -> Optional[dict]:
    ip = (lan_ip or "").strip()
    if not ip:
        return None
    conn = _conn()
    try:
        r = conn.execute(
            "SELECT * FROM hrm_devices WHERE lan_ip = ?", (ip,)
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


_SN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,31}$")
SPEEDFACE_MODEL = "SpeedFace-V5L"


def _acceptable_serial(sn: str, from_device: bool) -> bool:
    if from_device:
        return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{3,63}$", sn))
    return bool(_SN_RE.match(sn))


def create_device(
    serial_number: str,
    zone_id: Optional[int] = None,
    lan_ip: Optional[str] = None,
    zk_port: int = 4370,
    zk_comm_key: int = 0,
    model: str = SPEEDFACE_MODEL,
    firmware: Optional[str] = None,
    platform: Optional[str] = None,
    from_device: bool = False,
) -> dict:
    sn = serial_number.strip()
    if not sn:
        raise ValueError("serial_number required")
    if not _acceptable_serial(sn, from_device):
        raise ValueError(
            "Serial number looks wrong. The reader should report its hardware SN over TCP 4370."
        )
    if get_device_by_sn(sn):
        raise ValueError("A device with this serial number is already added")
    ip = (lan_ip or "").strip() or None
    if ip:
        clash = get_device_by_lan_ip(ip)
        if clash:
            raise ValueError(
                f"A device at {ip} is already added ({clash['serial_number']})"
            )
    if zk_port < 1 or zk_port > 65535:
        raise ValueError("Port must be 1–65535 (SpeedFace-V5L default is 4370)")
    if zk_comm_key < 0 or zk_comm_key > 999999:
        raise ValueError("Comm Key must be 0–999999")
    stamped = (model or "").strip() or SPEEDFACE_MODEL
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO hrm_devices"
                " (serial_number, zone_id, lan_ip, zk_port, zk_comm_key, model,"
                " firmware, platform, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OFFLINE', ?, ?)",
                (
                    sn, zone_id, ip, zk_port, zk_comm_key, stamped,
                    (firmware or "").strip() or None,
                    (platform or "").strip() or None,
                    now, now,
                ),
            )
            did = cur.lastrowid
        raw = get_device(did)
        return _device_public(raw, False)
    finally:
        conn.close()


def update_device(device_id: int, **kwargs) -> Optional[dict]:
    allowed = {"zone_id", "lan_ip", "zk_port", "zk_comm_key", "status"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    # A missing comm key means "keep the saved one". Never write NULL over it.
    if updates.get("zk_comm_key") is None:
        updates.pop("zk_comm_key", None)
    if "lan_ip" in updates:
        v = updates["lan_ip"]
        updates["lan_ip"] = (v.strip() if isinstance(v, str) and v.strip() else None)
        if updates["lan_ip"]:
            clash = get_device_by_lan_ip(updates["lan_ip"])
            if clash and clash["id"] != device_id:
                raise ValueError(
                    f"A device at {updates['lan_ip']} is already added ({clash['serial_number']})"
                )
    if "zone_id" in updates:
        updates["zone_id"] = int(updates["zone_id"]) if updates["zone_id"] else None
    if not updates:
        raw = get_device(device_id)
        return _device_public(raw, is_device_online(raw.get("last_seen_at"))) if raw else None
    updates["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE hrm_devices SET {set_clause} WHERE id = ?",
                list(updates.values()) + [device_id],
            )
        raw = get_device(device_id)
        return _device_public(raw, is_device_online(raw.get("last_seen_at") if raw else None)) if raw else None
    finally:
        conn.close()


def delete_device(device_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute("DELETE FROM hrm_device_commands WHERE device_id = ?", (device_id,))
            conn.execute("UPDATE access_points SET hrm_device_id = NULL WHERE hrm_device_id = ?", (device_id,))
            conn.execute("DELETE FROM hrm_devices WHERE id = ?", (device_id,))
    finally:
        conn.close()


def set_last_punch_at(device_id: int, punched_at_iso: str) -> None:
    now = _now()
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_devices SET last_punch_at = ?, updated_at = ? WHERE id = ?",
                (punched_at_iso, now, device_id),
            )
    finally:
        conn.close()


def device_has_punches(device_id: int) -> bool:
    """True once Acc has posted at least one access punch for this reader."""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM hrm_attendance_punches WHERE device_id = ? LIMIT 1",
            (int(device_id),),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def touch_device(
    serial: str,
    health: Optional[dict] = None,
) -> None:
    now = _now()
    conn = _conn()
    try:
        data = {"last_seen_at": now, "status": "ONLINE", "updated_at": now}
        if health:
            if health.get("firmware") is not None:
                data["firmware"] = health.get("firmware")
            if health.get("platform") is not None:
                data["platform"] = health.get("platform")
            if health.get("fpVersion") is not None or health.get("fp_version") is not None:
                data["fp_version"] = health.get("fpVersion") or health.get("fp_version")
            if health.get("deviceTime"):
                data["device_time_at"] = str(health["deviceTime"])
            if health.get("sizes") is not None:
                data["health_json"] = json.dumps(health["sizes"])
            data["last_health_at"] = now
        set_clause = ", ".join(f"{k} = ?" for k in data)
        with conn:
            conn.execute(
                f"UPDATE hrm_devices SET {set_clause} WHERE serial_number = ?",
                list(data.values()) + [serial],
            )
    finally:
        conn.close()


def device_detail(device_id: int) -> Optional[dict]:
    raw = get_device(device_id)
    if not raw:
        return None
    pub = _device_public(raw, is_device_online(raw.get("last_seen_at")))
    conn = _conn()
    try:
        cmds = conn.execute(
            "SELECT * FROM hrm_device_commands WHERE device_id = ? ORDER BY id DESC LIMIT 20",
            (device_id,),
        ).fetchall()
        backups = conn.execute(
            "SELECT id, byte_size, firmware, fp_version, note, created_at"
            " FROM hrm_device_backups WHERE device_id = ? ORDER BY id DESC LIMIT 20",
            (device_id,),
        ).fetchall()
        health_sizes = None
        if raw.get("health_json"):
            try:
                health_sizes = json.loads(raw["health_json"])
            except (json.JSONDecodeError, TypeError):
                health_sizes = None
        pub["recentCommands"] = [_row(c) for c in cmds]
        pub["backups"] = [_row(b) for b in backups]
        pub["healthSizes"] = health_sizes
        pub["pendingCommandCount"] = conn.execute(
            "SELECT COUNT(*) FROM hrm_device_commands WHERE device_id = ? AND status = 'PENDING'",
            (device_id,),
        ).fetchone()[0]
        return pub
    finally:
        conn.close()


# ── Commands (Push ADMS queue — in-process; agent queue retired) ──────────────

PUSH_FACE_QUERY = "DATA QUERY tablename=biodata,fielddesc=*,filter=Type=9"
# Acc access events live in ``transaction`` (not classic ATTLOG). Same Push
# DATA QUERY path that unlocked Type=9 faces — TCP named-table pull returns 0b.
PUSH_TRANSACTION_QUERY = "DATA QUERY tablename=transaction,fielddesc=*"
PUSH_ATTLOG_QUERY = "DATA QUERY tablename=attlog,fielddesc=*"


def cancel_pending_pin_grants(device_id: int, pin: str) -> None:
    """Drop a queued 'allow this PIN' so it cannot land after a revoke."""
    pin = (pin or "").strip()
    if not pin:
        return
    needle = f"Pin={pin}"
    now = _now()
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, command_string FROM hrm_device_commands"
            " WHERE device_id = ? AND status = 'PENDING'",
            (int(device_id),),
        ).fetchall()
        drop = []
        for row in rows:
            try:
                push = json.loads(row["command_string"] or "").get("push") or ""
            except json.JSONDecodeError:
                continue
            if "userauthorize" not in push or needle not in push:
                continue
            if "AuthorizeTimezoneId=0" in push:
                continue
            drop.append(row["id"])
        if not drop:
            return
        with conn:
            for cmd_id in drop:
                conn.execute(
                    "UPDATE hrm_device_commands SET status = 'ACKED',"
                    " result_message = ?, updated_at = ? WHERE id = ?",
                    ("superseded by revoke", now, cmd_id),
                )
    finally:
        conn.close()


def queue_push_command(device_id: int, command: str, *, kind: str = "push") -> dict:
    """Queue a Push getrequest command for a registered reader (SN must dial ADMS)."""
    payload = {"kind": kind, "push": (command or "").strip()}
    if not payload["push"]:
        raise ValueError("empty push command")
    now = _now()
    conn = _conn()
    try:
        with conn:
            # Collapse duplicate pending commands of the same push text.
            existing = conn.execute(
                "SELECT id, command_string FROM hrm_device_commands"
                " WHERE device_id = ? AND status = 'PENDING'",
                (device_id,),
            ).fetchall()
            for row in existing:
                try:
                    j = json.loads(row["command_string"] or "")
                except json.JSONDecodeError:
                    continue
                if j.get("push") == payload["push"]:
                    return {"id": row["id"], "status": "PENDING", "deduped": True}
            # Revive a SENT copy that never got ACKed / biodata — but only
            # after a cool-down. Acc must be given time to call getrequest;
            # reviving every options poll (every ~2s) kept it stuck.
            revive_after = float(os.getenv("VISION_HRM_CMD_REVIVE_SECS", "90"))
            sent = conn.execute(
                "SELECT id, command_string, sent_at FROM hrm_device_commands"
                " WHERE device_id = ? AND status = 'SENT'"
                " ORDER BY id DESC LIMIT 8",
                (device_id,),
            ).fetchall()
            for row in sent:
                try:
                    j = json.loads(row["command_string"] or "")
                except json.JSONDecodeError:
                    continue
                if j.get("push") != payload["push"]:
                    continue
                sent_at = row["sent_at"] or ""
                age_ok = True
                if sent_at and revive_after > 0:
                    try:
                        # SQLite timestamps are "YYYY-MM-DD HH:MM:SS" UTC-ish.
                        from datetime import datetime as _dt
                        then = _dt.strptime(str(sent_at)[:19], "%Y-%m-%d %H:%M:%S")
                        age_ok = (_dt.utcnow() - then).total_seconds() >= revive_after
                    except Exception:
                        age_ok = True
                if not age_ok:
                    return {"id": row["id"], "status": "SENT", "waiting": True}
                conn.execute(
                    "UPDATE hrm_device_commands SET status = 'PENDING', sent_at = NULL,"
                    " updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                return {"id": row["id"], "status": "PENDING", "revived": True}
            cur = conn.execute(
                "INSERT INTO hrm_device_commands"
                " (device_id, command_string, status, created_at, updated_at)"
                " VALUES (?, ?, 'PENDING', ?, ?)",
                (device_id, json.dumps(payload), now, now),
            )
            return {"id": cur.lastrowid, "status": "PENDING"}
    finally:
        conn.close()


def next_push_command_for_sn(sn: str) -> Optional[dict]:
    """Oldest pending Push command for this serial, or None."""
    sn = (sn or "").strip()
    if not sn:
        return None
    conn = _conn()
    try:
        row = conn.execute(
            """
            SELECT c.id, c.command_string, d.serial_number
            FROM hrm_device_commands c
            JOIN hrm_devices d ON d.id = c.device_id
            WHERE d.serial_number = ? AND c.status = 'PENDING'
            ORDER BY c.id ASC
            LIMIT 1
            """,
            (sn,),
        ).fetchone()
        if not row:
            return None
        try:
            j = json.loads(row["command_string"] or "")
        except json.JSONDecodeError:
            return None
        push = (j.get("push") or "").strip()
        if not push:
            return None
        return {
            "id": row["id"],
            "serial": row["serial_number"],
            "wire": f"C:{row['id']}:{push}",
            "push": push,
            "kind": j.get("kind") or "push",
        }
    finally:
        conn.close()


def mark_push_command_sent(command_id: int) -> bool:
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE hrm_device_commands SET status = 'SENT', sent_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'PENDING'",
                (now, now, int(command_id)),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def ack_push_command(command_id: int, ok: bool = True, message: Optional[str] = None) -> bool:
    now = _now()
    status = "ACKED" if ok else "FAILED"
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE hrm_device_commands SET status = ?, result_message = ?, updated_at = ?"
                " WHERE id = ?",
                (status, (message or "")[:500], now, int(command_id)),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def ack_command(command_id: int, ok: bool, message: Optional[str] = None) -> bool:
    return ack_push_command(command_id, ok=ok, message=message)


def record_backup(
    device_id: int,
    serial: str,
    storage_path: str,
    byte_size: int,
    firmware: Optional[str] = None,
    fp_version: Optional[str] = None,
    note: Optional[str] = None,
    command_id: Optional[int] = None,
) -> int:
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO hrm_device_backups"
                " (device_id, serial_number, storage_path, firmware, fp_version, byte_size, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (device_id, serial, storage_path, firmware, fp_version, byte_size, note, now),
            )
            bid = cur.lastrowid
            if command_id:
                conn.execute(
                    "UPDATE hrm_device_commands SET status = 'ACKED', sent_at = ?, result_message = ?, updated_at = ?"
                    " WHERE id = ? AND device_id = ?",
                    (now, f"backup #{bid} ({byte_size} bytes)", now, command_id, device_id),
                )
        return bid
    finally:
        conn.close()


def get_backup(backup_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM hrm_device_backups WHERE id = ?", (backup_id,)).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


# ── Punches / attendance rows ────────────────────────────────────────────────

def insert_punch(
    device_id: int,
    pin: str,
    punched_at_iso: str,
    verify_mode: Optional[str],
    employee_id: Optional[int],
) -> bool:
    """True if inserted, False if duplicate."""
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "INSERT INTO hrm_attendance_punches"
                " (employee_id, device_id, raw_pin, punched_at, raw_verify_mode, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (employee_id, device_id, pin, punched_at_iso, verify_mode, _now()),
            )
        return True
    except IntegrityError:
        return False
    finally:
        conn.close()


def verify_mode_label(verify_mode: Optional[str]) -> str:
    raw = str(verify_mode or "").strip()
    if raw in ("1", "fp"):
        return "Fingerprint"
    if raw in ("15", "face", "3"):
        return "Face"
    if raw in ("0", "password", "2"):
        return "Password / PIN"
    if raw:
        return f"Verify {raw}"
    return "Reader"


def _pkt_wall(iso) -> str:
    """HH:MM on the factory clock from a stored UTC instant."""
    dt = parse_iso(iso)
    if dt is None:
        return ""
    local = dt.astimezone(timezone(timedelta(hours=5)))
    return local.strftime("%Y-%m-%d %H:%M:%S")


def list_punches(
    *,
    q: str = "",
    decision: str = "",
    zone_id: Optional[int] = None,
    device_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 0,
    page_size: int = 25,
) -> dict:
    """Paginated SpeedFace punch log (who, result, when, which reader)."""
    from hrm.timezone import iso_utc, local_day_bounds

    where = ["1=1"]
    args: list = []
    if date_from and re.match(r"^\d{4}-\d{2}-\d{2}$", date_from):
        start, _ = local_day_bounds(date_from)
        where.append("p.punched_at >= ?")
        args.append(iso_utc(start))
    if date_to and re.match(r"^\d{4}-\d{2}-\d{2}$", date_to):
        _, end = local_day_bounds(date_to)
        where.append("p.punched_at <= ?")
        args.append(iso_utc(end))
    if device_id:
        where.append("p.device_id = ?")
        args.append(int(device_id))
    if zone_id:
        where.append("d.zone_id = ?")
        args.append(int(zone_id))
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        where.append(
            "(p.raw_pin LIKE ? OR IFNULL(e.safe_name,'') LIKE ? "
            "OR IFNULL(e.employee_code,'') LIKE ? OR IFNULL(d.serial_number,'') LIKE ? "
            "OR IFNULL(z.name,'') LIKE ?)"
        )
        args.extend([like, like, like, like, like])

    base_from = (
        " FROM hrm_attendance_punches p"
        " LEFT JOIN hrm_employees e ON e.id = p.employee_id"
        " JOIN hrm_devices d ON d.id = p.device_id"
        " LEFT JOIN zones z ON z.id = d.zone_id"
        " WHERE " + " AND ".join(where)
    )
    decision = (decision or "").strip().lower()
    dec_sql = ""
    dec_args: list = []
    if decision == "entered":
        dec_sql = " AND p.employee_id IS NOT NULL"
    elif decision in ("unknown", "tried"):
        dec_sql = " AND p.employee_id IS NULL"

    page = max(0, int(page or 0))
    page_size = max(1, min(int(page_size or 25), 200))

    conn = _conn()
    try:
        count_row = conn.execute(
            "SELECT COUNT(*) AS n,"
            " SUM(CASE WHEN p.employee_id IS NOT NULL THEN 1 ELSE 0 END) AS entered,"
            " SUM(CASE WHEN p.employee_id IS NULL THEN 1 ELSE 0 END) AS unknown"
            + base_from,
            args,
        ).fetchone()
        entered = int(count_row["entered"] or 0)
        unknown = int(count_row["unknown"] or 0)
        total_all = int(count_row["n"] or 0)
        total = entered if decision == "entered" else (
            unknown if decision in ("unknown", "tried") else total_all
        )
        rows = conn.execute(
            "SELECT p.id, p.employee_id, p.device_id, p.raw_pin, p.punched_at,"
            " p.raw_verify_mode, e.safe_name, e.employee_code, e.device_pin,"
            " d.serial_number, d.lan_ip, d.zone_id, z.name AS zone_name"
            + base_from + dec_sql
            + " ORDER BY p.punched_at DESC, p.id DESC LIMIT ? OFFSET ?",
            args + dec_args + [page_size, page * page_size],
        ).fetchall()
    finally:
        conn.close()

    out = []
    for r in rows:
        matched = r["employee_id"] is not None
        name = r["safe_name"] or ""
        out.append({
            "id": r["id"],
            "decision": "entered" if matched else "unknown",
            "name": name.replace("_", " ").title() if name else "Unknown",
            "safe_name": name,
            "employee_code": r["employee_code"] or "",
            "method": verify_mode_label(r["raw_verify_mode"]),
            "punched_at": r["punched_at"],
            "punched_at_local": _pkt_wall(r["punched_at"]),
            "device_id": r["device_id"],
            "device_serial": r["serial_number"],
            "lan_ip": r["lan_ip"],
            "zone_id": r["zone_id"],
            "zone": r["zone_name"] or "",
            "photo_url": f"/api/faces/{name}/photo" if name else "",
        })
    return {
        "rows": out,
        "total": total,
        "page": page,
        "page_size": page_size,
        "counts": {"all": total_all, "entered": entered, "unknown": unknown},
        "siteClock": "PKT+05",
    }


def punches_for_employee_day(employee_id: int, start_iso: str, end_iso: str) -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM hrm_attendance_punches"
            " WHERE employee_id = ? AND punched_at >= ? AND punched_at <= ?"
            " ORDER BY punched_at ASC",
            (employee_id, start_iso, end_iso),
        ).fetchall()
        return [_row(r) for r in rows]
    finally:
        conn.close()


def upsert_attendance_record(
    employee_id: int,
    date_str: str,
    check_in_at: Optional[str],
    check_out_at: Optional[str],
    status: str,
) -> None:
    now = _now()
    conn = _conn()
    try:
        with conn:
            existing = conn.execute(
                "SELECT id FROM hrm_attendance_records WHERE employee_id = ? AND date = ?",
                (employee_id, date_str),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE hrm_attendance_records SET check_in_at = ?, check_out_at = ?,"
                    " status = ?, updated_at = ? WHERE id = ?",
                    (check_in_at, check_out_at, status, now, existing["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO hrm_attendance_records"
                    " (employee_id, date, check_in_at, check_out_at, status, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (employee_id, date_str, check_in_at, check_out_at, status, now, now),
                )
    finally:
        conn.close()


def list_attendance_for_zone(zone_id: int, date_str: str) -> list[dict]:
    from hrm.timezone import iso_utc, local_day_bounds

    start, end = local_day_bounds(date_str)
    start_iso, end_iso = iso_utc(start), iso_utc(end)
    conn = _conn()
    try:
        emps = conn.execute(
            """
            SELECT e.* FROM hrm_employees e
            WHERE e.deleted_at IS NULL AND e.status = 'ACTIVE' AND (
              EXISTS (
                SELECT 1 FROM employee_zones ez
                WHERE ez.employee_name = e.safe_name AND ez.zone_id = ?
              )
              OR EXISTS (
                SELECT 1 FROM hrm_attendance_punches p
                JOIN hrm_devices d ON d.id = p.device_id
                WHERE p.employee_id = e.id
                  AND p.punched_at >= ? AND p.punched_at <= ?
                  AND (d.zone_id = ? OR d.zone_id IS NULL)
              )
            )
            ORDER BY e.safe_name
            """,
            (zone_id, start_iso, end_iso, zone_id),
        ).fetchall()
        recs = conn.execute(
            "SELECT * FROM hrm_attendance_records WHERE date = ?", (date_str,)
        ).fetchall()
        rec_by = {r["employee_id"]: _row(r) for r in recs}
        rows = []
        for e in emps:
            emp = _row(e)
            rec = rec_by.get(emp["id"])
            rows.append({
                "employee_id": emp["id"],
                "safe_name": emp["safe_name"],
                "employee_code": emp["employee_code"],
                "status": rec["status"] if rec else "ABSENT",
                "check_in_at": rec.get("check_in_at") if rec else None,
                "check_out_at": rec.get("check_out_at") if rec else None,
            })
        return rows
    finally:
        conn.close()


def recent_zk_punch(
    safe_name: str,
    zone_name: str = "",
    within_secs: int = 30,
    zone_id: Optional[int] = None,
) -> bool:
    emp = get_employee_by_name(safe_name)
    if not emp:
        return False
    from datetime import datetime, timedelta, timezone as tz
    from hrm.timezone import parse_iso

    cutoff = datetime.now(tz.utc) - timedelta(seconds=within_secs)
    conn = _conn()
    try:
        if zone_id:
            rows = conn.execute(
                """
                SELECT p.punched_at FROM hrm_attendance_punches p
                JOIN hrm_devices d ON d.id = p.device_id
                WHERE p.employee_id = ? AND d.zone_id = ?
                ORDER BY p.punched_at DESC
                LIMIT 20
                """,
                (emp["id"], int(zone_id)),
            ).fetchall()
        elif zone_name:
            rows = conn.execute(
                """
                SELECT p.punched_at FROM hrm_attendance_punches p
                JOIN hrm_devices d ON d.id = p.device_id
                LEFT JOIN zones z ON z.id = d.zone_id
                WHERE p.employee_id = ?
                  AND (z.name = ? OR ? = '')
                ORDER BY p.punched_at DESC
                LIMIT 20
                """,
                (emp["id"], zone_name, zone_name),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT punched_at FROM hrm_attendance_punches"
                " WHERE employee_id = ? ORDER BY punched_at DESC LIMIT 20",
                (emp["id"],),
            ).fetchall()
        for row in rows:
            dt = parse_iso(row["punched_at"])
            if dt is not None and dt >= cutoff:
                return True
        return False
    finally:
        conn.close()


# ── Shift windows ────────────────────────────────────────────────────────────

_DEFAULT_SHIFT = {
    "name": "Day",
    "in_window_start": "09:00",
    "in_window_end": "14:00",
    "out_window_start": "14:00",
}


def list_shifts_for_zone(zone_id: Optional[int]) -> list[dict]:
    """Shifts for a zone; fall back to site-wide rows; else the built-in default."""
    conn = _conn()
    try:
        rows: list = []
        if zone_id is not None:
            rows = conn.execute(
                "SELECT * FROM hrm_shift_windows WHERE zone_id = ? ORDER BY in_window_start, id",
                (zone_id,),
            ).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT * FROM hrm_shift_windows WHERE zone_id IS NULL"
                " ORDER BY in_window_start, id"
            ).fetchall()
        if not rows:
            return [dict(_DEFAULT_SHIFT)]
        return [_row(r) for r in rows]
    finally:
        conn.close()


def get_shift_for_zone(zone_id: Optional[int]) -> dict:
    """Compatibility: first shift for the zone (prefer caller pick via list)."""
    shifts = list_shifts_for_zone(zone_id)
    return shifts[0]


def get_shift_for_zone_name(zone_name: str) -> dict:
    if not zone_name:
        return get_shift_for_zone(None)
    conn = _conn()
    try:
        z = conn.execute("SELECT id FROM zones WHERE name = ?", (zone_name,)).fetchone()
        return get_shift_for_zone(z["id"] if z else None)
    finally:
        conn.close()


def list_shifts_for_zone_name(zone_name: str) -> list[dict]:
    if not zone_name:
        return list_shifts_for_zone(None)
    conn = _conn()
    try:
        z = conn.execute("SELECT id FROM zones WHERE name = ?", (zone_name,)).fetchone()
        return list_shifts_for_zone(z["id"] if z else None)
    finally:
        conn.close()


def list_shift_windows() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            """
            SELECT w.*, z.name AS zone_name
            FROM hrm_shift_windows w
            LEFT JOIN zones z ON z.id = w.zone_id
            ORDER BY w.zone_id IS NOT NULL, z.name, w.in_window_start, w.id
            """
        ).fetchall()
        out = []
        for r in rows:
            d = _row(r)
            d["location"] = {"id": d["zone_id"], "name": d.get("zone_name")} if d.get("zone_id") else None
            out.append(d)
        return out
    finally:
        conn.close()


def create_shift_window(
    zone_id: Optional[int],
    name: str,
    in_window_start: str,
    in_window_end: str,
    out_window_start: str,
) -> dict:
    """Always insert — a location may have Morning / Afternoon / Night."""
    now = _now()
    label = (name or "").strip() or "Shift"
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO hrm_shift_windows"
                " (zone_id, name, in_window_start, in_window_end, out_window_start, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (zone_id, label, in_window_start, in_window_end, out_window_start, now, now),
            )
            wid = cur.lastrowid
        r = conn.execute("SELECT * FROM hrm_shift_windows WHERE id = ?", (wid,)).fetchone()
        return _row(r)
    finally:
        conn.close()


def upsert_shift_window(
    zone_id: Optional[int],
    in_window_start: str,
    in_window_end: str,
    out_window_start: str,
    name: str = "Shift",
) -> dict:
    """Create a new shift row (multi-shift). Name kept for older callers."""
    return create_shift_window(
        zone_id, name, in_window_start, in_window_end, out_window_start,
    )


def delete_shift_window(window_id: int) -> None:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM hrm_shift_windows WHERE id = ?", (window_id,)).fetchone()
        if not row:
            raise ValueError("not found")
        with conn:
            conn.execute("DELETE FROM hrm_shift_windows WHERE id = ?", (window_id,))
    finally:
        conn.close()


# ── Device access schedules (Time Periods on the reader) ─────────────────────

def _access_public(row) -> dict:
    from hrm.access_control import always_open_days, explain_days, validate_days

    d = _row(row)
    always = bool(d.get("always_open"))
    try:
        raw_days = json.loads(d.get("days_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        raw_days = {}
    try:
        days = validate_days(raw_days, always_open=always)
    except ValueError:
        days = always_open_days() if always else raw_days
    d["always_open"] = always
    d["days"] = days
    d["summary"] = explain_days(days, always_open=always)
    d["location"] = (
        {"id": d["zone_id"], "name": d.get("zone_name")} if d.get("zone_id") else None
    )
    return d


def list_access_schedules() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            """
            SELECT s.*, z.name AS zone_name
            FROM hrm_access_schedules s
            LEFT JOIN zones z ON z.id = s.zone_id
            ORDER BY s.zone_id IS NOT NULL, z.name
            """
        ).fetchall()
        return [_access_public(r) for r in rows]
    finally:
        conn.close()


def get_access_schedule_for_zone(zone_id: Optional[int]) -> dict:
    """Zone-specific schedule, else whole-site default, else always-open."""
    from hrm.access_control import always_open_days, explain_days

    conn = _conn()
    try:
        row = None
        if zone_id:
            row = conn.execute(
                "SELECT s.*, z.name AS zone_name FROM hrm_access_schedules s"
                " LEFT JOIN zones z ON z.id = s.zone_id WHERE s.zone_id = ?",
                (zone_id,),
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT s.*, NULL AS zone_name FROM hrm_access_schedules s"
                " WHERE s.zone_id IS NULL"
            ).fetchone()
        if row is None:
            days = always_open_days()
            return {
                "id": None,
                "zone_id": None,
                "name": "Always open (fallback)",
                "always_open": True,
                "days": days,
                "zk_tz_id": 1,
                "summary": explain_days(days, always_open=True),
            }
        return _access_public(row)
    finally:
        conn.close()


def upsert_access_schedule(
    zone_id: Optional[int],
    *,
    name: str = "Access hours",
    always_open: bool = True,
    days: Optional[dict] = None,
    zk_tz_id: int = 1,
) -> dict:
    from hrm.access_control import validate_days

    days_norm = validate_days(days, always_open=bool(always_open))
    now = _now()
    conn = _conn()
    try:
        with conn:
            if zone_id is None:
                existing = conn.execute(
                    "SELECT id FROM hrm_access_schedules WHERE zone_id IS NULL"
                ).fetchone()
            else:
                existing = conn.execute(
                    "SELECT id FROM hrm_access_schedules WHERE zone_id = ?", (zone_id,)
                ).fetchone()
            name_s = (name or "Access hours").strip()[:80] or "Access hours"
            tz = max(1, min(50, int(zk_tz_id or 1)))
            days_s = json.dumps(days_norm)
            always_i = 1 if always_open else 0
            if existing:
                wid = existing["id"]
                conn.execute(
                    "UPDATE hrm_access_schedules SET name = ?, always_open = ?,"
                    " days_json = ?, zk_tz_id = ?, updated_at = ? WHERE id = ?",
                    (name_s, always_i, days_s, tz, now, wid),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO hrm_access_schedules"
                    " (zone_id, name, always_open, days_json, zk_tz_id, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (zone_id, name_s, always_i, days_s, tz, now, now),
                )
                wid = cur.lastrowid
        row = conn.execute(
            """
            SELECT s.*, z.name AS zone_name
            FROM hrm_access_schedules s
            LEFT JOIN zones z ON z.id = s.zone_id
            WHERE s.id = ?
            """,
            (wid,),
        ).fetchone()
        return _access_public(row)
    finally:
        conn.close()


def delete_access_schedule(schedule_id: int) -> None:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM hrm_access_schedules WHERE id = ?", (schedule_id,)
        ).fetchone()
        if not row:
            raise ValueError("not found")
        if row["zone_id"] is None:
            raise ValueError("Cannot delete the whole-site access schedule")
        with conn:
            conn.execute("DELETE FROM hrm_access_schedules WHERE id = ?", (schedule_id,))
    finally:
        conn.close()


def devices_for_access_zone(zone_id: Optional[int]) -> list[dict]:
    """Readers that should receive this schedule.

    Whole-site (zone_id NULL) → every reader with a LAN IP.
    Zone-specific → readers assigned to that zone only.
    """
    conn = _conn()
    try:
        if zone_id is None:
            rows = conn.execute(
                "SELECT * FROM hrm_devices WHERE lan_ip IS NOT NULL AND TRIM(lan_ip) != ''"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM hrm_devices WHERE zone_id = ?"
                " AND lan_ip IS NOT NULL AND TRIM(lan_ip) != ''",
                (zone_id,),
            ).fetchall()
        return [_row(r) for r in rows]
    finally:
        conn.close()


# ── Access points ────────────────────────────────────────────────────────────

def list_access_points() -> list[dict]:
    conn = _conn()
    try:
        rows = conn.execute(
            """
            SELECT ap.*, z.name AS zone_name, d.serial_number, r.name AS relay_name
            FROM access_points ap
            LEFT JOIN zones z ON z.id = ap.zone_id
            LEFT JOIN hrm_devices d ON d.id = ap.hrm_device_id
            LEFT JOIN relays r ON r.id = ap.relay_id
            ORDER BY ap.name
            """
        ).fetchall()
        return [_row(r) for r in rows]
    finally:
        conn.close()


def get_access_point(ap_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM access_points WHERE id = ?", (ap_id,)).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def create_access_point(
    name: str,
    controller: str,
    zone_id: Optional[int] = None,
    hrm_device_id: Optional[int] = None,
    relay_id: Optional[int] = None,
) -> dict:
    ctrl = (controller or "").strip().lower()
    if ctrl not in ("zkteco", "relay"):
        raise ValueError("controller must be zkteco or relay")
    now = _now()
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO access_points"
                " (name, zone_id, controller, hrm_device_id, relay_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    name.strip(),
                    zone_id,
                    ctrl,
                    hrm_device_id if ctrl == "zkteco" else None,
                    relay_id if ctrl == "relay" else None,
                    now, now,
                ),
            )
            aid = cur.lastrowid
        return get_access_point(aid) or {}
    finally:
        conn.close()


def update_access_point(ap_id: int, **kwargs) -> Optional[dict]:
    allowed = {"name", "zone_id", "controller", "hrm_device_id", "relay_id"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if "controller" in updates:
        ctrl = str(updates["controller"]).lower()
        if ctrl not in ("zkteco", "relay"):
            raise ValueError("controller must be zkteco or relay")
        updates["controller"] = ctrl
    if not updates:
        return get_access_point(ap_id)
    updates["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE access_points SET {set_clause} WHERE id = ?",
                list(updates.values()) + [ap_id],
            )
        return get_access_point(ap_id)
    finally:
        conn.close()


def delete_access_point(ap_id: int) -> None:
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE cameras SET access_point_id = NULL WHERE access_point_id = ?",
                (ap_id,),
            )
            conn.execute("DELETE FROM access_points WHERE id = ?", (ap_id,))
    finally:
        conn.close()


# ── Enroll sessions / per-reader sync ────────────────────────────────────────

ENROLL_TIMEOUT_SECS = float(os.getenv("VISION_ZK_ENROLL_TIMEOUT", "90"))
ENROLL_ACTIVE = frozenset({
    "queued", "starting", "waiting", "pressing", "merged", "harvested",
})
ENROLL_TERMINAL = frozenset({"stored", "failed", "cancelled", "timeout"})


class EnrollSessionBusy(Exception):
    def __init__(self, message: str, *, kind: str = "device"):
        super().__init__(message)
        self.kind = kind


def _parse_sql_ts(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "")
    if "T" not in text:
        text = text.replace(" ", "T", 1)
    dt = parse_iso(text if text.endswith("+00:00") or "+" in text[10:] else text)
    if dt is not None:
        return dt
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _iso_z(raw: Optional[str]) -> Optional[str]:
    dt = _parse_sql_ts(raw)
    if dt is None:
        return raw
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _device_brief(device_id: int) -> dict:
    raw = get_device(device_id)
    pub = _device_public(raw, is_device_online(raw.get("last_seen_at") if raw else None)) if raw else {}
    loc = pub.get("location") or {}
    return {
        "id": device_id,
        "serial": (raw or {}).get("serial_number") or "",
        "zone": loc.get("name") if isinstance(loc, dict) else None,
        "fp_version": (raw or {}).get("fp_version"),
        "online": bool(pub.get("online")),
    }


def session_public(row: dict) -> dict:
    targets = None
    if row.get("status") == "stored":
        emp = get_employee(int(row["employee_id"]))
        if emp:
            targets = [_device_brief(tid) for tid in get_target_device_ids(emp["safe_name"])]
    return {
        "id": row["id"],
        "employee": row.get("safe_name") or "",
        "device": _device_brief(int(row["device_id"])),
        "fid": int(row.get("fid") or 0),
        "status": row.get("status") or "queued",
        "presses": int(row.get("presses") or 0),
        "last_score": row.get("last_score"),
        "error": row.get("error"),
        "expires_at": _iso_z(row.get("expires_at")),
        "started_by": row.get("started_by"),
        "targets": targets,
    }


def _session_row(session_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        r = conn.execute(
            """
            SELECT s.*, e.safe_name, e.device_pin
            FROM hrm_enroll_sessions s
            JOIN hrm_employees e ON e.id = s.employee_id
            WHERE s.id = ?
            """,
            (session_id,),
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def get_enroll_session(session_id: int) -> Optional[dict]:
    return _session_row(session_id)


def active_session_for_device(device_id: int) -> Optional[dict]:
    marks = ",".join("?" * len(ENROLL_ACTIVE))
    conn = _conn()
    try:
        r = conn.execute(
            f"SELECT s.*, e.safe_name, e.device_pin FROM hrm_enroll_sessions s"
            f" JOIN hrm_employees e ON e.id = s.employee_id"
            f" WHERE s.device_id = ? AND s.status IN ({marks})"
            f" ORDER BY s.id DESC LIMIT 1",
            [device_id, *ENROLL_ACTIVE],
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def active_session_for_employee(employee_id: int) -> Optional[dict]:
    marks = ",".join("?" * len(ENROLL_ACTIVE))
    conn = _conn()
    try:
        r = conn.execute(
            f"SELECT s.*, e.safe_name, e.device_pin FROM hrm_enroll_sessions s"
            f" JOIN hrm_employees e ON e.id = s.employee_id"
            f" WHERE s.employee_id = ? AND s.status IN ({marks})"
            f" ORDER BY s.id DESC LIMIT 1",
            [employee_id, *ENROLL_ACTIVE],
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def create_enroll_session(
    employee_id: int,
    device_id: int,
    fid: int,
    started_by: str,
    timeout_secs: Optional[float] = None,
) -> dict:
    expire_stale_sessions()
    busy_dev = active_session_for_device(device_id)
    if busy_dev:
        brief = _device_brief(device_id)
        label = brief.get("zone") or brief.get("serial") or "This reader"
        raise EnrollSessionBusy(
            f"{label} is already enrolling someone — wait or pick another reader",
            kind="device",
        )
    busy_emp = active_session_for_employee(employee_id)
    if busy_emp:
        raise EnrollSessionBusy(
            "This person already has an enrollment in progress.",
            kind="employee",
        )
    now = _now()
    secs = float(timeout_secs if timeout_secs is not None else ENROLL_TIMEOUT_SECS)
    expires = datetime.now(timezone.utc) + timedelta(seconds=max(15.0, secs))
    expires_at = expires.strftime("%Y-%m-%d %H:%M:%S")
    conn = _conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO hrm_enroll_sessions"
                " (employee_id, device_id, fid, status, presses, started_by,"
                " created_at, updated_at, expires_at)"
                " VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?)",
                (employee_id, device_id, int(fid), started_by or None, now, now, expires_at),
            )
            sid = cur.lastrowid
    finally:
        conn.close()
    row = _session_row(int(sid))
    return row or {"id": sid}


def update_enroll_session(
    session_id: int,
    *,
    status: Optional[str] = None,
    presses: Optional[int] = None,
    last_score: Optional[int] = None,
    error: Optional[str] = None,
) -> Optional[dict]:
    row = _session_row(session_id)
    if not row:
        return None
    if row.get("status") in ENROLL_TERMINAL and status and status != row.get("status"):
        # Do not revive a finished session except to attach a late error.
        if status not in ENROLL_TERMINAL:
            return row
    fields: dict = {"updated_at": _now()}
    if status is not None:
        fields["status"] = status
    if presses is not None:
        fields["presses"] = int(presses)
    if last_score is not None:
        fields["last_score"] = int(last_score)
    if error is not None:
        fields["error"] = (error or "")[:500] or None
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    conn = _conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE hrm_enroll_sessions SET {set_clause} WHERE id = ?",
                list(fields.values()) + [session_id],
            )
    finally:
        conn.close()
    return _session_row(session_id)


def expire_stale_sessions() -> list[dict]:
    """Flip overdue active sessions to timeout. Caller must cancel the run."""
    now = datetime.now(timezone.utc)
    marks = ",".join("?" * len(ENROLL_ACTIVE))
    conn = _conn()
    expired: list[dict] = []
    try:
        rows = conn.execute(
            f"SELECT s.*, e.safe_name, e.device_pin FROM hrm_enroll_sessions s"
            f" JOIN hrm_employees e ON e.id = s.employee_id"
            f" WHERE s.status IN ({marks})",
            list(ENROLL_ACTIVE),
        ).fetchall()
        for r in rows:
            row = _row(r)
            exp = _parse_sql_ts(row.get("expires_at"))
            if exp is None or exp > now:
                continue
            with conn:
                conn.execute(
                    "UPDATE hrm_enroll_sessions SET status = 'timeout',"
                    " error = COALESCE(error, ?), updated_at = ? WHERE id = ? AND status IN"
                    f" ({marks})",
                    (
                        "Enrollment was interrupted. The reader has been re-enabled.",
                        _now(),
                        row["id"],
                        *ENROLL_ACTIVE,
                    ),
                )
            fresh = _session_row(int(row["id"]))
            if fresh:
                expired.append(fresh)
    finally:
        conn.close()
    return expired


def record_device_sync(
    employee_id: int,
    device_id: int,
    *,
    ok: bool,
    error: Optional[str] = None,
) -> None:
    now = _now()
    conn = _conn()
    try:
        with conn:
            existing = conn.execute(
                "SELECT last_ok_at FROM hrm_employee_device_sync"
                " WHERE employee_id = ? AND device_id = ?",
                (employee_id, device_id),
            ).fetchone()
            last_ok = now if ok else (existing["last_ok_at"] if existing else None)
            last_err = None if ok else (error or "push failed")[:500]
            if existing:
                conn.execute(
                    "UPDATE hrm_employee_device_sync SET last_ok_at = ?, last_error = ?,"
                    " updated_at = ? WHERE employee_id = ? AND device_id = ?",
                    (last_ok, last_err, now, employee_id, device_id),
                )
            else:
                conn.execute(
                    "INSERT INTO hrm_employee_device_sync"
                    " (employee_id, device_id, last_ok_at, last_error, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (employee_id, device_id, last_ok, last_err, now),
                )
    finally:
        conn.close()


def list_device_sync(safe_name: str) -> list[dict]:
    emp = get_employee_by_name(safe_name)
    if not emp:
        return []
    conn = _conn()
    try:
        rows = conn.execute(
            """
            SELECT s.*, d.serial_number, d.zone_id, d.fp_version, d.lan_ip
            FROM hrm_employee_device_sync s
            JOIN hrm_devices d ON d.id = s.device_id
            WHERE s.employee_id = ?
            ORDER BY d.serial_number
            """,
            (emp["id"],),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = _row(r)
        brief = _device_brief(int(d["device_id"]))
        out.append({
            "device_id": d["device_id"],
            "serial": d.get("serial_number"),
            "zone": brief.get("zone"),
            "fp_version": d.get("fp_version"),
            "last_ok_at": _iso_z(d.get("last_ok_at")),
            "last_error": d.get("last_error"),
            "updated_at": _iso_z(d.get("updated_at")),
        })
    return out


def apply_access_point_to_cameras(ap_id: int) -> None:
    """Cameras pointed at a ZK door default to auth_mode=zkteco."""
    ap = get_access_point(ap_id)
    if not ap:
        return
    mode = "zkteco" if ap.get("controller") == "zkteco" else "camera_relay"
    conn = _conn()
    try:
        with conn:
            conn.execute(
                "UPDATE cameras SET auth_mode = ? WHERE access_point_id = ?",
                (mode, ap_id),
            )
    finally:
        conn.close()
