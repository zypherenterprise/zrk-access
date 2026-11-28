"""
ZRK Access - hazard flags (dangerous items surfaced on the dashboard)
===============================================================================

Turns two very different signals into one small, uniformly-rendered marker on a
clip or an access-log row:

  * DETECTOR  - the fire/smoke pipeline (fire_detection/, gated by
                FireConfirmer's temporal k-of-n rule) already wrote
                access_status='fire'|'smoke'. Authoritative.
  * DESCRIPTION - an operator-editable watch list matched against the VLM
                appearance caption (clips.caption). A HINT, nothing more.

! THE `source` FIELD IS THE WHOLE POINT. A flag records that something was
  MENTIONED or DETECTED - never that a weapon was present. One of the two
  sources is a 1.8B VQA model documented to confabulate ("holding a cigarette"
  about a hand; a fireplace and potted plant that were not there), and this
  system writes permanent records that gate a physical door. If the UI ever
  renders a `description` flag the same way it renders a `detector` flag, the
  log stops being auditable - which is the same reasoning that keeps
  `description` and `caption` separate fields in backend/clip_description.py.

WHY THE WATCH LIST DOES NOT EDIT THE PROMPT. The obvious implementation is to
splice the operator's terms into vlm_client.DEFAULT_PROMPT. That prompt is
CALIBRATED and both of its failure modes are silent (see vlm_client.py:70-126):
an instruction-shaped directive collapses the reply to two tokens, and - fatally
here - a prompt that presupposes a thing makes the model INVENT it. moondream,
asked to describe "the people ... what they are carrying", reported two people
with a backpack about a photo of a closed door with nobody in it. A watch list
spliced into that prompt would let an operator manufacture "a man holding a
knife" onto a security record by typing a word into a settings box. So the list
drives THIS matcher instead, and the prompt is never touched.

DERIVED, NEVER STORED (phase 1). Like clip_description.describe_clip(), flags
are computed on read from data the query already holds. Editing the watch list
therefore re-flags the entire retention window instantly, at zero GPU cost,
with no migration and no backfill. See docs/hazard-flagging.md for the phase-2
stored column, which is only worth adding once "flagged only" FILTERING is
wanted (a derived flag cannot be expressed in the SQL WHERE clause).

! Nothing in this module may print() a caption, a matched term or a flag label.
  Model output is not guaranteed ASCII and CLAUDE.md documents
  UnicodeEncodeError on Windows when stdout is a redirected pipe.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Iterable, Sequence

# ── Settings keys (system_settings), mirroring backend/vision_mode.py ─────────

ENABLED_KEY = "hazard_flagging_enabled"
WATCH_KEY   = "hazard_watch"
IGNORE_KEY  = "hazard_ignore"

# Same 2s TTL and rationale as vision_mode/caption_worker: a value that changes
# maybe twice a month must not cost a SQLite round-trip per rendered row.
_CACHE_TTL = 2.0

# ── Vocabulary ───────────────────────────────────────────────────────────────

# Synonyms collapse to ONE label so a caption saying "pistol" and one saying
# "handgun" produce the same chip - three chips for one object would read as
# three findings. An operator-added term that is not in this map becomes its
# own label, so the list stays open-ended without needing a code change.
_LABEL_TERMS: dict[str, tuple[str, ...]] = {
    "knife": (
        "knife", "knives", "blade", "machete", "dagger", "cleaver",
    ),
    "firearm": (
        "gun", "guns", "firearm", "firearms", "pistol", "handgun",
        "revolver", "rifle", "shotgun",
    ),
    "weapon": (
        "weapon", "weapons",
    ),
    "fire": (
        "fire", "flame", "flames", "burning", "ablaze", "blaze",
    ),
    "smoke": (
        "smoke", "smoky", "smoke-filled", "smouldering", "smoldering",
    ),
}

# term -> label, built once.
_TERM_TO_LABEL: dict[str, str] = {
    term: label for label, terms in _LABEL_TERMS.items() for term in terms
}

DEFAULT_WATCH: tuple[str, ...] = tuple(
    term for terms in _LABEL_TERMS.values() for term in terms
)

# ! This list earns its keep immediately. moondream has ALREADY been observed on
#   this deployment reporting "holding a cigarette" about a hand, and small VLMs
#   confuse held objects constantly. These are the things most likely to sit
#   next to a watch term in a sentence and explain it away.
DEFAULT_IGNORE: tuple[str, ...] = (
    "cigarette", "cigarettes", "smoking", "vape", "vaping",
    "phone", "mobile phone", "cell phone", "smartphone",
    "umbrella", "bottle", "cup", "fork", "spoon",
    "fireplace", "candle", "lighter", "campfire",
)

# Ordering for display: highest consequence first, so a card with several flags
# leads with the one an operator must act on.
_LABEL_ORDER = ("fire", "smoke", "firearm", "knife", "weapon")

# Access-log statuses the fire pipeline writes. Also the names it logs under
# (backend/main.py::_record_fire_event), which is how a clip's aggregated
# `names` list carries the signal without another query.
DETECTOR_LABELS = ("fire", "smoke")

# A watch hit is suppressed when an ignore term appears in the SAME CLAUSE.
# Clause, not whole caption: "a man with a phone and a knife" must still flag
# the knife, while "smoke from a cigarette" must not flag smoke. Crude, but
# PREDICTABLE - an operator has to be able to guess what their list will do
# without reading this file.
#
# ! SPLIT ON COORDINATION ONLY, NEVER ON PREPOSITIONS. An earlier version also
#   split on "with"/"near"/"next to", which quietly defeated the ignore list in
#   exactly the case it exists for: "a lit fireplace with flames" became
#   "a lit fireplace" + "flames", the ignore term landed in a different clause,
#   and the fire flag fired anyway. Prepositions ATTACH a watch term to the
#   noun that explains it, so they must stay inside the clause; "and"/"but" and
#   punctuation are what genuinely separate one object from another.
_CLAUSE_SPLIT = re.compile(
    r"[,;:.!?]|\s+(?:and|but|while|whilst|although)\s+",
    re.IGNORECASE,
)

# Guard rails on operator input. Not security (the endpoint is manager-gated),
# just a stop on a paste accident turning every caption into a flag.
MAX_TERMS      = 64
MAX_TERM_CHARS = 40


# ── Settings access ──────────────────────────────────────────────────────────
#
# `database` is imported LAZILY inside these functions, never at module scope:
# database.py imports this module (to attach flags to its rows), so a top-level
# import here would be a cycle. clip_description.py sidesteps the same problem
# by being pure; this module cannot, because the watch list lives in the DB.

def _read_raw(key: str) -> str | None:
    try:
        import database
        return database.get_setting(key)
    except Exception:
        # A settings table that cannot be read must never take down a page
        # render. Falling back to defaults keeps flags working.
        return None


def _parse_terms(raw: str | None, fallback: Sequence[str]) -> tuple[str, ...]:
    """Stored JSON array -> normalized tuple. Falls back on anything unusable.

    An explicitly stored EMPTY list is honoured (it means "flag nothing from
    descriptions"); only a missing or corrupt value falls back to the defaults.
    """
    if raw is None or raw == "":
        return tuple(fallback)
    try:
        parsed = json.loads(raw)
    except Exception:
        return tuple(fallback)
    if not isinstance(parsed, list):
        return tuple(fallback)
    return normalize_terms(parsed)


def normalize_terms(terms: Iterable) -> tuple[str, ...]:
    """Lowercase, trim, drop junk, de-duplicate, preserve order, cap length.

    Shared by the settings PUT and the read path so the frontend is never the
    only place that normalizes - a term stored with different casing than the
    matcher expects would simply never fire, silently.
    """
    out: list[str] = []
    seen: set[str] = set()
    for t in terms:
        if not isinstance(t, str):
            continue
        term = " ".join(t.strip().lower().split())
        if not term or len(term) > MAX_TERM_CHARS or term in seen:
            continue
        seen.add(term)
        out.append(term)
        if len(out) >= MAX_TERMS:
            break
    return tuple(out)


def label_for(term: str) -> str:
    """Watch term -> display label. Unknown terms are their own label."""
    return _TERM_TO_LABEL.get(term, term)


# ── The matcher ──────────────────────────────────────────────────────────────

class HazardMatcher:
    """One compiled snapshot of the settings. Immutable and thread-safe.

    Compiled once per cache window rather than per row: list_clips() renders up
    to a page of rows per request and re-compiling a dozen regexes for each of
    them is pure waste.
    """

    __slots__ = ("enabled", "watch", "ignore", "_watch_res", "_ignore_re")

    def __init__(self, enabled: bool, watch: Sequence[str], ignore: Sequence[str]) -> None:
        self.enabled = bool(enabled)
        self.watch   = tuple(watch)
        self.ignore  = tuple(ignore)
        # Whole-word matching, so "knifed" fires but a substring accident
        # ("jackknife" in a product name) does not. Multi-word terms work
        # unchanged because \b sits at the ends of the escaped phrase.
        self._watch_res = [
            (term, re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE))
            for term in self.watch
        ]
        self._ignore_re = (
            re.compile(
                "|".join(rf"\b{re.escape(t)}\b" for t in self.ignore),
                re.IGNORECASE,
            )
            if self.ignore else None
        )

    # ── Caption matching ─────────────────────────────────────────────────────

    def _caption_labels(self, caption: str) -> list[tuple[str, str]]:
        """[(label, matched term)] found in the caption, ignore-list applied."""
        text = (caption or "").strip()
        if not text or not self._watch_res:
            return []

        clauses = [c for c in _CLAUSE_SPLIT.split(text) if c and c.strip()]
        if not clauses:
            clauses = [text]

        found: dict[str, str] = {}     # label -> first matching term
        for clause in clauses:
            # An ignore term in the same clause explains the watch term away.
            if self._ignore_re is not None and self._ignore_re.search(clause):
                continue
            for term, rx in self._watch_res:
                if rx.search(clause):
                    found.setdefault(label_for(term), term)
        return list(found.items())

    # ── Public API ───────────────────────────────────────────────────────────

    def flags_for(
        self,
        *,
        caption: str = "",
        names: Sequence[str] = (),
        access_status: str = "",
    ) -> list[dict]:
        """Flags for one clip or one access-log row. Never raises.

        `names`         - a clip's DISTINCT access_logs.name values; the fire
                          pipeline logs under "Fire"/"Smoke", so this carries
                          the detector signal with no extra query.
        `access_status` - an access-log row's own status, the per-row
                          equivalent of the above.
        `caption`       - the VLM appearance sentence, or "" when captioning is
                          off / still pending / failed.

        Detector flags are emitted even when flagging is switched off: they are
        a rendering of something the pipeline already established and already
        alerts on, not an opt-in inference. The switch governs the caption
        matcher only.
        """
        try:
            flags: list[dict] = []
            seen: set[str] = set()

            # Detector first - higher trust, and it suppresses a duplicate
            # description-sourced flag for the same label below.
            detected = {n.strip().lower() for n in (names or []) if isinstance(n, str)}
            status = (access_status or "").strip().lower()
            if status:
                detected.add(status)
            for label in DETECTOR_LABELS:
                if label in detected:
                    flags.append({"label": label, "source": "detector", "term": ""})
                    seen.add(label)

            if self.enabled and caption:
                for label, term in self._caption_labels(caption):
                    if label in seen:
                        # Already confirmed by the detector. Keep the stronger
                        # claim rather than showing both.
                        continue
                    flags.append({"label": label, "source": "description", "term": term})
                    seen.add(label)

            flags.sort(key=lambda f: (
                0 if f["source"] == "detector" else 1,
                _LABEL_ORDER.index(f["label"]) if f["label"] in _LABEL_ORDER
                else len(_LABEL_ORDER),
                f["label"],
            ))
            return flags
        except Exception:
            # A page render must never fail because of a flag.
            return []


# ── Module-level cached matcher ──────────────────────────────────────────────

_lock = threading.Lock()
_cached: tuple[HazardMatcher | None, float] = (None, 0.0)


def current_matcher(force: bool = False) -> HazardMatcher:
    """The live matcher, cached for _CACHE_TTL.

    Callers that render many rows should hold this ONCE for the loop instead of
    calling flags_for through a fresh lookup per row.
    """
    global _cached
    now = time.time()
    with _lock:
        matcher, read_at = _cached
        if not force and matcher is not None and (now - read_at) < _CACHE_TTL:
            return matcher

    enabled_raw = _read_raw(ENABLED_KEY)
    enabled = True if enabled_raw is None or enabled_raw == "" \
        else str(enabled_raw).strip().lower() in ("1", "true", "yes")
    matcher = HazardMatcher(
        enabled=enabled,
        watch=_parse_terms(_read_raw(WATCH_KEY), DEFAULT_WATCH),
        ignore=_parse_terms(_read_raw(IGNORE_KEY), DEFAULT_IGNORE),
    )

    with _lock:
        _cached = (matcher, now)
    return matcher


def invalidate() -> None:
    """Drop the cache so the next read picks up new settings immediately."""
    global _cached
    with _lock:
        _cached = (None, 0.0)


def flags_for(*, caption: str = "", names: Sequence[str] = (),
              access_status: str = "") -> list[dict]:
    """Convenience wrapper for one-off callers (a single row, a script)."""
    return current_matcher().flags_for(
        caption=caption, names=names, access_status=access_status,
    )


# ── Settings read/write, for the API layer ───────────────────────────────────

def get_settings() -> dict:
    """Current configuration plus the built-in defaults, for the settings UI."""
    m = current_matcher()
    return {
        "enabled":         m.enabled,
        "watch":           list(m.watch),
        "ignore":          list(m.ignore),
        "default_watch":   list(DEFAULT_WATCH),
        "default_ignore":  list(DEFAULT_IGNORE),
        "labels":          {t: label_for(t) for t in m.watch},
        "max_terms":       MAX_TERMS,
        "max_term_chars":  MAX_TERM_CHARS,
    }


def set_settings(*, enabled: bool | None = None,
                 watch: Iterable | None = None,
                 ignore: Iterable | None = None) -> dict:
    """Persist any subset of the settings and invalidate the cache.

    Terms are normalized HERE as well as in the browser: a term stored with
    stray casing or whitespace would never match and would look like a broken
    feature rather than a typo.
    """
    import database
    if enabled is not None:
        database.set_setting(ENABLED_KEY, "1" if enabled else "0")
    if watch is not None:
        database.set_setting(WATCH_KEY, json.dumps(list(normalize_terms(watch))))
    if ignore is not None:
        database.set_setting(IGNORE_KEY, json.dumps(list(normalize_terms(ignore))))
    invalidate()

    # ! MANDATORY, NOT AN OPTIMIZATION. Chips are still derived on read, but the
    #   "flagged only" FILTER reads a materialized column (clips.hazard_flags,
    #   see docs/hazard-flagging.md phase 2) because a derived value cannot
    #   appear in a SQL WHERE. Skip this recompute and the column keeps
    #   answering with the PREVIOUS watch list: the filter and the chips
    #   rendered on the same page start disagreeing, and removing a term stops
    #   un-flagging old clips. Pure text over the existing captions - no model
    #   call, no GPU - which is what keeps "edit the list, re-flag the whole
    #   retention window instantly" true after materializing it.
    #
    #   `invalidate()` must come FIRST: the recompute reads the matcher back
    #   through current_matcher(), and a stale cache would rewrite every row
    #   with the settings that were just replaced.
    try:
        database.recompute_hazard_flags()
    except Exception as exc:
        # Settings are already saved; a failed recompute leaves the filter stale
        # but the chips correct. Say so loudly rather than failing the request.
        print(f"[Hazard] flag recompute failed: {type(exc).__name__}: {exc}")
    return get_settings()
