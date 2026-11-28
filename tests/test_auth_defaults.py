"""First-run secret hardening — no published password/PIN defaults."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))


def _load_auth(monkeypatch):
    """Import auth with database stubbed so cv2/vision is not required."""
    fake_db = ModuleType("database")
    fake_db.get_setting = lambda _k: None
    fake_db.set_setting = lambda _k, _v: None
    fake_db.delete_setting = lambda _k: None
    fake_db.ensure_administrator = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "database", fake_db)

    # env_loader is light; ensure .env load does not explode.
    sys.modules.pop("auth", None)
    return importlib.import_module("auth")


def test_init_app_pin_requires_env_when_unset(monkeypatch):
    auth = _load_auth(monkeypatch)
    monkeypatch.setattr(auth, "env", lambda key, default="": "")
    monkeypatch.setattr(auth.database, "get_setting", lambda _k: None)
    with pytest.raises(RuntimeError, match="APP_PIN"):
        auth.init_app_pin()


def test_init_app_pin_rejects_non_digit(monkeypatch):
    auth = _load_auth(monkeypatch)
    monkeypatch.setattr(
        auth, "env", lambda key, default="": "12ab" if key == "APP_PIN" else ""
    )
    monkeypatch.setattr(auth.database, "get_setting", lambda _k: None)
    with pytest.raises(RuntimeError, match="4-6 digits"):
        auth.init_app_pin()


def test_init_app_pin_keeps_stored_hash(monkeypatch):
    auth = _load_auth(monkeypatch)
    monkeypatch.setattr(auth, "env", lambda key, default="": "")
    monkeypatch.setattr(
        auth.database,
        "get_setting",
        lambda key: "$2b$12$storedhash" if key == auth.PIN_SETTING_KEY else "1",
    )
    auth.init_app_pin()
    assert auth._pin_hash == "$2b$12$storedhash"


def test_init_admin_requires_password_on_first_seed(monkeypatch):
    auth = _load_auth(monkeypatch)
    monkeypatch.setattr(
        auth,
        "env",
        lambda key, default="": (
            "admin@example.com" if key in ("ADMIN_EMAIL", "ADMIN_USER") else ""
        ),
    )
    monkeypatch.setattr(auth, "current_admin_email", lambda: "")
    monkeypatch.setattr(auth.database, "get_setting", lambda _k: None)
    monkeypatch.setattr(auth.database, "delete_setting", lambda _k: None)
    monkeypatch.setattr(auth, "_load_admin_session_version", lambda: 1)

    fake_users = SimpleNamespace(get_by_email=lambda _email: None)
    with mock.patch.dict(sys.modules, {"users": fake_users}):
        with pytest.raises(RuntimeError, match="ADMIN_PASS"):
            auth.init_admin_credentials()


def test_status_payload_is_liveness_only():
    """Guard against reintroducing roster fields on the public healthcheck."""
    src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    start = src.index("async def get_status()")
    end = src.index('\n@app.get("/api/gpu")', start)
    body = src[start:end]
    assert "registered_people" not in body
    assert "registered_count" not in body
    assert 'return {"status": "online"}' in body
