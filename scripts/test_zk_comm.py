"""Live SpeedFace-V5L communication test (Pull SDK + ADMS options + attlog).

Usage (on the same LAN as the reader):

  python scripts/test_zk_comm.py --host 192.168.1.201
  python scripts/test_zk_comm.py --from-db
  python scripts/test_zk_comm.py --self-test

Prints whether TCP 4370 answers, what Cloud Server / ADMS the reader is
pointing at, how many punch records it reports, and what this backend
can decode. Never deletes users or clears the attlog.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "backend"))

from hrm import net, zkproto  # noqa: E402
from hrm.attlog import parse_attlog_body, parse_transaction_body  # noqa: E402
from hrm.zkproto import ZkError, connected, parse_attendance_records  # noqa: E402


def self_test() -> int:
    from datetime import datetime
    from struct import pack

    ts = zkproto.encode_zk_time(datetime(2026, 9, 23, 10, 15, 0))
    rec = pack("<H24sB4sB8s", 1, b"17".ljust(24, b"\x00"), 1, pack("<I", ts), 0, b"\x00" * 8)
    blob = pack("<I", 40) + rec
    rows = parse_attendance_records(blob)
    assert len(rows) == 1 and rows[0]["pin"] == "17", rows
    rows2 = parse_attendance_records(rec)
    assert len(rows2) == 1 and rows2[0]["pin"] == "17", rows2
    adms = parse_attlog_body("17\t2026-09-23 10:15:00\t0\t1\t0\n")
    assert len(adms) == 1 and adms[0]["pin"] == "17", adms
    kv = parse_attlog_body("PIN=5\tTIME=2026-09-23 10:15:00\tVERIFY=15\n")
    assert len(kv) == 1 and kv[0]["pin"] == "5", kv
    row = parse_transaction_body("1\t2026-09-23 22:05:00\t0\t15\t0\n")[0]
    assert row["punchedAt"].startswith("2026-09-23T17:05:00"), row
    tx = parse_transaction_body(
        "Time\tPIN\tName\tEvent\n"
        "2026-09-22 15:05:31\t1\tHamza Rehman\tVerify open\n"
        "2026-09-22 15:06:00\t0\t\tPower on\n"
        "2026-09-23 11:33:21\t2\tFaisal\tFingerprint verify\n"
    )
    assert [r["pin"] for r in tx] == ["1", "2"], tx
    # Acc Push querydata (SpeedFace access log) — time_second + eventtype.
    from hrm.zkproto import encode_zk_time
    ts = encode_zk_time(datetime(2026, 9, 28, 17, 5, 0))
    acc = parse_transaction_body(
        f"transaction index=1\tcardno=0\tpin=1\tverified=15\tdoorid=1\t"
        f"eventtype=3\tinoutstate=0\ttime_second={ts}\tmaskflag=0\r"
        f"transaction index=2\tcardno=0\tpin=0\tverified=200\tdoorid=1\t"
        f"eventtype=239\tinoutstate=2\ttime_second={ts}\tmaskflag=255\r"
    )
    assert len(acc) == 1 and acc[0]["pin"] == "1", acc
    print("self-test ok")
    return 0


def probe_one(host: str, port: int, comm_key: int) -> dict:
    report: dict = {
        "host": host,
        "port": port,
        "tcp4370": net.probe_port(host, port, timeout=1.2),
        "http": {str(p): net.probe_port(host, p, timeout=0.5) for p in (80, 8088, 4371)},
        "thisPcLanIp": net.lan_ip_toward(host),
        "admsPort": int(os.getenv("VISION_HRM_ADMS_PORT") or "8000"),
    }
    if not report["tcp4370"]:
        report["error"] = f"TCP {host}:{port} did not accept a connection"
        return report
    try:
        with connected(host, port, comm_key, timeout=12) as client:
            ident = client.identity()
            report["identity"] = {
                "serial": ident.serial,
                "mac": ident.mac,
                "firmware": ident.firmware,
                "platform": ident.platform,
                "deviceTime": client.device_time_iso(),
                "fpVersion": client.fp_version(),
            }
            try:
                report["sizes"] = client.sizes()
            except ZkError as e:
                report["sizes"] = None
                report["sizesError"] = str(e)
            try:
                report["adms"] = client.adms_options()
            except ZkError as e:
                report["adms"] = {}
                report["admsError"] = str(e)
            try:
                client.disable_device()
            except ZkError:
                pass
            raw = b""
            tx_raw = b""
            rows: list = []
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
            report["attlogBytes"] = len(raw or b"")
            report["attlogParsed"] = len(parse_attendance_records(raw or b""))
            report["transactionBytes"] = len(tx_raw or b"")
            report["transactionParsed"] = len(rows)
            report["attlogSample"] = [
                {
                    "pin": r.get("pin"),
                    "timestamp": r["timestamp"].isoformat() if r.get("timestamp") else None,
                    "status": r.get("status"),
                    "event": r.get("event"),
                    "source": r.get("source"),
                }
                for r in rows[-8:]
            ]
            if tx_raw and not rows:
                preview = tx_raw[:120]
                report["transactionPreview"] = preview.decode("utf-8", errors="replace")
    except ZkError as e:
        report["error"] = str(e)
    except OSError as e:
        report["error"] = str(e) or "timeout"
    return report


def main() -> int:
    p = argparse.ArgumentParser(description="Test SpeedFace Pull SDK + ADMS options")
    p.add_argument("--host")
    p.add_argument("--port", type=int, default=4370)
    p.add_argument("--comm-key", type=int, default=0)
    p.add_argument("--from-db", action="store_true")
    p.add_argument("--self-test", action="store_true")
    p.add_argument(
        "--set-time",
        action="store_true",
        help="Write the site wall clock (TZ, default Asia/Karachi) onto the reader",
    )
    args = p.parse_args()
    if args.self_test:
        return self_test()

    targets: list[tuple[str, int, int, str]] = []
    if args.from_db:
        import database
        from hrm import store
        database.init_db()
        for d in store.list_devices(with_lan=True):
            ip = (d.get("lan_ip") or "").strip()
            if ip:
                targets.append((
                    ip,
                    int(d.get("zk_port") or 4370),
                    int(d.get("zk_comm_key") or 0),
                    str(d.get("serial_number") or ""),
                ))
        if not targets:
            print("No registered readers with a LAN IP in the database.")
            return 2
    elif args.host:
        targets.append((args.host, args.port, args.comm_key, args.host))
    else:
        p.print_help()
        return 2

    rc = 0
    for host, port, key, label in targets:
        print(f"=== {label} {host}:{port} ===")
        if args.set_time:
            from hrm.timezone import site_now_naive
            try:
                with connected(host, port, key, timeout=12) as client:
                    when = site_now_naive()
                    client.set_time(when)
                    shown = client.device_time_iso()
                print(json.dumps({
                    "setTime": True,
                    "written": when.isoformat(),
                    "deviceTime": shown,
                    "tz": os.environ.get("TZ") or "Asia/Karachi",
                }, indent=2))
            except (ZkError, OSError) as e:
                print(json.dumps({"setTime": False, "error": str(e)}, indent=2))
                rc = 1
                continue
        report = probe_one(host, port, key)
        print(json.dumps(report, indent=2, default=str))
        if report.get("error") or not report.get("tcp4370"):
            rc = 1
        sizes = report.get("sizes") or {}
        parsed = int(report.get("transactionParsed") or report.get("attlogParsed") or 0)
        recs = sizes.get("records")
        adms = report.get("adms") or {}
        if parsed == 0:
            print(
                "NOTE: ATTLOG empty is normal on SpeedFace access. "
                "If transactionParsed is also 0, the named-table pull missed "
                "the access log — set Comm. > Cloud Server to this backend "
                "IP, port 8000, then Use this app as ADMS."
            )
        else:
            print(f"NOTE: decoded {parsed} user punch(es) from ATTLOG + transaction.")
        if adms:
            print("ADMS options on the reader (where it pushes punches):", adms)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
