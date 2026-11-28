#!/usr/bin/env bash
# Add 192.168.1.3/24 on the NIC cabled to a stock HW-584 (192.168.1.4).
# Does not replace the school LAN address — it is a second address.
#
#   sudo ./scripts/add-hw584-subnet.sh enp3s0
#   ip -br addr
#   ping -c 2 192.168.1.4
#   curl -sS --max-time 2 http://192.168.1.4/30000/99
#
set -euo pipefail
IFACE="${1:-}"
if [[ -z "$IFACE" ]]; then
  echo "usage: sudo $0 <iface>     e.g.  sudo $0 enp3s0" >&2
  echo "interfaces:" >&2
  ip -br link >&2
  exit 2
fi
if ! ip link show "$IFACE" >/dev/null 2>&1; then
  echo "no such interface: $IFACE" >&2
  exit 1
fi
if ip -4 addr show dev "$IFACE" | grep -q '192\.168\.1\.3/24'; then
  echo "192.168.1.3/24 already on $IFACE"
else
  ip addr add 192.168.1.3/24 dev "$IFACE"
  echo "added 192.168.1.3/24 on $IFACE"
fi
echo "persist (Ubuntu netplan): /etc/netplan/99-hw584.yaml"
echo "  network:"
echo "    version: 2"
echo "    ethernets:"
echo "      $IFACE:"
echo "        addresses:"
echo "          - 192.168.1.3/24"
