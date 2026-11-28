"""In-app notifications.

One row per recipient. The bootstrap administrator is recipient ``admin``.
A console user is ``u:<id>``. Delivery follows notification_settings, which
the Settings page edits. There is no email or browser-push channel.
"""
from __future__ import annotations

import database

# event id, title, which permission's holders also receive it (admin always does)
EVENTS: list[dict[str, str]] = [
    {"id": "unknown_person", "label": "Unknown person", "group": "Access",
     "permission": "activity.view"},
    {"id": "zone_violation", "label": "Zone violation", "group": "Access",
     "permission": "activity.view"},
    {"id": "fire", "label": "Fire detected", "group": "Hazards",
     "permission": "activity.view"},
    {"id": "smoke", "label": "Smoke detected", "group": "Hazards",
     "permission": "activity.view"},
    {"id": "shutter_open", "label": "Shutter left open", "group": "Site",
     "permission": "activity.view"},
    {"id": "camera_offline", "label": "Camera offline", "group": "Site",
     "permission": "camera.view"},
    {"id": "account_request", "label": "Account request", "group": "Accounts",
     "permission": "user.manage"},
]

EVENT_IDS = {e["id"] for e in EVENTS}

# alert.type values already written by the pipelines
_ALERT_TYPE_TO_EVENT = {
    "unauthorized": "zone_violation",
    "missing": "unknown_person",
    "unknown": "unknown_person",
    "fire": "fire",
    "smoke": "smoke",
    "shutter_open": "shutter_open",
    "camera_offline": "camera_offline",
}


def catalog() -> list[dict]:
    saved = {r["event_type"]: bool(r["send_in_app"]) for r in database.list_notification_settings()}
    out = []
    for event in EVENTS:
        item = dict(event)
        item["send_in_app"] = saved.get(event["id"], True)
        out.append(item)
    return out


def save_settings(rows: list[dict]) -> list[dict]:
    clean = []
    for row in rows:
        event_type = str(row.get("event_type") or row.get("id") or "")
        if event_type not in EVENT_IDS:
            continue
        clean.append({
            "event_type": event_type,
            "send_in_app": bool(row.get("send_in_app", True)),
        })
    if clean:
        database.set_notification_settings(clean)
    return catalog()


def recipient_key(session: dict) -> str:
    if session.get("role") == "admin":
        return "admin"
    user_id = session.get("user_id")
    return f"u:{int(user_id)}" if user_id else ""


def notify(
    event_type: str,
    title: str,
    message: str = "",
    entity_type: str = "",
    entity_id: str = "",
) -> None:
    if event_type not in EVENT_IDS:
        return
    if not database.notification_enabled(event_type):
        return
    perm = next(e["permission"] for e in EVENTS if e["id"] == event_type)
    import permissions as perms_mod
    holder_perms = {perm}
    for strong, implied in perms_mod._IMPLIES.items():
        if perm in implied or perm == strong:
            holder_perms.add(strong)
    for recipient in database.notification_recipients(sorted(holder_perms)):
        database.insert_notification(
            recipient, event_type, title, message, entity_type, entity_id,
        )


def on_alert(alert_type: str, description: str, gate: str = "") -> None:
    event = _ALERT_TYPE_TO_EVENT.get(alert_type)
    if not event:
        return
    title = next(e["label"] for e in EVENTS if e["id"] == event)
    where = f" at {gate}" if gate else ""
    notify(event, title, f"{description}{where}".strip(), "alert", "")


def list_for(session: dict, limit: int = 20) -> dict:
    key = recipient_key(session)
    if not key:
        return {"notifications": [], "unread": 0}
    return {
        "notifications": database.list_notifications(key, limit),
        "unread": database.unread_notification_count(key),
    }


def mark_read(session: dict, ids: list[int] | None = None) -> dict:
    key = recipient_key(session)
    if key:
        database.mark_notifications_read(key, ids)
    return list_for(session, 20)
