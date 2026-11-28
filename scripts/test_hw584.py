"""HW-584 driver tests — mock firmware, then optional live board.

    python scripts/test_hw584.py           # unit + mock HTTP (no hardware)
    python scripts/test_hw584.py --live    # real 192.168.1.4 (needs 192.168.1.3/24)
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "backend"))
sys.path.insert(0, str(_REPO_ROOT))

from hw584_relay import (  # noqa: E402
    channel_code, command_url, parse_bits,
    relay_on, relay_off, read_status, unlock, lock, send,
)


def _ok(name: str) -> None:
    print(f"  ok  {name}")


def _fail(name: str, detail: str) -> None:
    print(f"  FAIL  {name}: {detail}")
    raise AssertionError(f"{name}: {detail}")


def test_channel_codes() -> None:
    expected = {
        1: ("00", "01"), 2: ("02", "03"), 3: ("04", "05"), 4: ("06", "07"),
        5: ("08", "09"), 6: ("10", "11"), 7: ("12", "13"), 8: ("14", "15"),
        9: ("16", "17"), 10: ("18", "19"), 11: ("20", "21"), 12: ("22", "23"),
        13: ("24", "25"), 14: ("26", "27"), 15: ("28", "29"), 16: ("30", "31"),
    }
    for n, (off, on) in expected.items():
        if channel_code(n, False) != off:
            _fail("channel_code", f"ch {n} OFF got {channel_code(n, False)!r} want {off}")
        if channel_code(n, True) != on:
            _fail("channel_code", f"ch {n} ON got {channel_code(n, True)!r} want {on}")
    try:
        channel_code(0, True)
        _fail("channel_code range", "channel 0 should raise")
    except ValueError:
        pass
    try:
        channel_code(17, True)
        _fail("channel_code range", "channel 17 should raise")
    except ValueError:
        pass
    _ok("channel codes 1..16 + range")


def test_urls() -> None:
    u = command_url("01", host="192.168.1.4", path_port="30000", http_port=80)
    if u != "http://192.168.1.4/30000/01":
        _fail("url :80", u)
    u2 = command_url("99", host="192.168.1.4", path_port="30000", http_port=30000)
    if u2 != "http://192.168.1.4:30000/30000/99":
        _fail("url :30000", u2)
    if parse_bits("1111000011110000 extra") != "1111000011110000":
        _fail("parse_bits", parse_bits("1111000011110000 extra"))
    html = (
        '<center><p>Relay-01:  <font color="00FF00">ON  </font>'
        '<a href="http://192.168.1.4/30000/0">ON/OFF-01</a></p>'
        '<center><p>ASCII:   0000000000000000'
    )
    if parse_bits(html) != "0000000000000000":
        _fail("parse_bits ASCII line", parse_bits(html))
    _ok("URLs + status parse")


class _MockFw(BaseHTTPRequestHandler):
    bits = ["0"] * 16
    log: list[str] = []

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        parts = [p for p in self.path.split("?")[0].split("/") if p]
        cmd = parts[-1] if parts else ""
        _MockFw.log.append(cmd)
        if cmd == "99":
            body = "".join(self.bits)
        elif cmd == "55":
            _MockFw.bits = ["1"] * 16
            body = "".join(self.bits)
        elif cmd == "56":
            _MockFw.bits = ["0"] * 16
            body = "".join(self.bits)
        elif cmd.isdigit() and len(cmd) == 2 and 0 <= int(cmd) <= 31:
            n = int(cmd)
            ch = n // 2  # 0-based
            on = n % 2 == 1
            _MockFw.bits[ch] = "1" if on else "0"
            body = "".join(self.bits)
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _start_mock() -> tuple[HTTPServer, int]:
    _MockFw.bits = ["0"] * 16
    _MockFw.log = []
    httpd = HTTPServer(("127.0.0.1", 0), _MockFw)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def test_mock_protocol() -> None:
    httpd, port = _start_mock()
    kw = dict(host="127.0.0.1", path_port="30000", http_port=port, timeout=1.0)
    try:
        bits = read_status(**kw)
        if bits != "0000000000000000":
            _fail("status idle", bits)

        relay_on(1, **kw)
        if read_status(**kw)[0] != "1":
            _fail("relay 1 ON", read_status(**kw))

        relay_off(1, **kw)
        if read_status(**kw)[0] != "0":
            _fail("relay 1 OFF", read_status(**kw))

        if not unlock(1, **kw):
            _fail("unlock", "returned False")
        if read_status(**kw)[0] != "1":
            _fail("unlock latched", read_status(**kw))

        # Refresh must NOT turn the relay off (arbiter calls unlock again).
        if not unlock(1, **kw):
            _fail("refresh unlock", "returned False")
        if read_status(**kw)[0] != "1":
            _fail("still latched after refresh", read_status(**kw))

        if not lock(1, **kw):
            _fail("lock", "returned False")
        if read_status(**kw)[0] != "0":
            _fail("lock off", read_status(**kw))

        send("55", **kw)
        if read_status(**kw) != "1111111111111111":
            _fail("all on", read_status(**kw))
        send("56", **kw)
        if read_status(**kw) != "0000000000000000":
            _fail("all off", read_status(**kw))

        relay_on(16, **kw)
        if read_status(**kw)[15] != "1":
            _fail("relay 16 ON", read_status(**kw))
        relay_off(16, **kw)

        if "01" not in _MockFw.log or "00" not in _MockFw.log or "99" not in _MockFw.log:
            _fail("command log", str(_MockFw.log))
        _ok("mock firmware on/off/status/latch/refresh/lock/all/ch16")
    finally:
        httpd.shutdown()


def test_door_relay() -> None:
    try:
        import door_relay
        import hw584_relay
    except ImportError as exc:
        print(f"  SKIP  door_relay (host python missing a dep: {exc})")
        return
    calls: list[str] = []

    def fake_unlock(*a, **k):
        calls.append("unlock")
        return True

    def fake_lock(*a, **k):
        calls.append("lock")
        return True

    prev_en = door_relay.DOOR_ENABLED
    prev_unlock = hw584_relay.unlock
    prev_lock = hw584_relay.lock
    try:
        door_relay.DOOR_ENABLED = True
        hw584_relay.unlock = fake_unlock  # type: ignore[assignment]
        hw584_relay.lock = fake_lock  # type: ignore[assignment]
        if not door_relay.unlock():
            _fail("door_relay.unlock", "False")
        if not door_relay.lock():
            _fail("door_relay.lock", "False")
        info = door_relay.status()
        if info.get("backend") != "hw584":
            _fail("door_relay.status", str(info))
        if calls != ["unlock", "lock"]:
            _fail("door_relay call order", str(calls))
        _ok("door_relay dispatches unlock/lock/status to HW-584")
    finally:
        door_relay.DOOR_ENABLED = prev_en
        hw584_relay.unlock = prev_unlock  # type: ignore[assignment]
        hw584_relay.lock = prev_lock  # type: ignore[assignment]


def test_unreachable() -> None:
    if unlock(1, host="127.0.0.1", path_port="30000", http_port=1, timeout=0.2):
        _fail("unreachable unlock", "should be False")
    if lock(1, host="127.0.0.1", path_port="30000", http_port=1, timeout=0.2):
        _fail("unreachable lock", "should be False")
    _ok("unreachable host fails closed")


def test_live(host: str, http_port: int, channel: int) -> None:
    print(f"[live] probing {host} port={http_port} channel={channel}")
    kw = dict(host=host, path_port="30000", http_port=http_port, timeout=2.0)
    try:
        bits = read_status(**kw)
    except Exception as exc:
        print(f"  SKIP live: cannot reach {command_url('99', host=host, http_port=http_port)} ({exc})")
        print("  On the school PC: sudo ./scripts/add-hw584-subnet.sh <iface>")
        print("  then: ping 192.168.1.4 && python scripts/test_hw584.py --live")
        return
    print(f"  status {bits or '(empty)'}")
    if not unlock(channel, **kw):
        _fail("live unlock", "False")
    time.sleep(0.4)
    after_on = read_status(**kw)
    print(f"  after ON  {after_on}")
    if after_on and after_on[channel - 1] != "1":
        print(f"  WARN bit {channel} is {after_on[channel - 1]!r} (listen for the click)")
    if not lock(channel, **kw):
        _fail("live lock", "False")
    time.sleep(0.4)
    after_off = read_status(**kw)
    print(f"  after OFF {after_off}")
    _ok(f"live board {host} answered")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--live-only", action="store_true",
                   help="skip mock tests; click the real board only")
    p.add_argument("--host", default="192.168.1.4")
    p.add_argument("--http-port", type=int, default=80)
    p.add_argument("--relay", type=int, default=1)
    args = p.parse_args()
    print("HW-584 tests")
    if not args.live_only:
        test_channel_codes()
        test_urls()
        test_mock_protocol()
        test_door_relay()
        test_unreachable()
        print("all mock tests passed")
    if args.live or args.live_only:
        test_live(args.host, args.http_port, args.relay)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"FAILED: {exc}")
        sys.exit(1)
