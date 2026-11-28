"""
Pakistan vehicle license-plate normalization and format validation.

Phase 1 of the vehicle-authorization feature (see CLAUDE.md "Vehicle
authorization"). This package holds ONLY the text-level logic: turning
"LEB-1234" / "leb 1234" / "LEB1234" into one canonical value, and checking
whether a plate's shape matches a known Pakistani format. It has no camera,
detection, or OCR code — those are later phases (plate_detection/, and OCR
inside this package) and will import from here rather than duplicating any
of this logic.
"""
from __future__ import annotations

from .formats import PlateFormat, load_formats
from .normalize import (
    PlateValidation,
    display_plate,
    extract_plate_candidates,
    extract_registration,
    normalize_ocr_reading,
    normalize_plate,
    strip_probable_year,
    validate_plate,
)

__all__ = [
    "PlateFormat",
    "load_formats",
    "PlateValidation",
    "display_plate",
    "extract_plate_candidates",
    "extract_registration",
    "normalize_ocr_reading",
    "normalize_plate",
    "strip_probable_year",
    "validate_plate",
]
