"""
Console user accounts — signup, approval, bundles.

These are the people who log into the DASHBOARD. They are a different population
from enrolled employees: an enrolled employee has no login, and a console user
need not be enrolled. Never join `users.email` to `employee_zones.employee_name`.

The administrator is a row in this table, holding the Administrator role.
`auth.init_admin_credentials` creates that row from ADMIN_EMAIL / ADMIN_PASS
on first boot, then the database owns it.

Lifecycle:

    signup -> pending --approve--> approved  <--suspend--> suspended
                     \--reject--> rejected

Only `approved` may hold a session. Every transition bumps `session_version`,
which is what actually revokes a live cookie (see auth.py) — sessions are
stateless signed tokens, so there is no store to delete from.
"""
from __future__ import annotations

import re
from typing import Any, Optional

import bcrypt

import database
import permissions
from db.conn import IntegrityError

# A deliberately permissive shape check. Real address validation is delivery,
# which we cannot do offline; this only rejects obvious junk before it becomes a
# login key.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")

MIN_PASSWORD_LEN = 8
STATUS_PENDING   = "pending"
STATUS_APPROVED  = "approved"
STATUS_REJECTED  = "rejected"
STATUS_SUSPENDED = "suspended"

#: Shown to an applicant whose account exists but cannot hold a session. The
#: SAME text covers pending, rejected and suspended: telling someone they were
#: specifically rejected helps nobody and invites an argument with the admin.
INACTIVE_MESSAGE = (
    "Your account is awaiting administrator approval. "
    "Please contact your administrator."
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email)) and len(email) <= 254


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def check_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def _public(row: dict | None) -> Optional[dict]:
    """Strip the hash by construction rather than by remembering to."""
    if row is None:
        return None
    d = dict(row)
    d.pop("password_hash", None)
    return d


# ── Reads ─────────────────────────────────────────────────────────────────────

def get_by_email(email: str) -> Optional[dict]:
    """Full row INCLUDING password_hash — only for the login path."""
    conn = database._conn()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (normalize_email(email),)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_by_id(user_id: int) -> Optional[dict]:
    conn = database._conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _public(row)
    finally:
        conn.close()


def list_users(status: str = "") -> list[dict]:
    """All accounts, pending first (that is the admin's work queue)."""
    conn = database._conn()
    try:
        sql = f"SELECT {database.USER_PUBLIC_COLUMNS} FROM users"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += (
            " ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END,"
            " created_at DESC"
        )
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def count_pending() -> int:
    conn = database._conn()
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM users WHERE status = ?", (STATUS_PENDING,)
        ).fetchone()[0])
    finally:
        conn.close()


# ── Writes ────────────────────────────────────────────────────────────────────

def create_signup(name: str, email: str, password: str) -> Optional[dict]:
    """Create a pending account. Returns None when the email is already taken.

    The caller MUST respond identically either way — otherwise signup becomes an
    oracle for "does this person have an account here".
    """
    conn = database._conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, bundle, status, created_at)"
                " VALUES (?, ?, ?, 'viewer', ?, ?)",
                (normalize_email(email), name.strip(), hash_password(password),
                 STATUS_PENDING, database._now()),
            )
        return get_by_id(int(cur.lastrowid))
    except IntegrityError:
        return None                       # UNIQUE(email)
    finally:
        conn.close()


def create_approved(name: str, email: str, password: str, role_id: int | None,
                    created_by: str = "") -> Optional[dict]:
    """Admin creates an account directly, skipping the signup round-trip."""
    if role_id is not None and database.get_role(int(role_id)) is None:
        raise ValueError("Unknown role.")
    conn = database._conn()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, bundle, role_id, status,"
                " created_at, reviewed_at, reviewed_by)"
                " VALUES (?, ?, ?, '', ?, ?, ?, ?, ?)",
                (normalize_email(email), name.strip(), hash_password(password), role_id,
                 STATUS_APPROVED, database._now(), database._now(), created_by),
            )
        return get_by_id(int(cur.lastrowid))
    except IntegrityError:
        return None
    finally:
        conn.close()


def _update(user_id: int, sets: dict[str, Any], *, bump_session: bool) -> Optional[dict]:
    """Apply a patch, optionally invalidating every live session for this user.

    `bump_session` is not a convenience flag — leaving it off after an access
    change means the user keeps their old bundle until the cookie expires.
    """
    if not sets and not bump_session:
        return get_by_id(user_id)
    assignments = [f"{k} = ?" for k in sets]
    if bump_session:
        assignments.append("session_version = session_version + 1")
    conn = database._conn()
    try:
        with conn:
            conn.execute(
                f"UPDATE users SET {', '.join(assignments)} WHERE id = ?",
                (*sets.values(), user_id),
            )
    finally:
        conn.close()
    return get_by_id(user_id)


def primary_user_id() -> int | None:
    """The earliest console account. User management cannot change it."""
    conn = database._conn()
    try:
        row = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
    finally:
        conn.close()
    return int(row["id"]) if row else None


def _refuse_primary(user_id: int) -> None:
    first = primary_user_id()
    if first is not None and int(user_id) == first:
        raise ValueError("The first account cannot be changed from user management.")


def approve(user_id: int, role_id: int | None, reviewer: str) -> Optional[dict]:
    _refuse_primary(user_id)
    if role_id is not None and database.get_role(int(role_id)) is None:
        raise ValueError("Unknown role.")
    return _update(user_id, {
        "status": STATUS_APPROVED, "role_id": role_id,
        "reviewed_at": database._now(), "reviewed_by": reviewer,
    }, bump_session=True)


def reject(user_id: int, reviewer: str) -> Optional[dict]:
    _refuse_primary(user_id)
    return _update(user_id, {
        "status": STATUS_REJECTED,
        "reviewed_at": database._now(), "reviewed_by": reviewer,
    }, bump_session=True)


def set_status(user_id: int, status: str, reviewer: str) -> Optional[dict]:
    _refuse_primary(user_id)
    if status not in database.USER_STATUSES:
        raise ValueError("Invalid status.")
    return _update(user_id, {
        "status": status,
        "reviewed_at": database._now(), "reviewed_by": reviewer,
    }, bump_session=True)


def set_role(user_id: int, role_id: int | None, reviewer: str) -> Optional[dict]:
    """Assign a role. The first account keeps the Administrator role."""
    _refuse_primary(user_id)
    if role_id is not None and database.get_role(int(role_id)) is None:
        raise ValueError("Unknown role.")
    return _update(user_id, {
        "role_id": role_id,
        "reviewed_at": database._now(), "reviewed_by": reviewer,
    }, bump_session=True)


def set_name(user_id: int, name: str) -> Optional[dict]:
    """Display-name only: no access change, so live sessions survive."""
    _refuse_primary(user_id)
    return _update(user_id, {"name": name.strip()}, bump_session=False)


def set_avatar_ext(user_id: int, ext: str) -> Optional[dict]:
    _refuse_primary(user_id)
    return _update(user_id, {"avatar_ext": ext}, bump_session=False)


def set_password(user_id: int, password: str) -> Optional[dict]:
    """Bumps session_version — a password change must log out other devices."""
    return _update(user_id, {"password_hash": hash_password(password)}, bump_session=True)


def touch_login(user_id: int) -> None:
    conn = database._conn()
    try:
        with conn:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?",
                         (database._now(), user_id))
    finally:
        conn.close()


def delete_user(user_id: int) -> Optional[dict]:
    """Hard delete. Returns the removed row so the caller can bin the avatar."""
    _refuse_primary(user_id)
    existing = get_by_id(user_id)
    if existing is None:
        return None
    conn = database._conn()
    try:
        with conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    finally:
        conn.close()
    return existing
