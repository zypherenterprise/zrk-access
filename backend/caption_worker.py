"""
ZRK Access - clip caption worker (queue, retries, sweep, DB)
===============================================================================

Turns a finalized clip's poster frame into one appearance sentence via a local
VLM (backend/vlm_client.py) and stores it on the clip row.

WHERE THE WORK COMES FROM. Two paths, and the second is what makes the first
safe to be best-effort:

  * ClipRecorder._finalize() -> enqueue(clip_id), non-blocking. Fast path.
  * A periodic sweep of (status='ready' AND caption_status='pending'). This
    catches restarts, queue overflow, a crash mid-caption, and every clip
    recorded while Ollama happened to be down.

Because the sweep exists, enqueue() is allowed to silently drop on a full
queue. That matters: a blocking put would propagate back through _finalize into
the capture loop, which is the one thing that must never happen on a system
that gates a door.

WHY ONE THREAD. Concurrent requests to one small model on one GPU add
contention, not throughput, at this volume (a few hundred single-image requests
per day). The manual re-caption endpoint shares the same `_infer_lock`, so this
process never has two inferences in flight regardless of how it was triggered.

IT NEVER TOUCHES INFERENCE_LOCK. It has no reason to: the work is on the GPU in
another process and the face pipeline is on the CPU in this one. They are
genuinely disjoint, which is the entire point of running the model
out-of-process. Do not "helpfully" serialize this against recognition.

FAILS SOFT AT EVERY LAYER. Disabled, model missing, Ollama down, GPU absent,
queue full, timeout, malformed reply - every one of these results in no
caption, never an error surfaced to an operator and never a stall in the
capture or inference loops. A clip with no caption is a normal, expected state;
the factual description (backend/clip_description.py) always renders.
"""
from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path

import database
from vlm_client import CaptionResult, VlmClient

# ── Configuration ────────────────────────────────────────────────────────────

# ── The master switch lives in the DATABASE, not the environment ─────────────
#
# Settings > AI Descriptions owns it (`system_settings.caption_enabled`), the
# same way `vision_mode` owns face-vs-fire. An env var cannot be the switch
# here: turning captioning on is only safe once Ollama is actually reachable
# AND the model is pulled, and neither is knowable at import time. The UI
# checks both, reports whether the model landed on the GPU or the CPU, and only
# then lets the toggle be flipped - and a toggle that needs a container restart
# and a file edit to reach is not a toggle.
#
# VISION_CAPTION_ENABLED still exists, but ONLY as the first-run seed for a
# database that has never had the setting written. Once an operator has touched
# the toggle, the stored value wins and the env var is ignored.
SETTING_KEY = "caption_enabled"
CAPTION_ENABLED_DEFAULT = os.getenv("VISION_CAPTION_ENABLED", "0").strip().lower() in ("1", "true", "yes")
# Read on the worker loop and on every clip finalize, so it is cached for the
# same reason vision_mode is: a value that changes twice a month must not cost
# a SQLite round-trip several times a second.
_ENABLED_CACHE_TTL = 2.0
_enabled_cache: tuple[bool, float] | None = None
_enabled_lock = threading.Lock()


def is_enabled(force: bool = False) -> bool:
    """Current master switch, cached. Falls back to the env seed on any error."""
    global _enabled_cache
    now = time.time()
    with _enabled_lock:
        cached = _enabled_cache
        if not force and cached is not None and (now - cached[1]) < _ENABLED_CACHE_TTL:
            return cached[0]
    try:
        raw = database.get_setting(SETTING_KEY)
    except Exception:
        raw = None
    value = CAPTION_ENABLED_DEFAULT if raw is None or raw == "" \
        else str(raw).strip().lower() in ("1", "true", "yes")
    with _enabled_lock:
        _enabled_cache = (value, now)
    return value


def set_enabled(value: bool) -> bool:
    """Persist the switch and invalidate the cache. Returns the stored value."""
    global _enabled_cache
    database.set_setting(SETTING_KEY, "1" if value else "0")
    with _enabled_lock:
        _enabled_cache = (bool(value), time.time())
    return bool(value)
# Overflow drops to the sweep rather than blocking a producer. See module docs.
QUEUE_MAX   = max(1, int(os.getenv("VISION_CAPTION_QUEUE_MAX", "64")))
RETRIES     = max(1, int(os.getenv("VISION_CAPTION_RETRIES", "2")))
SWEEP_SECS  = max(30.0, float(os.getenv("VISION_CAPTION_SWEEP_SECS", "300")))
# One-shot catch-up over the whole retention window on startup. Off by default
# so enabling the feature does not immediately spend GPU time on 14 days of
# history unless that is what you asked for.
BACKFILL    = os.getenv("VISION_CAPTION_BACKFILL", "0").strip().lower() in ("1", "true", "yes")

# Rows claimed per sweep query. A backlog drains batch after batch inside one
# sweep, so this only bounds memory, not throughput.
_SWEEP_BATCH = 50
# Backoff between attempts on a per-clip failure. Short: the retry exists for a
# transient hiccup, not to wait out an outage (that is what `unreachable` and
# the sweep are for).
_RETRY_BACKOFF = 2.0
# After Ollama is found unreachable, stop hammering it. The sweep interval is
# the real recovery cadence; this just stops the queue draining into a wall.
_UNREACHABLE_BACKOFF = 60.0

# Same layout as backend/main.py::CLIPS_DIR. Duplicated deliberately rather
# than imported: scripts/caption_clip.py uses this module and must not drag in
# main.py (which starts camera workers and loads models on import).
CLIPS_DIR = Path(__file__).parent / "captured_faces" / "clips"
# Where _save_access_snapshot() puts the clean, un-annotated full frames that
# are the PREFERRED caption input (see _resolve_image and
# database.clip_snapshot_image).
CAPTURED_FACES_DIR = Path(__file__).parent / "captured_faces"


class _Unreachable(Exception):
    """The model server is down - a system state, not a per-clip failure."""


class CaptionWorker:
    """One thread, one bounded queue, one periodic sweep."""

    def __init__(self, client: VlmClient | None = None, clips_dir: Path = CLIPS_DIR,
                 enabled: bool | None = None,
                 snapshots_dir: Path = CAPTURED_FACES_DIR) -> None:
        # None = follow the stored setting, re-read on every check so the UI
        # toggle takes effect within seconds and without a restart. A real bool
        # pins it, which is what scripts/caption_clip.py uses to caption on
        # demand while the feature is switched off system-wide.
        self._forced_enabled = enabled
        self.clips_dir   = clips_dir
        self.snapshots_dir = snapshots_dir
        self.client      = client or VlmClient()
        self._queue: queue.Queue[int] = queue.Queue(maxsize=QUEUE_MAX)
        self._thread: threading.Thread | None = None
        self._stop       = threading.Event()
        # Serializes the actual model call across the worker thread and any
        # manual re-caption request. Held during a network call, so it is NOT
        # the lock that protects the counters below.
        self._infer_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._last_sweep = 0.0
        self._unreachable_until = 0.0
        self._stats = {
            "captioned": 0, "failed": 0, "skipped": 0, "dropped": 0, "last_error": "",
            "last_ms": 0,
        }

    @property
    def enabled(self) -> bool:
        return self._forced_enabled if self._forced_enabled is not None else is_enabled()

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the worker thread. Safe to call twice.

        The thread starts even when captioning is switched OFF, and idles: the
        switch now lives in the database and an operator can flip it at any
        moment, so there has to be something running to notice. The idle cost is
        one thread blocked on a 1s queue poll - far cheaper than the alternative
        of making the toggle require a backend restart.
        """
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        # Backfill is the opt-in that reaches back over clips recorded before
        # captioning was in effect. They sit at 'disabled' precisely so the
        # sweep cannot find them by itself, so promoting them is what makes the
        # flag do anything at all - and then sweep immediately rather than
        # waiting a full interval. Without the flag the normal path waits one
        # interval, so a restart during a busy shift does not fire a sweep into
        # a system already handling live enqueues.
        if BACKFILL:
            try:
                promoted = database.promote_disabled_captions()
                print(f"[Caption] Backfill: {promoted} previously-disabled clip(s) queued")
            except Exception as exc:
                print(f"[Caption] Backfill promote failed: {type(exc).__name__}: {exc}")
        self._last_sweep = 0.0 if BACKFILL else time.time()
        self._thread = threading.Thread(
            target=self._run, name="caption-worker", daemon=True,
        )
        self._thread.start()
        cfg = self.client.config()
        state = "ON" if self.enabled else "idle (off in Settings > AI Descriptions)"
        print(f"[Caption] Worker started, {state} - model={cfg['model']!r} "
              f"url={cfg['url']} backfill={int(BACKFILL)}")

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            # Bounded: the loop polls the queue on a 1s timeout, and an
            # in-flight request is capped by VISION_CAPTION_TIMEOUT anyway.
            t.join(timeout=2.0)
        self._thread = None

    # ── Producer API ─────────────────────────────────────────────────────────

    def enqueue(self, clip_id: int) -> None:
        """Best-effort, non-blocking. Never raises, never blocks the caller."""
        if not self.enabled or not clip_id:
            return
        try:
            self._queue.put_nowait(int(clip_id))
        except queue.Full:
            # Not an error: the sweep will find this clip still `pending`.
            with self._state_lock:
                self._stats["dropped"] += 1
        except Exception:
            pass

    def initial_caption_status(self) -> str:
        """What caption_status a clip finalizing right now should be stamped with.

        `disabled` (not `pending`) while the feature is off, so switching it on
        later does not stampede the entire retention window - only clips
        recorded from that point forward are queued, and a deliberate
        VISION_CAPTION_BACKFILL=1 is what reaches back over the old ones.
        """
        return "pending" if self.enabled else "disabled"

    # ── The one unit of work ─────────────────────────────────────────────────

    def caption_clip(self, clip_id: int, force: bool = False) -> dict:
        """Caption one clip synchronously. Never raises.

        Used by the worker thread, by POST /api/clips/{id}/caption (off the
        event loop) and by scripts/caption_clip.py. `force` re-captions a clip
        that is already ready/failed/skipped.

        Raises nothing, but signals an unreachable model server to the worker
        loop via the returned status so the loop can back off instead of
        burning the backlog to `failed`.
        """
        row = database.get_clip(clip_id)
        if row is None:
            return {"clip_id": clip_id, "status": "missing", "detail": "no such clip"}

        current = (row.get("caption_status") or "pending")
        if not force and current in ("ready", "failed", "skipped"):
            return {"clip_id": clip_id, "status": current, "detail": "already resolved"}

        poster = (row.get("poster") or "").strip()
        if not poster or row.get("status") != "ready":
            # Terminal: an empty/error clip has no poster and never will.
            database.set_clip_caption_status(clip_id, "skipped")
            with self._state_lock:
                self._stats["skipped"] += 1
            return {"clip_id": clip_id, "status": "skipped", "detail": "no poster"}

        jpeg, source = self._resolve_image(clip_id, poster)
        if jpeg is None:
            # Media pruned or never written - retrying cannot resurrect it.
            database.set_clip_caption_status(clip_id, "skipped")
            with self._state_lock:
                self._stats["skipped"] += 1
                self._stats["last_error"] = "no readable image for clip"
            return {"clip_id": clip_id, "status": "skipped", "detail": "no readable image"}

        last: CaptionResult | None = None
        for attempt in range(RETRIES):
            with self._infer_lock:
                last = self.client.caption(jpeg)
            if last.ok:
                database.set_clip_caption(
                    clip_id, last.text, last.model, last.elapsed_ms, "ready",
                )
                with self._state_lock:
                    self._stats["captioned"] += 1
                    self._stats["last_ms"] = last.elapsed_ms
                # LENGTH and ms only - never the text (see vlm_client docstring).
                # `source` is worth logging: a run captioning posters instead
                # of snapshots explains a drop in quality on its own.
                print(f"[Caption] clip {clip_id}: {len(last.text)} chars "
                      f"in {last.elapsed_ms} ms from {source}")
                return {"clip_id": clip_id, "status": "ready",
                        "caption": last.text, "caption_ms": last.elapsed_ms,
                        "caption_model": last.model, "source": source}
            if last.unreachable:
                # Leave the row `pending`. The sweep retries when it is back.
                with self._state_lock:
                    self._stats["last_error"] = last.error
                    self._unreachable_until = time.time() + _UNREACHABLE_BACKOFF
                return {"clip_id": clip_id, "status": "pending",
                        "detail": last.error, "unreachable": True}
            if attempt + 1 >= RETRIES:
                break
            if self._stop.wait(_RETRY_BACKOFF):
                # Shutting down mid-retry. Leave the row `pending` - burning it
                # to `failed` would make a restart look like a model problem.
                return {"clip_id": clip_id, "status": "pending", "detail": "stopping"}

        detail = last.error if last else "no attempt made"
        database.set_clip_caption(clip_id, "", self.client.model, 0, "failed")
        with self._state_lock:
            self._stats["failed"] += 1
            self._stats["last_error"] = detail
        print(f"[Caption] clip {clip_id} failed after {RETRIES} attempt(s): {detail}")
        return {"clip_id": clip_id, "status": "failed", "detail": detail}

    def _resolve_image(self, clip_id: int, poster: str) -> tuple[bytes | None, str]:
        """Bytes to caption, and which source they came from.

        CLEAN SNAPSHOT FIRST, poster only as a fallback. The poster is sampled
        from the MJPEG stream, which carries the drawn detection overlay; the
        model reads those rectangles as objects in the scene and its output
        degrades badly (see database.clip_snapshot_image for the measurements).
        The snapshot is the same moment without the annotation.

        The poster fallback still matters: fire/smoke clips and any window
        whose rows carry no snapshot would otherwise never be captioned, and a
        boxed image is worth more than nothing.
        """
        try:
            snap = database.clip_snapshot_image(clip_id)
        except Exception:
            snap = ""
        if snap:
            try:
                return (self.snapshots_dir / snap).read_bytes(), "snapshot"
            except Exception:
                pass    # pruned or mid-write - fall through to the poster
        try:
            return (self.clips_dir / poster).read_bytes(), "poster"
        except Exception:
            return None, ""

    # ── Worker loop ──────────────────────────────────────────────────────────

    def _run(self) -> None:
        while not self._stop.is_set():
            # Switched off: idle without sweeping or draining. Checked every
            # pass rather than at start-up so flipping the toggle in Settings
            # takes effect within a couple of seconds, with no restart.
            if not self.enabled:
                self._stop.wait(1.0)
                continue

            try:
                self._maybe_sweep()
            except Exception as exc:
                print(f"[Caption] sweep error: {type(exc).__name__}: {exc}")

            try:
                clip_id = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            except Exception:
                continue

            if self._cooling_down():
                # Ollama is known-down: leave it `pending` for the sweep rather
                # than spending the queue on calls that will all fail.
                continue
            try:
                self.caption_clip(clip_id)
            except Exception as exc:
                # caption_clip already swallows everything; this is belt and
                # braces so one bad row can never kill the thread.
                print(f"[Caption] clip {clip_id} raised: {type(exc).__name__}: {exc}")

    def _cooling_down(self) -> bool:
        with self._state_lock:
            return time.time() < self._unreachable_until

    def _maybe_sweep(self) -> None:
        now = time.time()
        if (now - self._last_sweep) < SWEEP_SECS:
            return
        self._last_sweep = now
        # A sweep is also the recovery path, so it must be allowed to run even
        # while cooling down - that is precisely when it discovers Ollama is back.
        with self._state_lock:
            self._unreachable_until = 0.0

        total = 0
        # Every outcome except `unreachable` moves a row out of the pending
        # set, so the next query returns the FOLLOWING batch and the loop
        # terminates. `seen` is the backstop: should a row ever come back
        # pending for a reason not caught below, the sweep exits instead of
        # re-captioning it forever at GPU cost.
        seen: set[int] = set()
        while not self._stop.is_set():
            rows = database.clips_awaiting_caption(_SWEEP_BATCH)
            if not rows:
                break
            fresh = [int(r["id"]) for r in rows if int(r["id"]) not in seen]
            if not fresh:
                break
            for clip_id in fresh:
                if self._stop.is_set():
                    return
                seen.add(clip_id)
                result = self.caption_clip(clip_id)
                if result.get("unreachable"):
                    # Stop the whole sweep: every remaining row would fail the
                    # same way, and they must stay `pending`.
                    if total:
                        print(f"[Caption] sweep stopped after {total} - "
                              f"{result.get('detail', 'server unreachable')}")
                    return
                total += 1
        if total:
            print(f"[Caption] sweep captioned/resolved {total} clip(s)")

    # ── Introspection ────────────────────────────────────────────────────────

    def stats(self) -> dict:
        with self._state_lock:
            s = dict(self._stats)
        s["queue_depth"] = self._queue.qsize()
        s["running"] = bool(self._thread is not None and self._thread.is_alive())
        return s

    def status(self) -> dict:
        """Full payload for GET /api/caption/status. Makes 2 short network calls.

        Drives Settings > AI Descriptions, so it has to answer the two questions
        the operator is actually asking before flipping the switch: *is the
        model there* and *will it use the GPU*. It is therefore probed
        unconditionally - including while captioning is switched OFF, which is
        exactly when someone is looking at this screen deciding whether to
        switch it on.
        """
        cfg = self.client.config()
        payload = {"enabled": self.enabled, **cfg, **self.stats()}
        payload["backfill"] = BACKFILL
        payload["sweep_secs"] = SWEEP_SECS
        try:
            payload["pending"] = database.count_clips_awaiting_caption()
        except Exception:
            payload["pending"] = -1

        reachable, detail = self.client.health()
        payload["reachable"] = reachable
        payload["detail"] = detail
        # health() folds "server down" and "model not pulled" into one bool, but
        # they are different jobs for whoever is reading the screen (start a
        # service vs pull a model), so the UI gets them apart.
        payload["service_up"]    = reachable or "not pulled" in detail
        payload["model_present"] = reachable
        payload["runtime"] = self.client.runtime()
        # The gate the UI enforces: no switching this on against a model that
        # is not there, because every clip would just fail and the operator
        # would have no idea why.
        payload["can_enable"] = reachable
        return payload


# ── Module-level singleton (mirrors door_relay's module-function style) ────────

WORKER = CaptionWorker()


def start() -> None:
    WORKER.start()


def stop() -> None:
    WORKER.stop()


def enqueue(clip_id: int) -> None:
    WORKER.enqueue(clip_id)


def initial_caption_status() -> str:
    return WORKER.initial_caption_status()


def caption_clip(clip_id: int, force: bool = False) -> dict:
    return WORKER.caption_clip(clip_id, force)


def stats() -> dict:
    return WORKER.stats()


def status() -> dict:
    return WORKER.status()


def warm() -> tuple[bool, str]:
    """Load the model so placement (GPU vs CPU) becomes reportable."""
    return WORKER.client.warm()
