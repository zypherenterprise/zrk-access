"""Plate normalization — registry key vs OCR reading."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
vision = ROOT / "vision"
if str(vision) not in sys.path:
    sys.path.insert(0, str(vision))

from plate_recognition.normalize import (  # noqa: E402
    display_plate,
    normalize_plate,
    strip_separators,
)


def test_normalize_plate_strips_separators():
    assert normalize_plate("LEB-1234") == "LEB1234"
    assert normalize_plate("leb 1234") == "LEB1234"
    assert normalize_plate("leb1234") == "LEB1234"


def test_normalize_plate_empty():
    assert normalize_plate("") == ""
    assert strip_separators("") == ""


def test_display_plate():
    assert display_plate("LEB1234") == "LEB-1234"
    assert display_plate("leb-1234") == "LEB-1234"
