from __future__ import annotations
"""
Lifter tag identity normalization — the single place a decoded QR payload
and an OCR'd painted number become the same canonical key.

Deliberately standalone (imports nothing from `backend`), the same reasoning
`plate_recognition` already applies to keeping normalization logic
importable without backend's sys.path bootstrap (see
scripts/test_plate_pipeline.py). `backend/database.py` imports THIS module
rather than duplicating the logic, mirroring how it already imports
`plate_recognition.normalize_plate`.

Unlike a vehicle plate — which mixes letters and digits and has a dozen
provincial formats — a lifter's identity is a single system-generated
number (see CLAUDE.md "Lifter zone authorization": `create_lifter()`
gap-fills the lowest free 3-digit number). So there is only one
normalization rule, not a province-format registry: keep digits only,
re-render zero-padded to 3 digits. "007", "07", "7" and the decoded QR
payload "VAI-LFT:007" all normalize to "007".
"""

#: Namespace prefix baked into every generated QR payload
#: (`qr_payload_for("007")` -> "VAI-LFT:007"). Chosen to be unmistakably
#: NOT a vehicle plate or anything else this system might scan, so
#: `lifter_detection.qr.QrReader` can safely ignore every other QR code in
#: frame (a pallet barcode, a poster, a phone screen) without false-triggering.
QR_PAYLOAD_PREFIX = "VAI-LFT:"


def normalize_lifter_tag(raw: str) -> str:
    """Canonical match key for a lifter identity read from EITHER detection
    channel. Strips the QR namespace prefix if present, keeps digits only,
    then re-renders zero-padded to 3 digits. Returns "" for no digits at all
    (an unreadable OCR frame, or a QR code that isn't ours)."""
    raw = (raw or "").strip()
    if raw.upper().startswith(QR_PAYLOAD_PREFIX):
        raw = raw[len(QR_PAYLOAD_PREFIX):]
    digits = "".join(c for c in raw if c.isdigit())
    if not digits:
        return ""
    return f"{int(digits):03d}"


def qr_payload_for(tag_normalized: str) -> str:
    """Deterministic QR payload for a given tag — the two are ONE identity,
    never independently editable (see CLAUDE.md)."""
    return f"{QR_PAYLOAD_PREFIX}{tag_normalized}"
