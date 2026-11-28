"""Structured logger — ASCII-safe JSON lines."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import logutil  # noqa: E402


def test_info_emits_json(capsys):
    logutil.info("hello", device="CAM-01", count=2)
    out = capsys.readouterr().out.strip()
    data = json.loads(out)
    assert data["level"] == "info"
    assert data["message"] == "hello"
    assert data["device"] == "CAM-01"
    assert data["count"] == 2
    assert "ts" in data


def test_non_ascii_replaced(capsys):
    logutil.warn("door — unlocked")
    err = capsys.readouterr().err.strip()
    data = json.loads(err)
    assert data["level"] == "warn"
    assert "—" not in data["message"]
