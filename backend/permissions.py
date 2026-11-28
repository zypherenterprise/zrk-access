"""
Access bundles — Viewer < Operator < Manager < Admin (cumulative).

Two things live here, and nothing else:

  1. The BUNDLE LADDER. Access is granted as one of three cumulative bundles,
     stored as a single rank value per user rather than three booleans. Three
     booleans would permit incoherent states (Manager-without-Viewer) that every
     consumer would then have to defend against; a rank comparison cannot.

  2. The API MAP. Which HTTP path prefix requires which bundle, split by method
     class. This is the real access boundary of the system — a hidden sidebar
     link is not one. `backend/main.py::session_gate_middleware` consults it on
     every request.

Kept out of `auth.py` so that file stays about *sessions*, and out of `main.py`
because both import it.

  ! FAIL CLOSED. `required_bundle()` returns "admin" for any /api/ path it does
    not recognise, so an endpoint added later is admin-only until someone
    deliberately places it in the map. The opposite default would let every new
    route ship wide open.
"""
from __future__ import annotations

# ── The ladder ───────────────────────────────────────────────────────────────

#: Bundles an administrator may assign. "admin" is deliberately absent — it is a
#: rank in the same ladder so one comparison covers every check, but it belongs
#: only to the env-based administrator session and is rejected by the
#: user-management API.
BUNDLES = ("viewer", "operator", "manager")

BUNDLE_RANK: dict[str, int] = {
    "viewer":   1,
    "operator": 2,
    "manager":  3,
    "admin":    4,
}

#: Human-readable page grants per bundle. The user-management UI must show these
#: next to each option — an administrator should never have to infer what a
#: bundle name hands out. Mirrored in frontend/src/lib/permissions.ts.
BUNDLE_GRANTS: dict[str, list[str]] = {
    "viewer":   ["Dashboard", "Live Monitor"],
    "operator": ["Employees", "Fleet (vehicles & lifters)", "Access Logs", "Alerts", "Attendance (daily sheet & punch log)"],
    "manager":  ["Cameras", "Hardware (camera relays)", "Settings (Zones, Detection, Security, Hardware status)", "SpeedFace-V5L", "Hours (shifts & door unlock)"],
}


def has_bundle(actual: str, required: str) -> bool:
    """True when `actual` sits at or above `required` on the ladder.

    Unknown `actual` scores 0 (denied); unknown `required` scores 99 (denied).
    Both directions fail closed.
    """
    return BUNDLE_RANK.get(actual, 0) >= BUNDLE_RANK.get(required, 99)


def is_assignable(bundle: str) -> bool:
    """Guards the user-management API against granting `admin`."""
    return bundle in BUNDLES


# ── The API map ──────────────────────────────────────────────────────────────
#
# Method classes, because method sensitivity is mandatory here: the kiosk
# monitor genuinely needs GET /api/cameras but must never get
# DELETE /api/cameras/{id}.
#
#   read   GET, HEAD, OPTIONS
#   write  POST, PUT, PATCH
#   delete DELETE            (defaults to `write` when a rule omits it)
#
# `delete` is broken out where destroying data deserves a higher bar than
# creating it — deleting an employee wipes their biometric gallery.

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Paths readable with NO session at all. Deliberately tiny and read-only:
#: the login screen, landing page and anonymous kiosk all render the site logo
#: before anyone has authenticated, so branding has to be fetchable then.
#: Writes to these same paths are NOT public — they fall through to the rules
#: below (admin) and additionally carry require_admin at the endpoint.
_PUBLIC_READ_PREFIXES = ("/api/branding",)

def is_public_read(path: str, method: str) -> bool:
    return (method.upper() in _READ_METHODS
            and path.startswith(_PUBLIC_READ_PREFIXES))

# (prefix, read, write, delete|None). Order in this list is irrelevant: it is
# sorted by descending prefix length at import time so the most specific rule
# always wins (/api/faces/backup must beat /api/faces).
_RULES: list[tuple[str, str, str, str | None]] = [
    # ── Live view: everything a gate kiosk needs, and nothing more ──────────
    # A PIN-unlocked kiosk carries role="monitor", which maps to viewer rank.
    # These four prefixes are exactly what monitor/page.tsx and LiveFeed.tsx
    # call. Narrow them and every deployed gate tablet goes dark.
    ("/video/",                 "viewer",   "admin",    None),
    ("/ws/",                    "viewer",   "admin",    None),
    ("/api/stream/",            "viewer",   "admin",    None),
    ("/api/stats",              "viewer",   "admin",    None),

    # ── Detection mode: anyone may read it, only a manager may switch it ────
    ("/api/mode",               "viewer",   "manager",  None),
    # Welcome announcement. The kiosk does not call this — it reads the flag
    # off GET /api/stream/result so the four live prefixes stay complete.
    # Settings uses this prefix; write is manager, same as /api/mode.
    ("/api/welcome",            "viewer",   "manager",  None),

    # ── Faces / enrolment ───────────────────────────────────────────────────
    # Bulk personal-data export and full-store restore are the same class of
    # act as a backup: admin. Individual embedding curation likewise.
    ("/api/faces/backup",       "admin",    "admin",    "admin"),
    ("/api/faces/export",       "admin",    "admin",    "admin"),
    ("/api/faces/enroll/",      "operator", "operator", "operator"),
    ("/api/faces/register",     "operator", "operator", "operator"),
    ("/api/augmentations",      "admin",    "admin",    "admin"),
    # Reads stay at viewer: the kiosk lists enrolled people to render the
    # identity card. Writes are operator; deletes wipe a gallery, so admin.
    ("/api/faces",              "viewer",   "operator", "admin"),
    # GET-by-filename only (image bytes for the monitor's "Unknown person"
    # card and Access Logs/Clips thumbnails) — the browse/delete/register
    # management endpoints were removed with the Faces page. Stays at viewer
    # because the kiosk PIN role reaches it directly.
    ("/api/captured-faces",     "viewer",   "operator", "operator"),
    ("/api/camera/snapshot",    "operator", "operator", "operator"),

    # ── Operations ──────────────────────────────────────────────────────────
    ("/api/access-logs",        "operator", "operator", "operator"),
    ("/api/clips",              "operator", "operator", "operator"),
    ("/api/alerts",             "operator", "operator", "operator"),
    # VLM caption health (queue depth, model, whether Ollama is reachable). A
    # NEW PREFIX, so without this line it falls through to admin and prints
    # "[Perms] unmapped path". Re-captioning a single clip is deliberately NOT
    # here - POST /api/clips/{id}/caption rides the /api/clips rule above, at
    # operator, since it is part of reading an event rather than configuring
    # the system.
    ("/api/caption",            "manager",  "manager",  "admin"),
    ("/api/employees",          "operator", "operator", "operator"),
    # HRM: kiosk reads live ZK identity events; operators run roster/attendance;
    # managers configure devices, doors and shifts. Device I/O is in-process.
    ("/api/hrm/live-events",    "viewer",   "admin",    None),
    ("/api/hrm/attendance",     "operator", "operator", None),
    ("/api/hrm/punches",        "operator", "operator", None),
    ("/api/hrm/employees",      "operator", "operator", "operator"),
    # LAN scan of TCP 4370 — same rank as probe, listed above /devices so a
    # topology scan is not treated as an ordinary device-list read.
    ("/api/hrm/devices/discover", "manager", "manager", "manager"),
    ("/api/hrm/devices/probe",    "manager", "manager", "manager"),
    ("/api/hrm/devices/refresh-health", "manager", "manager", "manager"),
    ("/api/hrm/devices",        "manager",  "manager",  "manager"),
    ("/api/hrm/access-schedules", "manager", "manager", "manager"),
    ("/api/hrm/shifts",         "operator", "manager",  "manager"),
    ("/api/hrm/doors",          "operator", "manager",  "manager"),
    ("/api/hrm",                "operator", "manager",  "manager"),
    ("/api/designations",       "operator", "operator", "operator"),
    # Registered-vehicle roster (ANPR gate authorization, Phase 1 — CRUD
    # only). Same rank as Employees: day-to-day roster maintenance, not
    # system configuration. Photo upload/delete rides this same prefix.
    ("/api/vehicles",           "operator", "operator", "operator"),
    # Lifter (forklift) registry + zone assignment + event history — same
    # rank as Vehicles/Employees: day-to-day roster maintenance, not system
    # configuration. QR-code image generation and photo upload/delete ride
    # this same prefix.
    ("/api/lifters",            "operator", "operator", "operator"),

    # ── Cameras ─────────────────────────────────────────────────────────────
    # release-local is part of the guided enrolment wizard, not camera admin,
    # so it sits below /api/cameras on the ladder (longer prefix wins).
    ("/api/cameras/release-local", "operator", "operator", "operator"),
    # A LAN port scan reveals internal network topology — gate it at manager
    # even though it's a GET, unlike the general camera-list read below.
    ("/api/cameras/discover",   "manager",  "manager",  "manager"),
    # Probe opens a candidate RTSP URL with no camera row — manager, same as
    # Add Camera itself (a wall tablet must not probe LAN cameras).
    ("/api/cameras/probe",      "manager",  "manager",  "manager"),
    ("/api/cameras",            "viewer",    "manager",  "manager"),

    # ── Configuration ───────────────────────────────────────────────────────
    # Operators read zone names to render access logs; only managers edit them.
    ("/api/zones",              "operator", "manager",  "manager"),
    ("/api/settings/",          "manager",  "manager",  "manager"),
    # Container shutters. A NEW PREFIX, so without this line every route under
    # it falls through to admin and prints "[Perms] unmapped path".
    #
    # Reads are OPERATOR, not viewer: shutter state is operational event data of
    # the same class as alerts and access logs. Viewer would also hand it to the
    # PIN kiosk (role="monitor" maps to viewer rank), widening the deliberately
    # tiny set of endpoints a wall tablet can reach for no benefit - the kiosk
    # does not render shutters. Defining a region, calibrating it or changing
    # the alert time is configuration, hence manager; /preview additionally
    # carries require_bundle("manager") at the endpoint because it returns a
    # live camera crop.
    ("/api/shutters",           "operator", "manager",  "manager"),

    # ── Physical door control ───────────────────────────────────────────────
    # Reading legacy single-door status is manager; firing the relay is admin.
    ("/api/door",               "manager",  "admin",    "admin"),
    # Relay hardware — the multi-gate Hardware tab. Same rank as /api/door:
    # reading which boards exist/their status is manager, but creating,
    # editing, testing (which can physically pulse a relay) or deleting one
    # is admin, matching the "physical door control" sensitivity above.
    ("/api/relays",             "manager",  "admin",    "admin"),

    # ── Inference hardware ──────────────────────────────────────────────────
    # Read-only VRAM / device-placement report behind Settings > GPU. Manager,
    # matching /api/door and the rest of the Settings page: it exposes host
    # process names (the nvidia-smi breakdown) so it stays out of the viewer
    # rank that the PIN kiosk maps to. There is nothing to write here, so the
    # write/delete columns are placeholders on the same rank as the read.
    ("/api/gpu",                "manager",  "manager",  "manager"),

    # ── Site branding ───────────────────────────────────────────────────────
    # Reads are handled by is_public_read() above; only writes reach here.
    ("/api/branding",           "viewer",   "admin",    "admin"),

    # ── Account surfaces ────────────────────────────────────────────────────
    # /api/profile acts on the caller's own session; the endpoints additionally
    # reject role="monitor", which has no profile to edit.
    ("/api/profile",            "viewer",   "viewer",   "viewer"),
    ("/api/users",              "user.manage", "user.manage", "user.manage"),
    ("/api/roles",              "user.manage", "user.manage", "user.manage"),
    ("/api/notifications",      "dashboard.view", "dashboard.view", None),
    ("/api/notification-settings", "settings.view", "settings.edit", None),
    ("/api/admin/",             "admin",    "admin",    "admin"),
]

# Longest prefix wins.
_RULES.sort(key=lambda r: len(r[0]), reverse=True)

#: Paths seen at runtime that matched no rule and fell back to admin. Reported
#: once each so an omission is visible instead of silently locking an endpoint.
_unmapped_seen: set[str] = set()


# Permission ids. A role is a set of these. There is no viewer/operator/manager
# ladder. The bootstrap administrator holds every permission. A PIN kiosk holds
# only MONITOR_PERMS (live view), which is not an assignable role.
PERMISSIONS: list[dict[str, str]] = [
    {"id": "dashboard.view", "module": "Dashboard", "name": "View dashboard and live monitor"},
    {"id": "activity.view", "module": "Activity", "name": "View access logs and alerts"},
    {"id": "activity.edit", "module": "Activity", "name": "Dismiss alerts and recaption clips"},
    {"id": "employee.view", "module": "People", "name": "View employees and attendance"},
    {"id": "employee.edit", "module": "People", "name": "Enroll and edit employees"},
    {"id": "employee.delete", "module": "People", "name": "Delete employees and restore enrollment backups"},
    {"id": "fleet.view", "module": "Fleet", "name": "View vehicles and lifters"},
    {"id": "fleet.edit", "module": "Fleet", "name": "Edit vehicles and lifters"},
    {"id": "camera.view", "module": "Cameras", "name": "View cameras"},
    {"id": "camera.edit", "module": "Cameras", "name": "Add and edit cameras and shutters"},
    {"id": "camera.delete", "module": "Cameras", "name": "Delete cameras"},
    {"id": "hardware.view", "module": "Hardware", "name": "View relays, door status, and GPU"},
    {"id": "hardware.control", "module": "Hardware", "name": "Unlock the door and edit relay boards"},
    {"id": "hrm.manage", "module": "Readers", "name": "Configure SpeedFace readers, doors, and shifts"},
    {"id": "settings.view", "module": "Settings", "name": "View settings"},
    {"id": "settings.edit", "module": "Settings", "name": "Change detection, security, and notification settings"},
    {"id": "user.manage", "module": "Users", "name": "Manage users, roles, and site branding"},
]

PERMISSION_IDS = frozenset(p["id"] for p in PERMISSIONS)

# Holding a stronger permission includes the weaker ones in the same module.
_IMPLIES: dict[str, frozenset[str]] = {
    "activity.edit": frozenset({"activity.view"}),
    "employee.edit": frozenset({"employee.view"}),
    "employee.delete": frozenset({"employee.view", "employee.edit"}),
    "fleet.edit": frozenset({"fleet.view"}),
    "camera.edit": frozenset({"camera.view"}),
    "camera.delete": frozenset({"camera.view", "camera.edit"}),
    "hardware.control": frozenset({"hardware.view"}),
    "settings.edit": frozenset({"settings.view"}),
    "hrm.manage": frozenset({"employee.view"}),
}

# Live kiosk. Not a role an administrator assigns.
MONITOR_PERMS = frozenset({"dashboard.view", "camera.view", "employee.view"})


def expand(held: set[str]) -> set[str]:
    out = set(held)
    changed = True
    while changed:
        changed = False
        for perm in list(out):
            extra = _IMPLIES.get(perm)
            if extra and not extra <= out:
                out |= extra
                changed = True
    return out


def rank_to_perm(path: str, rank: str, method: str) -> str | tuple[str, ...]:
    """Turn a legacy rule cell into a permission id.

    Rule cells that are already permission ids pass through. Viewer-rank reads
    that the kiosk and the dashboard both need accept either permission.
    """
    if rank in PERMISSION_IDS:
        return rank
    write = method.upper() not in _READ_METHODS
    if rank == "viewer":
        if path.startswith("/api/cameras"):
            return ("camera.view", "dashboard.view")
        if path.startswith("/api/faces") or path.startswith("/api/captured-faces"):
            return ("employee.view", "dashboard.view")
        return "dashboard.view"
    if rank == "operator":
        if path.startswith(("/api/vehicles", "/api/lifters")):
            return "fleet.edit" if write else "fleet.view"
        if path.startswith((
            "/api/employees", "/api/hrm/employees", "/api/hrm/attendance",
            "/api/hrm/punches", "/api/faces", "/api/designations",
            "/api/cameras/release-local",
        )):
            return "employee.edit" if write else "employee.view"
        if path.startswith("/api/zones") and not write:
            return "settings.view"
        return "activity.edit" if write else "activity.view"
    if rank == "manager":
        if path.startswith("/api/cameras") or path.startswith("/api/shutters"):
            if method.upper() == "DELETE":
                return "camera.delete"
            return "camera.edit" if write else "camera.view"
        if path.startswith("/api/hrm"):
            return "hrm.manage"
        if path.startswith(("/api/door", "/api/relays", "/api/gpu")):
            return "hardware.view"
        return "settings.edit" if write else "settings.view"
    # "admin" and anything unmapped
    if path.startswith(("/api/door", "/api/relays")) and write:
        return "hardware.control"
    if path.startswith(("/api/users", "/api/roles", "/api/admin")):
        return "user.manage"
    if method.upper() == "DELETE" and path.startswith("/api/faces"):
        return "employee.delete"
    if path.startswith(("/api/faces/backup", "/api/faces/export", "/api/augmentations", "/api/branding")):
        return "user.manage"
    return "user.manage"


def session_allows(session: dict | None, permission: str) -> bool:
    """True when this session holds `permission`. Administrator holds all."""
    if not session or not permission:
        return False
    if session.get("role") == "admin":
        return True
    if session.get("role") == "monitor":
        held = set(MONITOR_PERMS)
    else:
        raw = session.get("permissions") or []
        held = expand(set(raw))
    return permission in held


def session_allows_any(session: dict | None, permissions: str | tuple[str, ...] | None) -> bool:
    if permissions is None:
        return True
    if isinstance(permissions, tuple):
        return any(session_allows(session, p) for p in permissions)
    return session_allows(session, permissions)


def required_bundle(path: str, method: str) -> str | tuple[str, ...] | None:
    """Permission needed for `method path`, or None when the path is unguarded.

    The name is historical. The return value is a permission id (or a tuple
    when either of two permissions is enough), never a bundle rank.
    """
    method = method.upper()
    for prefix, read, write, delete in _RULES:
        if path.startswith(prefix):
            if method in _READ_METHODS:
                cell = read
            elif method == "DELETE":
                cell = delete or write
            else:
                cell = write
            return rank_to_perm(path, cell, method)

    if path.startswith("/api/"):
        if path not in _unmapped_seen:
            _unmapped_seen.add(path)
            print(f"[Perms] unmapped path {method} {path} - defaulting to user.manage")
        return "user.manage"
    return None
