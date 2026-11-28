"""Lean ADMS + HRM worker stack for LAN watch (no camera/vision models).

Usage (repo root, venv active):
  python scripts/run_hrm_stack.py
  python scripts/run_hrm_stack.py --register-device 192.168.18.22 --comm-key 123456

Serves /iclock/* on :8000 so a SpeedFace Cloud Server pointed at this PC works.
Also runs the in-process punch/harvest/sync worker against registered readers.
"""
from __future__ import annotations

import argparse
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "backend"))

# Load .env before anything else reads config.
import env_loader  # noqa: E402,F401

import database  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from hrm import adms as adms_mod  # noqa: E402
from hrm import store, worker as hrm_worker  # noqa: E402
from hrm.adms import advertised_host_port  # noqa: E402
from hrm.zkproto import connected, ZkError  # noqa: E402


def _register_from_live(host: str, port: int, comm_key: int) -> dict:
    with connected(host, port, comm_key, timeout=12) as client:
        ident = client.identity()
        sn = (ident.serial or "").strip()
        if not sn:
            raise RuntimeError("Reader did not return a serial number")
        existing = store.get_device_by_sn(sn)
        if existing:
            store.update_device(
                int(existing["id"]),
                lan_ip=host,
                zk_port=port,
                zk_comm_key=comm_key,
            )
            store.touch_device(sn, {
                "ok": True,
                "firmware": ident.firmware,
                "platform": ident.platform,
                "fpVersion": client.fp_version(),
                "deviceTime": client.device_time_iso(),
                "sizes": client.sizes(),
            })
            return store.get_device_by_sn(sn) or existing
        row = store.create_device(
            serial_number=sn,
            lan_ip=host,
            zk_port=port,
            zk_comm_key=comm_key,
            firmware=ident.firmware,
            platform=ident.platform or "SpeedFace-V5L",
            from_device=True,
        )
        store.touch_device(sn, {
            "ok": True,
            "firmware": ident.firmware,
            "platform": ident.platform,
            "fpVersion": client.fp_version(),
            "deviceTime": client.device_time_iso(),
            "sizes": client.sizes(),
        })
        return row


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    host, port = advertised_host_port()
    print(f"[HRM-stack] ADMS advertise http://{host or '(set VISION_HRM_ADMS_HOST)'}:{port}")
    print(f"[HRM-stack] Devices: {len(store.list_devices())}")
    hrm_worker.start()
    print("[HRM-stack] Device worker started")
    yield
    hrm_worker.stop()
    print("[HRM-stack] stopped")


app = FastAPI(title="ZRK Access HRM/ADMS watch", lifespan=lifespan)
app.include_router(adms_mod.adms)


@app.get("/api/status")
def status():
    host, port = advertised_host_port()
    devices = store.list_devices(with_lan=True)
    return {
        "ok": True,
        "mode": "hrm-adms-watch",
        "adms": {"host": host, "port": port},
        "devices": [
            {
                "id": d["id"],
                "serial": d.get("serial_number"),
                "lan_ip": d.get("lan_ip"),
                "online": d.get("online"),
                "last_seen_at": d.get("last_seen_at"),
                "last_punch_at": d.get("last_punch_at"),
                "health": d.get("health") or d.get("healthJson"),
            }
            for d in devices
        ],
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--register-device", metavar="IP", help="Probe + register a SpeedFace")
    p.add_argument("--comm-key", type=int, default=0)
    p.add_argument("--zk-port", type=int, default=4370)
    args = p.parse_args()

    database.init_db()
    if args.register_device:
        try:
            row = _register_from_live(args.register_device, args.zk_port, args.comm_key)
        except (ZkError, OSError, RuntimeError, ValueError) as e:
            print(f"[HRM-stack] register failed: {e}")
            return 1
        print(
            f"[HRM-stack] registered SN={row.get('serial_number')} "
            f"id={row.get('id')} ip={row.get('lan_ip')}"
        )

    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
