"""ZKTeco Pull SDK client: identify, health, users, attendance, time, restart.

This backend dials SpeedFace-V5L on the factory LAN (TCP 4370, Comm Key)
and also reads the ADMS/cloud-server options the reader uses to *push*
punches over HTTP. Packet layout matches pyzk / the published zk-protocol
(magic 0x5050/0x7D82).
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from socket import AF_INET, SOCK_STREAM, socket, timeout as socket_timeout
from struct import pack, unpack
from typing import Callable

CMD_CONNECT = 1000
CMD_EXIT = 1001
CMD_ENABLEDEVICE = 1002
CMD_DISABLEDEVICE = 1003
CMD_RESTART = 1004
CMD_ACK_OK = 2000
CMD_ACK_UNAUTH = 2005
# Newer visible-light firmware (SenseFace / some SpeedFace) answers CONNECT
# with 6001 instead of 2005. Treat it as "send CMD_AUTH".
CMD_ACK_UNAUTH_NEW = 6001
_UNAUTH_CODES = (CMD_ACK_UNAUTH, CMD_ACK_UNAUTH_NEW)
CMD_OPTIONS_RRQ = 11
CMD_OPTIONS_WRQ = 12
CMD_USER_WRQ = 8
CMD_USERTEMP_RRQ = 9
CMD_USERTEMP_WRQ = 10
CMD_DB_RRQ = 7
CMD_ATTLOG_RRQ = 13
CMD_GET_FREE_SIZES = 50
CMD_STARTVERIFY = 60
CMD_STARTENROLL = 61
CMD_CANCELCAPTURE = 62
CMD_USERTZ_RRQ = 23
CMD_USERTZ_WRQ = 24
CMD_GRPTZ_RRQ = 25
CMD_GRPTZ_WRQ = 26
CMD_TZ_RRQ = 27
CMD_TZ_WRQ = 28
CMD_ULG_RRQ = 29
CMD_ULG_WRQ = 30
CMD_REG_EVENT = 500
CMD_REFRESHDATA = 1013
CMD_VERSION = 1100
CMD_GET_TIME = 201
CMD_SET_TIME = 202
CMD_AUTH = 1102
CMD_PREPARE_DATA = 1500
CMD_DATA = 1501
CMD_FREE_DATA = 1502
CMD_PREPARE_BUFFER = 1503
CMD_READ_BUFFER = 1504
CMD_GET_USERTEMP = 88
CMD_SAVE_USERTEMPS = 110
CMD_CLEAR_DATA = 14
# Command 18. A short payload deletes one fingerprint slot. A 72-byte
# record (uid + PIN) deletes the whole user. Measured on SpeedFace-V5L:
# the user disappears and the other users stay.
CMD_DELETE_USER = 18
CMD_DELETE_USERTEMP = CMD_DELETE_USER
CMD_ENABLE_USER = 85

FCT_ATTLOG = 1
FCT_FINGERTMP = 2
FCT_USER = 5

EF_ATTLOG = 1
EF_FINGER = 1 << 1
EF_ENROLLFINGER = 1 << 3
EF_VERIFY = 1 << 7
EF_FPFTR = 1 << 8

#: Keys SpeedFace / iClock firmware use for the HTTP ADMS push server.
ADMS_OPTION_KEYS = (
    "~ICLOCKSVR", "ICLOCKSVR", "ICLOCKURL", "~ICLOCKURL",
    "ServerURL", "WebServerIP", "~WebServerIP",
    "~IsSupportAdms", "IsSupportAdms", "EnableAdms", "~EnableAdms",
    "~PushProtVer", "PUSHVER", "~PUSHVER",
    "ATTLOGStamp", "OPERLOGStamp", "TransStamp", "TransactionStamp",
    "~TransFlag", "TransFlag",
)

USHRT_MAX = 65535
TCP_MAGIC_1 = 0x5050
TCP_MAGIC_2 = 0x7D82

DEFAULT_PORT = 4370
DEFAULT_TIMEOUT = 2.5
OPS_TIMEOUT = 20.0


class ZkError(Exception):
    def __init__(self, message: str, handshake: dict | None = None):
        super().__init__(message)
        self.handshake = handshake or {}


class EnrollNotSupported(ZkError):
    pass


class EnrollCancelled(ZkError):
    pass


class EnrollTimeout(ZkError):
    pass


def encode_zk_time(when: datetime) -> int:
    return (
        ((when.year % 100) * 12 * 31 + ((when.month - 1) * 31) + when.day - 1)
        * (24 * 60 * 60)
        + (when.hour * 60 + when.minute) * 60
        + when.second
    )


def decode_zk_time(t: int) -> datetime | None:
    second = t % 60
    t //= 60
    minute = t % 60
    t //= 60
    hour = t % 24
    t //= 24
    day = t % 31 + 1
    t //= 31
    month = t % 12 + 1
    t //= 12
    year = t + 2000
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def decode_zk_time_bytes(raw: bytes) -> datetime | None:
    if len(raw) < 4:
        return None
    return decode_zk_time(unpack("<I", raw[:4])[0])


def _plausible_punch_ts(ts: datetime | None) -> bool:
    if ts is None:
        return False
    now = datetime.now()
    return 2020 <= ts.year <= 2036 and ts < now + timedelta(days=2)


def _parse_att_sized(data: bytes, rec: int) -> list[dict]:
    out: list[dict] = []
    if rec == 40:
        while len(data) >= 40:
            uid, user_id, status, ts_raw, punch, _space = unpack("<H24sB4sB8s", data[:40])
            ts = decode_zk_time_bytes(ts_raw)
            if _plausible_punch_ts(ts):
                out.append({
                    "uid": int(uid),
                    "pin": _cstr(user_id),
                    "timestamp": ts,
                    "status": int(status),
                    "punch": int(punch),
                })
            data = data[40:]
    elif rec == 36:
        while len(data) >= 36:
            uid, user_id, status, ts_raw, punch, _res = unpack("<H24sB4sB4s", data[:36])
            ts = decode_zk_time_bytes(ts_raw)
            if _plausible_punch_ts(ts):
                out.append({
                    "uid": int(uid),
                    "pin": _cstr(user_id),
                    "timestamp": ts,
                    "status": int(status),
                    "punch": int(punch),
                })
            data = data[36:]
    elif rec == 16:
        while len(data) >= 16:
            user_id, ts_raw, status, punch, _res, _wc = unpack("<I4sBB2sI", data[:16])
            ts = decode_zk_time_bytes(ts_raw)
            if _plausible_punch_ts(ts):
                out.append({
                    "uid": int(user_id),
                    "pin": str(user_id),
                    "timestamp": ts,
                    "status": int(status),
                    "punch": int(punch),
                })
            data = data[16:]
    elif rec == 8:
        while len(data) >= 8:
            uid, status, ts_raw, punch = unpack("<HB4sB", data[:8])
            ts = decode_zk_time_bytes(ts_raw)
            if _plausible_punch_ts(ts):
                out.append({
                    "uid": int(uid),
                    "pin": str(uid),
                    "timestamp": ts,
                    "status": int(status),
                    "punch": int(punch),
                })
            data = data[8:]
    return out


def parse_attendance_records(raw: bytes) -> list[dict]:
    """Best-effort attlog decode. SpeedFace firmware varies the header/size."""
    if not raw:
        return []
    candidates: list[list[dict]] = []
    if len(raw) >= 4:
        rec = unpack("<I", raw[:4])[0]
        if rec in (8, 16, 36, 40) and (len(raw) - 4) % rec == 0:
            candidates.append(_parse_att_sized(raw[4:], rec))
    for rec in (40, 36, 16, 8):
        if len(raw) >= rec and len(raw) % rec == 0:
            candidates.append(_parse_att_sized(raw, rec))
    if not candidates:
        return []
    return max(candidates, key=len)


def _cstr(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()


@contextmanager
def connected(
    host: str,
    port: int = DEFAULT_PORT,
    comm_key: int = 0,
    timeout: float = OPS_TIMEOUT,
):
    client = ZkClient(host, port, comm_key, timeout)
    try:
        client.connect()
        yield client
    finally:
        client.close()


def make_commkey(key: int, session_id: int, ticks: int = 50) -> bytes:
    """Scramble Comm Key + session id (commpro.c MakeKey), same as pyzk."""
    key = int(key)
    session_id = int(session_id)
    k = 0
    for i in range(32):
        if key & (1 << i):
            k = (k << 1) | 1
        else:
            k <<= 1
    k += session_id
    raw = pack(b"I", k & 0xFFFFFFFF)
    b0, b1, b2, b3 = unpack(b"BBBB", raw)
    mixed = pack(
        b"BBBB",
        b0 ^ ord("Z"),
        b1 ^ ord("K"),
        b2 ^ ord("S"),
        b3 ^ ord("O"),
    )
    h0, h1 = unpack(b"HH", mixed)
    swapped = pack(b"HH", h1, h0)
    c0, c1, c2, c3 = unpack(b"BBBB", swapped)
    b = 0xFF & ticks
    return pack(b"BBBB", c0 ^ b, c1 ^ b, b, c3 ^ b)


def _checksum(payload: bytes) -> int:
    chk = 0
    i = 0
    n = len(payload)
    while n > 1:
        chk += payload[i] | (payload[i + 1] << 8)
        if chk > USHRT_MAX:
            chk -= USHRT_MAX
        i += 2
        n -= 2
    if n:
        chk += payload[i]
    while chk > USHRT_MAX:
        chk -= USHRT_MAX
    chk = ~chk
    while chk < 0:
        chk += USHRT_MAX
    return chk & 0xFFFF


def udp_search_packet() -> bytes:
    """Inner Pull-SDK CMD_CONNECT (no TCP magic) for a UDP 4370 broadcast."""
    packet, _ = _create_header(CMD_CONNECT, b"", 0, USHRT_MAX - 1)
    return packet


def _create_header(command: int, data: bytes, session_id: int, reply_id: int) -> tuple[bytes, int]:
    buf = pack("<4H", command, 0, session_id, reply_id) + data
    chk = _checksum(buf)
    reply_id = reply_id + 1
    if reply_id >= USHRT_MAX:
        reply_id -= USHRT_MAX
    return pack("<4H", command, chk, session_id, reply_id) + data, reply_id


def _recv_exact(sock: socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ZkError("connection closed")
        buf.extend(chunk)
    return bytes(buf)


@dataclass
class ZkIdentity:
    serial: str | None
    mac: str | None
    firmware: str | None
    platform: str | None


class ZkClient:
    def __init__(self, host: str, port: int = DEFAULT_PORT, comm_key: int = 0,
                 timeout: float = DEFAULT_TIMEOUT):
        self.host = host
        self.port = port
        self.comm_key = int(comm_key or 0)
        self.timeout = timeout
        self._sock: socket | None = None
        self.session_id = 0
        self.reply_id = USHRT_MAX - 1
        self.handshake: dict = {}

    def _open_tcp(self) -> None:
        sock = socket(AF_INET, SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect((self.host, self.port))
        except OSError as e:
            sock.close()
            raise ZkError(f"TCP {self.host}:{self.port} failed ({e})") from e
        self._sock = sock
        self.session_id = 0
        self.reply_id = USHRT_MAX - 1

    def _drop_socket(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is None:
            return
        try:
            sock.close()
        except OSError:
            pass
        self.session_id = 0
        self.reply_id = USHRT_MAX - 1

    def _auth_factories(self) -> list[tuple[str, Callable[[int], bytes]]]:
        key = self.comm_key
        out: list[tuple[str, Callable[[int], bytes]]] = [
            ("pyzk50", lambda sid, k=key: make_commkey(k, sid, 50)),
            ("pyzk0", lambda sid, k=key: make_commkey(k, sid, 0)),
            ("raw32", lambda sid, k=key: pack("<I", k & 0xFFFFFFFF)),
        ]
        if key:
            out.append(("zero", lambda sid: make_commkey(0, sid, 50)))
        return out

    def connect(self) -> None:
        attempts: list[dict] = []
        last_msg = "Comm Key rejected"
        try:
            for name, factory in self._auth_factories():
                self._drop_socket()
                self._open_tcp()
                rec: dict = {"method": name}
                try:
                    code, sess, _extra = self._command(CMD_CONNECT)
                except ZkError as e:
                    rec["error"] = str(e)
                    attempts.append(rec)
                    last_msg = str(e)
                    continue
                self.session_id = sess
                rec["connect"] = code
                rec["session"] = sess
                if code == CMD_ACK_OK:
                    self.handshake = {"ok": True, **rec, "attempts": attempts}
                    return
                if code not in _UNAUTH_CODES:
                    rec["error"] = f"connect cmd {code}"
                    attempts.append(rec)
                    last_msg = f"connect rejected (cmd {code})"
                    continue
                try:
                    acode, asess, _ = self._command(CMD_AUTH, factory(self.session_id))
                except ZkError as e:
                    rec["error"] = str(e)
                    attempts.append(rec)
                    last_msg = str(e)
                    continue
                rec["auth"] = acode
                if acode == CMD_ACK_OK:
                    self.session_id = asess or self.session_id
                    self.handshake = {"ok": True, **rec, "attempts": attempts}
                    return
                attempts.append(rec)
                last_msg = (
                    f"Comm Key rejected (connect={code} auth={acode} method={name}). "
                    "Use Comm. > PC Connection > Comm Key — not the web/admin PIN."
                )
            self._drop_socket()
            raise ZkError(last_msg, handshake={"attempts": attempts})
        except ZkError:
            self._drop_socket()
            raise

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is None:
            return
        try:
            self._command(CMD_EXIT)
        except Exception:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _command(self, command: int, data: bytes = b"", recv_hint: int = 1024) -> tuple[int, int, bytes]:
        if self._sock is None:
            raise ZkError("not connected")
        packet, self.reply_id = _create_header(command, data, self.session_id, self.reply_id)
        wrapped = pack("<HHI", TCP_MAGIC_1, TCP_MAGIC_2, len(packet)) + packet
        self._sock.sendall(wrapped)
        header = _recv_exact(self._sock, 8)
        magic1, magic2, length = unpack("<HHI", header)
        if magic1 != TCP_MAGIC_1 or magic2 != TCP_MAGIC_2:
            raise ZkError("not a ZKTeco Pull-SDK reply")
        if length < 8 or length > 70_000:
            raise ZkError("bad ZK packet length")
        rest = _recv_exact(self._sock, length)
        cmd, _chk, sess, reply = unpack("<4H", rest[:8])
        self.reply_id = reply
        extra = rest[8:]
        leftover = recv_hint  # keep signature used by callers; unused
        del leftover
        return cmd, sess, extra

    def _option(self, name: bytes) -> str | None:
        code, _sess, data = self._command(CMD_OPTIONS_RRQ, name + b"\x00")
        if code != CMD_ACK_OK or not data:
            return None
        raw = data.split(b"=", 1)[-1].split(b"\x00")[0].replace(b"=", b"")
        text = raw.decode("utf-8", errors="replace").strip()
        return text or None

    def identity(self) -> ZkIdentity:
        serial = self._option(b"~SerialNumber")
        mac = self._option(b"MAC")
        platform = self._option(b"~DeviceName") or self._option(b"~Platform")
        firmware = None
        try:
            code, _sess, data = self._command(CMD_VERSION)
            if code == CMD_ACK_OK and data:
                firmware = data.split(b"\x00")[0].decode("utf-8", errors="replace").strip() or None
        except ZkError:
            firmware = None
        return ZkIdentity(serial=serial, mac=mac, firmware=firmware, platform=platform)

    def fp_version(self) -> str | None:
        return self._option(b"~ZKFPVersion") or self._option(b"ZKFPVersion")

    def adms_options(self) -> dict[str, str]:
        """HTTP/ADMS cloud-server settings the reader will push punches to."""
        out: dict[str, str] = {}
        for key in ADMS_OPTION_KEYS:
            try:
                val = self._option(key.encode("ascii"))
            except ZkError:
                val = None
            if val:
                out[key] = val
        return out

    def set_option(self, name: str, value: str) -> bool:
        payload = f"{name}={value}".encode("ascii", "replace") + b"\x00"
        try:
            code, _sess, _data = self._command(CMD_OPTIONS_WRQ, payload)
        except ZkError:
            return False
        return self._ok(code)

    def device_time_iso(self) -> str | None:
        try:
            code, _sess, data = self._command(CMD_GET_TIME)
        except ZkError:
            return None
        if code != CMD_ACK_OK or len(data) < 4:
            return None
        t = unpack("<I", data[:4])[0]
        second = t % 60
        t //= 60
        minute = t % 60
        t //= 60
        hour = t % 24
        t //= 24
        day = t % 31 + 1
        t //= 31
        month = t % 12 + 1
        t //= 12
        year = t + 2000
        try:
            return datetime(year, month, day, hour, minute, second).isoformat()
        except ValueError:
            return None

    def sizes(self) -> dict | None:
        """Used/capacity counters from CMD_GET_FREE_SIZES (pyzk layout)."""
        try:
            code, _sess, data = self._command(CMD_GET_FREE_SIZES)
        except ZkError:
            return None
        if code != CMD_ACK_OK or not data:
            return None
        raw = data[:80] if len(data) >= 80 else data + (b"\x00" * (80 - len(data)))
        try:
            fields = unpack("<20i", raw[:80])
        except Exception:
            return None

        def n(i: int) -> int | None:
            v = int(fields[i])
            if v < 0 or v > 10_000_000:
                return None
            return v

        out = {
            "users": n(4),
            "fingers": n(6),
            "records": n(8),
            "faces": n(18),
            "userCapacity": n(15),
            "fingerCapacity": n(16),
            "recordCapacity": n(17),
            "faceCapacity": n(19),
        }
        # Visilight / SpeedFace often put a free-slot or unrelated counter in
        # the classic "faces used" field (seen: 9994 with 6 users). Drop it
        # when it cannot be a real enrolled-face count.
        faces = out.get("faces")
        users = out.get("users")
        if faces is not None and users is not None and faces > max(100, users * 20):
            out.pop("faces", None)
        return {k: v for k, v in out.items() if v is not None} or None

    def _ok(self, code: int) -> bool:
        return code in (CMD_ACK_OK, CMD_DATA)

    def enable_device(self) -> None:
        try:
            self._command(CMD_ENABLEDEVICE)
        except ZkError:
            pass

    def disable_device(self) -> None:
        try:
            self._command(CMD_DISABLEDEVICE)
        except ZkError:
            pass

    def refresh_data(self) -> None:
        try:
            self._command(CMD_REFRESHDATA)
        except ZkError:
            pass

    def set_timezone(self, tz_id: int, payload: bytes) -> None:
        """Write one Acc/TFT timezone (Time Period) via CMD_TZ_WRQ.

        ``payload`` is the full data field (index + 7 day periods). Acc
        SpeedFace often ignores this and needs ADMS ``DATA UPDATE timezone``
        instead — callers should try both.
        """
        if not payload:
            raise ZkError("empty timezone payload")
        code, _sess, _data = self._command(CMD_TZ_WRQ, payload)
        if not self._ok(code):
            raise ZkError(f"set timezone {tz_id} rejected (cmd {code})")
        try:
            self.refresh_data()
        except ZkError:
            pass

    def set_group_timezones(
        self,
        group_no: int = 1,
        tz1: int = 1,
        tz2: int = 0,
        tz3: int = 0,
        verify_style: int = 0,
    ) -> None:
        """CMD_GRPTZ_WRQ — group inherits Time Period tz1 (default group 1 → TZ 1)."""
        # group no (1) + tz1/tz2/tz3 as u16 LE + verify+holiday byte
        payload = pack(
            "<BHHHB",
            int(group_no) & 0xFF,
            int(tz1) & 0xFFFF,
            int(tz2) & 0xFFFF,
            int(tz3) & 0xFFFF,
            int(verify_style) & 0xFF,
        )
        # Spec also accepts 8-byte form with pad; some Acc want trailing zeros.
        payload = payload + b"\x00"
        code, _sess, _data = self._command(CMD_GRPTZ_WRQ, payload)
        if not self._ok(code):
            raise ZkError(f"set group {group_no} rejected (cmd {code})")
        try:
            self.refresh_data()
        except ZkError:
            pass

    def set_unlock_combination(self, comb_no: int = 1, group1: int = 1) -> None:
        """CMD_ULG_WRQ — comb 1 = only group 1 needed (normal single-person unlock)."""
        payload = pack(
            "<BBBBBBH",
            int(comb_no) & 0xFF,
            int(group1) & 0xFF,
            0, 0, 0, 0,
            1,  # valid groups
        )
        code, _sess, _data = self._command(CMD_ULG_WRQ, payload)
        if not self._ok(code):
            raise ZkError(f"set unlock comb {comb_no} rejected (cmd {code})")
        try:
            self.refresh_data()
        except ZkError:
            pass

    def set_user_use_group_tz(self, uid: int) -> None:
        """CMD_USERTZ_WRQ — user follows the group's Time Period (flag + tzs = 0)."""
        payload = pack("<IIIII", int(uid), 0, 0, 0, 0)
        code, _sess, _data = self._command(CMD_USERTZ_WRQ, payload)
        if not self._ok(code):
            raise ZkError(f"set user tz {uid} rejected (cmd {code})")

    def set_time(self, when: datetime | None = None) -> None:
        """Write a naive wall clock. SpeedFace has no timezone field.

        Default is the site TZ (TZ=Asia/Karachi). datetime.now() inside Docker
        with TZ=UTC is what left this reader 5 hours behind PKT.
        """
        if when is None:
            from hrm.timezone import site_now_naive
            when = site_now_naive()
        elif when.tzinfo is not None:
            when = when.replace(tzinfo=None)
        packed = pack("<I", encode_zk_time(when))
        code, _sess, _data = self._command(CMD_SET_TIME, packed)
        if not self._ok(code):
            raise ZkError(f"set time rejected (cmd {code})")

    def restart(self) -> None:
        try:
            self._command(CMD_RESTART)
        except ZkError:
            pass

    def _free_data(self) -> None:
        try:
            self._command(CMD_FREE_DATA)
        except ZkError:
            pass

    def _read_chunk(self, start: int, size: int) -> bytes:
        code, _sess, extra = self._command(CMD_READ_BUFFER, pack("<ii", start, size))
        if extra is None:
            raise ZkError(f"empty chunk at {start}")
        return extra

    def read_with_buffer(self, command: int, fct: int = 0, ext: int = 0) -> bytes:
        """ZK6+ buffered read (CMD 1503 / 1504), same layout as pyzk."""
        payload = pack("<bhii", 1, command, fct, ext)
        try:
            code, _sess, extra = self._command(CMD_PREPARE_BUFFER, payload)
        except ZkError:
            self._free_data()
            raise
        if code == CMD_DATA:
            return extra or b""
        if not self._ok(code) or len(extra) < 5:
            self._free_data()
            raise ZkError("buffered read not supported")
        size = unpack("<I", extra[1:5])[0]
        if size <= 0:
            self._free_data()
            return b""
        max_chunk = 0xFFC0
        out = bytearray()
        start = 0
        try:
            while start < size:
                chunk = min(max_chunk, size - start)
                out.extend(self._read_chunk(start, chunk))
                start += chunk
        finally:
            self._free_data()
        return bytes(out)

    def get_users(self) -> list[dict]:
        raw = self.read_with_buffer(CMD_USERTEMP_RRQ, FCT_USER)
        if len(raw) < 4:
            return []
        rec = unpack("<I", raw[:4])[0]
        data = raw[4:]
        if not data:
            return []
        if rec not in (28, 72):
            if len(data) % 72 == 0:
                rec = 72
            elif len(data) % 28 == 0:
                rec = 28
            else:
                rec = 72
        users: list[dict] = []
        if rec == 28:
            while len(data) >= 28:
                uid, privilege, password, name, card, group_id, _tz, user_id = unpack(
                    "<HB5s8sIxBhI", data[:28]
                )
                users.append({
                    "uid": int(uid),
                    "privilege": int(privilege),
                    "password": _cstr(password),
                    "name": _cstr(name),
                    "card": int(card),
                    "group_id": str(group_id),
                    "user_id": str(user_id),
                })
                data = data[28:]
        else:
            while len(data) >= 72:
                uid, privilege, password, name, card, group_id, user_id = unpack(
                    "<HB8s24sIx7sx24s", data[:72]
                )
                users.append({
                    "uid": int(uid),
                    "privilege": int(privilege),
                    "password": _cstr(password),
                    "name": _cstr(name),
                    "card": int(card),
                    "group_id": _cstr(group_id) or "1",
                    "user_id": _cstr(user_id),
                })
                data = data[72:]
        return users

    def set_user(
        self,
        uid: int,
        user_id: str,
        name: str = "",
        privilege: int = 0,
        password: str = "",
        group_id: str = "1",
        card: int = 0,
    ) -> None:
        name_pad = name.encode("utf-8", errors="ignore").ljust(24, b"\x00")[:24]
        pwd = password.encode("utf-8", errors="ignore").ljust(8, b"\x00")[:8]
        card_str = pack("<I", int(card or 0))
        gid = (group_id or "1").encode("utf-8", errors="ignore").ljust(7, b"\x00")[:7]
        uid_s = str(user_id).encode("utf-8", errors="ignore").ljust(24, b"\x00")[:24]
        payload = pack(
            "<HB8s24s4sx7sx24s",
            int(uid), int(privilege or 0), pwd, name_pad, card_str, gid, uid_s,
        )
        code, _sess, _data = self._command(CMD_USER_WRQ, payload)
        if not self._ok(code):
            raise ZkError(f"set user {user_id} rejected (cmd {code})")

    def delete_user(self, uid: int, user_id: str) -> None:
        """Remove one user from this reader. Other users are left in place."""
        uid_s = str(user_id).encode("ascii", "ignore")[:24].ljust(24, b"\x00")
        payload = pack("<H", int(uid)) + (b"\x00" * 46) + uid_s
        code, _sess, _data = self._command(CMD_DELETE_USER, payload)
        if not self._ok(code):
            raise ZkError(f"delete user {user_id} rejected (cmd {code})")
        try:
            self.refresh_data()
        except ZkError:
            pass

    def _attlog_legacy(self) -> bytes:
        """Older readers return attlog on CMD_ATTLOG_RRQ without the buffer."""
        try:
            code, _sess, extra = self._command(CMD_ATTLOG_RRQ)
        except ZkError:
            return b""
        if code in (CMD_DATA, CMD_ACK_OK) and extra:
            return extra
        return b""

    def get_attendance_raw(self) -> bytes:
        raw = b""
        try:
            raw = self.read_with_buffer(CMD_ATTLOG_RRQ, FCT_ATTLOG)
        except ZkError:
            raw = b""
        if not raw:
            raw = self._attlog_legacy()
        return raw

    def get_attendance(self) -> list[dict]:
        return parse_attendance_records(self.get_attendance_raw())

    def _read_prepared_payload(self, payload: bytes) -> bytes:
        """CMD 1503 with a string (named table), then the same 1504 drain."""
        self._free_data()
        code, _sess, extra = self._command(CMD_PREPARE_BUFFER, payload)
        extra = extra or b""
        if code == CMD_DATA:
            return extra
        if not self._ok(code):
            raise ZkError(f"named table rejected (cmd {code})")
        if len(extra) < 5:
            return extra
        size = unpack("<I", extra[1:5])[0]
        if size <= 0:
            return b""
        if size > 2_000_000:
            raise ZkError("named table larger than 2MB")
        max_chunk = 0xFFC0
        out = bytearray()
        start = 0
        while start < size:
            chunk = min(max_chunk, size - start)
            out.extend(self._read_chunk(start, chunk))
            start += chunk
        self._free_data()
        return bytes(out)

    def get_transactions_raw(self) -> bytes:
        """SpeedFace access log (Push ``transaction``), not classic ATTLOG.

        Visible-light firmware 6.60 keeps Verify-open events here. CMD_ATTLOG_RRQ
        and sizes.records stay 0 even when the on-device event list is full.
        """
        from hrm.attlog import parse_transaction_records

        payloads = (
            b"C:transaction\x00",
            b"C:data_type=transaction\x00",
            b"C:transaction\tStartTime=2000-01-01 00:00:00\tEndTime=2036-12-31 23:59:59\x00",
        )
        best = b""
        best_n = 0
        for payload in payloads:
            try:
                raw = self._read_prepared_payload(payload)
            except ZkError:
                continue
            if not raw:
                continue
            n = len(parse_transaction_records(raw))
            if n > best_n or (n == best_n and len(raw) > len(best)):
                best = raw
                best_n = n
            if n >= 1:
                return raw
        return best

    def get_punch_records(
        self,
        att_raw: bytes | None = None,
        tx_raw: bytes | None = None,
    ) -> list[dict]:
        """ATTLOG plus access-transaction rows, deduped, user punches only."""
        from hrm.attlog import is_user_punch, parse_transaction_records

        if att_raw is None:
            att_raw = self.get_attendance_raw()
        if tx_raw is None:
            tx_raw = self.get_transactions_raw()

        seen: set[tuple[str, str]] = set()
        out: list[dict] = []

        def _add(rows: list[dict], source: str) -> None:
            for rec in rows:
                pin = str(rec.get("pin") or "").strip()
                ts = rec.get("timestamp")
                event = str(rec.get("event") or rec.get("status") or "")
                if not is_user_punch(pin, event):
                    continue
                if not isinstance(ts, datetime):
                    continue
                key = (pin, ts.isoformat(sep=" ", timespec="seconds"))
                if key in seen:
                    continue
                seen.add(key)
                row = dict(rec)
                row["source"] = rec.get("source") or source
                out.append(row)

        _add(parse_attendance_records(att_raw or b""), "attlog")
        tx_rows = parse_transaction_records(tx_raw or b"")
        if not tx_rows and tx_raw:
            _add(parse_attendance_records(tx_raw), "transaction")
        else:
            _add(tx_rows, "transaction")
        return out

    def _send_only(self, command: int, data: bytes = b"") -> None:
        if self._sock is None:
            raise ZkError("not connected")
        packet, self.reply_id = _create_header(command, data, self.session_id, self.reply_id)
        wrapped = pack("<HHI", TCP_MAGIC_1, TCP_MAGIC_2, len(packet)) + packet
        self._sock.sendall(wrapped)

    def _ack_ok(self) -> None:
        try:
            self._send_only(CMD_ACK_OK)
        except (ZkError, OSError):
            pass

    def _recv_packet(self, timeout: float | None = None) -> tuple[int, int, int, bytes]:
        if self._sock is None:
            raise ZkError("not connected")
        prev = self._sock.gettimeout()
        if timeout is not None:
            self._sock.settimeout(timeout)
        try:
            header = _recv_exact(self._sock, 8)
            magic1, magic2, length = unpack("<HHI", header)
            if magic1 != TCP_MAGIC_1 or magic2 != TCP_MAGIC_2:
                raise ZkError("not a ZKTeco Pull-SDK reply")
            if length < 8 or length > 70_000:
                raise ZkError("bad ZK packet length")
            rest = _recv_exact(self._sock, length)
        finally:
            if timeout is not None:
                try:
                    self._sock.settimeout(prev)
                except OSError:
                    pass
        cmd, _chk, sess, reply = unpack("<4H", rest[:8])
        self.reply_id = reply
        return cmd, sess, reply, rest[8:]

    def register_events(self, flags: int) -> None:
        code, _sess, _data = self._command(CMD_REG_EVENT, pack("<I", int(flags) & 0xFFFFFFFF))
        if not self._ok(code):
            raise ZkError(f"register events rejected (cmd {code})")

    def cancel_capture(self) -> None:
        try:
            self._command(CMD_CANCELCAPTURE)
        except ZkError:
            pass

    def start_verify(self) -> None:
        try:
            self._command(CMD_STARTVERIFY)
        except ZkError:
            pass

    def enable_user(self, user_id: str, enabled: bool) -> bool:
        """Best-effort enable/disable. Never deletes the user."""
        pin = str(user_id).encode("ascii", "replace")[:24].ljust(24, b"\x00")
        flag = 1 if enabled else 0
        payload = pack("<24sB", pin, flag)
        for cmd in (CMD_ENABLE_USER,):
            try:
                code, _sess, _data = self._command(cmd, payload)
                if self._ok(code):
                    return True
            except ZkError:
                continue
        opt = f"PIN2={user_id}\tEnabled={flag}".encode("ascii", "replace")
        try:
            code, _sess, _data = self._command(CMD_OPTIONS_WRQ, opt)
            if self._ok(code):
                return True
        except ZkError:
            pass
        try:
            users = self.get_users()
        except ZkError:
            return False
        match = next((u for u in users if str(u.get("user_id") or "").strip() == str(user_id).strip()), None)
        if not match:
            return False
        try:
            tz_payload = pack("<Hb", int(match["uid"]), 0 if not enabled else 1)
            code, _sess, _data = self._command(CMD_USERTZ_WRQ, tz_payload)
            if self._ok(code):
                return True
        except ZkError:
            pass
        return False

    # Real ZKFinger blobs are hundreds of bytes; SpeedFace often replies to an
    # empty slot with a tiny stub (~8 B). Never treat those as templates.
    _MIN_TEMPLATE_BYTES = 64

    def list_templates(self) -> list[dict]:
        """All fingerprint templates on the reader.

        Prefers a bulk buffered DB read. SpeedFace-V5L rejects
        ``FCT_FINGERTMP`` bulk reads and — worse — a failed attempt leaves
        the session unable to serve ``GET_USERTEMP`` until reconnect. So an
        empty/failed bulk path always reconnects before the per-slot scan.
        """
        out = self._list_templates_bulk()
        if out:
            return out
        try:
            self._reconnect()
        except ZkError:
            pass
        return self._list_templates_per_slot()

    def _list_templates_bulk(self) -> list[dict]:
        try:
            raw = self.read_with_buffer(CMD_DB_RRQ, FCT_FINGERTMP)
        except ZkError:
            return []
        if len(raw) < 4:
            return []
        total = unpack("<i", raw[:4])[0]
        data = raw[4:]
        out: list[dict] = []
        remaining = total if total > 0 else len(data)
        while remaining > 0 and len(data) >= 6:
            size, uid, fid, valid = unpack("<HHbb", data[:6])
            if size < 6 or size > len(data):
                break
            blob = data[6:size]
            if len(blob) >= self._MIN_TEMPLATE_BYTES:
                out.append({
                    "uid": int(uid),
                    "fid": int(fid),
                    "valid": int(valid),
                    "tmp": blob,
                })
            data = data[size:]
            remaining -= size
        return out

    def _list_templates_per_slot(self) -> list[dict]:
        """Scan every uid×fid. Reconnect after each hit — SpeedFace-V5L only
        yields one successful GET_USERTEMP per TCP session."""
        try:
            users = self.get_users()
        except ZkError:
            return []
        out: list[dict] = []
        for u in users:
            uid = u.get("uid")
            if uid is None:
                continue
            pin = str(u.get("user_id") or "").strip()
            fid = 0
            while fid < 10:
                t = self.get_user_template(int(uid), int(fid))
                if not t:
                    fid += 1
                    continue
                blob = t.get("tmp") or b""
                if len(blob) < self._MIN_TEMPLATE_BYTES:
                    fid += 1
                    continue
                out.append({
                    "uid": int(uid),
                    "fid": int(fid),
                    "valid": int(t.get("valid") or 1),
                    "tmp": blob,
                    "user_id": pin,
                })
                fid += 1
                try:
                    self._reconnect()
                except ZkError as e:
                    print(f"[Zk] ! reconnect after template harvest: {e}")
                    return out
        return out

    def _reconnect(self) -> None:
        """Fresh Pull-SDK session on the same client (host/key unchanged)."""
        self._drop_socket()
        self.connect()

    def get_user_template(self, uid: int, fid: int) -> dict | None:
        """One fingerprint slot.

        SpeedFace often answers with CMD_PREPARE_DATA (size) then a buffered
        payload via CMD_READ_BUFFER — not a single CMD_DATA packet. Empty slots
        return a non-ACK code (e.g. 4993) with no body.
        """
        try:
            code, _sess, extra = self._command(
                CMD_GET_USERTEMP, pack("<hb", int(uid), int(fid)),
            )
        except ZkError:
            return None
        extra = extra or b""
        resp: bytes | None = None
        if code == CMD_DATA and len(extra) >= self._MIN_TEMPLATE_BYTES:
            resp = extra
        elif code == CMD_PREPARE_DATA and len(extra) >= 4:
            size = unpack("<I", extra[:4])[0]
            if size < self._MIN_TEMPLATE_BYTES or size > 20_000:
                self._free_data()
                return None
            try:
                # Full-size single READ_BUFFER. This firmware only yields one
                # successful GET_USERTEMP per TCP session; list_templates
                # reconnects after each hit.
                piece = self._read_chunk(0, size)
            except ZkError:
                piece = b""
            finally:
                self._free_data()
            resp = piece or None
        elif self._ok(code) and len(extra) >= self._MIN_TEMPLATE_BYTES:
            resp = extra
        else:
            return None
        if not resp or len(resp) < self._MIN_TEMPLATE_BYTES:
            return None
        if len(resp) > 6 and resp[-6:] == b"\x00" * 6:
            resp = resp[:-6]
        if len(resp) < self._MIN_TEMPLATE_BYTES:
            return None
        return {"uid": int(uid), "fid": int(fid), "valid": 1, "tmp": resp}

    def _send_with_buffer(self, buffer: bytes) -> None:
        self._free_data()
        code, _sess, _data = self._command(CMD_PREPARE_DATA, pack("<I", len(buffer)))
        if not self._ok(code):
            raise ZkError("cannot prepare data")
        chunk = 1024
        start = 0
        while start < len(buffer):
            code, _sess, _data = self._command(CMD_DATA, buffer[start:start + chunk])
            if not self._ok(code):
                raise ZkError("cannot send template chunk")
            start += chunk

    def set_template(self, uid: int, fid: int, blob: bytes, user: dict | None = None) -> None:
        payload = pack("<HHbb", 6 + len(blob), int(uid), int(fid), 1) + blob
        code, _sess, _data = self._command(CMD_USERTEMP_WRQ, payload)
        if self._ok(code):
            self.refresh_data()
            return
        if user is None:
            raise ZkError(f"template write rejected (cmd {code})")
        name_pad = str(user.get("name") or "").encode("utf-8", "ignore").ljust(24, b"\x00")[:24]
        pwd = str(user.get("password") or "").encode("utf-8", "ignore").ljust(8, b"\x00")[:8]
        card_str = pack("<I", int(user.get("card") or 0))
        gid = str(user.get("group_id") or "1").encode("utf-8", "ignore").ljust(7, b"\x00")[:7]
        uid_s = str(user.get("user_id") or "").encode("utf-8", "ignore").ljust(24, b"\x00")[:24]
        upack = pack(
            "<HB8s24s4sx7sx24s",
            int(uid), int(user.get("privilege") or 0), pwd, name_pad, card_str, gid, uid_s,
        )
        table = pack("<bHbI", 2, int(uid), 0x10 + int(fid), 0)
        packet = pack("<III", len(upack), len(table), len(blob)) + upack + table + blob
        self._send_with_buffer(packet)
        code, _sess, _data = self._command(CMD_SAVE_USERTEMPS, pack("<IHH", 12, 0, 8))
        if not self._ok(code):
            raise ZkError(f"template save rejected (cmd {code})")
        self.refresh_data()

    def clear_data(self) -> None:
        """Wipe users, fingerprints, and attendance on the reader.

        This is the format action. Adding a reader must never call it.
        """
        code, _sess, _data = self._command(CMD_CLEAR_DATA)
        if not self._ok(code):
            raise ZkError(f"reader refused to clear its data (cmd {code})")
        try:
            self.refresh_data()
        except ZkError:
            pass

    def delete_template(self, uid: int, fid: int) -> bool:
        """Best-effort remove one fingerprint slot. Never deletes the user row."""
        try:
            code, _sess, _data = self._command(
                CMD_DELETE_USERTEMP, pack("<Hb", int(uid), int(fid) & 0xFF),
            )
            if self._ok(code):
                try:
                    self.refresh_data()
                except ZkError:
                    pass
                return True
        except ZkError:
            pass
        return False

    def enroll_fingerprint(
        self,
        user_id: str,
        finger_id: int,
        on_progress: Callable[[int, int], None] | None = None,
        cancel_event=None,
        deadline: float | None = None,
    ) -> bool:
        """STARTENROLL + REG_EVENT loop. Always re-enables the reader."""
        pin = str(user_id).encode("ascii", "replace")[:24].ljust(24, b"\x00")
        payload = pack("<24sBB", pin, int(finger_id) & 0xFF, 1)
        self.disable_device()
        try:
            try:
                self.register_events(0xFFFF)
            except ZkError:
                pass
            self.cancel_capture()
            code, _sess, _data = self._command(CMD_STARTENROLL, payload)
            if not self._ok(code):
                raise EnrollNotSupported("STARTENROLL not accepted")
            self.start_verify()
            presses = 0
            done = False
            while not done:
                if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                    raise EnrollCancelled("cancelled")
                if deadline is not None and time.monotonic() >= deadline:
                    raise EnrollTimeout("deadline")
                try:
                    cmd, sess, _reply, data = self._recv_packet(timeout=2.0)
                except socket_timeout:
                    continue
                except (ZkError, OSError) as e:
                    if "timed out" in str(e).lower() or "timeout" in str(e).lower():
                        continue
                    raise
                if cmd != CMD_REG_EVENT:
                    continue
                self._ack_ok()
                result = int(sess)
                score = int(data[0]) if data else 0
                if len(data) == 1 or result == 0x64 or result == EF_FPFTR or result == EF_FINGER:
                    if len(data) != 1 and result == EF_FINGER and presses >= 3:
                        continue
                    if result in (4, 6) and not data:
                        raise ZkError("enroll failed on reader")
                    if result == 5:
                        raise ZkError("finger already enrolled")
                    if result in (0x64, EF_FPFTR) or len(data) == 1:
                        presses = min(3, presses + 1)
                        if on_progress:
                            on_progress(presses, score)
                    elif result == EF_FINGER:
                        continue
                if result == EF_ENROLLFINGER or (len(data) >= 2 and result not in (0x64, EF_FPFTR, EF_FINGER)):
                    res16 = unpack("<H", data[:2])[0] if len(data) >= 2 else result
                    if res16 == 0:
                        done = True
                    elif res16 == 5:
                        raise ZkError("finger already enrolled")
                    elif res16 in (4, 6):
                        raise ZkError("enroll failed on reader")
                    else:
                        raise ZkError(f"enroll result {res16}")
                elif result == 0 and presses >= 3:
                    done = True
                elif result == 0 and presses == 0:
                    raise ZkError("enroll failed on reader")
                elif result in (4, 6):
                    raise ZkError("enroll failed on reader")
                elif result == 5:
                    raise ZkError("finger already enrolled")
            return True
        finally:
            try:
                self.cancel_capture()
            except Exception:
                pass
            try:
                self.register_events(0)
            except Exception:
                pass
            try:
                self.start_verify()
            except Exception:
                pass
            self.enable_device()


def identify(
    host: str,
    port: int = DEFAULT_PORT,
    comm_key: int = 0,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Connect, read hardware serial, always disconnect. Never raises.

    Discovery calls this on every TCP-open host — keep it short. Capacity
    and device time live on probe_health(), used after a reader is added.
    """
    client = ZkClient(host, port, comm_key, timeout)
    try:
        client.connect()
        ident = client.identity()
        return {
            "ok": True,
            "serial": ident.serial,
            "mac": ident.mac,
            "firmware": ident.firmware,
            "platform": ident.platform,
            "error": None if ident.serial else "Connected, but the reader did not return a serial number.",
        }
    except ZkError as e:
        return {
            "ok": False,
            "serial": None,
            "mac": None,
            "firmware": None,
            "platform": None,
            "error": str(e),
        }
    except (OSError, socket_timeout) as e:
        return {
            "ok": False,
            "serial": None,
            "mac": None,
            "firmware": None,
            "platform": None,
            "error": str(e) or "timeout",
        }
    finally:
        client.close()


def probe_health(
    host: str,
    port: int = DEFAULT_PORT,
    comm_key: int = 0,
    timeout: float = 4.0,
) -> dict:
    """Connect, read serial + firmware + capacity. Never raises."""
    empty = {
        "ok": False,
        "serial": None,
        "mac": None,
        "firmware": None,
        "platform": None,
        "fpVersion": None,
        "deviceTime": None,
        "sizes": None,
        "error": None,
    }
    client = ZkClient(host, port, comm_key, timeout)
    try:
        client.connect()
        ident = client.identity()
        sizes = None
        fp_ver = None
        device_time = None
        try:
            fp_ver = client.fp_version()
        except ZkError:
            fp_ver = None
        try:
            device_time = client.device_time_iso()
        except ZkError:
            device_time = None
        try:
            sizes = client.sizes()
        except ZkError:
            sizes = None
        ok = bool(ident.serial)
        return {
            "ok": ok,
            "serial": ident.serial,
            "mac": ident.mac,
            "firmware": ident.firmware,
            "platform": ident.platform,
            "fpVersion": fp_ver,
            "deviceTime": device_time,
            "sizes": sizes,
            "error": None if ok else "Connected, but the reader did not return a serial number.",
        }
    except ZkError as e:
        empty["error"] = str(e)
        return empty
    except (OSError, socket_timeout) as e:
        empty["error"] = str(e) or "timeout"
        return empty
    finally:
        client.close()
