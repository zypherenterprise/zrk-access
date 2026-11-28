"""Legacy single-door facade over the HW-584 Ethernet relay.

Cameras with no ``relay_id`` still vote on one site-wide door. That door is
an HW-584 board configured via ``HW584_*`` env vars; multi-gate sites assign
per-camera rows in the ``relays`` table instead (see ``relay_manager.py``).

``unlock(relay_sec=...)`` accepts the arbiter's kwargs and ignores the pulse
duration — HW-584 latches ON until ``lock()``; the arbiter owns the hold
window.
"""
from __future__ import annotations

import os

import hw584_relay

DOOR_ENABLED = os.getenv("DOOR_ENABLED", "1").strip().lower() in ("1", "true", "yes")
# Hold window for the legacy single-door arbiter. Prefer DOOR_HOLD_SECS;
# ESP_AUTO_LOCK_SECS is accepted as a one-release alias for existing .env files.
DOOR_HOLD_SECS = float(
    os.getenv("DOOR_HOLD_SECS")
    or os.getenv("ESP_AUTO_LOCK_SECS")
    or "5.0"
)


def unlock(**_kwargs) -> bool:
    if not DOOR_ENABLED:
        print("[Door] Disabled (DOOR_ENABLED=0) - skipping unlock")
        return False
    return hw584_relay.unlock()


def lock(**_kwargs) -> bool:
    if not DOOR_ENABLED:
        print("[Door] Disabled (DOOR_ENABLED=0) - skipping lock")
        return False
    return hw584_relay.lock()


def status() -> dict:
    info = hw584_relay.status()
    info["enabled"] = DOOR_ENABLED
    info["hold_secs"] = DOOR_HOLD_SECS
    # Drop MQTT/ESP leftover keys the old status() used to advertise.
    for k in (
        "mqtt_broker", "mqtt_topic", "mqtt_connected",
        "led_sec", "buzzer_sec", "relay_sec", "device",
    ):
        info.pop(k, None)
    return info
