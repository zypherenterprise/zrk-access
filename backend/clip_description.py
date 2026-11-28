"""
ZRK Access - clip descriptions (Phase 0: templates, no model)

Turns the facts a clip ALREADY carries - who was recognized, how the door
responded, which gate - into one operator-readable sentence. No inference, no
network, no extra CPU beyond a few string joins per row.

Three design choices worth keeping:

* **Derived, never stored.** The text is computed on read from the same
  aggregates `database.list_clips()` already produces, so it can never go stale
  when access_logs rows land in (or are pruned from) a clip's window, and
  adding it needed no migration and no backfill.
* **Clip-level, not row-level.** A clip is one camera activity window and every
  access_logs row inside it shares the clip id, so a single sentence describes
  the whole event - the same granularity a vision-model caption would use. A
  10-person wave gets one description, not ten, matching how ClipRecorder
  already collapses that wave into one video.
* **Only what the pipeline established.** Never clothing, intent, or direction
  of travel: the face pipeline does not observe any of that, and a description
  that guesses is worse than none on a record an operator audits.

A VLM appearance caption now sits ALONGSIDE this text rather than replacing it
(`clips.caption`, backend/caption_worker.py). The two are composed, never
merged: this sentence asserts what the pipeline established and always renders;
the caption only describes what a model saw, may be absent, and is marked as
machine-generated in the UI. A model that hallucinated "two people entered"
onto a record that gates a physical door would damage the log's credibility far
more than a missing caption ever could - so the facts must stay separable.
"""
from __future__ import annotations

from typing import Sequence

# Fire/smoke events share access_logs with door events and log under the names
# "Fire"/"Smoke" (backend/main.py::_record_fire_event). They are people in
# neither the roster nor the sentence.
_HAZARD_NAMES = ("fire", "smoke")

# Every stranger logs under this one display name, so SELECT DISTINCT collapses
# all of them in a window into a single entry - see describe_clip's docstring.
_UNKNOWN_NAME = "Unknown"

# Past this many recognized people the list stops being scannable at a glance.
_MAX_LISTED_NAMES = 3


def _pretty(name: str) -> str:
    """`john_doe` -> `John Doe`.

    Mirrors ClipsView.tsx::titleName so a card's title and its description
    spell the same person the same way. Uppercasing only the first letter
    (rather than `str.title()`) preserves "McDonald" instead of "Mcdonald".
    """
    return " ".join(w[:1].upper() + w[1:] for w in name.replace("_", " ").split())


def _join(items: Sequence[str]) -> str:
    """English list, truncated once it stops being readable."""
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) > _MAX_LISTED_NAMES:
        others = len(items) - _MAX_LISTED_NAMES
        return (f"{', '.join(items[:_MAX_LISTED_NAMES])} "
                f"and {others} other{'' if others == 1 else 's'}")
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _where(gate_label: str, camera_name: str) -> str:
    """Prefer the gate label - it is what an operator calls the place - and
    fall back to the camera only when the gate is unset."""
    gate = (gate_label or "").strip()
    if gate:
        return f" at {gate}"
    cam = (camera_name or "").strip()
    if cam:
        return f" on {cam}"
    return ""


def describe_clip(
    *,
    names: Sequence[str],
    authorized_count: int = 0,
    unauthorized_count: int = 0,
    missing_count: int = 0,
    gate_label: str = "",
    camera_name: str = "",
) -> str:
    """One or two sentences summarising a clip's activity window.

    `names` is the DISTINCT set of access_logs.name values for the clip, so it
    counts recognized identities accurately but collapses every stranger into a
    single "Unknown" - which is why unknown volume is taken from
    `missing_count` instead.
    """
    hazards: list[str] = []
    known:   list[str] = []
    for raw in names:
        n = (raw or "").strip()
        if not n:
            continue
        if n.lower() in _HAZARD_NAMES:
            # Lowercase: "fire" is a common noun here, not a name. The hazard
            # clause always leads, so sentence-casing restores its capital.
            hazards.append(n.lower())
        elif n != _UNKNOWN_NAME:
            known.append(_pretty(n))
    hazards = sorted(set(hazards))
    known   = sorted(set(known), key=str.lower)

    clauses: list[str] = []

    # The location rides on the leading clause only; anything after it is a
    # follow-up sentence about the same window and the same place. Both helpers
    # read `clauses`, so they must be called while building each f-string -
    # before that clause is appended.
    def place() -> str:
        return _where(gate_label, camera_name) if not clauses else ""

    def also() -> str:
        return "" if not clauses else "also "

    # Hazards lead: they outrank any door event in the same window.
    if hazards:
        clauses.append(f"{_join(hazards)} detected{place()}")

    if known:
        who  = _join(known)
        verb = "was" if len(known) == 1 else "were"
        if unauthorized_count and authorized_count:
            clauses.append(f"{who} {verb} seen{place()}, with "
                           f"{_plural(unauthorized_count, 'zone violation')}")
        elif unauthorized_count:
            clauses.append(f"{who} {verb} refused entry{place()} "
                           f"- not cleared for this zone")
        else:
            clauses.append(f"{who} {verb} granted access{place()}")

    # missing_count counts unknown *detections*, not distinct strangers: the
    # position tracker can log one fast walker more than once (CLAUDE.md,
    # "Access logging / dedup"), so only the single-row case can honestly be
    # called one person.
    if missing_count == 1:
        clauses.append(f"an unrecognized person was {also()}seen{place()}")
    elif missing_count > 1:
        clauses.append(f"{missing_count} unrecognized detections were "
                       f"{also()}recorded{place()}")

    # A clip with no loggable detections still exists - the recorder opened on
    # something. Say that rather than returning an empty cell.
    if not clauses:
        clauses.append(f"motion recorded{place()}")

    return ". ".join(c[:1].upper() + c[1:] for c in clauses) + "."
