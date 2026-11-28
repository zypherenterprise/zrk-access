"""Direct SpeedFace-V5L actions from this backend over TCP 4370.

ZRK Access and the readers share a factory LAN, so Health / Set time /
Backup / Restart / punch collection / auto sync talk to the device from
this process. Existing factory users are never deleted — INACTIVE PINs
are disabled only.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from datetime import datetime, timezone

from hrm import backups, net, punches, store, zkproto
from hrm.timezone import iso_utc, parse_iso, site_now_naive, site_tzinfo
from hrm.zkproto import ZkError, connected

OPS_TIMEOUT = float(os.getenv("VISION_HRM_DEVICE_TIMEOUT", "20"))
# Full auto-sync (users + FP push + disable) every N punch-poll ticks.
SYNC_EVERY_N_TICKS = max(1, int(os.getenv("VISION_HRM_SYNC_EVERY_N", "4")))

DEVICE_OPS = frozenset({
    "SET_TIME", "BACKUP", "RESTART", "ENABLE_ADMS", "APPLY_ACCESS",
    "FORMAT", "RETRIEVE",
})

_locks: dict[int, threading.RLock] = {}
_locks_guard = threading.Lock()
_push_timers: dict[str, threading.Timer] = {}
_sync_timers: dict[int, threading.Timer] = {}
_schedule_guard = threading.Lock()
_PUSH_DEBOUNCE_SECS = 1.5
_device_tick: dict[int, int] = {}
_device_tick_guard = threading.Lock()
# How long we starve TCP harvest/sync waiting for Acc to POST Type=9 faces.
_FACE_PULL_YIELD_MAX_SECS = float(os.getenv("VISION_HRM_FACE_PULL_YIELD_SECS", "600"))
_FACE_PULL_STARTED: dict[int, float] = {}


def device_lock(device_id: int) -> threading.RLock:
    with _locks_guard:
        lock = _locks.get(device_id)
        if lock is None:
            lock = threading.RLock()
            _locks[device_id] = lock
        return lock


def _lan(device: dict) -> tuple[str, int, int]:
    ip = (device.get("lan_ip") or "").strip()
    if not ip:
        raise ValueError("Device has no LAN IP.")
    return (
        ip,
        int(device.get("zk_port") or 4370),
        int(device.get("zk_comm_key") or 0),
    )


def _stamp_health(device: dict, client: zkproto.ZkClient | None = None) -> dict:
    ip, port, key = _lan(device)
    if client is not None:
        ident = client.identity()
        report = {
            "ok": True,
            "firmware": ident.firmware,
            "platform": ident.platform,
            "fpVersion": client.fp_version(),
            "deviceTime": client.device_time_iso(),
            "sizes": client.sizes(),
        }
    else:
        report = zkproto.probe_health(ip, port, key, timeout=OPS_TIMEOUT)
    if report.get("ok"):
        store.touch_device(device["serial_number"], report)
    return report


def run_action(device_id: int, op: str) -> dict:
    op = (op or "").strip().upper()
    if op not in DEVICE_OPS:
        raise ValueError(f"Unknown action {op}")
    device = store.get_device(device_id)
    if not device:
        raise LookupError("Device not found")
    _lan(device)
    lock = device_lock(device_id)
    if not lock.acquire(timeout=0.2):
        raise RuntimeError("This reader is already busy. Try again in a moment.")
    try:
        if op == "SET_TIME":
            return _set_time(device)
        if op == "RESTART":
            return _restart(device)
        if op == "BACKUP":
            return _backup(device)
        if op == "ENABLE_ADMS":
            return enable_adms(device)
        if op == "APPLY_ACCESS":
            return apply_access_to_device(device, force=True)
        if op == "FORMAT":
            return format_device(device)
        if op == "RETRIEVE":
            return retrieve_from_device(device)
        raise ValueError(f"Unknown action {op}")
    finally:
        lock.release()


def disable_pin(device: dict, pin: str) -> bool:
    """Disable a PIN on this reader without deleting the user."""
    pin = (pin or "").strip()
    if not pin:
        return False
    lock = device_lock(int(device["id"]))
    if not lock.acquire(timeout=8):
        return False
    try:
        ip, port, key = _lan(device)
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            return bool(client.enable_user(pin, False))
    finally:
        lock.release()


def collect_punches(device: dict, force: bool = False) -> dict:
    """Read attendance logs and ingest new rows. Skips if the reader is busy."""
    device_id = int(device["id"])
    lock = device_lock(device_id)
    got = lock.acquire(timeout=8) if force else lock.acquire(blocking=False)
    if not got:
        return {"skipped": True, "reason": "busy", "message": "Reader is busy."}
    try:
        ip, port, key = _lan(device)
        sizes = None
        adms = {}
        raw_len = 0
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            try:
                sizes = client.sizes()
            except ZkError:
                sizes = None
            try:
                adms = client.adms_options()
            except ZkError:
                adms = {}
            try:
                client.disable_device()
            except ZkError:
                pass
            raw = b""
            tx_raw = b""
            rows = []
            try:
                raw = client.get_attendance_raw()
                try:
                    tx_raw = client.get_transactions_raw()
                except ZkError:
                    tx_raw = b""
                rows = client.get_punch_records(att_raw=raw, tx_raw=tx_raw)
                raw_len = len(raw or b"") + len(tx_raw or b"")
            finally:
                try:
                    client.enable_device()
                except Exception:
                    pass
        since = parse_iso(device.get("last_punch_at"))
        payload = []
        newest = since
        for rec in rows:
            ts = rec.get("timestamp")
            if not isinstance(ts, datetime):
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=site_tzinfo())
            if since is not None and ts <= since:
                continue
            payload.append({
                "pin": str(rec.get("pin") or "").strip(),
                "punchedAt": iso_utc(ts),
                "verifyMode": str(rec.get("event") or rec.get("status") or rec.get("punch") or ""),
            })
            if newest is None or ts > newest:
                newest = ts
        result = punches.ingest_punches(
            device_id, payload, device.get("serial_number") or "",
        )
        if newest is not None and payload:
            store.set_last_punch_at(device_id, iso_utc(newest))
        store.touch_device(device.get("serial_number") or "", {
            "ok": True,
            "sizes": sizes,
        } if sizes else None)
        sn = device.get("serial_number") or "?"
        raw_n = len(rows)
        new_n = int(result.get("inserted") or 0)
        rec_n = (sizes or {}).get("records")
        print(
            f"[HRM] {sn}: punches {raw_n} parsed/{raw_len}b, "
            f"{len(payload)} new, {new_n} ingested"
            + (f", device records={rec_n}" if rec_n is not None else "")
            + (f", ADMS={adms}" if adms else "")
        )
        if raw_n == 0:
            print(
                f"[HRM] {sn}: ! ATTLOG and transaction table both empty. "
                "If the reader shows Verify-open events, run Test comm."
            )
            # Acc Acc: TCP named-table pull stays empty; punches only move over
            # ADMS DATA QUERY / realtime push. Queue that path when TCP is blank.
            try:
                from hrm import adms as adms_mod
                adms_mod.schedule_punch_harvest(device)
            except Exception as e:
                print(f"[HRM] {sn}: punch ADMS QUERY schedule: {e}")
        msg = f"Pulled {raw_n} punch(es), ingested {new_n}."
        if raw_n == 0:
            msg += " No ATTLOG or access-transaction rows."
        return {
            "skipped": False,
            "message": msg,
            "raw": raw_n,
            "deviceRecords": rec_n,
            "adms": adms,
            **result,
        }
    finally:
        lock.release()


def diagnose_comm(device: dict) -> dict:
    """Live Pull-SDK + ADMS-option + attlog test. Does not change device users."""
    device_id = int(device["id"])
    ip, port, key = _lan(device)
    http_ports = {}
    for hp in (80, 8088, 4371):
        http_ports[str(hp)] = net.probe_port(ip, hp, timeout=0.6)
    lock = device_lock(device_id)
    if not lock.acquire(timeout=8):
        raise RuntimeError("This reader is already busy. Try again in a moment.")
    try:
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            ident = client.identity()
            sizes = None
            fp_ver = None
            try:
                sizes = client.sizes()
            except ZkError:
                pass
            try:
                fp_ver = client.fp_version()
            except ZkError:
                fp_ver = None
            adms = {}
            try:
                adms = client.adms_options()
            except ZkError:
                pass
            device_time = None
            try:
                device_time = client.device_time_iso()
            except ZkError:
                pass
            raw = b""
            tx_raw = b""
            try:
                client.disable_device()
            except ZkError:
                pass
            try:
                raw = client.get_attendance_raw()
                try:
                    tx_raw = client.get_transactions_raw()
                except ZkError:
                    tx_raw = b""
                rows = client.get_punch_records(att_raw=raw, tx_raw=tx_raw)
            finally:
                try:
                    client.enable_device()
                except Exception:
                    pass
        store.touch_device(device.get("serial_number") or "", {
            "ok": True,
            "firmware": ident.firmware,
            "platform": ident.platform,
            "fpVersion": fp_ver,
            "sizes": sizes,
            "deviceTime": device_time,
        })
        sample = []
        for rec in rows[-8:]:
            ts = rec.get("timestamp")
            sample.append({
                "pin": rec.get("pin"),
                "timestamp": ts.isoformat() if isinstance(ts, datetime) else None,
                "status": rec.get("status"),
            })
        rec_n = (sizes or {}).get("records")
        talking = True
        hint = "Pull SDK answered. "
        if rows:
            hint += f"Decoded {len(rows)} user punch(es) (ATTLOG + transaction)."
        elif rec_n:
            hint += (
                f"Reader reports {rec_n} stored punch(es) but the Pull SDK "
                "returned none — configure Cloud Server (ADMS) to this backend."
            )
        else:
            hint += (
                "ATTLOG is empty (normal on SpeedFace access). "
                "Transaction table also had no user punches."
            )
        if adms:
            hint += f" ADMS options: {adms}."
        from hrm.adms import advertised_host_port
        host, aport = advertised_host_port()
        return {
            "ok": talking,
            "message": hint,
            "tcp4370": True,
            "identity": {
                "serial": ident.serial,
                "firmware": ident.firmware,
                "platform": ident.platform,
                "deviceTime": device_time,
            },
            "sizes": sizes,
            "adms": adms,
            "httpPorts": http_ports,
            "attlogBytes": len(raw or b""),
            "attlogParsed": len(zkproto.parse_attendance_records(raw or b"")),
            "transactionBytes": len(tx_raw or b""),
            "transactionParsed": len(rows),
            "attlogSample": sample,
            "lastPunchAt": device.get("last_punch_at"),
            "admsListen": f"http://{host}:{aport}/iclock/cdata" if host else None,
        }
    finally:
        lock.release()


def enable_adms(device: dict) -> dict:
    """Write this backend's address as the reader's Cloud Server / ADMS target."""
    from hrm.adms import advertised_host_port

    host, aport = advertised_host_port()
    if not host:
        raise ValueError(
            "Set VISION_HRM_ADMS_HOST to this server's factory-LAN IP "
            "(the reader cannot reach a Docker 172.x address)."
        )
    ip, port, key = _lan(device)
    written: list[str] = []
    failed: list[str] = []
    lock = device_lock(int(device["id"]))
    if not lock.acquire(timeout=8):
        raise RuntimeError("This reader is already busy. Try again in a moment.")
    try:
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            # SpeedFace firmwares split the cloud target across several keys.
            # ICLOCKSVR / ServerURL alone is not enough — many builds dial
            # getrequest (Type=9 face QUERY) and punch push off WebServerIP.
            # TransFlag MUST include BioData + EnrollFACE/ChgFACE or Acc never
            # POSTs Type=9 faces (Push SDK Table 2-1 + unified biodata).
            from hrm.adms import _FACE_TRANSFLAG

            pairs = (
                ("ICLOCKSVR", host),
                ("~ICLOCKSVR", host),
                ("WebServerIP", host),
                ("~WebServerIP", host),
                ("WebServerPort", str(aport)),
                ("~WebServerPort", str(aport)),
                ("ServerURL", f"http://{host}:{aport}"),
                ("ICLOCKURL", f"http://{host}:{aport}"),
                ("EnableAdms", "1"),
                ("~EnableAdms", "1"),
                ("IsSupportAdms", "1"),
                ("~IsSupportAdms", "1"),
                ("TransFlag", _FACE_TRANSFLAG),
                ("~TransFlag", _FACE_TRANSFLAG),
            )
            for name, value in pairs:
                if client.set_option(name, value):
                    written.append(f"{name}={value}")
                else:
                    failed.append(name)
            # Acc silently truncates TransFlag sometimes — verify face tags stuck.
            try:
                got = client._option(b"TransFlag") or ""
            except ZkError:
                got = ""
            if not (("BioData" in got) or ("EnrollFACE" in got)):
                failed.append("TransFlag(face tags missing after write)")
            else:
                written.append(f"TransFlag.readback={got}")
            try:
                client.refresh_data()
            except ZkError:
                pass
            _stamp_health(device, client)
    finally:
        lock.release()
    msg = (
        f"Pointed Cloud Server at {host}:{aport} ({len(written)} option(s) written)."
        f" On the reader also set Comm. > Cloud Server to that IP and port {aport}, then restart it."
    )
    if failed:
        msg += f" Reader ignored: {', '.join(failed)}."
    return {"message": msg, "written": written, "failed": failed, "host": host, "port": aport}


def apply_access_to_device(device: dict, *, force: bool = False, schedule: dict | None = None) -> dict:
    """Push Time Period + per-PIN AuthorizeTimezoneId to one Acc reader.

    Primary path: ADMS Push ``DATA UPDATE timezone`` / ``userauthorize``
    (SpeedFace Acc). TCP CMD_TZ / group / unlock is best-effort fallback.
    """
    from hrm.access_control import (
        classic_tz_payload,
        timezone_push_command,
        userauthorize_push_command,
    )

    device_id = int(device["id"])
    zone_id = device.get("zone_id")
    try:
        zone_id = int(zone_id) if zone_id is not None else None
    except (TypeError, ValueError):
        zone_id = None
    sched = schedule or store.get_access_schedule_for_zone(zone_id)
    days = sched.get("days") or {}
    tz_id = int(sched.get("zk_tz_id") or 1)
    always = bool(sched.get("always_open"))

    tz_cmd = timezone_push_command(tz_id, days)
    store.queue_push_command(device_id, tz_cmd, kind="ACCESS_TZ")

    pins: list[str] = []
    payload = store.employees_for_device(device_id)
    for emp in payload.get("employees") or []:
        pin = str(emp.get("devicePin") or "").strip()
        if pin:
            pins.append(pin)
    # Factory users (no app PIN) stay authorized so a Time Period rewrite
    # does not lock them out. App people who are not in this zone are revoked
    # instead: leaving them authorized is how a removed person still opens the door.
    known_pins = store.employee_pins()
    allowed = set(pins)
    try:
        ip, port, key = _lan(device)
        with connected(ip, port, key, timeout=min(8.0, OPS_TIMEOUT)) as client:
            for u in client.get_users():
                pin = str(u.get("user_id") or "").strip()
                if not pin or pin in allowed:
                    continue
                if pin in known_pins:
                    store.cancel_pending_pin_grants(device_id, pin)
                    uid = u.get("uid")
                    if uid is not None:
                        try:
                            client.delete_user(int(uid), pin)
                        except ZkError:
                            pass
                    continue
                pins.append(pin)
    except (ZkError, ValueError, OSError):
        pass

    auth_n = 0
    for pin in pins:
        store.queue_push_command(
            device_id,
            userauthorize_push_command(pin, tz_id),
            kind="ACCESS_AUTH",
        )
        auth_n += 1

    tcp_ok = False
    tcp_err = None
    if force:
        try:
            ip, port, key = _lan(device)
            with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
                client.disable_device()
                try:
                    client.set_timezone(tz_id, classic_tz_payload(tz_id, days))
                    try:
                        client.set_group_timezones(1, tz_id, 0, 0)
                    except ZkError:
                        pass
                    try:
                        client.set_unlock_combination(1, 1)
                    except ZkError:
                        pass
                    for u in client.get_users():
                        uid = u.get("uid")
                        if uid is None:
                            continue
                        try:
                            client.set_user_use_group_tz(int(uid))
                        except ZkError:
                            pass
                    tcp_ok = True
                finally:
                    try:
                        client.enable_device()
                    except Exception:
                        pass
        except (ZkError, ValueError, OSError) as e:
            tcp_err = str(e)

    sn = device.get("serial_number") or device_id
    print(
        f"[HRM] {sn}: queued access TZ={tz_id} "
        f"({'always' if always else 'custom'}) + {auth_n} userauthorize; "
        f"tcp={'ok' if tcp_ok else ('skip' if not force else f'fail:{tcp_err}')}"
    )
    msg = (
        f"Queued Time Period {tz_id} and {auth_n} user authorize command(s) "
        f"for ADMS Push. Reader applies them on the next getrequest "
        f"(Cloud Server must point at this app)."
    )
    if force and tcp_ok:
        msg += " Also wrote timezone over TCP 4370."
    elif force and tcp_err:
        msg += f" TCP write skipped ({tcp_err})."
    return {
        "message": msg,
        "tzId": tz_id,
        "alwaysOpen": always,
        "authorizeQueued": auth_n,
        "tcpOk": tcp_ok,
        "tcpError": tcp_err,
        "schedule": sched.get("name") or sched.get("summary"),
    }


def push_access_schedule(zone_id: int | None = None, *, force: bool = True) -> dict:
    """Save-time push: apply the schedule for this zone to matching readers."""
    sched = store.get_access_schedule_for_zone(zone_id)
    devices = store.devices_for_access_zone(zone_id)
    results = []
    for device in devices:
        try:
            results.append({
                "serial": device.get("serial_number"),
                "ok": True,
                **apply_access_to_device(device, force=force, schedule=sched),
            })
        except Exception as e:
            results.append({
                "serial": device.get("serial_number"),
                "ok": False,
                "message": str(e),
            })
    ok_n = sum(1 for r in results if r.get("ok"))
    return {
        "message": f"Pushed access hours to {ok_n}/{len(devices)} reader(s).",
        "schedule": sched,
        "results": results,
    }


def _set_time(device: dict) -> dict:
    from hrm.timezone import site_tzinfo
    ip, port, key = _lan(device)
    with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
        when = site_now_naive()
        client.set_time(when)
        shown = client.device_time_iso()
        _stamp_health(device, client)
    tz = site_tzinfo()
    tz_name = (os.getenv("VISION_HRM_TZ") or "").strip() or getattr(tz, "key", None) or "Asia/Karachi"
    return {
        "message": f"Reader clock set to {when.isoformat()} ({tz_name}).",
        "written": when.isoformat(),
        "deviceTime": shown,
    }


def _restart(device: dict) -> dict:
    ip, port, key = _lan(device)
    with connected(ip, port, key, timeout=min(OPS_TIMEOUT, 8.0)) as client:
        client.restart()
    return {"message": "Restart sent. The reader will come back in about a minute."}


def _backup(device: dict) -> dict:
    ip, port, key = _lan(device)
    with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
        client.disable_device()
        try:
            users = client.get_users()
            ident = client.identity()
            sizes = client.sizes()
            fp_ver = client.fp_version()
            device_time = client.device_time_iso()
        finally:
            client.enable_device()
    report = {
        "ok": True,
        "firmware": ident.firmware,
        "platform": ident.platform,
        "fpVersion": fp_ver,
        "deviceTime": device_time,
        "sizes": sizes,
    }
    store.touch_device(device["serial_number"], report)
    snapshot = json.dumps({
        "meta": {
            "serial": device["serial_number"],
            "firmware": ident.firmware,
            "fpVersion": fp_ver,
            "platform": ident.platform,
            "capturedAt": datetime.now(timezone.utc).isoformat(),
        },
        "health": report,
        "users": [
            {k: v for k, v in u.items() if k != "password"}
            for u in users
        ],
    }, default=str)
    saved = backups.save_backup(device["serial_number"], snapshot)
    bid = store.record_backup(
        device["id"],
        device["serial_number"],
        saved["storage_path"],
        saved["byte_size"],
        ident.firmware or device.get("firmware"),
        fp_ver or device.get("fp_version"),
        "roster + health",
        None,
    )
    return {
        "message": f"Backup saved ({len(users)} users, {saved['byte_size']} bytes).",
        "backupId": bid,
        "userCount": len(users),
    }


def _next_free_uid(used_uids: set[int]) -> int:
    n = 1
    while n in used_uids:
        n += 1
    used_uids.add(n)
    return n


def _find_existing_user(by_pin: dict, pin: str) -> dict | None:
    pin = (pin or "").strip()
    if not pin:
        return None
    if pin in by_pin:
        return by_pin[pin]
    want = store.pin_key(pin)
    for k, u in by_pin.items():
        if store.pin_key(k) == want:
            return u
    return None


def _upsert_user_on_client(
    client: zkproto.ZkClient,
    pin: str,
    name: str,
    by_pin: dict,
    used_uids: set[int],
) -> dict:
    prev = _find_existing_user(by_pin, pin)
    uid = int(prev["uid"]) if prev and prev.get("uid") is not None else _next_free_uid(used_uids)
    clean = (name or "").replace("\r", " ").replace("\n", " ").strip()[:24]
    user = {
        "uid": uid,
        "user_id": pin,
        "name": clean or (prev.get("name") if prev else "") or pin,
        "privilege": int(prev["privilege"]) if prev else 0,
        "password": (prev.get("password") if prev else "") or "",
        "group_id": (prev.get("group_id") if prev else None) or "1",
        "card": int(prev["card"]) if prev and prev.get("card") is not None else 0,
    }
    client.set_user(
        uid=user["uid"],
        user_id=user["user_id"],
        name=user["name"],
        privilege=user["privilege"],
        password=user["password"],
        group_id=user["group_id"],
        card=user["card"],
    )
    by_pin[pin] = user
    return user


def _devices_for_employee(safe_name: str) -> list[dict]:
    """Readers this person should appear on. Empty zones → no readers (fail-closed)."""
    out: list[dict] = []
    for did in store.get_target_device_ids(safe_name):
        d = store.get_device(did)
        if d and (d.get("lan_ip") or "").strip():
            out.append(d)
    return out


def _revoke_pin(device: dict, pin: str) -> None:
    """Remove this PIN from one reader. A timezone-0 update does not stop the door."""
    pin = (pin or "").strip()
    if not pin:
        return
    try:
        store.cancel_pending_pin_grants(int(device["id"]), pin)
    except Exception as e:
        print(f"[HRM] revoke queue {pin} on {device.get('serial_number')}: {e}")
    lock = device_lock(int(device["id"]))
    if not lock.acquire(timeout=8):
        raise RuntimeError("reader busy")
    try:
        ip, port, key = _lan(device)
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            match = next(
                (u for u in client.get_users() if str(u.get("user_id") or "").strip() == pin),
                None,
            )
            if match is None or match.get("uid") is None:
                return
            client.delete_user(int(match["uid"]), pin)
    finally:
        lock.release()


def push_employee(safe_name: str) -> dict:
    """Write one employee onto the readers for their zones.

    On every other reader the user record is deleted, so the door cannot
    verify them there. Putting them back on the zone enrolls them again.
    """
    emp = store.get_employee_by_name(safe_name)
    pin = str((emp or {}).get("device_pin") or "").strip()
    gone = (not emp) or bool(emp.get("deleted_at")) or str((emp or {}).get("status") or "").upper() == "INACTIVE"
    if gone:
        if pin:
            for device in store.list_devices(with_lan=True):
                try:
                    _revoke_pin(device, pin)
                except Exception as e:
                    print(f"[HRM] revoke {pin} on {device.get('serial_number')}: {e}")
        why = "No employee row." if not emp else (
            "Employee is inactive." if emp and str(emp.get("status") or "").upper() == "INACTIVE"
            else "Employee was removed."
        )
        return {"written": 0, "devices": [], "revoked": bool(pin), "message": why}
    if not pin:
        return {"written": 0, "devices": [], "message": "Employee has no PIN."}
    name = str(emp.get("safe_name") or safe_name).replace("_", " ").title()
    written = 0
    failed: list[dict] = []
    touched: list[str] = []
    targets = _devices_for_employee(safe_name)
    target_ids = {int(d["id"]) for d in targets}
    for device in targets:
        lock = device_lock(int(device["id"]))
        if not lock.acquire(timeout=8):
            failed.append({"serial": device.get("serial_number"), "error": "busy"})
            continue
        try:
            ip, port, key = _lan(device)
            with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
                client.disable_device()
                try:
                    existing = client.get_users()
                    by_pin = {str(u.get("user_id") or "").strip(): u for u in existing}
                    used_uids = {int(u["uid"]) for u in existing if u.get("uid") is not None}
                    _upsert_user_on_client(client, pin, name, by_pin, used_uids)
                    try:
                        client.enable_user(pin, True)
                    except ZkError:
                        pass
                    client.refresh_data()
                    _stamp_health(device, client)
                    written += 1
                    touched.append(str(device.get("serial_number") or device["id"]))
                finally:
                    client.enable_device()
        except (ZkError, ValueError, OSError) as e:
            failed.append({"serial": device.get("serial_number"), "error": str(e)})
        finally:
            lock.release()
    revoked = 0
    for device in store.list_devices(with_lan=True):
        if int(device["id"]) in target_ids:
            continue
        try:
            _revoke_pin(device, pin)
            revoked += 1
        except Exception as e:
            failed.append({"serial": device.get("serial_number"), "error": str(e)})
    msg = f"Pushed PIN {pin} to {written} reader{'s' if written != 1 else ''}."
    if revoked:
        msg += f" Removed from {revoked} other reader{'s' if revoked != 1 else ''}."
    if failed:
        msg += f" {len(failed)} failed."
    return {
        "written": written, "failed": failed, "devices": touched,
        "revoked": revoked, "message": msg,
    }


def schedule_push_employee(safe_name: str) -> None:
    """Debounced background push so enroll/zone edits do not block the HTTP request."""
    safe_name = (safe_name or "").strip()
    if not safe_name:
        return
    with _schedule_guard:
        prev = _push_timers.pop(safe_name, None)
        if prev is not None:
            prev.cancel()
        t = threading.Timer(_PUSH_DEBOUNCE_SECS, _run_scheduled_push, args=(safe_name,))
        t.daemon = True
        _push_timers[safe_name] = t
        t.start()


def _run_scheduled_push(safe_name: str) -> None:
    with _schedule_guard:
        _push_timers.pop(safe_name, None)
    try:
        result = push_employee(safe_name)
        print(f"[HRM] auto-push {safe_name}: {result.get('message')}")
    except Exception as e:
        print(f"[HRM] auto-push {safe_name}: {e}")


def format_device(device: dict) -> dict:
    """Clear the reader, then write the app roster back onto it.

    The only path that wipes a SpeedFace. Adding a reader must not call this.
    """
    ip, port, key = _lan(device)
    with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
        client.disable_device()
        try:
            client.clear_data()
        finally:
            try:
                client.enable_device()
            except Exception:
                pass
    pushed = _sync_users(device)
    return {
        "message": (
            "Reader cleared, then the app roster was written back. "
            + str(pushed.get("message") or "")
        ).strip(),
        "cleared": True,
        "written": pushed.get("written"),
        "templatesWritten": pushed.get("templatesWritten"),
    }


def retrieve_from_device(device: dict) -> dict:
    """Copy people and fingerprints from the reader into the app.

    Existing app rows win. The reader is not cleared and not rewritten.
    """
    import base64 as _b64

    ip, port, key = _lan(device)
    zone_id = device.get("zone_id")
    try:
        zone_id = int(zone_id) if zone_id is not None else None
    except (TypeError, ValueError):
        zone_id = None
    with connected(ip, port, key, timeout=max(OPS_TIMEOUT, 90.0)) as client:
        client.disable_device()
        try:
            users = client.get_users()
            try:
                templates = client.list_templates()
            except ZkError:
                templates = []
            _stamp_health(device, client)
        finally:
            try:
                client.enable_device()
            except Exception:
                pass
    by_uid = {int(u["uid"]): u for u in users if u.get("uid") is not None}
    created = 0
    kept = 0
    fingers = 0
    for user in users:
        pin = str(user.get("user_id") or "").strip()
        if not pin or pin == "0":
            continue
        outcome = store.import_reader_user(pin, str(user.get("name") or ""), zone_id)
        if outcome == "created":
            created += 1
        else:
            kept += 1
    for tmpl in templates:
        user = by_uid.get(int(tmpl.get("uid") or -1))
        if not user:
            continue
        pin = str(user.get("user_id") or "").strip()
        blob = tmpl.get("tmp") or b""
        if not pin or not blob:
            continue
        emp = store.get_employee_by_pin(pin)
        if not emp:
            continue
        have = {
            int(t.get("fid") or 0)
            for t in store.parse_fingerprint_template(emp.get("fingerprint_template"))
            if t.get("tmp")
        }
        fid = int(tmpl.get("fid") or 0)
        if fid in have:
            continue
        if store.add_fingerprint(
            emp["safe_name"],
            fid,
            _b64.b64encode(blob).decode("ascii"),
            source="device_retrieve",
        ):
            fingers += 1
    return {
        "message": (
            f"Retrieved {created} new people from the reader"
            f" ({kept} already in the app, {fingers} fingerprints copied)."
            " Existing app records were left as they are."
        ),
        "created": created,
        "kept": kept,
        "fingerprints": fingers,
    }


def schedule_sync_device(device_id: int) -> None:
    """After a reader is added or its zone changes, write current app PINs onto it.

    Additive only. This never clears the reader — Format is the only wipe.
    """
    try:
        did = int(device_id)
    except (TypeError, ValueError):
        return
    with _schedule_guard:
        prev = _sync_timers.pop(did, None)
        if prev is not None:
            prev.cancel()
        t = threading.Timer(_PUSH_DEBOUNCE_SECS, _run_scheduled_sync, args=(did,))
        t.daemon = True
        _sync_timers[did] = t
        t.start()


def _run_scheduled_sync(device_id: int) -> None:
    with _schedule_guard:
        _sync_timers.pop(device_id, None)
    device = store.get_device(device_id)
    if not device:
        return
    lock = device_lock(device_id)
    if not lock.acquire(timeout=8):
        print(f"[HRM] auto-sync device {device_id}: busy")
        return
    try:
        result = _sync_users(device)
        print(f"[HRM] auto-sync device {device_id}: {result.get('message')}")
    except Exception as e:
        print(f"[HRM] auto-sync device {device_id}: {e}")
    finally:
        lock.release()


def _sync_users(device: dict) -> dict:
    """Push ACTIVE zone members (PIN + FP).

    An app person who is not in this zone is deleted from this reader.
    Factory users who are not in the app are left alone.

    Unzoned readers get nobody until a zone is assigned (fail-closed).
    Type=9 face push is scheduled via the ADMS command queue when the reader
    is SpeedFace / Visilight (see hrm.adms).
    """
    payload = store.employees_for_device(device["id"])
    employees = payload.get("employees") or []
    disable_pins = [p for p in (payload.get("disablePins") or []) if p]
    ip, port, key = _lan(device)
    written = 0
    templates_written = 0
    disabled = 0
    failed: list[dict] = []
    existing_count = 0
    fp_version = str(device.get("fp_version") or "").strip()
    with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
        client.disable_device()
        try:
            try:
                client.set_time()
            except ZkError:
                pass
            try:
                fp_version = str(client.fp_version() or fp_version or "").strip()
            except ZkError:
                pass
            existing = client.get_users()
            existing_count = len(existing)
            by_pin = {str(u.get("user_id") or "").strip(): u for u in existing}
            used_uids = {int(u["uid"]) for u in existing if u.get("uid") is not None}
            allowed_pins = {
                str(emp.get("devicePin") or "").strip() for emp in employees
            }
            known_pins = store.employee_pins()
            for pin in by_pin:
                if pin and pin not in allowed_pins and pin in known_pins and pin not in disable_pins:
                    disable_pins.append(pin)
            for emp in employees:
                pin = str(emp.get("devicePin") or "").strip()
                if not pin:
                    continue
                try:
                    user = _upsert_user_on_client(
                        client, pin, str(emp.get("name") or ""), by_pin, used_uids,
                    )
                    try:
                        client.enable_user(pin, True)
                    except ZkError:
                        pass
                    written += 1
                    for finger in emp.get("fingers") or []:
                        tmp_b64 = finger.get("tmp")
                        if not tmp_b64:
                            continue
                        tver = str(finger.get("fp_version") or "").strip()
                        if fp_version and tver and fp_version != tver:
                            failed.append({
                                "pin": pin,
                                "error": f"fp_version {tver} != device {fp_version}",
                            })
                            continue
                        try:
                            blob = base64.b64decode(tmp_b64)
                        except Exception:
                            failed.append({"pin": pin, "error": "bad fingerprint base64"})
                            continue
                        if not blob:
                            continue
                        try:
                            client.set_template(
                                int(user["uid"]), int(finger.get("fid") or 0), blob, user=user,
                            )
                            templates_written += 1
                        except ZkError as e:
                            failed.append({"pin": pin, "error": str(e)})
                except ZkError as e:
                    failed.append({"pin": pin, "error": str(e)})
            for pin in disable_pins:
                user = by_pin.get(pin)
                if not user or user.get("uid") is None:
                    continue
                try:
                    store.cancel_pending_pin_grants(int(device["id"]), pin)
                    client.delete_user(int(user["uid"]), pin)
                    disabled += 1
                except ZkError as e:
                    failed.append({"pin": pin, "error": str(e)})
            client.refresh_data()
            health = _stamp_health(device, client)
            health = dict(health or {})
            health["lastAutoSyncAt"] = iso_utc(datetime.now(timezone.utc))
            health["lastAutoSync"] = {
                "written": written,
                "templates": templates_written,
                "disabled": disabled,
                "failed": len(failed),
            }
            store.touch_device(device["serial_number"], health)
        finally:
            client.enable_device()

    # Schedule Type=9 face push/query for Visilight readers (ADMS path).
    try:
        from hrm import adms as adms_mod
        adms_mod.schedule_face_sync(device)
    except Exception as e:
        print(f"[HRM] face sync schedule: {e}")

    # Keep Acc Time Period / userauthorize aligned with the app schedule.
    try:
        apply_access_to_device(device, force=False)
    except Exception as e:
        print(f"[HRM] access schedule push: {e}")

    msg = (
        f"Synced {written} user(s), {templates_written} fingerprint(s);"
        f" removed {disabled} PIN(s) that do not belong on this reader."
    )
    if failed:
        msg += f" {len(failed)} failed."
    msg += f" {existing_count} device user(s) left on reader."
    return {
        "message": msg,
        "written": written,
        "templatesWritten": templates_written,
        "disabled": disabled,
        "failed": failed,
        "deviceUserCount": existing_count,
        "employeeCount": len(employees),
    }


def harvest_biometrics(device: dict, force: bool = False) -> dict:
    """Pull fingerprints from the reader into hrm_employees for known PINs."""
    device_id = int(device["id"])
    lock = device_lock(device_id)
    got = lock.acquire(timeout=8) if force else lock.acquire(blocking=False)
    if not got:
        return {"skipped": True, "reason": "busy", "message": "Reader is busy."}
    harvested = 0
    skipped = 0
    try:
        ip, port, key = _lan(device)
        sn = str(device.get("serial_number") or "")
        with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
            client.disable_device()
            try:
                fp_ver = ""
                try:
                    fp_ver = str(client.fp_version() or "").strip()
                except ZkError:
                    pass
                users = client.get_users()
                by_uid = {int(u["uid"]): u for u in users if u.get("uid") is not None}
                templates = client.list_templates()
                for t in templates:
                    uid = int(t.get("uid") or 0)
                    fid = int(t.get("fid") or 0)
                    blob = t.get("tmp")
                    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 64:
                        skipped += 1
                        continue
                    user = by_uid.get(uid)
                    if not user:
                        skipped += 1
                        continue
                    pin = str(user.get("user_id") or "").strip()
                    emp = store.get_employee_by_pin(pin) if pin else None
                    if not emp:
                        skipped += 1
                        continue
                    # Only harvest onto people who belong on this reader.
                    if device_id not in store.get_target_device_ids(emp["safe_name"]):
                        skipped += 1
                        continue
                    tmp = base64.b64encode(bytes(blob)).decode("ascii")
                    if store.add_fingerprint(
                        emp["safe_name"],
                        fid,
                        tmp,
                        fp_version=fp_ver or None,
                        source="device_harvest",
                        enrolled_on=sn or None,
                    ):
                        harvested += 1
                health = _stamp_health(device, client)
                health = dict(health or {})
                health["lastHarvestAt"] = iso_utc(datetime.now(timezone.utc))
                health["lastHarvest"] = {"fingerprints": harvested, "skipped": skipped}
                store.touch_device(sn, health)
            finally:
                client.enable_device()
        # Ask ADMS path to QUERY biodata Type=9 when the device pushes next.
        try:
            from hrm import adms as adms_mod
            adms_mod.schedule_face_harvest(device)
        except Exception as e:
            print(f"[HRM] face harvest schedule: {e}")
    finally:
        lock.release()
    return {
        "message": f"Harvested {harvested} fingerprint(s).",
        "harvested": harvested,
        "skipped": skipped,
    }


def remove_fingerprint_everywhere(safe_name: str, fid: int) -> dict:
    """Delete one finger from DB targets' readers (best-effort TCP delete)."""
    emp = store.get_employee_by_name(safe_name)
    if not emp:
        return {"removed": 0, "failed": [], "message": "Employee not found."}
    pin = str(emp.get("device_pin") or "").strip()
    removed = 0
    failed: list[dict] = []
    for device in _devices_for_employee(safe_name):
        lock = device_lock(int(device["id"]))
        if not lock.acquire(timeout=8):
            failed.append({"serial": device.get("serial_number"), "error": "busy"})
            continue
        try:
            ip, port, key = _lan(device)
            with connected(ip, port, key, timeout=OPS_TIMEOUT) as client:
                client.disable_device()
                try:
                    users = client.get_users()
                    match = next(
                        (u for u in users if str(u.get("user_id") or "").strip() == pin),
                        None,
                    )
                    if not match:
                        continue
                    if client.delete_template(int(match["uid"]), int(fid)):
                        removed += 1
                    else:
                        failed.append({
                            "serial": device.get("serial_number"),
                            "error": "delete rejected",
                        })
                finally:
                    client.enable_device()
        except (ZkError, ValueError, OSError) as e:
            failed.append({"serial": device.get("serial_number"), "error": str(e)})
        finally:
            lock.release()
    return {
        "removed": removed,
        "failed": failed,
        "message": f"Removed fingerprint {fid} from {removed} reader(s).",
    }


def service_device(device: dict) -> dict:
    """One worker pass: punches, harvest FP, and periodic full sync."""
    device_id = int(device["id"])
    # Acc face pull uses the reader's HTTP client; TCP disable_device every
    # tick aborts that. Yield while BioDataStamp/QUERY is in flight, and
    # briefly while this SpeedFace still has zero harvested Type=9 faces —
    # otherwise the first TCP harvest after boot races Acc's ADMS reconnect.
    # Cap the "needs faces" yield so a dead Acc HTTP client cannot starve
    # punch/FP sync forever (operator must toggle Cloud Server on the reader).
    try:
        from hrm import adms as adms_mod
        from hrm import store as store_mod
        # Punch catch-up is ADMS-only (HTTP getrequest). Queue it even while
        # TCP is quiet for faces — otherwise offline punches never land.
        adms_mod.schedule_punch_harvest(device)
        yield_adms = adms_mod.tcp_should_yield_for_adms(device_id)
        if adms_mod.is_speedface(device):
            emps = store_mod.employees_for_device(device_id).get("employees") or []
            needs_faces = bool(emps) and not any(e.get("faces") for e in emps)
            if needs_faces:
                started = _FACE_PULL_STARTED.setdefault(device_id, time.time())
                if (time.time() - started) < _FACE_PULL_YIELD_MAX_SECS:
                    adms_mod.schedule_face_harvest(device)
                    adms_mod._quiet_tcp_for_device(device, secs=90.0)
                    yield_adms = True
                else:
                    # Give up the hard yield; keep the push command queued.
                    adms_mod.schedule_face_harvest(device)
            else:
                _FACE_PULL_STARTED.pop(device_id, None)
        if yield_adms:
            until = adms_mod._ADMS_QUIET_UNTIL.get(device_id, 0.0)
            if until and (until - time.time()) > 80:
                print(
                    f"[HRM] {device.get('serial_number') or device_id}: "
                    "yielding TCP for Acc face pull"
                )
            return {
                "punch": {"skipped": True, "reason": "adms_face_pull"},
                "harvest": {"skipped": True, "reason": "adms_face_pull", "harvested": 0},
                "sync": {"skipped": True, "reason": "adms_face_pull"},
            }
    except Exception:
        pass
    punch = collect_punches(device)
    harvest = {"harvested": 0}
    sync = None
    with _device_tick_guard:
        n = _device_tick.get(device_id, 0) + 1
        _device_tick[device_id] = n
        do_sync = (n % SYNC_EVERY_N_TICKS) == 0
    try:
        harvest = harvest_biometrics(device)
    except (ZkError, ValueError, OSError) as e:
        harvest = {"error": str(e), "harvested": 0}
    if do_sync:
        lock = device_lock(device_id)
        if lock.acquire(blocking=False):
            try:
                sync = _sync_users(device)
            finally:
                lock.release()
        else:
            sync = {"skipped": True, "reason": "busy"}
    return {"punch": punch, "harvest": harvest, "sync": sync}
