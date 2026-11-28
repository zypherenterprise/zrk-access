"""
Plate-text normalization — the single place "LEB-1234", "LEB 1234" and
"leb1234" become the same stored value.

Two representations are kept, side by side, never collapsed into one — the
same split as an employee's display name vs. their filesystem `safe_name`
(see CLAUDE.md "Where identity is stored"):

  - `plate_number`     what a human typed, or what a future OCR/annotation
                        step framed with normal separators, e.g. "LEB-1234".
                        Shown in the UI, kept exactly as entered.
  - `plate_normalized` the canonical MATCH KEY — upper-case, letters and
                        digits only, no separators, e.g. "LEB1234". Every
                        database lookup, duplicate check, and (later) OCR-
                        vs-registry comparison uses this value, never
                        `plate_number` — otherwise "LEB-1234" and "LEB1234"
                        would silently be treated as two different vehicles.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .formats import PlateFormat, load_formats

_SEPARATORS_RE = re.compile(r"[\s\-_.]+")
_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]")
_LETTERS_THEN_DIGITS_RE = re.compile(r"^([A-Z]+)([0-9]+)$")
_TOKEN_RE = re.compile(r"[A-Z]+|[0-9]+")

# Province/government words OCR often glues onto the registration. Matching
# is exact OR a small edit-distance (PaddleOCR routinely reads PUNJAB as
# PUNJAS / CUNJAS / RUNIAB / UNUAB on a phone-photo of a real plate).
_WATERMARK_WORDS = (
    "PUNJAB", "SINDH", "ISLAMABAD", "ICT", "KPK", "KHYBER", "PAKHTUNKHWA",
    "KHYBERPAKHTUNKHWA", "BALOCHISTAN", "GILGIT", "BALTISTAN",
    "GILGITBALTISTAN", "AJK", "KASHMIR", "PAKISTAN", "GOVT", "GOVERNMENT",
    "POLICE", "EXCISE", "MOTOR", "TRANSPORT", "REPUBLIC", "ISLAMIC",
)


def strip_separators(raw: str) -> str:
    """Upper-case and drop everything but letters/digits. The one function
    every other one in this module builds on."""
    if not raw:
        return ""
    text = raw.strip().upper()
    text = _SEPARATORS_RE.sub("", text)
    text = _NON_ALNUM_RE.sub("", text)
    return text


def split_letters_digits(compact: str) -> tuple[str, str] | None:
    """'LEB1234' -> ('LEB', '1234'). None if it isn't a clean
    letters-then-digits shape (e.g. mixed like '12AB34' — left as-is
    elsewhere rather than guessed at)."""
    m = _LETTERS_THEN_DIGITS_RE.match(compact)
    if not m:
        return None
    return m.group(1), m.group(2)


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[-1]


def _is_watermark_token(token: str) -> bool:
    """True when a letter-run is the province strip (or a typical OCR
    misspelling of it), not the registration prefix. Prefixes are 1-4
    letters; watermarks are longer AND close to a known province word."""
    if not token.isalpha():
        return False
    if token in _WATERMARK_WORDS:
        return True
    if len(token) < 4:
        return False
    for word in _WATERMARK_WORDS:
        if abs(len(token) - len(word)) > 2:
            continue
        # 2 edits covers the misspellings seen on this deployment's
        # Punjab plate (PUNJAS, CUNJAS, RUNIAB, UNUAB) without also
        # eating a 3-letter series code.
        if _levenshtein(token, word) <= 2:
            return True
    return False


def strip_probable_year(compact: str) -> str:
    """Best-effort removal of a 2-digit registration-year that is NOT the
    serial.

    New-format Pakistani plates print the year as a small 2-digit code next
    to the letter prefix (top row), with the real 3-4 digit serial on the
    row below. Concatenated OCR therefore looks like LETTERS + YEAR + SERIAL
    (e.g. LEB + 06 + 5700 -> LEB065700). Older plates sometimes print the
    year after the serial. Either way the year is 2 digits and the serial is
    3-4; a 5-6 digit run after the letters is serial+year glued together.

    Deliberately NOT called by normalize_plate() for manually-typed
    registrations — an admin registering a real plate must never have digits
    silently trimmed off what they typed. Only normalize_ocr_reading()
    applies this.
    """
    parts = split_letters_digits(compact)
    if not parts:
        return compact
    letters, digits = parts
    if len(digits) >= 6:
        # Prefer the LAST 4: year-then-serial (LEB065700 -> 5700) is the
        # layout this system's real Punjab plates produce. First-4 would
        # keep the year and drop the actual number (0657).
        digits = digits[-4:]
    elif len(digits) == 5:
        digits = digits[-4:]
    return f"{letters}{digits}"


def extract_plate_candidates(raw: str) -> list[str]:
    """Turn a noisy OCR string into one or more plausible registration keys.

    A phone-photo of a Punjab plate on this deployment produced, across
    consecutive frames of the SAME plate:

        LEB5700, LEB06UNUAB5700, LEBB065700, LEB806PUNJAS5700, LEBJA95700

    Exact-string voting can never confirm those. This splits the reading
    into letter/digit runs, drops the year code (1-2 digits) and the
    province watermark (even misspelled), and rebuilds PREFIX + SERIAL.
    The first candidate is the best guess; extras cover 3-vs-4 letter
    prefixes and first-vs-last digit slices so a registry lookup can
    still hit.
    """
    compact = strip_separators(raw)
    if not compact:
        return []

    seen: list[str] = []

    def _add(text: str) -> None:
        if text and text not in seen:
            seen.append(text)

    _add(compact)
    glued = split_letters_digits(compact)
    if glued:
        _add(strip_probable_year(compact))

    tokens = _TOKEN_RE.findall(compact)
    prefixes: list[str] = []
    serials: list[str] = []
    for tok in tokens:
        if tok.isalpha():
            if _is_watermark_token(tok):
                continue
            if 1 <= len(tok) <= 4:
                prefixes.append(tok)
            elif len(tok) >= 5:
                # Glued prefix+junk (LEBJA) — keep the leading 2 and 3
                # letters, which is the actual series code.
                prefixes.append(tok[:3])
                prefixes.append(tok[:2])
        else:
            if len(tok) <= 2:
                continue  # year / series code ("06")
            if 3 <= len(tok) <= 4:
                serials.append(tok)
            else:
                serials.append(tok[-4:])
                serials.append(tok[-3:])

    for prefix in prefixes:
        for serial in serials:
            _add(f"{prefix}{serial}")
        # 4-letter OCR of a 3-letter series (LEBB for LEB) — also try
        # dropping the extra letter.
        if len(prefix) == 4:
            for serial in serials:
                _add(f"{prefix[:3]}{serial}")

    # Leading 2-3 letters + trailing 3-4 digits, ignoring whatever OCR
    # stuffed in the middle (year, watermark, bolts).
    lead = re.match(r"^([A-Z]{2,3})", compact)
    tail = re.search(r"([0-9]{3,4})$", compact)
    if lead and tail:
        _add(lead.group(1) + tail.group(1))

    return seen


def extract_registration(raw: str) -> str:
    """Single best-guess registration key from an OCR reading."""
    candidates = extract_plate_candidates(raw)
    if not candidates:
        return ""

    def _score(c: str) -> int:
        parts = split_letters_digits(c)
        if not parts:
            return -1
        letters, digits = parts
        score = 0
        if 2 <= len(letters) <= 3:
            score += 3
        elif len(letters) in (1, 4):
            score += 1
        else:
            return -1
        if len(digits) == 4:
            score += 4
        elif len(digits) == 3:
            score += 2
        else:
            return -1
        return score

    return max(candidates, key=_score)


def normalize_plate(raw: str) -> str:
    """The canonical match key for a plate — formatting only. Never guesses
    at a year suffix or corrects OCR confusions; see strip_probable_year()
    and normalize_ocr_reading() for the recognition pipeline's stronger
    (and explicitly heuristic) normalization."""
    return strip_separators(raw)


def normalize_ocr_reading(raw: str) -> str:
    """Canonical match key for a LIVE OCR reading: drop separators, drop the
    printed year code, drop province-watermark garbage, keep PREFIX+SERIAL.

    Never use this on manually-typed registry input — that goes through
    normalize_plate() and must stay exactly what the admin typed.
    """
    return extract_registration(raw)


def display_plate(raw: str) -> str:
    """A tidy human-facing form: LETTERS-DIGITS, e.g. 'LEB-1234'. Falls back
    to the plain normalized form when the text isn't a clean
    letters-then-digits shape, rather than guessing where to hyphenate."""
    compact = strip_separators(raw)
    parts = split_letters_digits(compact)
    if not parts:
        return compact
    letters, digits = parts
    return f"{letters}-{digits}"


@dataclass(frozen=True)
class PlateValidation:
    normalized: str
    recognized: bool
    format_id: str | None
    format_label: str | None
    provinces: tuple[str, ...]


def validate_plate(raw_or_normalized: str) -> PlateValidation:
    """Check a plate's shape against the configured format registry.

    This is INFORMATIONAL, not a gate. `recognized=False` means "doesn't
    match a known shape yet", not "invalid" — Pakistan's plate formats are
    too varied, and too under-documented in one authoritative place, to
    justify refusing to register a real vehicle over it (see
    plate_recognition/formats.py). Authorization (a later phase) is a
    separate, much stricter decision made against the registered-vehicle
    database, never against plate shape.
    """
    normalized = normalize_plate(raw_or_normalized)
    for fmt in load_formats():
        if fmt.compiled().match(normalized):
            return PlateValidation(normalized, True, fmt.id, fmt.label, fmt.provinces)
    return PlateValidation(normalized, False, None, None, ())
