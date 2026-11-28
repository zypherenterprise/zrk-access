"""SpeedFace-V5L LAN discovery and TCP 4370 reachability.

ZKTeco SpeedFace-V5L on this site speaks the standalone Pull SDK on TCP 4370
(the same socket this backend uses). Official UDP "search" broadcast
does not leave a Docker bridge network, so discovery is a unicast /24 probe of
port 4370, then a Pull-SDK session to read ~SerialNumber. Same shape as camera
LAN discovery.
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import socket
import time

from hrm import zkproto

ZK_TCP_PORT = zkproto.DEFAULT_PORT
PROBE_TIMEOUT = 1.5
DISCOVER_PROBE_TIMEOUT = 0.3
IDENTIFY_TIMEOUT = 2.5
MAX_SCAN_HOSTS = 256


def probe_port(ip: str, port: int, timeout: float = PROBE_TIMEOUT) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((ip, port)) == 0
    except OSError:
        return False


def parse_ipv4(host: str) -> str:
    """Return a dotted IPv4 or raise ValueError. Strips a pasted scheme/path."""
    s = (host or "").strip()
    s = s.replace("rtsp://", "").replace("http://", "").replace("https://", "")
    if "@" in s:
        s = s.rsplit("@", 1)[-1]
    s = s.split("/")[0].split("?")[0]
    if ":" in s:
        s = s.rsplit(":", 1)[0]
    ipaddress.IPv4Address(s)
    return s


def local_outbound_ip() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def lan_ip_toward(peer: str) -> str | None:
    """This machine's IPv4 on the path to a reader — what VISION_HRM_ADMS_HOST should be."""
    peer = (peer or "").strip()
    if not peer:
        return local_outbound_ip()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((peer, 4370))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return local_outbound_ip()


# SpeedFace-V5L factory Ethernet default (Comm. > Ethernet). Used when the
# process is in Docker and its own NIC is 172.x, which is never the factory LAN.
SPEEDFACE_DEFAULT_NET = ipaddress.ip_network("192.168.1.0/24")
MAX_AUTO_SUBNETS = 3
_DOCKER_BRIDGES = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
)


def guess_local_subnet() -> str:
    nets = guess_scan_subnets()
    return str(nets[0]) if nets else str(SPEEDFACE_DEFAULT_NET)


def _container_bridge_net() -> ipaddress.IPv4Network | None:
    """The /24 this process sits on when it is a Docker bridge, else None.

    A UDP connect to 8.8.8.8 from inside compose returns 172.18.x, which is
    the container network — not the factory LAN the SpeedFace readers are on.
    """
    ip = local_outbound_ip()
    if not ip:
        return None
    addr = ipaddress.IPv4Address(ip)
    if any(addr in n for n in _DOCKER_BRIDGES):
        return ipaddress.ip_network(f"{ip}/24", strict=False)
    return None


def guess_scan_subnets(hint_ips: list[str] | None = None) -> list[ipaddress.IPv4Network]:
    """Factory LAN /24s: camera/relay/device IPs, then SpeedFace 192.168.1.0/24.

    Never auto-picks the Docker bridge the backend container is sitting on.
    """
    skip = _container_bridge_net()
    found: list[ipaddress.IPv4Network] = []
    seen: set[str] = set()

    def add(net: ipaddress.IPv4Network) -> None:
        key = str(net)
        if key in seen:
            return
        if skip is not None and net == skip:
            return
        if not (net.is_private or net.is_loopback):
            return
        if net.num_addresses > MAX_SCAN_HOSTS:
            return
        seen.add(key)
        found.append(net)

    for raw in hint_ips or []:
        try:
            ip = ipaddress.IPv4Address((raw or "").strip())
        except ValueError:
            continue
        if skip is not None and ip in skip:
            continue
        add(ipaddress.ip_network(f"{ip}/24", strict=False))
    add(SPEEDFACE_DEFAULT_NET)
    return found[:MAX_AUTO_SUBNETS] or [SPEEDFACE_DEFAULT_NET]


def parse_scan_subnet(raw: str | None) -> ipaddress.IPv4Network:
    net_str = (raw or "").strip() or guess_local_subnet()
    try:
        net = ipaddress.ip_network(net_str, strict=False)
    except ValueError as e:
        raise ValueError(f"Invalid network: {net_str!r}") from e
    if not isinstance(net, ipaddress.IPv4Network):
        raise ValueError("Only IPv4 ranges are supported.")
    if net.num_addresses > MAX_SCAN_HOSTS:
        raise ValueError("Scan is limited to a /24 (256 addresses) or smaller.")
    if not (net.is_private or net.is_loopback):
        raise ValueError("Only private/local network ranges can be scanned.")
    return net


def _udp_search(port: int, timeout: float = 0.8) -> list[str]:
    """Best-effort Pull-SDK UDP search. Empty from a Docker bridge."""
    found: list[str] = []
    seen: set[str] = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        packet = zkproto.udp_search_packet()
        try:
            sock.sendto(packet, ("255.255.255.255", port))
        except OSError:
            return []
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                _data, addr = sock.recvfrom(1024)
            except OSError:
                continue
            ip = addr[0]
            if ip not in seen:
                seen.add(ip)
                found.append(ip)
    finally:
        sock.close()
    return found


def _probe_one(ip: str, port: int) -> str | None:
    return ip if probe_port(ip, port, DISCOVER_PROBE_TIMEOUT) else None


def _identify_one(ip: str, port: int, comm_key: int) -> dict:
    info = zkproto.identify(ip, port, comm_key, IDENTIFY_TIMEOUT)
    return {"ip": ip, "port": port, **info}


def discover_readers(
    subnet: str | None,
    comm_key: int = 0,
    port: int = ZK_TCP_PORT,
    registered: list[dict] | None = None,
    hint_ips: list[str] | None = None,
) -> dict:
    """Scan factory-LAN /24(s) for TCP 4370, then read each reader's serial.

    Blank subnet (or the Docker bridge the backend is on) auto-picks the LAN
    cameras/relays already live on, plus SpeedFace's 192.168.1.0/24 default.
    `registered` is existing hrm_devices rows so the UI can mark duplicates.
    """
    bridge = _container_bridge_net()
    requested = (subnet or "").strip()
    if requested:
        one = parse_scan_subnet(requested)
        if bridge is not None and one == bridge:
            nets = guess_scan_subnets(hint_ips)
        else:
            nets = [one]
    else:
        nets = guess_scan_subnets(hint_ips)

    self_ip = local_outbound_ip()
    hosts: list[str] = []
    seen_hosts: set[str] = set()
    for net in nets:
        for h in net.hosts():
            ip = str(h)
            if ip == self_ip or ip in seen_hosts:
                continue
            seen_hosts.add(ip)
            hosts.append(ip)

    open_ips: set[str] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futs = [pool.submit(_probe_one, ip, port) for ip in hosts]
        for fut in concurrent.futures.as_completed(futs):
            hit = fut.result()
            if hit:
                open_ips.add(hit)

    for ip in _udp_search(port):
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if addr.is_private or addr.is_loopback:
            open_ips.add(ip)

    identified: list[dict] = []
    if open_ips:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_identify_one, ip, port, comm_key) for ip in sorted(open_ips, key=_ip_key)]
            for fut in concurrent.futures.as_completed(futs):
                identified.append(fut.result())

    by_sn = {}
    by_ip = {}
    for row in registered or []:
        sn = (row.get("serial_number") or "").strip()
        ip = (row.get("lan_ip") or "").strip()
        if sn:
            by_sn[sn] = row.get("id")
        if ip:
            by_ip[ip] = row.get("id")

    devices = []
    for d in sorted(identified, key=lambda x: _ip_key(x["ip"])):
        sn = (d.get("serial") or "").strip() or None
        already_id = (by_sn.get(sn) if sn else None) or by_ip.get(d["ip"])
        devices.append({
            "ip": d["ip"],
            "port": d["port"],
            "serial": sn,
            "mac": d.get("mac"),
            "firmware": d.get("firmware"),
            "platform": d.get("platform"),
            "ok": bool(d.get("ok") and sn),
            "error": d.get("error"),
            "already_added": already_id is not None,
            "existing_id": already_id,
        })

    return {
        "subnet": str(nets[0]),
        "subnets": [str(n) for n in nets],
        "skipped_docker_subnet": str(bridge) if bridge else None,
        "port": port,
        "scanned": len(hosts),
        "devices": devices,
    }


def _ip_key(ip: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in ip.split("."))
    except ValueError:
        return (999, 0, 0, 0)
