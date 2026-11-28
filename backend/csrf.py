"""Double-submit CSRF for cookie-authenticated mutating API calls.

Cookie ``vision_csrf`` is readable by JS (not httpOnly). The frontend must
echo the same value in ``X-CSRF-Token`` on POST/PUT/PATCH/DELETE. SameSite=lax
already blocks most cross-site POSTs; this closes the gap when CORS is wrong
or a same-site attacker can still trigger credentialed requests.

Login/signup/PIN under ``/api/auth/`` are exempt (no cookie yet). Device ADMS
under ``/iclock/`` never hits this path. GETs are exempt.
"""
from __future__ import annotations

import secrets
from typing import Any

from fastapi import Request, Response

import env_loader  # noqa: F401 — loads .env on import
from env_loader import env

CSRF_COOKIE = "vision_csrf"
CSRF_HEADER = "x-csrf-token"
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _cookie_secure() -> bool:
    return env("COOKIE_SECURE", "0").lower() in ("1", "true", "yes")


def generate_token() -> str:
    return secrets.token_hex(32)


def validate(cookie_token: str | None, header_token: str | None) -> bool:
    if not cookie_token or not header_token:
        return False
    if len(cookie_token) != len(header_token):
        return False
    return secrets.compare_digest(cookie_token, header_token)


def is_exempt(path: str) -> bool:
    """Paths that establish or probe auth before a CSRF cookie exists."""
    if path.startswith("/api/auth/"):
        return True
    return False


def requires_check(method: str, path: str) -> bool:
    if method.upper() not in _MUTATING:
        return False
    if is_exempt(path):
        return False
    # Only cookie-gated surfaces. Public branding writes still require a
    # session (middleware), so they need CSRF too once authenticated.
    if path.startswith("/api/") or path.startswith("/video/") or path.startswith("/ws/"):
        return True
    return False


def _cookie_params() -> dict[str, Any]:
    return {
        "max_age": 30 * 24 * 3600,
        "httponly": False,
        "secure": _cookie_secure(),
        "samesite": "lax",
        "path": "/",
    }


def set_csrf_cookie(response: Response, token: str | None = None) -> str:
    value = token or generate_token()
    response.set_cookie(key=CSRF_COOKIE, value=value, **_cookie_params())
    return value


def clear_csrf_cookie(response: Response) -> None:
    response.delete_cookie(key=CSRF_COOKIE, **_cookie_params())


def ensure_csrf_cookie(request: Request, response: Response) -> None:
    """Mint a CSRF cookie on authenticated responses that lack one."""
    if request.cookies.get(CSRF_COOKIE):
        return
    set_csrf_cookie(response)


def check_request(request: Request) -> bool:
    return validate(
        request.cookies.get(CSRF_COOKIE),
        request.headers.get(CSRF_HEADER),
    )
