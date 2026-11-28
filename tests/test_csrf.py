"""CSRF helpers — no FastAPI app required."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import csrf  # noqa: E402


def test_validate_matching_tokens():
    token = csrf.generate_token()
    assert csrf.validate(token, token) is True


def test_validate_rejects_mismatch():
    a = csrf.generate_token()
    b = csrf.generate_token()
    assert a != b
    assert csrf.validate(a, b) is False


def test_validate_rejects_missing():
    assert csrf.validate(None, "abc") is False
    assert csrf.validate("abc", None) is False
    assert csrf.validate("", "abc") is False


def test_auth_paths_exempt():
    assert csrf.is_exempt("/api/auth/login") is True
    assert csrf.is_exempt("/api/auth/pin") is True
    assert csrf.requires_check("POST", "/api/auth/login") is False


def test_mutating_api_requires_csrf():
    assert csrf.requires_check("POST", "/api/door/unlock") is True
    assert csrf.requires_check("DELETE", "/api/faces/john") is True
    assert csrf.requires_check("GET", "/api/cameras") is False
    assert csrf.requires_check("OPTIONS", "/api/cameras") is False
