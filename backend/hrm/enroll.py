"""In-process SpeedFace fingerprint enrollment.

The dashboard starts a session; this module owns the TCP 4370 reader
session. Templates are never printed. The reader is always re-enabled.
"""
from __future__ import annotations

import base64
import os
import threading
import time

from hrm import device_ops, store, zkproto
from hrm.zkproto import EnrollCancelled, EnrollNotSupported, EnrollTimeout, ZkError, connected

ENROLL_TIMEOUT = float(os.getenv("VISION_ZK_ENROLL_TIMEOUT", "90"))
READER_OFFLINE_SECS = 30

FIRMWARE_REJECT = (
    "This reader did not accept remote enrollment. Enroll on its menu instead "
    "or use the desk scanner."
)


def push_enroll_command(kind: str, pin: str, *, fid: int = 0) -> tuple[str, str]:
    """ZKTeco Push protocol 12.6 — the commands ZKBio sends to open the panel.

    Face must be ``ENROLL_BIO TYPE=9`` first (visible light). A ``Type=`` field
    after PIN, or ``NO=0``, is a different command: the reader ACKs it and
    never opens the capture screen. Fingerprint is ``ENROLL_FP``, not TCP
    ``STARTENROLL`` (that call blanks the SpeedFace screen).
    """
    pin = (pin or "").strip()
    if not pin:
        raise ValueError("Employee has no device PIN")
    which = (kind or "").strip().lower()
    if which == "face":
        # This SpeedFace (DeviceType=acc) answers ENROLL_BIO with Return=-725
        # and does not open the camera, with or without CardNo=. On-device
        # User Mgt is what actually captures a face on this firmware.
        return (
            "ENROLL_BIO",
            f"ENROLL_BIO TYPE=9\tPIN={pin}\tRETRY=3\tOVERWRITE=1",
        )
    if which in ("fingerprint", "fp"):
        finger = int(fid)
        if finger < 0 or finger > 9:
            raise ValueError("Finger index must be 0-9")
        return (
            "ENROLL_FP",
            f"ENROLL_FP PIN={pin}\tFID={finger}\tRETRY=3\tOVERWRITE=1",
        )
    raise ValueError("kind must be face or fingerprint")


def userinfo_command(pin: str, name: str) -> str:
    """Acc user row. Attendance USERINFO is rejected on this SpeedFace (Return=-629)."""
    label = (name or pin).replace("\t", " ")[:24]
    return (
        f"DATA UPDATE user Pin={pin}\tName={label}\tPrivilege=0\tPassword=\tCardNo=\tGroup=1"
    )


def queue_reader_enroll(device_id: int, pin: str, kind: str, *, fid: int = 0, name: str = "") -> dict:
    """Queue the SDK user row, then one remote enroll. Hold every other command."""
    import database

    cmd_kind, push = push_enroll_command(kind, pin, fid=fid)
    user_push = userinfo_command(pin, name or pin)
    conn = database._conn()
    try:
        with conn:
            conn.execute(
                "UPDATE hrm_device_commands SET status = 'DEFERRED',"
                " result_message = 'held for remote enroll'"
                " WHERE device_id = ? AND status = 'PENDING'",
                (int(device_id),),
            )
    finally:
        conn.close()
    user = store.queue_push_command(int(device_id), user_push, kind="USERINFO")
    queued = store.queue_push_command(int(device_id), push, kind=cmd_kind)
    print(
        f"[HRM] queued USERINFO id={user.get('id')} then {cmd_kind} id={queued.get('id')}"
        f" pin={pin} device={int(device_id)}"
    )
    return {"kind": cmd_kind, "push": push, "user_command_id": user.get("id"), **queued}


HARVEST_MISS = "The reader reported success but no fingerprint was saved. Try again."
NO_FINGER = "No finger was detected in time. Try again."
INTERRUPTED = "Enrollment was interrupted. The reader has been re-enabled."
GENERIC_FAIL = "Enrollment failed. The reader has been re-enabled."

_cancel: dict[int, threading.Event] = {}
_cancel_guard = threading.Lock()


def _actor(session: dict | None) -> str:
    if not session:
        return "console"
    return str(
        session.get("username")
        or session.get("email")
        or session.get("name")
        or session.get("role")
        or "console"
    )


def signal_cancel(session_id: int) -> None:
    with _cancel_guard:
        ev = _cancel.get(int(session_id))
    if ev is not None:
        ev.set()


def start_enroll_thread(session_id: int) -> None:
    ev = threading.Event()
    with _cancel_guard:
        _cancel[int(session_id)] = ev
    threading.Thread(
        target=_run_session,
        args=(int(session_id), ev),
        daemon=True,
        name=f"hrm-enroll-{session_id}",
    ).start()


def cancel_session(session_id: int, *, reason: str = "cancelled") -> None:
    row = store.get_enroll_session(session_id)
    if not row:
        return
    if row.get("status") in store.ENROLL_ACTIVE:
        if reason == "timeout":
            store.update_enroll_session(session_id, status="timeout", error=INTERRUPTED)
        else:
            store.update_enroll_session(session_id, status="cancelled")
    signal_cancel(session_id)


def disable_pin_everywhere(pin: str, *, reason: str = "") -> None:
    """Best-effort disable on every LAN reader. Never deletes factory users."""
    pin = (pin or "").strip()
    if not pin:
        return
    threading.Thread(
        target=_disable_pin_everywhere,
        args=(pin, reason),
        daemon=True,
        name="hrm-disable-pin",
    ).start()


def _disable_pin_everywhere(pin: str, reason: str) -> None:
    why = reason or "disable"
    for d in store.list_devices(with_lan=True):
        sn = d.get("serial_number") or "?"
        try:
            ok = device_ops.disable_pin(d, pin)
            if not ok:
                print(f"[HRM] could not disable PIN {pin} on {sn} ({why})")
        except Exception as e:
            print(f"[HRM] could not disable PIN {pin} on {sn}: {e}")


def _next_uid(used: set[int]) -> int:
    n = 1
    while n in used:
        n += 1
    used.add(n)
    return n


def _ensure_user(client: zkproto.ZkClient, pin: str, name: str) -> dict:
    users = client.get_users()
    by_pin = {str(u.get("user_id") or "").strip(): u for u in users}
    if pin in by_pin:
        return by_pin[pin]
    used = {int(u["uid"]) for u in users if u.get("uid") is not None}
    uid = _next_uid(used)
    client.set_user(
        uid=uid,
        user_id=pin,
        name=(name or pin)[:24],
        privilege=0,
    )
    try:
        client.refresh_data()
    except ZkError:
        pass
    users = client.get_users()
    by_pin = {str(u.get("user_id") or "").strip(): u for u in users}
    return by_pin.get(pin) or {"uid": uid, "user_id": pin, "privilege": 0, "name": name}


def _harvest(client: zkproto.ZkClient, uid: int, fid: int) -> bytes | None:
    try:
        rows = client.list_templates()
    except ZkError:
        rows = []
    for rec in rows:
        if int(rec.get("uid") or -1) == int(uid) and int(rec.get("fid") or -1) == int(fid):
            blob = rec.get("tmp")
            if isinstance(blob, (bytes, bytearray)) and blob:
                return bytes(blob)
    try:
        one = client.get_user_template(uid, fid)
    except ZkError:
        one = None
    if one and isinstance(one.get("tmp"), (bytes, bytearray)) and one["tmp"]:
        return bytes(one["tmp"])
    return None


def _push_to_targets(
    emp: dict,
    enroll_device: dict,
    fid: int,
    blob: bytes,
    fp_version: str | None,
) -> None:
    targets = store.get_target_device_ids(emp["safe_name"])
    pin = str(emp.get("device_pin") or "").strip()
    name = str(emp.get("safe_name") or "").replace("_", " ").title()[:24]
    enroll_ver = (fp_version or enroll_device.get("fp_version") or "").strip()
    for tid in targets:
        target = store.get_device(tid)
        if not target or not (target.get("lan_ip") or "").strip():
            continue
        tver = str(target.get("fp_version") or "").strip()
        if enroll_ver and tver and enroll_ver != tver:
            store.record_device_sync(
                emp["id"], tid, ok=False,
                error=f"fp_version {tver} != {enroll_ver}",
            )
            continue
        sn = target.get("serial_number") or "?"
        try:
            _push_one(target, pin, name, fid, blob)
            store.record_device_sync(emp["id"], tid, ok=True)
        except Exception as e:
            print(f"[HRM] push template {sn} pin={pin}: {e}")
            store.record_device_sync(emp["id"], tid, ok=False, error=str(e)[:200])


def _push_one(device: dict, pin: str, name: str, fid: int, blob: bytes) -> None:
    ip, port, key = device_ops._lan(device)
    lock = device_ops.device_lock(int(device["id"]))
    if not lock.acquire(timeout=8):
        raise RuntimeError("reader busy")
    try:
        with connected(ip, port, key, timeout=device_ops.OPS_TIMEOUT) as client:
            client.disable_device()
            try:
                user = _ensure_user(client, pin, name)
                client.set_template(int(user["uid"]), int(fid), blob, user=user)
            finally:
                client.enable_device()
    finally:
        lock.release()


def _run_session(session_id: int, cancel_event: threading.Event) -> None:
    row = store.get_enroll_session(session_id)
    if not row:
        with _cancel_guard:
            _cancel.pop(session_id, None)
        return
    device = store.get_device(int(row["device_id"]))
    emp = store.get_employee(int(row["employee_id"]))
    if not device or not emp:
        store.update_enroll_session(session_id, status="failed", error="Employee or reader missing.")
        with _cancel_guard:
            _cancel.pop(session_id, None)
        return
    pin = str(emp.get("device_pin") or "").strip()
    fid = int(row.get("fid") or 0)
    sn = device.get("serial_number") or "?"
    display = str(emp.get("safe_name") or "").replace("_", " ").title()[:24]
    lock = device_ops.device_lock(int(device["id"]))
    lock_held = False
    if not lock.acquire(timeout=5):
        store.update_enroll_session(
            session_id, status="failed",
            error="This reader is already busy. Try again in a moment.",
        )
        with _cancel_guard:
            _cancel.pop(session_id, None)
        return
    lock_held = True
    client = None
    stored = False
    blob: bytes | None = None
    fp_ver = device.get("fp_version")
    try:
        if cancel_event.is_set() or (store.get_enroll_session(session_id) or {}).get("status") in store.ENROLL_TERMINAL:
            return
        store.update_enroll_session(session_id, status="starting")
        ip, port, key = device_ops._lan(device)
        client = zkproto.ZkClient(ip, port, key, timeout=max(device_ops.OPS_TIMEOUT, 8.0))
        client.connect()
        user = _ensure_user(client, pin, display)
        uid = int(user["uid"])
        if cancel_event.is_set():
            store.update_enroll_session(session_id, status="cancelled")
            return
        store.update_enroll_session(session_id, status="waiting")
        exp = store._parse_sql_ts(row.get("expires_at"))
        remain = ENROLL_TIMEOUT - 10.0
        if exp is not None:
            remain = min(remain, max(8.0, (exp.timestamp() - time.time()) - 5.0))
        deadline = time.monotonic() + max(8.0, remain)

        def on_progress(presses: int, score: int) -> None:
            store.update_enroll_session(
                session_id, status="pressing", presses=presses, last_score=score,
            )

        try:
            client.enroll_fingerprint(pin, fid, on_progress, cancel_event, deadline)
        except EnrollNotSupported:
            store.update_enroll_session(session_id, status="failed", error=FIRMWARE_REJECT)
            return
        except EnrollCancelled:
            current = store.get_enroll_session(session_id)
            if current and current.get("status") not in store.ENROLL_TERMINAL:
                store.update_enroll_session(session_id, status="cancelled")
            return
        except EnrollTimeout:
            current = store.get_enroll_session(session_id)
            if current and current.get("status") == "timeout":
                return
            store.update_enroll_session(session_id, status="timeout", error=NO_FINGER)
            return

        current = store.get_enroll_session(session_id)
        if current and current.get("status") in store.ENROLL_TERMINAL:
            return
        store.update_enroll_session(session_id, status="merged")
        try:
            fp_ver = client.fp_version() or fp_ver
        except ZkError:
            pass
        client.disable_device()
        try:
            blob = _harvest(client, uid, fid)
        finally:
            client.enable_device()
        if not blob:
            store.update_enroll_session(session_id, status="failed", error=HARVEST_MISS)
            return
        store.update_enroll_session(session_id, status="harvested")
        tmp = base64.b64encode(blob).decode("ascii")
        last = (store.get_enroll_session(session_id) or {}).get("last_score")
        store.add_fingerprint(
            emp["safe_name"],
            fid,
            tmp,
            fp_version=fp_ver,
            source="reader_remote",
            quality=int(last) if last is not None else None,
            enrolled_on=sn,
        )
        store.update_enroll_session(session_id, status="stored")
        stored = True
    except Exception as e:
        print(f"[HRM] enroll session {session_id}: {e}")
        current = store.get_enroll_session(session_id)
        if current and current.get("status") not in store.ENROLL_TERMINAL:
            store.update_enroll_session(session_id, status="failed", error=GENERIC_FAIL)
    finally:
        if client is not None:
            # Enrollment-station readers must not leave this PIN active
            # (harvest-miss / firmware-reject / cancel included).
            try:
                targets = store.get_target_device_ids(emp["safe_name"])
                if pin and int(device["id"]) not in targets:
                    if not client.enable_user(pin, False):
                        print(f"[HRM] could not disable PIN {pin} on enroll station {sn}")
            except Exception:
                pass
            try:
                client.enable_device()
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass
        if lock_held:
            lock.release()
        with _cancel_guard:
            _cancel.pop(session_id, None)
    if stored and blob is not None:
        try:
            _push_to_targets(emp, device, fid, blob, fp_ver)
        except Exception as e:
            print(f"[HRM] enroll push after session {session_id}: {e}")
