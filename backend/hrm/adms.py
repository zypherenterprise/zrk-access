"""ZKTeco ADMS / iClock HTTP push — punches + SpeedFace Type=9 biodata.

SpeedFace-V5L firmware in Cloud Server / ADMS mode POSTs ATTLOG / transaction
rows and answers getrequest commands. These routes are unauthenticated on
purpose: the device has no session. Only a serial already in hrm_devices is
ingested. Type=9 visible-light faces are harvested and pushed via the Push
command queue (DATA QUERY / DATA UPDATE biodata) — never CMD 150/151.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Request, Response

from hrm import net, punches, store
from hrm.attlog import parse_attlog_body, parse_transaction_body
from hrm.timezone import site_tzinfo

adms = APIRouter(tags=["hrm-adms"])

_BIODATA_KV = re.compile(r"(?P<k>[A-Za-z0-9_]+)=(?P<v>[^\t]*)")

# While Acc is expected to POST Type=9 faces, pause TCP disable_device cycles
# so the reader's HTTP ADMS client is not interrupted mid-upload.
_ADMS_QUIET_UNTIL: dict[int, float] = {}
_ADMS_QUIET_SECS = float(os.getenv("VISION_HRM_ADMS_QUIET_SECS", "120"))
_TRANSFLAG_BIODATA_OK: set[int] = set()


def tcp_should_yield_for_adms(device_id: int) -> bool:
    """True while we are waiting on Acc biodata / getrequest face harvest."""
    return time.time() < _ADMS_QUIET_UNTIL.get(int(device_id), 0.0)


def _quiet_tcp_for_device(device: dict | None, secs: float | None = None) -> None:
    if not device or not device.get("id"):
        return
    hold = float(secs if secs is not None else _ADMS_QUIET_SECS)
    _ADMS_QUIET_UNTIL[int(device["id"])] = time.time() + max(15.0, hold)


def advertised_host_port() -> tuple[str, int]:
    """Where the reader should POST. Never advertise a Docker-bridge IP."""
    host = (os.getenv("VISION_HRM_ADMS_HOST") or "").strip()
    try:
        port = int(os.getenv("VISION_HRM_ADMS_PORT") or "8000")
    except ValueError:
        port = 8000
    if not host:
        ip = net.local_outbound_ip()
        if ip and not _is_docker_or_loopback(ip):
            host = ip
        else:
            host = ""
    return host, port


def _is_docker_or_loopback(ip: str) -> bool:
    """True for loopback and typical Docker bridge ranges (172.16/12, 10.0 docker)."""
    if not ip or ip.startswith("127."):
        return True
    parts = ip.split(".")
    if len(parts) != 4:
        return True
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError:
        return True
    # RFC1918 172.16.0.0/12 covers Docker's default bridge.
    if a == 172 and 16 <= b <= 31:
        return True
    return False


def _tz_hours() -> int:
    off = site_tzinfo().utcoffset(datetime.now())
    if off is None:
        return 0
    return int(off.total_seconds() // 3600)


def _biodata_stamp_for(sn: str) -> str:
    """``0`` forces Acc to POST on-device Type=9 faces once; ``None`` after we have any."""
    device = _device_for_sn(sn)
    if not device:
        return "0"
    try:
        for emp in (store.employees_for_device(int(device["id"])).get("employees") or []):
            if emp.get("faces"):
                return "None"
    except Exception:
        pass
    return "0"


def _transaction_stamp_for(sn: str) -> str:
    """Always ``0`` so Acc dumps its access log on options renegotiation.

    Acc Acc punches are not available over TCP. While the app is offline the
    reader keeps logging locally and only Realtime-pushes when ADMS is up —
    so a reconnect *must* force a full transaction dump. ``ingest_punches``
    dedups by (device, pin, time), so re-uploading known rows is harmless.

    (Previously we flipped to ``None`` after the first punch, which permanently
    stopped catch-up after any downtime.)
    """
    _ = sn  # stamp is not per-device content — Acc tracks its own cursor
    return "0"


_PUNCH_QUERY_COOLDOWN = float(os.getenv("VISION_HRM_PUNCH_QUERY_SECS", "300"))
_PUNCH_QUERY_LAST: dict[int, float] = {}


def _device_has_faces(device: dict | None) -> bool:
    if not device or not device.get("id"):
        return False
    try:
        for emp in (store.employees_for_device(int(device["id"])).get("employees") or []):
            if emp.get("faces"):
                return True
    except Exception:
        pass
    return False


# On-device + HTTP TransFlag: BioData for Type=9 dump/query, EnrollFACE/ChgFACE
# for Push-SDK auto-upload of new visible-light enrollments (Push manual Table 2-1).
_FACE_TRANSFLAG = (
    "TransData AttLog Transaction OpLog AttPhoto BioData BioPhoto "
    "EnrollFACE ChgFACE EnrollUser ChgUser EnrollFP ChgFP"
)


def schedule_punch_harvest(device: dict, *, force: bool = False) -> None:
    """Queue DATA QUERY transaction — Acc Acc punches are ADMS-only (TCP returns 0b).

    Runs on a cooldown (default 5 min), not "once ever". Offline punches stay
    on the reader until the next QUERY; skipping after the first ingest was
    the catch-up bug.
    """
    if not device or not device.get("id"):
        return
    device_id = int(device["id"])
    now = time.time()
    if not force:
        last = _PUNCH_QUERY_LAST.get(device_id, 0.0)
        if _PUNCH_QUERY_COOLDOWN > 0 and (now - last) < _PUNCH_QUERY_COOLDOWN:
            return
    _PUNCH_QUERY_LAST[device_id] = now
    # Prefer transaction (SpeedFace access log); also ask ATTLOG in case firmware
    # dual-writes. Dedup in queue_push_command collapses identical pending rows.
    store.queue_push_command(
        device_id, store.PUSH_TRANSACTION_QUERY, kind="QUERY_TRANSACTION",
    )
    store.queue_push_command(
        device_id, store.PUSH_ATTLOG_QUERY, kind="QUERY_ATTLOG",
    )
    _quiet_tcp_for_device(device, secs=60.0)
    sn = device.get("serial_number") or device_id
    print(f"[HRM] ADMS queued punch QUERY (transaction+attlog) for {sn}")


def _options_body(sn: str, *, device_type: str = "") -> str:
    """ADMS options handshake for Acc / SpeedFace Push 3.x.

    Observed failure mode on SpeedFace-V5L Acc: device loops
    ``cdata?options=all&PushOptionsFlag=1`` + ``registry`` forever and never
    calls ``/iclock/getrequest``, so queued Type=9 QUERY never runs.

    Root causes we hit in the field:
    - Returning ``C:<id>:<cmd>`` on ``/registry`` (Acc expects ``OK`` /
      ``RegistryCode=...`` only). Acc then never advances to getrequest.
    - Echoing ``PushOptionsFlag=1`` in the *response* keeps Acc renegotiating.
    - Listing ``SupportPing`` in ``PushOptions`` when Acc has no such option
      also traps it in the options loop.
    - Acc wants ``TransactionStamp`` (not only AttLogStamp).

    Experiment (Push SDK + hybrid Visilight stacks):
    - ``TransFlag`` includes ``EnrollFACE``/``ChgFACE`` (auto-upload on enroll)
      plus ``BioData`` (unified Type=9 table).
    - ``MultiBioDataSupport`` advertises FP+face so Acc enters biodata mode.
    - ``BioDataStamp=0`` still requests a one-shot Type=9 dump when supported.
    """
    host, port = advertised_host_port()
    # Acc dumps BioData on TransTimes; include "a minute from now" so a fresh
    # BioDataStamp=0 does not wait until 14:00.
    soon = (datetime.now(tz=site_tzinfo()) + timedelta(minutes=1)).strftime("%H:%M")
    is_acc = (device_type or "").strip().lower() == "acc"
    bio = _biodata_stamp_for(sn)
    tx_stamp = _transaction_stamp_for(sn)
    lines = [
        f"GET OPTION FROM: {sn}",
        # Names MUST match PushOptions below (Acc rejects mismatched negotiation).
        # Stamp=0 = dump all of that table; Stamp=None = do not request it.
        # Acc access punches are NOT in classic ATTLOG — keep AttLogStamp=None,
        # drive TransactionStamp/TransStamp instead (and DATA QUERY as backup).
        "AttLogStamp=None",
        "OpLogStamp=0",
        "AttPhotoStamp=None",
        f"BioDataStamp={bio}",
        "ErrorDelay=30",
        "Delay=10",
        f"TransTimes={soon};00:00;14:00",
        "TransInterval=1",
        f"TransFlag={_FACE_TRANSFLAG}",
        f"TimeZone={_tz_hours()}",
        "Realtime=1",
        "Encrypt=0",
        "PushProtVer=3.1.2",
        "PushVersion=3.1.2",
        # StandTech / Push SDK: ServerVer is mandatory; some Acc ignore ServerVersion alone.
        "ServerVer=3.0.1",
        "ServerVersion=3.0.1",
        # Hybrid Visilight — Acc SpeedFace reports 10 slots with face at 8+9
        # (MultiBioVersion ...:12.0:39.3). Match Acc's width so intersection works.
        "MultiBioDataSupport=0:1:0:0:0:0:0:0:1:1",
        "MultiBioPhotoSupport=0:0:0:0:0:0:0:0:0:1",
    ]
    # Config stamps Acc must honour + capability keys Acc posts back on registry
    # (StandTech PushOptionsFlag=1 list). Missing FaceFunOn / VisilightFun /
    # MultiBio* from PushOptions is a known Acc options-loop trap.
    push_opts = [
        "AttLogStamp", "OpLogStamp", "AttPhotoStamp", "BioDataStamp",
        "ErrorDelay", "Delay", "TransTimes", "TransInterval", "TransFlag",
        "TimeZone", "Realtime", "Encrypt", "ServerVer", "ServerVersion",
        "PushVersion", "PushProtVer",
        "MultiBioDataSupport", "MultiBioPhotoSupport",
        "FingerFunOn", "FaceFunOn", "VisilightFun", "BioDataFun", "BioPhotoFun",
        "FPVersion", "FaceVersion", "MultiBioVersion",
        "MaxMultiBioDataCount", "MaxMultiBioPhotoCount",
    ]
    if is_acc:
        # Acc access-control firmware keys off Transaction / TransStamp, not AttLog.
        # Keep Stamp=0 until we have ingested at least one punch (mirrors BioDataStamp).
        lines.insert(2, f"TransactionStamp={tx_stamp}")
        lines.insert(3, f"TransStamp={tx_stamp}")
        push_opts.insert(0, "TransactionStamp")
        push_opts.insert(1, "TransStamp")
    lines.append("PushOptions=" + ",".join(push_opts))
    if host:
        lines.append(f"ServerUrl=http://{host}:{port}")
    return "\n".join(lines) + "\n"


def _plain(text: str, status: int = 200) -> Response:
    # Acc firmware is picky: charset + explicit body (no chunk surprises).
    return Response(
        content=text,
        media_type="text/plain; charset=utf-8",
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def _device_for_sn(sn: str) -> dict | None:
    sn = (sn or "").strip()
    if not sn:
        return None
    return store.get_device_by_sn(sn)


def is_speedface(device: dict | None) -> bool:
    """Heuristic from health / name — Visilight Type=9 readers."""
    if not device:
        return False
    health = device.get("health") or device.get("healthJson") or {}
    if isinstance(health, str):
        try:
            import json
            health = json.loads(health)
        except Exception:
            health = {}
    fw = str(device.get("firmware") or health.get("firmware") or "").lower()
    platform = str(device.get("platform") or health.get("platform") or "").lower()
    sn = str(device.get("serial_number") or "").upper()
    if "speedface" in fw or "speedface" in platform:
        return True
    if health.get("VisilightFun") in (1, "1", True):
        return True
    multi = str(health.get("MultiBioVersion") or health.get("multibioversion") or "")
    if multi.endswith("39.3") or "39.3" in multi.split(","):
        return True
    # ACC DeviceType from Push handshake stored in health
    if str(health.get("DeviceType") or "").lower() == "acc":
        return True
    if sn.startswith("SYZ"):
        return True
    return False


def schedule_face_harvest(device: dict, *, force: bool = False) -> None:
    """Queue DATA QUERY biodata Type=9 when the reader next polls getrequest."""
    if not device or not device.get("id"):
        return
    if not is_speedface(device) and not device.get("lan_ip"):
        return
    # Once we have faces, stop re-queuing on every sync tick / SENT revive —
    # Acc was answering QUERY forever (cmdid climbing into the 100s). New
    # enrollments arrive via EnrollFACE realtime or BioDataStamp=0.
    if not force and _device_has_faces(device):
        return
    store.queue_push_command(int(device["id"]), store.PUSH_FACE_QUERY, kind="QUERY_FACES")
    _quiet_tcp_for_device(device)
    # Acc only uploads tables listed in its *on-device* TransFlag. The HTTP
    # options TransFlag is not enough — push BioData onto the reader via TCP.
    try:
        _ensure_device_biodata_transflag(device)
    except Exception as e:
        print(f"[HRM] ADMS TransFlag BioData write: {e}")


def _ensure_device_biodata_transflag(device: dict) -> None:
    """Best-effort TCP write so Acc's local TransFlag includes BioData + EnrollFACE."""
    from hrm.device_ops import OPS_TIMEOUT, _lan, device_lock
    from hrm.zkproto import ZkError, connected

    device_id = int(device["id"])
    if device_id in _TRANSFLAG_BIODATA_OK:
        return
    lock = device_lock(device_id)
    if not lock.acquire(blocking=False):
        return
    try:
        ip, port, key = _lan(device)
        with connected(ip, port, key, timeout=min(OPS_TIMEOUT, 6.0)) as client:
            ok_flag = client.set_option("TransFlag", _FACE_TRANSFLAG)
            ok_tilde = client.set_option("~TransFlag", _FACE_TRANSFLAG)
            try:
                client.refresh_data()
            except ZkError:
                pass
            got = ""
            try:
                got = client._option(b"TransFlag") or ""
            except ZkError:
                pass
            has_face = ("BioData" in got) or ("EnrollFACE" in got) or ("FACE" in got.upper())
            print(
                f"[HRM] ADMS device TransFlag face="
                f"{'ok' if has_face else 'ignored'} "
                f"(set={ok_flag} ~set={ok_tilde}) readback={got!r} "
                f"for {device.get('serial_number') or device_id}"
            )
            if has_face:
                _TRANSFLAG_BIODATA_OK.add(device_id)
    finally:
        lock.release()


def schedule_face_sync(device: dict) -> None:
    """Queue DATA UPDATE biodata for each Type=9 face assigned to this reader's zone."""
    if not device or not device.get("id"):
        return
    payload = store.employees_for_device(int(device["id"]))
    sn = str(device.get("serial_number") or "")
    queued = 0
    for emp in payload.get("employees") or []:
        pin = str(emp.get("devicePin") or "").strip()
        if not pin:
            continue
        for face in emp.get("faces") or []:
            tmp = face.get("tmp")
            if not tmp:
                continue
            ftype = int(face.get("type") or 9)
            if ftype != 9:
                continue
            major = int(face.get("majorver") or 39)
            minor = int(face.get("minorver") or 3)
            fmt = int(face.get("format") or 0)
            face_id = int(face.get("faceId") or 0)
            cmd = (
                f"DATA UPDATE biodata pin={pin}\tno={face_id}\tindex=0\tvalid=1\tduress=0"
                f"\ttype=9\tmajorver={major}\tminorver={minor}\tformat={fmt}\ttmp={tmp}"
            )
            store.queue_push_command(int(device["id"]), cmd, kind="PUSH_FACE")
            queued += 1
    if queued:
        print(f"[HRM] ADMS queued {queued} Type=9 face push(es) for {sn or device['id']}")
    # Harvest only when this reader still has zero Type=9 faces locally.
    if not _device_has_faces(device):
        schedule_face_harvest(device)


def ingest_adms_attlog(sn: str, body: str, source_ip: str = "") -> dict:
    device = _device_for_sn(sn)
    if not device:
        print(f"[HRM] ADMS unknown SN={sn} from {source_ip}")
        return {"inserted": 0, "skipped": 0, "unknown": True}
    rows = parse_transaction_body(body, user_only=True) or parse_attlog_body(body)
    if not rows:
        # Acc transaction format varies — log a short preview so we can adapt.
        all_rows = parse_transaction_body(body, user_only=False)
        preview = (body or "").replace("\r", "\\r").replace("\n", " | ")[:320]
        print(
            f"[HRM] ADMS {sn}: log empty or unparsed ({len(body)} bytes, "
            f"{len(all_rows)} raw row(s) before user filter) "
            f"from {source_ip} preview={preview!r}"
        )
        return {"inserted": 0, "skipped": 0}
    result = punches.ingest_punches(
        int(device["id"]), rows, device.get("serial_number") or sn,
    )
    newest = None
    for row in rows:
        ts = row.get("punchedAt")
        if ts and (newest is None or ts > newest):
            newest = ts
    if newest:
        store.set_last_punch_at(int(device["id"]), newest)
    store.touch_device(sn)
    print(
        f"[HRM] ADMS {sn}: {len(rows)} posted, "
        f"{result.get('inserted') or 0} ingested from {source_ip}"
    )
    return result


def ingest_biodata(sn: str, body: str, source_ip: str = "") -> dict:
    """Parse Push biodata Type=9 rows into hrm_employees.face_template."""
    device = _device_for_sn(sn)
    if not device:
        print(f"[HRM] ADMS biodata unknown SN={sn} from {source_ip}")
        return {"stored": 0, "skipped": 0, "unknown": True}
    stored = 0
    skipped = 0
    for line in (body or "").splitlines():
        line = line.strip()
        if not line or line.upper() in ("OK", "OK:"):
            continue
        kv = {m.group("k").lower(): m.group("v").strip() for m in _BIODATA_KV.finditer(line)}
        if not kv and "\t" in line:
            # Fallback: pin=… style already covered; skip noise.
            continue
        pin = str(kv.get("pin") or kv.get("pin2") or "").strip()
        tmp = str(kv.get("tmp") or "").strip()
        try:
            ftype = int(kv.get("type") or 9)
        except ValueError:
            ftype = 9
        if ftype != 9 or not pin or not tmp:
            skipped += 1
            continue
        try:
            face_id = int(kv.get("no") or kv.get("index") or 0)
        except ValueError:
            face_id = 0
        try:
            major = int(kv.get("majorver") or 39)
            minor = int(kv.get("minorver") or 3)
            fmt = int(kv.get("format") or 0)
        except ValueError:
            major, minor, fmt = 39, 3, 0
        emp = store.get_employee_by_pin(pin)
        if not emp:
            skipped += 1
            continue
        if int(device["id"]) not in store.get_target_device_ids(emp["safe_name"]):
            skipped += 1
            continue
        if store.store_face_template(
            pin,
            face_id,
            tmp,
            face_type=9,
            majorver=major,
            minorver=minor,
            format=fmt,
            source="device_harvest",
            enrolled_on=device.get("serial_number") or sn,
        ):
            stored += 1
        else:
            skipped += 1
    if stored:
        print(f"[HRM] ADMS {sn}: stored {stored} Type=9 face(s) from {source_ip}")
        # Faces landed — TCP worker can resume.
        if device and device.get("id"):
            _ADMS_QUIET_UNTIL.pop(int(device["id"]), None)
    return {"stored": stored, "skipped": skipped}


@adms.api_route("/iclock/cdata", methods=["GET", "POST"])
@adms.api_route("/iclock/cdata/", methods=["GET", "POST"])
async def iclock_cdata(request: Request):
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    src = request.client.host if request.client else ""
    if request.method == "GET":
        device = _device_for_sn(sn) if sn else None
        dtype = (request.query_params.get("DeviceType") or "").strip()
        if device:
            try:
                store.touch_device(sn)
                if _biodata_stamp_for(sn) == "0":
                    _quiet_tcp_for_device(device)
                    # Never let harvest/TCP side-effects 500 the options
                    # handshake — Acc treats that as a dead server and backs off.
                    schedule_face_harvest(device)
                if _transaction_stamp_for(sn) == "0":
                    schedule_punch_harvest(device)
            except Exception as e:
                print(f"[HRM] ADMS options side-effects: {e}")
        print(
            f"[HRM] ADMS options SN={sn or '?'} from {src} "
            f"pushver={request.query_params.get('pushver') or '-'} "
            f"DeviceType={dtype or '-'} "
            f"PushOptionsFlag={request.query_params.get('PushOptionsFlag') or '-'} "
            f"BioDataStamp={_biodata_stamp_for(sn)}"
        )
        try:
            body = _options_body(sn, device_type=dtype)
        except Exception as e:
            print(f"[HRM] ADMS options body failed: {e}")
            body = f"GET OPTION FROM: {sn}\nErrorDelay=30\nDelay=10\n"
        return _plain(body)
    body = (await request.body()).decode("utf-8", errors="replace")
    table = (request.query_params.get("table") or request.query_params.get("Table") or "").upper()
    if table in ("", "ATTLOG", "TRANSACTION", "TRANS"):
        if body.strip():
            ingest_adms_attlog(sn, body, src)
        elif not table:
            print(f"[HRM] ADMS handshake SN={sn} from {src}")
    elif table in ("BIODATA", "OPERLOG", "BIOPHOTO"):
        if body.strip() and (
            "type=9" in body.lower() or "tmp=" in body.lower() or table == "BIODATA"
        ):
            ingest_biodata(sn, body, src)
        elif body.strip():
            print(f"[HRM] ADMS {sn}: {table} {len(body)}b from {src} (no Type=9 parse)")
    else:
        print(f"[HRM] ADMS cdata table={table or '-'} SN={sn} {len(body)}b from {src}")
        if body.strip() and ("type=9" in body.lower() or "tmp=" in body.lower()):
            ingest_biodata(sn, body, src)
    return _plain("OK")


@adms.api_route("/iclock/querydata", methods=["GET", "POST"])
@adms.api_route("/iclock/querydata/", methods=["GET", "POST"])
async def iclock_querydata(request: Request):
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    table = (request.query_params.get("tablename") or request.query_params.get("table") or "").lower()
    cmdid = (request.query_params.get("cmdid") or request.query_params.get("CmdID") or "").strip()
    body = (await request.body()).decode("utf-8", errors="replace")
    src = request.client.host if request.client else ""
    if table in ("biodata", "biophoto") or (
        table not in ("transaction", "attlog", "trans")
        and ("type=9" in body.lower() or "tmp=" in body.lower())
    ):
        ingest_biodata(sn, body, src)
    elif table in ("transaction", "attlog", "trans", "") and body.strip():
        ingest_adms_attlog(sn, body, src)
    # Acc answers DATA QUERY on /querydata (not /devicecmd) — ACK so SENT
    # commands are not revived into another harvest loop every 90s.
    if cmdid.isdigit():
        store.ack_push_command(int(cmdid), ok=True, message=f"querydata table={table or '-'}")
    return _plain("OK")


@adms.api_route("/iclock/ping", methods=["GET", "POST"])
@adms.api_route("/iclock/ping/", methods=["GET", "POST"])
async def iclock_ping(request: Request):
    """Acc SupportPing=1 heartbeat — firmware then polls getrequest for commands."""
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    src = request.client.host if request.client else ""
    if sn and _device_for_sn(sn):
        store.touch_device(sn)
    print(f"[HRM] ADMS ping SN={sn or '?'} from {src}")
    return _plain("OK")


@adms.api_route("/iclock/getrequest", methods=["GET", "POST"])
@adms.api_route("/iclock/getrequest/", methods=["GET", "POST"])
async def iclock_getrequest(request: Request):
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    src = request.client.host if request.client else ""
    cmd = store.next_push_command_for_sn(sn) if sn else None
    if not cmd:
        return _plain("OK")
    # Mark SENT so we do not re-issue forever if the device never ACKs.
    store.mark_push_command_sent(int(cmd["id"]))
    print(
        f"[HRM] ADMS getrequest SN={sn} from {src}: "
        f"dispatch {cmd.get('kind') or 'push'} id={cmd['id']}"
    )
    return _plain(cmd["wire"] + "\n")


@adms.api_route("/iclock/devicecmd", methods=["GET", "POST"])
@adms.api_route("/iclock/devicecmd/", methods=["GET", "POST"])
async def iclock_devicecmd(request: Request):
    # Device reports ID=…&Return=… after executing a Push command.
    params = request.query_params
    body = (await request.body()).decode("utf-8", errors="replace")
    # Return and CMD usually arrive in the body (ID=1&Return=0&CMD=ENROLL_BIO).
    # Reading only the query string recorded Return as empty and looked like success.
    fields: dict[str, str] = {}
    for key, value in params.items():
        fields[key.lower()] = value
    for part in body.replace("\n", "&").split("&"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip().lower()
        if key:
            fields[key] = value.strip()
    cid = fields.get("id") or ""
    ret = fields.get("return") or ""
    cmd_name = fields.get("cmd") or ""
    if cid.isdigit():
        ok = ret.strip() in ("", "0", "OK", "ok")
        detail = f"Return={ret}"
        if cmd_name:
            detail = f"{detail} CMD={cmd_name}"
        store.ack_push_command(int(cid), ok=ok, message=detail[:200])
        print(f"[HRM] ADMS devicecmd id={cid} ok={ok} Return={ret!r} CMD={cmd_name!r}")
    return _plain("OK")


def _parse_registry_kv(raw: bytes | str) -> dict[str, str]:
    """Acc registry body is comma- or newline-separated key=value (keys may be ~prefixed)."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    out: dict[str, str] = {}
    for part in re.split(r"[\n\r,]+", text):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lstrip("~")
        if k:
            out[k] = v.strip()
    return out


@adms.api_route("/iclock/registry", methods=["GET", "POST"])
@adms.api_route("/iclock/registry/", methods=["GET", "POST"])
async def iclock_registry(request: Request):
    """Acc registration heartbeat.

    Must NOT return ``C:<id>:<cmd>`` here — that kept SpeedFace Acc in an
    options+registry loop forever. Commands go out on ``iclock_getrequest``.

    Acc Push 3.1.2 Acc firmware often wants an explicit ``RegistryCode=Ok``
    (not a bare ``OK``) before it advances to getrequest / TransTimes dumps.
    """
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    src = request.client.host if request.client else ""
    device = _device_for_sn(sn) if sn else None
    body = b""
    if request.method == "POST":
        body = await request.body()
    if device:
        store.touch_device(sn)
        _quiet_tcp_for_device(device, secs=90.0)
        pending = store.next_push_command_for_sn(sn)
        extra = f" pending={pending.get('kind')}:{pending['id']}" if pending else ""
        kv = _parse_registry_kv(body)
        # Log the hybrid/visilight negotiation bits Acc already posts here.
        interesting = (
            "DeviceType", "DeviceName", "FirmVer", "PushVersion", "MultiBioVersion",
            "MultiBioDataSupport", "MultiBioPhotoSupport", "VisilightFun",
            "BioDataFun", "BioPhotoFun", "FaceFunOn", "MaxMultiBioDataCount",
            "MaxMultiBioPhotoCount", "IPAddress",
        )
        bits = " ".join(f"{k}={kv[k]}" for k in interesting if k in kv)
        preview = (body[:240].decode("utf-8", errors="replace").replace("\n", " ") if body else "")
        print(
            f"[HRM] ADMS registry SN={sn} from {src}{extra} body={len(body)}b"
            + (f" {bits}" if bits else "")
            + (f" preview={preview!r}" if preview and not bits else "")
        )
    # Explicit RegistryCode — bare OK left Acc Acc looping options+registry.
    return _plain("RegistryCode=Ok\n")


@adms.api_route("/iclock/{path:path}", methods=["GET", "POST"])
async def iclock_unhandled(path: str, request: Request):
    """Log Acc paths we do not model yet so firmware surprises are visible."""
    sn = (request.query_params.get("SN") or request.query_params.get("sn") or "").strip()
    src = request.client.host if request.client else ""
    body_len = len(await request.body()) if request.method == "POST" else 0
    print(f"[HRM] ADMS unhandled /iclock/{path} SN={sn or '?'} from {src} body={body_len}b")
    return _plain("OK")
