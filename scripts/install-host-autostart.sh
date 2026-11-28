#!/usr/bin/env bash
# Install boot-start + health watchdog so ZRK Access stays up 24/7.
#
#   cd /path/to/visionAI
#   sudo ./scripts/install-host-autostart.sh
#
# Optional:
#   sudo VISIONAI_ROOT=/home/you/Desktop/Vision/visionAI ./scripts/install-host-autostart.sh
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="${VISIONAI_ROOT:-$REPO_DIR}"

if [[ ! -f "$ROOT/docker-compose.yml" ]]; then
  echo "ERROR: $ROOT does not look like the ZRK Access repo (no docker-compose.yml)" >&2
  exit 1
fi

echo "==> ZRK Access root: $ROOT"

# Docker must start at boot (containers use restart: unless-stopped).
systemctl enable docker
systemctl start docker

# Disable sleep / suspend so a "closed lid" or idle policy cannot take the door offline.
if command -v systemctl >/dev/null 2>&1; then
  systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target 2>/dev/null || true
fi
# GNOME / desktop idle (harmless if unused)
if [[ -d /etc/systemd/logind.conf.d ]]; then
  :
else
  mkdir -p /etc/systemd/logind.conf.d
fi
cat >/etc/systemd/logind.conf.d/00-visionai-nosleep.conf <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
IdleAction=ignore
EOF
systemctl restart systemd-logind 2>/dev/null || true

install -m 0755 "$ROOT/scripts/visionai-watchdog.sh" /usr/local/bin/visionai-watchdog.sh

# Rewrite WorkingDirectory / Environment to the real install path.
sed "s|/opt/visionAI|$ROOT|g" \
  "$ROOT/scripts/systemd/visionai.service" \
  >/etc/systemd/system/visionai.service

sed "s|/opt/visionAI|$ROOT|g" \
  "$ROOT/scripts/systemd/visionai-watchdog.service" \
  >/etc/systemd/system/visionai-watchdog.service

cp "$ROOT/scripts/systemd/visionai-watchdog.timer" /etc/systemd/system/visionai-watchdog.timer

systemctl daemon-reload
systemctl enable visionai.service
systemctl enable --now visionai-watchdog.timer

# Bring the stack up now (safe if already running).
systemctl start visionai.service

echo
echo "==> Installed"
systemctl is-enabled docker visionai.service visionai-watchdog.timer
systemctl list-timers | grep -E 'visionai|NEXT' || true
echo
echo "Boot:     systemctl status visionai"
echo "Watchdog: journalctl -u visionai-watchdog.service -n 30"
echo "Manual:   /usr/local/bin/visionai-watchdog.sh"
echo
echo "Reboot once to verify:  sudo reboot"
echo "After reboot:           docker compose -f $ROOT/docker-compose.yml ps"
echo "                        curl -s http://127.0.0.1:8000/api/status"
