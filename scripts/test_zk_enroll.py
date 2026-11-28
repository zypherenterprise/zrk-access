"""Manual STARTENROLL test against a SpeedFace-V5L (no dashboard).

Usage:
  python scripts/test_zk_enroll.py --host 192.168.1.201 --pin 17 --fid 0
  python scripts/test_zk_enroll.py --host 192.168.1.201 --pin 17 --comm-key 0

Never prints template bytes. Always re-enables the reader.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "backend"))

from hrm.zkproto import (  # noqa: E402
    EnrollCancelled, EnrollNotSupported, EnrollTimeout, ZkClient, ZkError,
)


def main() -> int:
    p = argparse.ArgumentParser(description="STARTENROLL on a SpeedFace-V5L")
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=4370)
    p.add_argument("--comm-key", type=int, default=0)
    p.add_argument("--pin", required=True)
    p.add_argument("--fid", type=int, default=0)
    p.add_argument("--timeout", type=float, default=80)
    args = p.parse_args()
    if args.fid < 0 or args.fid > 9:
        print("fid must be 0-9")
        return 2

    client = ZkClient(args.host, args.port, args.comm_key, timeout=8.0)
    try:
        client.connect()
        users = client.get_users()
        pins = {str(u.get("user_id") or "").strip() for u in users}
        if args.pin not in pins:
            used = {int(u["uid"]) for u in users if u.get("uid") is not None}
            uid = 1
            while uid in used:
                uid += 1
            print(f"creating PIN {args.pin} as uid {uid} (privilege 0)")
            client.set_user(uid=uid, user_id=args.pin, name=args.pin, privilege=0)
        print("place finger on the reader (up to 3 presses)")

        def progress(presses: int, score: int) -> None:
            print(f"  press {presses}/3 score={score}")

        deadline = time.monotonic() + max(15.0, args.timeout)
        ok = client.enroll_fingerprint(args.pin, args.fid, progress, None, deadline)
        print("enroll ok" if ok else "enroll returned false")
        return 0 if ok else 1
    except EnrollNotSupported:
        print("STARTENROLL not accepted. This firmware may not support remote enrollment.")
        return 3
    except EnrollTimeout:
        print("no finger within the timeout; reader re-enabled")
        return 4
    except EnrollCancelled:
        print("cancelled; reader re-enabled")
        return 5
    except (ZkError, OSError) as e:
        print(f"failed: {e}")
        return 1
    finally:
        try:
            client.enable_device()
        except Exception:
            pass
        try:
            client.close()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
