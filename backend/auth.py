"""Signed-session auth: separate admin login + monitor PIN cookies."""
from __future__ import annotations

import re
import threading
import time
from typing import Any

import bcrypt
from fastapi import Depends, HTTPException, Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

import database
import env_loader  # noqa: F401 — loads .env on import
import permissions
from env_loader import env

ADMIN_COOKIE = "vision_admin_session"
MONITOR_COOKIE = "vision_monitor_session"
USER_COOKIE = "vision_user_session"
LEGACY_COOKIE = "vision_session"  # migrated reads only; no longer written

#: Non-httpOnly companion cookie carrying the caller's bundle so the Next.js
#: proxy (which does not hold SESSION_SECRET and therefore cannot verify a
#: signed session) can redirect out-of-bundle routes for UX.
#:
#:   ! THIS IS A UX HINT, NEVER A BOUNDARY. It is user-editable by design.
#:     Nothing in this backend may read it. Anyone who forges it reaches a page
#:     whose every API call then 403s, which is the behaviour the permissions
#:     map guarantees. Stated explicitly because this repo was previously bitten
#:     by a frontend cookie that looked like a boundary (the literal "1").
UI_HINT_COOKIE = "vision_ui"

SESSION_MAX_AGE = 30 * 24 * 3600
VERIFY_FAIL_WINDOW_MIN = 15
VERIFY_FAIL_MAX = 5
PIN_SETTING_KEY = "monitor_pin_hash"
PIN_VERSION_KEY = "monitor_pin_version"

# Env-seeded bootstrap, then DB-owned — same pattern as APP_PIN / monitor_pin.
# Keeping the administrator OUT of the users table is deliberate: a broken
# users table must never lock everyone out of a physical door system.
ADMIN_USER_KEY = "admin_username"
ADMIN_EMAIL_KEY = "admin_email"
ADMIN_PASS_KEY = "admin_password_hash"
ADMIN_SESSION_VERSION_KEY = "admin_session_version"
ADMIN_MIN_PASSWORD_LEN = 8
_ADMIN_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")

_serializer: URLSafeTimedSerializer | None = None
_pin_hash: str | None = None
_pin_version: int = 1
_admin_username: str = "admin"
_admin_password_hash: str | None = None
_admin_session_version: int = 1
_fail_attempts: dict[str, list[float]] = {}
_rate_lock = threading.Lock()


def _session_secret() -> str:
    secret = (env("SESSION_SECRET") or "").strip()
    if not secret:
        raise RuntimeError(
            "SESSION_SECRET is required. Generate one with "
            "`python -c \"import secrets; print(secrets.token_hex(32))\"` "
            "and set it in .env. A missing or shared secret lets anyone "
            "forge an admin cookie and open the door."
        )
    return secret


def _serializer_instance() -> URLSafeTimedSerializer:
    global _serializer
    if _serializer is None:
        _serializer = URLSafeTimedSerializer(_session_secret(), salt="vision-session")
    return _serializer


def cookie_secure() -> bool:
    return env("COOKIE_SECURE", "0").lower() in ("1", "true", "yes")


def _cookie_params() -> dict[str, Any]:
    return {
        "max_age": SESSION_MAX_AGE,
        "httponly": True,
        "secure": cookie_secure(),
        "samesite": "lax",
        "path": "/",
    }


def _hash_pin(pin: str) -> str:
    return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def current_pin_version() -> int:
    return _pin_version


def _load_pin_version() -> int:
    raw = database.get_setting(PIN_VERSION_KEY)
    try:
        return max(1, int(raw)) if raw else 1
    except ValueError:
        return 1


def _bump_pin_version() -> int:
    global _pin_version
    _pin_version = _load_pin_version() + 1
    database.set_setting(PIN_VERSION_KEY, str(_pin_version))
    return _pin_version


def init_app_pin() -> None:
    """Load monitor PIN hash from DB, or seed from APP_PIN env on first run."""
    global _pin_hash, _pin_version
    _pin_version = _load_pin_version()
    stored = database.get_setting(PIN_SETTING_KEY)
    if stored:
        _pin_hash = stored
        return
    pin = (env("APP_PIN") or "").strip()
    if not pin:
        raise RuntimeError(
            "APP_PIN is required on first run (4-6 digits). Set it in .env — "
            "there is no default kiosk PIN."
        )
    if not validate_pin_format(pin):
        raise RuntimeError("APP_PIN must be 4-6 digits.")
    _pin_hash = _hash_pin(pin)
    database.set_setting(PIN_SETTING_KEY, _pin_hash)


def update_monitor_pin(pin: str) -> int:
    """Persist a new monitor PIN and bump version (invalidates monitor sessions only)."""
    global _pin_hash, _pin_version
    _pin_hash = _hash_pin(pin)
    database.set_setting(PIN_SETTING_KEY, _pin_hash)
    return _bump_pin_version()


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _check_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def current_admin_username() -> str:
    return _admin_username


def current_admin_session_version() -> int:
    return _admin_session_version


def _load_admin_session_version() -> int:
    raw = database.get_setting(ADMIN_SESSION_VERSION_KEY)
    try:
        return max(1, int(raw)) if raw else 1
    except ValueError:
        return 1


def _bump_admin_session_version() -> int:
    global _admin_session_version
    _admin_session_version = _load_admin_session_version() + 1
    database.set_setting(ADMIN_SESSION_VERSION_KEY, str(_admin_session_version))
    return _admin_session_version


def validate_admin_username(username: str) -> str:
    """Strip and validate a login username. Raises ValueError on bad input."""
    cleaned = (username or "").strip()
    if not _ADMIN_USERNAME_RE.match(cleaned):
        raise ValueError(
            "Username must be 3-64 characters: letters, digits, '.', '_' or '-'."
        )
    return cleaned


def _email_or_blank(value: str) -> str:
    cleaned = (value or "").strip().lower()
    if "@" in cleaned and "." in cleaned.split("@", 1)[-1]:
        return cleaned
    return ""


def init_admin_credentials() -> None:
    """Move the administrator into the users table, once.

    Sign-in is the same as every other account: email and password on a users
    row, with the Administrator role. A leftover system_settings password is
    copied across and then removed so it cannot sign in a second time.
    """
    global _admin_username, _admin_password_hash, _admin_session_version
    import users as user_accounts

    _admin_session_version = _load_admin_session_version()
    _admin_password_hash = None
    seed_email = _email_or_blank(env("ADMIN_EMAIL", "")) or _email_or_blank(env("ADMIN_USER", ""))
    stored_email = current_admin_email() or seed_email
    stored_hash = database.get_setting(ADMIN_PASS_KEY)
    if stored_email and user_accounts.get_by_email(stored_email):
        _admin_username = stored_email
        for key in (ADMIN_EMAIL_KEY, ADMIN_PASS_KEY, ADMIN_USER_KEY):
            database.delete_setting(key)
        return
    if stored_email and stored_hash:
        name = (database.get_setting("admin_display_name") or "").strip() or "Administrator"
        database.ensure_administrator(stored_email, stored_hash, name)
        for key in (ADMIN_EMAIL_KEY, ADMIN_PASS_KEY, ADMIN_USER_KEY):
            database.delete_setting(key)
        _admin_username = stored_email
        return
    if not seed_email:
        print("[Auth] WARNING: ADMIN_EMAIL is not set. There is no administrator account.")
        _admin_username = ""
        return
    seed_pass = (env("ADMIN_PASS") or "").strip()
    if not seed_pass:
        raise RuntimeError(
            "ADMIN_PASS is required on first run. Set it in .env — there is no "
            "default administrator password."
        )
    if len(seed_pass) < ADMIN_MIN_PASSWORD_LEN:
        raise RuntimeError(
            f"ADMIN_PASS must be at least {ADMIN_MIN_PASSWORD_LEN} characters."
        )
    database.ensure_administrator(seed_email, _hash_password(seed_pass), "Administrator")
    _admin_username = seed_email


def current_admin_email() -> str:
    """Login address. A stored username is accepted only when it is already an email."""
    stored = (database.get_setting(ADMIN_EMAIL_KEY) or "").strip().lower()
    if "@" in stored and "." in stored.split("@", 1)[-1]:
        return stored
    legacy = (_admin_username or "").strip().lower()
    if "@" in legacy and "." in legacy.split("@", 1)[-1]:
        return legacy
    return ""


def verify_admin_login(email: str, password: str) -> bool:
    if _admin_password_hash is None:
        return False
    expected = current_admin_email()
    if not expected or (email or "").strip().lower() != expected:
        return False
    return _check_password(password, _admin_password_hash)


def update_admin_password(current: str, new: str) -> int:
    """Verify current password, store a new hash, invalidate other admin sessions."""
    global _admin_password_hash
    if _admin_password_hash is None or not _check_password(current, _admin_password_hash):
        raise ValueError("Current password is incorrect.")
    if len(new) < ADMIN_MIN_PASSWORD_LEN:
        raise ValueError(
            f"Password must be at least {ADMIN_MIN_PASSWORD_LEN} characters."
        )
    if new == current:
        raise ValueError("New password must be different from the current one.")
    _admin_password_hash = _hash_password(new)
    database.set_setting(ADMIN_PASS_KEY, _admin_password_hash)
    return _bump_admin_session_version()


def update_admin_username(current_password: str, new_username: str) -> str:
    """Change the admin login name. Requires the current password; bumps sessions."""
    global _admin_username
    if _admin_password_hash is None or not _check_password(
        current_password, _admin_password_hash
    ):
        raise ValueError("Current password is incorrect.")
    cleaned = validate_admin_username(new_username)
    if cleaned == _admin_username:
        return _admin_username
    _admin_username = cleaned
    database.set_setting(ADMIN_USER_KEY, _admin_username)
    _bump_admin_session_version()
    return _admin_username


def validate_pin_format(pin: str) -> bool:
    return 4 <= len(pin) <= 6 and pin.isdigit()


def pin_gate_enabled() -> bool:
    return _pin_hash is not None


def verify_pin(pin: str) -> bool:
    if _pin_hash is None:
        return False
    try:
        return bcrypt.checkpw(pin.encode("utf-8"), _pin_hash.encode("utf-8"))
    except Exception:
        return False


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def _prune_fails(ip: str, now: float) -> list[float]:
    window = now - VERIFY_FAIL_WINDOW_MIN * 60
    return [t for t in _fail_attempts.get(ip, []) if t > window]


def locked_out(key: str) -> bool:
    """Generic per-key failure limiter. `key` is a bucket, not just an IP —
    user logins pass "login:<ip>" so a wrong password cannot lock a gate tablet
    out of the monitor PIN, or vice versa."""
    now = time.time()
    with _rate_lock:
        recent = _prune_fails(key, now)
        _fail_attempts[key] = recent
        return len(recent) >= VERIFY_FAIL_MAX


def record_fail(key: str) -> None:
    now = time.time()
    with _rate_lock:
        recent = _prune_fails(key, now)
        recent.append(now)
        _fail_attempts[key] = recent


def retry_after_seconds(key: str) -> int:
    now = time.time()
    with _rate_lock:
        recent = _prune_fails(key, now)
        if not recent:
            return VERIFY_FAIL_WINDOW_MIN * 60
        oldest = min(recent)
        return max(1, int(oldest + VERIFY_FAIL_WINDOW_MIN * 60 - now))


def login_bucket(ip: str) -> str:
    return f"login:{ip}"


# Kept as the PIN gate's names; the bucket is the bare IP as before.
def pin_locked_out(ip: str) -> bool:
    return locked_out(ip)


def record_pin_fail(ip: str) -> None:
    record_fail(ip)


def create_session_token(role: str, username: str = "", **extra: Any) -> str:
    """Mint a signed session.

    `extra` carries role-specific claims — for a user session that is
    user_id / email / bundle / sess_v (see `set_user_cookie`). The bundle in the
    cookie is a CACHE, not the source of truth; `sess_v` is what makes that safe,
    because every change to a user's access bumps their session_version and
    invalidates the cookie carrying the stale bundle.
    """
    payload: dict[str, Any] = {"authenticated": True, "role": role}
    if username:
        payload["username"] = username
    if role == "monitor":
        payload["pin_v"] = _pin_version
    if role == "admin" and "admin_v" not in extra:
        payload["admin_v"] = _admin_session_version
    payload.update(extra)
    return _serializer_instance().dumps(payload)


def _monitor_session_still_valid(session: dict[str, Any]) -> bool:
    return session.get("pin_v") == _pin_version


def _admin_session_still_valid(session: dict[str, Any]) -> bool:
    # Cookies minted before admin_v existed have no claim — treat them as
    # version 1 so a first-run seed does not mass-sign-out, but any later
    # credential change (which bumps past 1) invalidates them.
    claimed = session.get("admin_v", 1)
    try:
        return int(claimed) == _admin_session_version
    except (TypeError, ValueError):
        return False


def decode_session_token(token: str, *, for_monitor: bool = False) -> dict[str, Any] | None:
    try:
        data = _serializer_instance().loads(token, max_age=SESSION_MAX_AGE)
        if not isinstance(data, dict) or not data.get("authenticated"):
            return None
        if for_monitor and not _monitor_session_still_valid(data):
            return None
        return data
    except (BadSignature, SignatureExpired):
        return None


def _read_admin_session(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(ADMIN_COOKIE)
    if token:
        session = decode_session_token(token)
        if (
            session
            and session.get("role") == "admin"
            and _admin_session_still_valid(session)
        ):
            # Prefer the live username over a stale cookie claim (username can
            # change without the caller re-reading the cookie body).
            session["username"] = _admin_username
            return session
    # Legacy single-cookie admin sessions
    legacy = request.cookies.get(LEGACY_COOKIE)
    if legacy:
        session = decode_session_token(legacy)
        if (
            session
            and (session.get("role") == "admin" or session.get("username"))
            and _admin_session_still_valid(session)
        ):
            session["username"] = _admin_username
            return session
    return None


def _read_monitor_session(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(MONITOR_COOKIE)
    if token:
        session = decode_session_token(token, for_monitor=True)
        if session and session.get("role") == "monitor":
            return session
    # Legacy: monitor unlock may have used shared cookie
    legacy = request.cookies.get(LEGACY_COOKIE)
    if legacy:
        session = decode_session_token(legacy, for_monitor=True)
        if session and session.get("role") == "monitor":
            return session
    return None


def _read_user_session(request: Request) -> dict[str, Any] | None:
    """Decode the user cookie AND re-check it against the live account row.

    Sessions are stateless signed cookies — there is no server-side store to
    delete from — so revocation works by version: the token carries the
    session_version it was minted with and the row's counter moves on whenever
    the account's access changes (bundle change, suspension, rejection, password
    change). Without this check, demoting a Manager to Viewer would silently do
    nothing for up to 30 days. Mirrors the pin_version design above.
    """
    token = request.cookies.get(USER_COOKIE)
    if not token:
        return None
    session = decode_session_token(token)
    if not session or session.get("role") != "user":
        return None

    user_id = session.get("user_id")
    if not isinstance(user_id, int):
        return None

    state = database.get_user_session_state(user_id)
    if state is None:                                   # deleted account
        return None
    if state["status"] != "approved":                   # suspended / rejected
        return None
    if int(state["session_version"]) != int(session.get("sess_v", -1)):
        return None                                     # access changed since login

    # Trust the row over the cookie for the bundle — the version check above
    # means they agree, but reading through costs nothing and removes any doubt
    # about which one wins.
    session["bundle"] = state["bundle"]
    session["name"] = state["name"]
    session["role_id"] = state.get("role_id")
    session["permissions"] = database.permissions_for_role(state.get("role_id"))
    return session


def admin_session_from_request(request: Request) -> dict[str, Any] | None:
    return _read_admin_session(request)


def monitor_session_from_request(request: Request) -> dict[str, Any] | None:
    return _read_monitor_session(request)


def user_session_from_request(request: Request) -> dict[str, Any] | None:
    return _read_user_session(request)


def console_session_from_request(request: Request) -> dict[str, Any] | None:
    """A dashboard identity — admin or approved user, but NOT a PIN kiosk."""
    return _read_admin_session(request) or _read_user_session(request)


def session_from_request(request: Request) -> dict[str, Any] | None:
    """Any valid session (admin, user or monitor) — for API / video / WS access."""
    return (
        _read_admin_session(request)
        or _read_user_session(request)
        or _read_monitor_session(request)
    )


def session_bundle(session: dict[str, Any] | None) -> str:
    """Map a session onto the permissions ladder.

    A PIN-unlocked kiosk (role="monitor") resolves to "viewer" so it keeps the
    handful of read endpoints the monitor page needs — and loses everything
    else, which is the point: before bundles existed, any valid session reached
    every route, so a tablet holding only the kiosk PIN could fire the door
    relay.
    """
    if session is None:
        return ""
    role = session.get("role")
    if role == "admin":
        return "admin"
    if role == "monitor":
        return "viewer"
    if role == "user":
        return str(session.get("bundle") or "viewer")
    return ""


def session_from_token(token: str | None, *, for_monitor: bool = False) -> dict[str, Any] | None:
    if not token:
        return None
    return decode_session_token(token, for_monitor=for_monitor)


async def require_auth(request: Request) -> dict[str, Any]:
    session = session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return session


async def require_admin(request: Request) -> dict[str, Any]:
    session = _read_admin_session(request)
    if session is None:
        raise HTTPException(
            status_code=403,
            detail="Administrator login required. Sign in at /login.",
        )
    return session


def require_bundle(required: str):
    """Dependency factory. `required` is a permission id (`settings.edit`).

    A legacy rank name (`manager`) only rejects a kiosk session. The middleware
    map is the path-level permission check.
    """
    async def _dep(request: Request) -> dict[str, Any]:
        session = console_session_from_request(request)
        if session is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        if "." in required and not permissions.session_allows(session, required):
            raise HTTPException(
                status_code=403,
                detail="Your access level does not permit this action.",
            )
        return session
    return _dep


async def require_console(request: Request) -> dict[str, Any]:
    """Any signed-in dashboard identity (admin or approved user), not a kiosk."""
    session = console_session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return session


def set_admin_cookie(response: Response, username: str | None = None) -> None:
    response.set_cookie(
        key=ADMIN_COOKIE,
        value=create_session_token(
            "admin",
            username or _admin_username,
            admin_v=_admin_session_version,
        ),
        **_cookie_params(),
    )
    _set_ui_hint(response, "admin")
    import csrf as _csrf
    _csrf.set_csrf_cookie(response)


def set_monitor_cookie(response: Response) -> None:
    response.set_cookie(
        key=MONITOR_COOKIE,
        value=create_session_token("monitor"),
        **_cookie_params(),
    )
    import csrf as _csrf
    _csrf.set_csrf_cookie(response)


def set_user_cookie(response: Response, user: dict[str, Any]) -> None:
    """Issue a user session from an approved account row."""
    response.set_cookie(
        key=USER_COOKIE,
        value=create_session_token(
            "user",
            user_id=int(user["id"]),
            email=user["email"],
            bundle=user["bundle"],
            sess_v=int(user["session_version"]),
        ),
        **_cookie_params(),
    )
    perms = database.permissions_for_role(user.get("role_id"))
    _set_ui_hint(response, ",".join(sorted(perms)) or "none")
    import csrf as _csrf
    _csrf.set_csrf_cookie(response)


def _set_ui_hint(response: Response, bundle: str) -> None:
    """Write the readable bundle hint for the Next.js proxy. Not a boundary."""
    params = _cookie_params()
    params["httponly"] = False
    response.set_cookie(key=UI_HINT_COOKIE, value=bundle, **params)


def clear_ui_hint(response: Response) -> None:
    params = _cookie_params()
    params["httponly"] = False
    response.delete_cookie(key=UI_HINT_COOKIE, **params)


def clear_admin_cookie(response: Response) -> None:
    params = _cookie_params()
    response.delete_cookie(key=ADMIN_COOKIE, **params)
    response.delete_cookie(key=LEGACY_COOKIE, **params)
    clear_ui_hint(response)


def clear_user_cookie(response: Response) -> None:
    params = _cookie_params()
    response.delete_cookie(key=USER_COOKIE, **params)
    clear_ui_hint(response)


def clear_monitor_cookie(response: Response) -> None:
    params = _cookie_params()
    response.delete_cookie(key=MONITOR_COOKIE, **params)
    # Legacy shared cookie may still carry a monitor session.
    response.delete_cookie(key=LEGACY_COOKIE, **params)


def clear_all_cookies(response: Response) -> None:
    clear_admin_cookie(response)
    clear_monitor_cookie(response)
    clear_user_cookie(response)
    import csrf as _csrf
    _csrf.clear_csrf_cookie(response)


def path_requires_auth(path: str) -> bool:
    if path == "/api/status":
        return False
    if path.startswith("/api/auth/"):
        return False
    if path.startswith("/api/"):
        return True
    if path.startswith("/video/"):
        return True
    if path.startswith("/ws/"):
        return True
    return False
