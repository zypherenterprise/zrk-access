"""Poll SpeedFace-V5L punches, harvest biometrics, and auto-sync from this process.

One daemon thread, every VISION_HRM_PUNCH_POLL seconds. With zero registered
readers the tick is a no-op. Never takes a model lock — TCP 4370 only.
"""
from __future__ import annotations

import os
import threading

from hrm import device_ops, store
from hrm.zkproto import ZkError, connected

TICK_SECS = float(os.getenv("VISION_HRM_PUNCH_POLL", "15"))

_worker: HrmDeviceWorker | None = None


class HrmDeviceWorker(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="hrm-device-worker")
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:
                print(f"[HRM] Device worker crashed: {e}")
            if self._stop.wait(max(2.0, TICK_SECS)):
                break

    def _tick(self) -> None:
        rows = [d for d in store.list_devices(with_lan=True) if (d.get("lan_ip") or "").strip()]
        for d in rows:
            if self._stop.is_set():
                return
            # RLock.locked() only exists on 3.13+; probe with a non-blocking acquire.
            lock = device_ops.device_lock(int(d["id"]))
            if not lock.acquire(blocking=False):
                continue
            lock.release()
            sn = d.get("serial_number") or "?"
            try:
                result = device_ops.service_device(d)
            except (ZkError, ValueError, OSError) as e:
                print(f"[HRM] Device pass {sn}: {e}")
                continue
            except Exception as e:
                print(f"[HRM] Device pass {sn}: {e}")
                continue
            punch = result.get("punch") or {}
            harvest = result.get("harvest") or {}
            sync = result.get("sync")
            inserted = int(punch.get("inserted") or 0)
            harvested = int(harvest.get("harvested") or 0)
            if inserted:
                print(f"[HRM] {sn}: ingested {inserted} punch(es)")
            if harvested:
                print(f"[HRM] {sn}: harvested {harvested} fingerprint(s)")
            if sync and not sync.get("skipped") and sync.get("written") is not None:
                print(f"[HRM] {sn}: {sync.get('message')}")

    def stop(self) -> None:
        self._stop.set()


def _startup_enable() -> None:
    """Re-enable every registered LAN reader after a crash mid-enroll."""
    for d in store.list_devices(with_lan=True):
        ip = (d.get("lan_ip") or "").strip()
        if not ip:
            continue
        sn = d.get("serial_number") or "?"
        try:
            with connected(
                ip,
                int(d.get("zk_port") or 4370),
                int(d.get("zk_comm_key") or 0),
                timeout=min(device_ops.OPS_TIMEOUT, 6.0),
            ) as client:
                client.enable_device()
        except Exception as e:
            print(f"[HRM] startup enable {sn}: {e}")


def start() -> HrmDeviceWorker:
    global _worker
    if _worker is not None and _worker.is_alive():
        return _worker
    threading.Thread(target=_startup_enable, daemon=True, name="hrm-startup-enable").start()
    _worker = HrmDeviceWorker()
    _worker.start()
    print(
        f"[HRM] Device worker started "
        f"(poll {TICK_SECS:g}s, sync every {device_ops.SYNC_EVERY_N_TICKS} ticks)"
    )
    return _worker


def stop() -> None:
    global _worker
    if _worker is not None:
        _worker.stop()
        _worker = None
