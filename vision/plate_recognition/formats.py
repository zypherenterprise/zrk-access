"""
Pakistani license-plate format registry.

Pakistan's registration system is decentralized — every province/territory
(Punjab, Sindh, Islamabad/ICT, Khyber Pakhtunkhwa, Balochistan, plus AJK and
Gilgit-Baltistan) designs and issues its own plates, and formats have also
changed within a province over time (e.g. Punjab moved from 3-digit to
4-digit serials around August 2020, and older plates additionally carry a
small embossed registration year that this system's normalization
deliberately ignores — see plate_recognition/normalize.py::strip_probable_year).

! DO NOT HARD-CODE ONE FORMAT. This file exists precisely so a real
  deployment that keeps meeting a plate shape none of the defaults below
  cover can add it — either by editing DEFAULT_FORMATS, or, without a code
  change at all, by pointing VISION_PLATE_FORMATS_FILE at a JSON file (see
  load_formats()). Nothing downstream (normalize.py, the vehicles API, the
  future OCR/authorization pipeline) may assume a specific province's shape;
  they only ever iterate `load_formats()`.

These shapes are sourced from the general, publicly documented structure of
Pakistani plates (1-3 letters + 3-4 digits, assigned ascending from AAA-001)
and are DELIBERATELY PERMISSIVE. Matching one of these is purely
INFORMATIONAL — it tells an admin "this looks like a recognized plate shape"
on the registration form. It is NOT a validation gate: a real, currently
circulating plate that doesn't happen to match yet must still be
registerable (see normalize.validate_plate's docstring), and it is NOT an
authorization gate either — that is a separate, much stricter decision made
later against the registered-vehicle database, never against plate shape.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PlateFormat:
    id: str
    """Stable key. Reusing an existing id in a site override REPLACES that
    default rather than adding a duplicate — see load_formats()."""

    label: str
    """Human label shown in the admin UI, e.g. '3 letters + 4 digits'."""

    provinces: tuple[str, ...]
    """Informational only — which jurisdictions commonly issue this shape.
    Never used to restrict matching by itself; plate text carries no reliable
    province marker once it's flattened to letters+digits."""

    pattern: str
    """Regex applied to the fully NORMALIZED string (upper-case, letters and
    digits only, no separators — see normalize.normalize_plate())."""

    example: str

    def compiled(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


_ALL_PROVINCES = (
    "Punjab", "Sindh", "Islamabad/ICT", "Khyber Pakhtunkhwa", "Balochistan",
)

# Letters I, O, U are the ones Pakistani plates are documented to skip (visual
# confusion with 1, 0, V), but that convention is not universal across every
# category (diplomatic/government/older series), and rejecting a real plate
# over one letter would be exactly the false negative this module is meant to
# avoid — so the patterns below accept the full A-Z range rather than
# hard-excluding I/O/U. Shape (letter-count/digit-count), not alphabet, is
# what actually distinguishes these formats from each other.
DEFAULT_FORMATS: tuple[PlateFormat, ...] = (
    PlateFormat(
        id="pk_2to3l_3d",
        label="2-3 letters + 3 digits (e.g. ABC-123)",
        provinces=_ALL_PROVINCES,
        pattern=r"^[A-Z]{2,3}[0-9]{3}$",
        example="LEA123",
    ),
    PlateFormat(
        id="pk_2to3l_4d",
        label="2-3 letters + 4 digits (e.g. LEA-1234)",
        provinces=_ALL_PROVINCES,
        pattern=r"^[A-Z]{2,3}[0-9]{4}$",
        example="LEA1234",
    ),
    PlateFormat(
        id="pk_1l_4d",
        label="1 letter + 4 digits (e.g. G-1234)",
        provinces=("Islamabad/ICT",),
        pattern=r"^[A-Z][0-9]{4}$",
        example="G1234",
    ),
    PlateFormat(
        id="pk_4l_3to4d",
        label="4 letters + 3-4 digits (older/embassy-style series)",
        provinces=("Generic",),
        pattern=r"^[A-Z]{4}[0-9]{3,4}$",
        example="ABCD123",
    ),
)


def _override_path() -> Path | None:
    raw = os.environ.get("VISION_PLATE_FORMATS_FILE", "").strip()
    return Path(raw) if raw else None


def load_formats() -> tuple[PlateFormat, ...]:
    """DEFAULT_FORMATS, plus (or overridden by) a site-specific JSON file at
    VISION_PLATE_FORMATS_FILE — a JSON array of objects with the same fields
    as PlateFormat (id, label, provinces, pattern, example). A site format
    reusing a default's id replaces it; a new id is appended. This is the
    "configurable, not hard-coded" path: a plate shape this file doesn't
    cover can be added with a JSON edit + backend restart, no redeploy of
    this module.
    """
    path = _override_path()
    if not path or not path.exists():
        return DEFAULT_FORMATS
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        extra = [
            PlateFormat(
                id=str(r["id"]),
                label=str(r.get("label", r["id"])),
                provinces=tuple(r.get("provinces") or ()),
                pattern=str(r["pattern"]),
                example=str(r.get("example", "")),
            )
            for r in raw
        ]
    except Exception as e:
        print(f"[Plates] Could not load {path}: {e} - using built-in formats only.")
        return DEFAULT_FORMATS

    by_id: dict[str, PlateFormat] = {f.id: f for f in DEFAULT_FORMATS}
    for fmt in extra:
        by_id[fmt.id] = fmt
    return tuple(by_id.values())
