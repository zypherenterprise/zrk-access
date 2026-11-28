"""FastAPI routes for HRM staff UI. Device I/O is in-process over TCP 4370."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import database
from auth import require_bundle
from env_loader import env
from hrm import attendance, device_ops, enroll, live_events, net, store, zkproto
from hrm.timezone import to_local_date_string

from datetime import datetime, timezone

staff = APIRouter(prefix="/api/hrm", tags=["hrm"])

_HHMM = re.compile(r"^\d{2}:\d{2}$")


# ── Staff: employees ─────────────────────────────────────────────────────────

class EmployeePatch(BaseModel):
    employee_code: Optional[str] = None
    status: Optional[str] = None


@staff.patch("/employees/{name}")
def patch_hrm_employee(name: str, body: EmployeePatch):
    if not store.get_employee_by_name(name):
        store.ensure_employee(name)
    row = store.update_employee(name, employee_code=body.employee_code, status=body.status)
    if not row:
        raise HTTPException(404, "Employee not found")
    if str(row.get("status") or "").upper() == "ACTIVE":
        device_ops.schedule_push_employee(name)
    else:
        pin = str(row.get("device_pin") or "").strip()
        if pin:
            enroll.disable_pin_everywhere(pin, reason="status_inactive")
        for did in store.get_target_device_ids(name):
            device_ops.schedule_sync_device(did)
    return _employee_public(row)


def _console_name(session: dict) -> str:
    return str(
        session.get("username")
        or session.get("email")
        or session.get("name")
        or session.get("role")
        or "console"
    )


def _employee_public(row: dict) -> dict:
    out = dict(row)
    out.pop("fingerprint_template", None)
    out.pop("face_template", None)
    pin = str(out.pop("device_pin", "") or "").strip()
    out["has_device_pin"] = bool(pin)
    out["fingers"] = store.list_fingerprints(row.get("safe_name") or "")
    return out


@staff.get("/employees/{name}")
def get_hrm_employee(name: str):
    row = store.get_employee_by_name(name)
    if not row:
        row = store.ensure_employee(name)
    return _employee_public(row)


@staff.get("/employees/{name}/device-sync")
def employee_device_sync(name: str):
    if not store.get_employee_by_name(name):
        store.ensure_employee(name)
    return {"rows": store.list_device_sync(name)}


@staff.delete("/employees/{name}/fingerprints/{fid}")
def delete_fingerprint(
    name: str,
    fid: int,
    session: dict = Depends(require_bundle("manager")),
):
    emp = store.get_employee_by_name(name)
    if not emp:
        raise HTTPException(404, "Employee not found")
    if not store.remove_fingerprint(name, fid):
        raise HTTPException(404, "Fingerprint not found")
    result = device_ops.remove_fingerprint_everywhere(name, int(fid))
    actor = _console_name(session)
    print(
        f"[HRM] fingerprint delete user={actor} pin={emp.get('device_pin')} "
        f"fid={int(fid)} readers={result.get('removed')}"
    )
    return {
        "ok": True,
        "fingers": store.list_fingerprints(name),
        "device": result,
    }


# ── Staff: devices ───────────────────────────────────────────────────────────

class DeviceCreate(BaseModel):
    serial_number: str = ""
    zone_id: Optional[int] = None
    lan_ip: Optional[str] = None
    zk_port: int = 4370
    zk_comm_key: int = 0


class DeviceUpdate(BaseModel):
    zone_id: Optional[int] = None
    lan_ip: Optional[str] = None
    zk_port: Optional[int] = None
    zk_comm_key: Optional[int] = None


class DeviceProbe(BaseModel):
    lan_ip: str
    zk_port: int = 4370
    zk_comm_key: int = 0


class DeviceActionBody(BaseModel):
    op: str


def _health_flash(report: dict) -> str:
    parts = ["Online"]
    fw = (report.get("firmware") or "").strip()
    if fw:
        parts.append(fw)
    sizes = report.get("sizes") or {}
    summary = store._health_summary(sizes) if isinstance(sizes, dict) else None
    if summary:
        bits = []
        for key, label in (("users", "users"), ("faces", "faces"), ("fingers", "fingers")):
            n = summary.get(key)
            if n is not None:
                bits.append(f"{n} {label}")
        if bits:
            parts.append(", ".join(bits))
    return ". ".join(parts) + "."


def _probe_registered(device: dict) -> dict:
    ip = (device.get("lan_ip") or "").strip()
    if not ip:
        return {"ok": False, "error": "Device has no LAN IP."}
    return zkproto.probe_health(
        ip,
        int(device.get("zk_port") or net.ZK_TCP_PORT),
        int(device.get("zk_comm_key") or 0),
    )


@staff.post("/devices/probe")
def probe_device(body: DeviceProbe):
    """Connect to a SpeedFace-V5L on TCP 4370 and read ~SerialNumber.

    Used from Add Device before a row exists. A TCP-open-only check is not
    enough — Comm Key must work and the hardware SN must come back.
    """
    try:
        ip = net.parse_ipv4(body.lan_ip)
    except ValueError:
        raise HTTPException(400, "Enter a valid IPv4 address for the SpeedFace-V5L.")
    port = body.zk_port or net.ZK_TCP_PORT
    ident = zkproto.probe_health(ip, port, body.zk_comm_key or 0)
    if ident["ok"] and ident.get("serial"):
        return {
            "success": True,
            "ip": ip,
            "port": port,
            "serial": ident["serial"],
            "mac": ident.get("mac"),
            "firmware": ident.get("firmware"),
            "platform": ident.get("platform"),
            "fpVersion": ident.get("fpVersion"),
            "deviceTime": ident.get("deviceTime"),
            "sizes": ident.get("sizes"),
        }
    if ident.get("serial") is None and ident.get("ok"):
        return {
            "success": False,
            "ip": ip,
            "port": port,
            "serial": None,
            "error": ident.get("error") or "Connected, but the reader did not return a serial number.",
        }
    err = ident.get("error") or f"Nothing answered on {ip}:{port}."
    if "Comm Key" in err:
        hint = err
    else:
        hint = (
            f"{err} Check the LAN cable, that the reader and this server are "
            "on the same network, and Comm. > Ethernet."
        )
    return {
        "success": False,
        "ip": ip,
        "port": port,
        "serial": None,
        "error": hint,
    }


def _lan_hint_ips() -> list[str]:
    """IPs already known on the factory LAN (cameras, relays, readers, .env)."""
    ips: list[str] = []

    def take(raw: str | None) -> None:
        try:
            ips.append(net.parse_ipv4(raw or ""))
        except ValueError:
            pass

    for cam in database.get_cameras():
        host = urlparse((cam.get("rtsp_url") or "").strip()).hostname
        if host:
            take(host)
    for row in database.get_relays():
        take(row.get("host"))
    for row in store.list_devices():
        take(row.get("lan_ip"))
    take(env("HW584_HOST"))
    return ips


@staff.get("/devices/discover")
def discover_devices(
    subnet: Optional[str] = Query(None),
    comm_key: int = Query(0, ge=0, le=999999),
    port: int = Query(4370, ge=1, le=65535),
):
    """Unicast /24 scan of TCP 4370, then Pull-SDK identity (hardware SN)."""
    try:
        return net.discover_readers(
            subnet,
            comm_key=comm_key or 0,
            port=port or net.ZK_TCP_PORT,
            registered=store.list_devices(),
            hint_ips=_lan_hint_ips(),
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@staff.get("/devices")
def list_devices():
    return {"devices": store.list_devices()}


@staff.post("/devices/refresh-health")
def refresh_devices_health():
    """Live Pull-SDK health for every registered reader the backend can reach.

    This is what the SpeedFace page uses so Online / users / firmware show up
    from a live TCP 4370 probe.
    """
    rows = [d for d in store.list_devices() if (d.get("lan_ip") or "").strip()]
    updated: list[str] = []
    failed: list[dict] = []

    def one(d: dict) -> tuple[str, bool, str | None]:
        report = _probe_registered(d)
        sn = d.get("serial_number") or ""
        if report.get("ok"):
            store.touch_device(sn, report)
            return sn, True, None
        return sn, False, report.get("error") or "no answer"

    if rows:
        workers = min(8, len(rows))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(one, d) for d in rows]
            for fut in as_completed(futs):
                sn, ok, err = fut.result()
                if ok:
                    updated.append(sn)
                else:
                    failed.append({"serial": sn, "error": err})
    return {
        "devices": store.list_devices(),
        "updated": updated,
        "failed": failed,
    }


@staff.post("/devices")
def create_device(body: DeviceCreate):
    lan_ip = body.lan_ip
    if lan_ip:
        try:
            lan_ip = net.parse_ipv4(lan_ip)
        except ValueError:
            raise HTTPException(400, "Enter a valid IPv4 address for the SpeedFace-V5L.")
    if not lan_ip:
        raise HTTPException(
            400, "LAN IP is required so this server can reach the SpeedFace-V5L.",
        )
    report = zkproto.probe_health(
        lan_ip, body.zk_port or net.ZK_TCP_PORT, body.zk_comm_key or 0,
    )
    serial = (report.get("serial") or body.serial_number or "").strip()
    if not serial:
        raise HTTPException(
            400,
            report.get("error")
            or "Could not read the hardware serial number. Check Comm Key and that this is a ZKTeco reader.",
        )
    try:
        row = store.create_device(
            serial, body.zone_id, lan_ip, body.zk_port, body.zk_comm_key,
            model=store.SPEEDFACE_MODEL,
            firmware=report.get("firmware"),
            platform=report.get("platform"),
            from_device=True,
        )
    except ValueError as e:
        raise HTTPException(409 if "already" in str(e).lower() else 400, str(e))
    if report.get("ok"):
        store.touch_device(row["serial_number"], report)
    # Register + push the app roster. Never formats the reader.
    device_ops.schedule_sync_device(row["id"])
    return store.get_device_public(row["id"]) or row


@staff.get("/devices/{device_id}")
def get_device(device_id: int):
    d = store.device_detail(device_id)
    if not d:
        raise HTTPException(404, "Device not found")
    return d


def _probe_saved_device(device_id: int) -> dict:
    """One Probe: live status plus the punch/ADMS check. Does not change people."""
    device = store.get_device(device_id)
    if not device:
        raise HTTPException(404, "Device not found")
    if not (device.get("lan_ip") or "").strip():
        raise HTTPException(400, "Device has no LAN IP.")
    try:
        report = device_ops.diagnose_comm(device)
    except LookupError:
        raise HTTPException(404, "Device not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except zkproto.ZkError as e:
        raise HTTPException(502, str(e))
    except OSError as e:
        raise HTTPException(502, str(e) or "The SpeedFace-V5L did not answer on TCP 4370.")
    ident = report.get("identity") or {}
    status = _health_flash({
        "firmware": ident.get("firmware"),
        "sizes": report.get("sizes"),
    })
    detail = (report.get("message") or "").strip()
    pub = store.get_device_public(device_id)
    return {
        "ok": True,
        "device": pub,
        "message": f"{status} {detail}".strip(),
        **{k: v for k, v in report.items() if k != "message"},
    }


@staff.post("/devices/{device_id}/health")
def probe_device_health(device_id: int):
    """Probe a saved reader: status, counts, and whether punches can be pulled."""
    return _probe_saved_device(device_id)


@staff.patch("/devices/{device_id}")
def patch_device(device_id: int, body: DeviceUpdate):
    if not store.get_device(device_id):
        raise HTTPException(404, "Device not found")
    lan_ip = body.lan_ip
    if lan_ip:
        try:
            lan_ip = net.parse_ipv4(lan_ip)
        except ValueError:
            raise HTTPException(400, "Enter a valid IPv4 address for the SpeedFace-V5L.")
    try:
        updated = store.update_device(
            device_id,
            zone_id=body.zone_id,
            lan_ip=lan_ip,
            zk_port=body.zk_port,
            zk_comm_key=body.zk_comm_key,
        )
    except ValueError as e:
        raise HTTPException(409 if "already" in str(e).lower() else 400, str(e))
    device_ops.schedule_sync_device(device_id)
    return updated


@staff.delete("/devices/{device_id}")
def delete_device(device_id: int):
    if not store.get_device(device_id):
        raise HTTPException(404, "Device not found")
    store.delete_device(device_id)
    return {"ok": True}


@staff.post("/devices/{device_id}/comm")
def test_device_comm(device_id: int):
    """Same as Probe. Kept so an older client that still posts /comm keeps working."""
    return _probe_saved_device(device_id)


@staff.post("/devices/{device_id}/action")
def device_action(device_id: int, body: DeviceActionBody):
    """Run Set time / Backup / Restart / Enable ADMS (worker owns punch collect + sync)."""
    try:
        result = device_ops.run_action(device_id, body.op)
    except LookupError:
        raise HTTPException(404, "Device not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except zkproto.ZkError as e:
        raise HTTPException(502, str(e))
    except OSError as e:
        raise HTTPException(502, str(e) or "The SpeedFace-V5L did not answer on TCP 4370.")
    pub = store.get_device_public(device_id)
    return {"ok": True, "device": pub, **result}


# ── Staff: attendance / shifts / live ────────────────────────────────────────

@staff.get("/punches")
def punch_logs(
    q: str = "",
    decision: str = "",
    zone_id: Optional[int] = None,
    device_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 0,
    page_size: int = 25,
):
    """Event log of SpeedFace punches — who, result, when, which reader."""
    for raw in (date_from, date_to):
        if raw and not re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
            raise HTTPException(400, "date_from / date_to must be YYYY-MM-DD")
    payload = store.list_punches(
        q=q,
        decision=decision,
        zone_id=zone_id,
        device_id=device_id,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )
    payload["devices"] = [
        {
            "id": d["id"],
            "serial": d.get("serial_number"),
            "zone": (d.get("location") or {}).get("name") if isinstance(d.get("location"), dict) else None,
        }
        for d in store.list_devices()
    ]
    return payload


@staff.get("/attendance")
def daily_attendance(zone_id: int, date: Optional[str] = None):
    date_str = date or to_local_date_string(datetime.now(timezone.utc))
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
        raise HTTPException(400, "date must be YYYY-MM-DD")
    attendance.ensure_absent_records(zone_id, date_str)
    rows = store.list_attendance_for_zone(zone_id, date_str)
    for r in rows:
        attendance.recompute_attendance_record(int(r["employee_id"]), date_str)
    rows = store.list_attendance_for_zone(zone_id, date_str)
    counts = {"PRESENT": 0, "LATE": 0, "ABSENT": 0, "INCOMPLETE": 0}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"date": date_str, "zone_id": zone_id, "rows": rows, "counts": counts}


@staff.get("/shifts")
def list_shifts():
    return store.list_shift_windows()


class ShiftBody(BaseModel):
    zone_id: Optional[int] = None
    name: str = "Shift"
    in_window_start: str
    in_window_end: str
    out_window_start: str


@staff.post("/shifts")
def create_shift(body: ShiftBody):
    for field in (body.in_window_start, body.in_window_end, body.out_window_start):
        if not _HHMM.match(field):
            raise HTTPException(400, "Use HH:mm format")
    name = (body.name or "").strip() or "Shift"
    return store.create_shift_window(
        body.zone_id, name, body.in_window_start, body.in_window_end, body.out_window_start,
    )


@staff.delete("/shifts/{window_id}")
def delete_shift(window_id: int):
    try:
        store.delete_shift_window(window_id)
    except ValueError as e:
        code = 404 if str(e) == "not found" else 400
        raise HTTPException(code, str(e))
    return {"ok": True}


# ── Device access hours (SpeedFace Time Periods) ─────────────────────────────

@staff.get("/access-schedules")
def list_access_schedules():
    return store.list_access_schedules()


class AccessScheduleBody(BaseModel):
    zone_id: Optional[int] = None
    name: str = "Access hours"
    always_open: bool = True
    days: Optional[dict] = None
    zk_tz_id: int = 1
    push: bool = True


@staff.post("/access-schedules")
def upsert_access_schedule(body: AccessScheduleBody):
    try:
        row = store.upsert_access_schedule(
            body.zone_id,
            name=body.name,
            always_open=body.always_open,
            days=body.days,
            zk_tz_id=body.zk_tz_id,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    push_result = None
    if body.push:
        try:
            push_result = device_ops.push_access_schedule(body.zone_id, force=True)
        except Exception as e:
            push_result = {"message": str(e), "results": []}
    return {"schedule": row, "push": push_result}


@staff.delete("/access-schedules/{schedule_id}")
def delete_access_schedule(schedule_id: int):
    try:
        store.delete_access_schedule(schedule_id)
    except ValueError as e:
        code = 404 if str(e) == "not found" else 400
        raise HTTPException(code, str(e))
    return {"ok": True}


@staff.post("/access-schedules/push")
def push_access_schedules(zone_id: Optional[int] = None):
    """Re-push the resolved schedule for a zone (or whole site) to readers."""
    return device_ops.push_access_schedule(zone_id, force=True)


@staff.get("/live-events")
def get_live_events(since: Optional[float] = None):
    return {"events": live_events.recent(since)}


# ── Staff: doors / access points ─────────────────────────────────────────────

class AccessPointCreate(BaseModel):
    name: str
    controller: str
    zone_id: Optional[int] = None
    hrm_device_id: Optional[int] = None
    relay_id: Optional[int] = None


class AccessPointUpdate(BaseModel):
    name: Optional[str] = None
    controller: Optional[str] = None
    zone_id: Optional[int] = None
    hrm_device_id: Optional[int] = None
    relay_id: Optional[int] = None


@staff.get("/doors")
def list_doors():
    return {"doors": store.list_access_points()}


@staff.post("/doors")
def create_door(body: AccessPointCreate):
    try:
        ap = store.create_access_point(
            body.name, body.controller, body.zone_id, body.hrm_device_id, body.relay_id,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.apply_access_point_to_cameras(ap["id"])
    return ap


@staff.patch("/doors/{ap_id}")
def patch_door(ap_id: int, body: AccessPointUpdate):
    if not store.get_access_point(ap_id):
        raise HTTPException(404, "Door not found")
    try:
        ap = store.update_access_point(ap_id, **body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(400, str(e))
    store.apply_access_point_to_cameras(ap_id)
    return ap


@staff.delete("/doors/{ap_id}")
def delete_door(ap_id: int):
    if not store.get_access_point(ap_id):
        raise HTTPException(404, "Door not found")
    store.delete_access_point(ap_id)
    return {"ok": True}
