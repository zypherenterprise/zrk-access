from __future__ import annotations
"""
Shutter monitor - the always-on thread that watches container shutters
===============================================================================

! THIS IS NOT A vision_mode. It runs continuously, in face mode AND fire mode.

  `vision_mode` is face|fire and MUTUALLY EXCLUSIVE because both are expensive
  detectors competing for a detector slot. Adding MODE_SHUTTER as a
  third value is the obvious move and it is wrong: a facility that watches its
  container shutters still needs face recognition to let people in, so making
  this a mode would mean turning it on turns the door controller off. It is
  orthogonal to both and cheap enough to run alongside either.

! IT MUST NEVER TAKE ANY OF THE MODEL LOCKS (FACE_MODEL_LOCK /
  YOLO_MODEL_LOCK / OCR_MODEL_LOCK in backend/main.py). Those serialise ONNX /
  FaceDetectorYN / PaddleOCR session state, which is not thread-safe. Nothing
  here touches a model or a shared session - it is pure numpy/OpenCV on an
  independent crop, on the CPU, and it stays that way after the GPU migration.
  Taking a model lock for a 128x128 correlation would stall every camera for no
  reason. The next person to read this will reflexively want to add it; don't.

WHY ONE THREAD RATHER THAN A TICK INSIDE CameraWorker._inference_loop:
  * that loop opens with a mode gate, so living inside it means threading the
    call correctly past that gate in BOTH branches and keeping it correct
    forever - whereas a separate thread is simply never subject to the mode
    question, which is what "always on" means;
  * it cannot be starved by, or accidentally entangled with, the face path;
  * one thread covers every camera (~1 ms per ROI at ~1 Hz, so a site with 20
    shutters spends well under 1% of one core);
  * it survives CameraWorker restarts, which happen whenever cameras change.

Talks to backend/main.py only through `ShutterHooks` (frames, clips, snapshots)
so this module never imports main - the same shape as enrollment_backup's
`reload_fn`.

Nothing here may print a shutter name unescaped: operators name their own
containers and CLAUDE.md records UnicodeEncodeError on Windows when stdout is a
redirected pipe. Log ids and numbers.
"""

import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

import database
from shutter_detection.classify import (
    STATE_CLOSED,
    STATE_OPEN,
    STATE_UNCLEAR,
    STATE_UNKNOWN,
    ShutterReference,
    Verdict,
    classify,
    extract_features,
    warp_quad,
)
from shutter_detection.confirm import ShutterConfirmer

# ── Tunables ─────────────────────────────────────────────────────────────────

#: Seconds between passes. Shutters move over seconds and the dwell threshold is
#: in minutes, so 1 Hz is already ~300x finer than a 5-minute alert needs.
TICK_SECS = float(os.getenv("VISION_SHUTTER_TICK", "1.0"))

#: Fallback when a shutter has no per-shutter override and the setting is unset.
DEFAULT_OPEN_ALERT_SECS = int(os.getenv("VISION_SHUTTER_OPEN_ALERT_SECS", "300"))
#: Continuous unreadable view before it is reported as needing attention.
DEFAULT_UNCLEAR_ALERT_SECS = int(os.getenv("VISION_SHUTTER_UNCLEAR_ALERT_SECS", "600"))
#: A camera producing no frames for this long counts as unreadable too.
CAMERA_STALE_SECS = float(os.getenv("VISION_SHUTTER_CAMERA_STALE", "30"))

SETTING_OPEN_ALERT = "shutter_open_alert_secs"
SETTING_UNCLEAR_ALERT = "shutter_unclear_alert_secs"
SETTINGS_CACHE_TTL = 2.0     # same pattern and rationale as vision_mode.py

REFS_DIR = Path(__file__).resolve().parent / "shutter_refs"

# access_logs statuses. Kept OUT of database.ACCESS_STATUSES on purpose - see
# the comment there; that omission is what keeps "Shutter" from appearing as an
# employee in get_person_summaries.
STATUS_OPENED = "shutter_open"
STATUS_CLOSED = "shutter_closed"


# ── Settings (2s cache) ──────────────────────────────────────────────────────

_settings_lock = threading.Lock()
_settings_cached: tuple[dict, float] = ({}, 0.0)


def _int_setting(key: str, fallback: int) -> int:
    try:
        raw = (database.get_setting(key) or "").strip()
        return max(0, int(raw)) if raw else fallback
    except (ValueError, TypeError, Exception):
        return fallback


def get_settings(force: bool = False) -> dict:
    """Alert thresholds, cached. A tick must not hit SQLite every second for a
    value an operator changes maybe twice a year."""
    global _settings_cached
    now = time.time()
    with _settings_lock:
        cached, read_at = _settings_cached
        if not force and cached and (now - read_at) < SETTINGS_CACHE_TTL:
            return cached

    settings = {
        "open_alert_secs": _int_setting(SETTING_OPEN_ALERT, DEFAULT_OPEN_ALERT_SECS),
        "unclear_alert_secs": _int_setting(
            SETTING_UNCLEAR_ALERT, DEFAULT_UNCLEAR_ALERT_SECS
        ),
    }
    with _settings_lock:
        _settings_cached = (settings, now)
    return settings


def set_settings(
    open_alert_secs: Optional[int] = None,
    unclear_alert_secs: Optional[int] = None,
) -> dict:
    if open_alert_secs is not None:
        database.set_setting(SETTING_OPEN_ALERT, str(max(10, int(open_alert_secs))))
    if unclear_alert_secs is not None:
        database.set_setting(
            SETTING_UNCLEAR_ALERT, str(max(30, int(unclear_alert_secs)))
        )
    return get_settings(force=True)


# ── Reference store (files, like faces/) ─────────────────────────────────────

_refs_lock = threading.Lock()
_refs_cache: dict[int, list[ShutterReference]] = {}


def _shutter_dir(shutter_id: int) -> Path:
    return REFS_DIR / str(int(shutter_id))


def invalidate_references(shutter_id: int) -> None:
    with _refs_lock:
        _refs_cache.pop(int(shutter_id), None)


def load_references(shutter_id: int) -> list[ShutterReference]:
    """Read this shutter's calibration crops, computing features on load.

    The JPEG is the single source of truth: features are derived from it rather
    than read from the sidecar, so a stored scalar can never drift out of step
    with the image it claims to describe. Cached because a tick would otherwise
    re-decode every reference every second.
    """
    sid = int(shutter_id)
    with _refs_lock:
        hit = _refs_cache.get(sid)
    if hit is not None:
        return hit

    refs: list[ShutterReference] = []
    folder = _shutter_dir(sid)
    if folder.is_dir():
        for path in sorted(folder.glob("*.jpg")):
            label = STATE_OPEN if path.name.startswith("open_") else (
                STATE_CLOSED if path.name.startswith("closed_") else ""
            )
            if not label:
                continue
            try:
                img = cv2.imread(str(path))
                feats = extract_features(img)
                if feats is not None:
                    refs.append(ShutterReference(label, path.stem, feats))
            except Exception as exc:
                print(f"[Shutter] reference {path.name} unreadable: {exc}")

    with _refs_lock:
        _refs_cache[sid] = refs
    return refs


def reference_summary(shutter_id: int) -> dict:
    refs = load_references(shutter_id)
    return {
        "open": sum(1 for r in refs if r.label == STATE_OPEN),
        "closed": sum(1 for r in refs if r.label == STATE_CLOSED),
        "calibrated": any(r.label == STATE_OPEN for r in refs)
        and any(r.label == STATE_CLOSED for r in refs),
        "items": [{"stem": r.stem, "label": r.label} for r in refs],
    }


def save_reference(shutter_id: int, label: str, crop: np.ndarray) -> str:
    """Store one warped calibration crop. Returns its stem."""
    if label not in (STATE_OPEN, STATE_CLOSED):
        raise ValueError("label must be 'open' or 'closed'")
    folder = _shutter_dir(shutter_id)
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{label}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    cv2.imwrite(str(folder / f"{stem}.jpg"), crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
    # Sidecar is audit metadata only - never read back for classification.
    (folder / f"{stem}.json").write_text(
        json.dumps(
            {
                "label": label,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "crop_w": int(crop.shape[1]),
                "crop_h": int(crop.shape[0]),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    invalidate_references(shutter_id)
    return stem


def delete_reference(shutter_id: int, stem: str) -> bool:
    folder = _shutter_dir(shutter_id)
    # The stem is generated above, never user input, but this is a filesystem
    # path built from an API argument - reject anything that could traverse.
    if "/" in stem or "\\" in stem or ".." in stem:
        return False
    removed = False
    for suffix in (".jpg", ".json"):
        path = folder / f"{stem}{suffix}"
        if path.is_file():
            path.unlink(missing_ok=True)
            removed = True
    if removed:
        invalidate_references(shutter_id)
    return removed


def delete_all_references(shutter_id: int) -> None:
    folder = _shutter_dir(shutter_id)
    if folder.is_dir():
        for path in folder.iterdir():
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError:
            pass
    invalidate_references(shutter_id)


# ── Hooks into backend/main.py ───────────────────────────────────────────────

@dataclass
class ShutterHooks:
    """Everything the monitor needs from main.py, injected to avoid a cycle.

    frame_for   -> (original full-res BGR frame, gate label, zone name, frame
                   age in seconds); frame is None and age inf when that camera
                   is not producing.
    open_clip   -> clip id for this camera's current activity window, or None.
    save_shot   -> persist a full-frame snapshot, returning its filename.
    """
    frame_for: Callable[[int], tuple[Optional[np.ndarray], str, str, float]]
    open_clip: Callable[[int], Optional[int]]
    save_shot: Callable[[np.ndarray, str], str]


# ── The monitor ──────────────────────────────────────────────────────────────

@dataclass
class _Tracked:
    """Per-shutter runtime state, rebuilt from SQLite on first sight."""
    confirmer: ShutterConfirmer
    quad_key: str = ""                  # detects an ROI edit under us
    last_unclear_alert: float = 0.0
    last_verdict: Optional[Verdict] = None
    last_seen: float = 0.0


class ShutterMonitor(threading.Thread):
    def __init__(self, hooks: ShutterHooks) -> None:
        super().__init__(daemon=True, name="shutter-monitor")
        self.hooks = hooks
        self.running = True
        self._tracked: dict[int, _Tracked] = {}
        self._lock = threading.Lock()

    # -- public ---------------------------------------------------------

    def stop(self) -> None:
        self.running = False

    def live_state(self, shutter_id: int) -> dict:
        """Latest verdict for the calibration UI (diagnostics, not the DB state)."""
        with self._lock:
            tr = self._tracked.get(int(shutter_id))
            if tr is None:
                return {"observed": None, "held_secs": 0.0, "unclear_secs": 0.0}
            return {
                "observed": tr.last_verdict.as_dict() if tr.last_verdict else None,
                "held_secs": round(tr.confirmer.held_for(), 1),
                "unclear_secs": round(tr.confirmer.unclear_for(), 1),
                "confirmed_once": tr.confirmer.confirmed_once,
            }

    def forget(self, shutter_id: int) -> None:
        with self._lock:
            self._tracked.pop(int(shutter_id), None)

    # -- loop -----------------------------------------------------------

    def run(self) -> None:
        print(f"[Shutter] Monitor started - tick {TICK_SECS}s")
        while self.running:
            started = time.time()
            try:
                self._pass(started)
            except Exception as exc:
                # A monitor failure must never take the door controller with it.
                print(f"[Shutter] pass failed: {type(exc).__name__}: {exc}")
            # Sleep the remainder of the tick, in short slices so stop() is
            # responsive during shutdown.
            elapsed = time.time() - started
            remaining = max(0.0, TICK_SECS - elapsed)
            while remaining > 0 and self.running:
                nap = min(0.25, remaining)
                time.sleep(nap)
                remaining -= nap
        print("[Shutter] Monitor stopped")

    def _pass(self, now: float) -> None:
        try:
            shutters = database.get_shutters()
        except Exception as exc:
            print(f"[Shutter] cannot read shutters: {exc}")
            return

        if not shutters:
            # Nothing configured: this is how the feature stays inert on every
            # deployment that never sets one up, which is what makes "always
            # on" safe to ship without a master switch.
            return

        settings = get_settings()
        live_ids = set()

        for shutter in shutters:
            sid = int(shutter["id"])
            live_ids.add(sid)
            if not shutter.get("enabled") or len(shutter.get("quad") or []) != 4:
                continue
            try:
                self._tick_shutter(shutter, settings, now)
            except Exception as exc:
                print(f"[Shutter] id={sid} tick failed: "
                      f"{type(exc).__name__}: {exc}")

        # Drop runtime state for shutters that were deleted.
        with self._lock:
            for gone in [k for k in self._tracked if k not in live_ids]:
                self._tracked.pop(gone, None)

    def _tracked_for(self, shutter: dict) -> _Tracked:
        sid = int(shutter["id"])
        quad_key = json.dumps(shutter.get("quad") or [])
        with self._lock:
            tr = self._tracked.get(sid)
            if tr is not None and tr.quad_key == quad_key:
                return tr

        # First sight, or the operator moved the ROI. Seed from SQLite so a
        # restart resumes the dwell clock instead of resetting it.
        since = _parse_ts(shutter.get("state_since") or "")
        tr = _Tracked(
            confirmer=ShutterConfirmer(
                state=shutter.get("state") or STATE_UNKNOWN,
                state_since=since,
            ),
            quad_key=quad_key,
        )
        with self._lock:
            self._tracked[sid] = tr
        return tr

    def _tick_shutter(self, shutter: dict, settings: dict, now: float) -> None:
        sid = int(shutter["id"])
        camera_id = int(shutter["camera_id"])
        tr = self._tracked_for(shutter)

        frame, gate, zone, age = self.hooks.frame_for(camera_id)

        if frame is None or age > CAMERA_STALE_SECS:
            # A camera going offline is NOT a shutter closing. There is no
            # evidence either way, so hold the state and drop any run in
            # progress - but do not let it be silent: an offline camera is a
            # hole in the monitoring, and the same "needs attention" alert
            # covers it as covers an obstructed view.
            tr.confirmer.reset_view()
            self._maybe_unclear_alert(
                shutter, tr, settings, now, gate,
                reason="the camera is not producing frames",
            )
            return

        refs = load_references(sid)
        crop = warp_quad(frame, shutter["quad"])
        verdict = classify(extract_features(crop), refs)
        tr.last_verdict = verdict
        tr.last_seen = now

        change = tr.confirmer.update(verdict.state, now)

        if verdict.state == STATE_UNCLEAR:
            self._maybe_unclear_alert(
                shutter, tr, settings, now, gate,
                reason="the view does not match either calibration reference",
            )
        if change is not None:
            self._record_change(shutter, tr, change, frame, gate, zone, now)

        self._maybe_dwell_alert(shutter, tr, settings, now, gate)

    # -- events ---------------------------------------------------------

    def _record_change(self, shutter, tr, change, frame, gate, zone, now) -> None:
        """Persist a confirmed transition and write it to the shared timeline."""
        sid = int(shutter["id"])
        name = shutter.get("name") or f"Shutter {sid}"
        opened = change.current == STATE_OPEN

        # Persist first: the dwell clock must survive a crash on the next line.
        # Clearing last_alert_at on every transition is what re-arms escalation
        # for the next opening.
        database.set_shutter_state(
            sid, change.current, _iso(change.at), last_alert_at=""
        )
        # The live feed reads the confirmed state through a 2s cache; flip the
        # drawn label with the transition rather than up to a tick later.
        invalidate_overlays()

        # ! ESTABLISHING a state is not an EVENT. The first confirmed reading
        #   after a boot (or after the ROI was redrawn) transitions from
        #   STATE_UNKNOWN, and nothing actually happened at the shutter - we
        #   simply looked for the first time. Recording it would put a phantom
        #   "closed after 0s" row and a clip into access_logs on every single
        #   restart, on every shutter, which on a watchdog-managed host is a
        #   steady drip of fabricated events and wasted clip encodes.
        #   The state is persisted above either way; only the event is skipped.
        if change.previous == STATE_UNKNOWN:
            print(f"[Shutter] id={sid} initial state {change.current}")
            return

        snapshot = ""
        try:
            snapshot = self.hooks.save_shot(frame, "shutter")
        except Exception as exc:
            print(f"[Shutter] id={sid} snapshot failed: {exc}")

        # A clip is the whole reason these rows live in access_logs: the admin
        # wants to see what actually happened when the shutter went up.
        clip_id = None
        try:
            clip_id = self.hooks.open_clip(int(shutter["camera_id"]))
        except Exception as exc:
            print(f"[Shutter] id={sid} clip failed: {exc}")

        if opened:
            display = f"{name} opened"
        else:
            display = f"{name} closed after {_human_duration(change.duration)}"

        try:
            database.log_access_event(
                name=display,
                authorized=False,
                confidence=round(max(0.0, 1.0 - min(verdict_distance(tr), 1.0)), 4),
                gate=gate,
                access_status=STATUS_OPENED if opened else STATUS_CLOSED,
                face_image=snapshot,
                camera_id=int(shutter["camera_id"]),
                zone_name=zone or "",
                # Groups every event for this shutter without ever colliding
                # with an employee key. Excluded from person analytics anyway
                # by _ACCESS_ONLY_SQL, this is belt and braces.
                employee_key=f"shutter:{sid}",
                clip_id=clip_id,
            )
        except Exception as exc:
            print(f"[Shutter] id={sid} log failed: {exc}")

        print(f"[Shutter] id={sid} {change.previous} -> {change.current}"
              f" (held {change.duration:.0f}s)")

    def _maybe_dwell_alert(self, shutter, tr, settings, now, gate) -> None:
        """Alert once the shutter has been open past its threshold, then escalate."""
        if tr.confirmer.state != STATE_OPEN:
            return
        # A state reloaded from SQLite is a claim about a frame nobody has
        # looked at since the process died. Keep the clock, but wait for one
        # fresh agreeing read before alerting - otherwise a restart during an
        # after-hours outage fires a burst of alerts for shutters already shut.
        if not tr.confirmer.confirmed_once:
            return

        threshold = int(shutter.get("open_threshold_secs") or 0) or int(
            settings["open_alert_secs"]
        )
        held = tr.confirmer.held_for(now)
        if held < threshold:
            return

        last = _parse_ts(shutter.get("last_alert_at") or "")
        # Escalate on the same cadence as the threshold: one alert then silence
        # makes an ignored alert indistinguishable from a resolved one.
        if last and (now - last) < threshold:
            return

        sid = int(shutter["id"])
        name = shutter.get("name") or f"Shutter {sid}"
        database.set_shutter_state(
            sid, tr.confirmer.state, _iso(tr.confirmer.state_since),
            last_alert_at=_iso(now),
        )
        shutter["last_alert_at"] = _iso(now)
        try:
            database.create_alert(
                type="shutter_open",
                severity="high",
                description=f"{name} has been open for {_human_duration(held)}.",
                gate=gate,
            )
        except Exception as exc:
            print(f"[Shutter] id={sid} alert failed: {exc}")
        print(f"[Shutter] id={sid} open {held:.0f}s - alert raised")

    def _maybe_unclear_alert(self, shutter, tr, settings, now, gate, reason) -> None:
        """Report a shutter that cannot be read at all.

        Without this, a bumped camera or a lorry parked across the ROI leaves
        the feature monitoring nothing while looking perfectly healthy - the
        failure mode CLAUDE.md records for fire mode.
        """
        threshold = int(settings["unclear_alert_secs"])
        if tr.confirmer.unclear_for(now) < threshold:
            # An offline camera has no unclear-clock of its own; drive it off
            # the last successful observation instead.
            if tr.last_seen and (now - tr.last_seen) < threshold:
                return
            if not tr.last_seen:
                return

        if tr.last_unclear_alert and (now - tr.last_unclear_alert) < threshold:
            return
        tr.last_unclear_alert = now

        sid = int(shutter["id"])
        name = shutter.get("name") or f"Shutter {sid}"
        try:
            database.create_alert(
                type="shutter_unreadable",
                severity="medium",
                description=(
                    f"{name} cannot be read - {reason}. "
                    f"Check the camera view, or recapture its references."
                ),
                gate=gate,
            )
        except Exception as exc:
            print(f"[Shutter] id={sid} unreadable alert failed: {exc}")
        print(f"[Shutter] id={sid} unreadable - alert raised")


# ── live-stream overlay ──────────────────────────────────────────────────────
#
# The MJPEG encoder draws a labelled polygon per configured shutter, the same
# way it draws a box per face. It runs at STREAM_TARGET_FPS per camera, so it
# must NOT read SQLite per frame - hence the same 2s cache as get_settings().
# It also must not reach into ShutterMonitor's internals: the confirmed state is
# already persisted by _record_change, so the DB row is the authority here and
# the overlay keeps working even before the monitor's first tick (or with the
# monitor thread dead).

_OVERLAY_CACHE_TTL = 2.0
_overlay_lock = threading.Lock()
_overlay_cache: tuple[dict[int, list[dict]], float] = ({}, 0.0)


def _overlay_label(shutter: dict) -> str:
    """ASCII-only display name for cv2.putText.

    Operators name their own containers; the Hershey fonts OpenCV draws with
    cover ASCII only, so a non-ASCII name would render as a row of boxes. Drop
    what cannot be drawn and fall back to the id rather than an empty label.
    """
    raw = (shutter.get("name") or "").encode("ascii", "ignore").decode("ascii").strip()
    return raw or f"Shutter {int(shutter['id'])}"


def overlays_by_camera(force: bool = False) -> dict[int, list[dict]]:
    """Every enabled shutter's ROI + confirmed state, keyed by camera id."""
    global _overlay_cache
    now = time.time()
    with _overlay_lock:
        cached, read_at = _overlay_cache
        if not force and (now - read_at) < _OVERLAY_CACHE_TTL:
            return cached

    by_camera: dict[int, list[dict]] = {}
    try:
        shutters = database.get_shutters()
    except Exception:
        # A DB hiccup must never break the video stream - serve the last good
        # map (empty on the very first call) and try again next window.
        with _overlay_lock:
            last = _overlay_cache[0]
            _overlay_cache = (last, now)
        return last

    for shutter in shutters:
        quad = shutter.get("quad") or []
        if not shutter.get("enabled") or len(quad) != 4:
            continue
        by_camera.setdefault(int(shutter["camera_id"]), []).append(
            {
                "id": int(shutter["id"]),
                "label": _overlay_label(shutter),
                "quad": quad,
                "state": shutter.get("state") or STATE_UNKNOWN,
            }
        )

    with _overlay_lock:
        _overlay_cache = (by_camera, now)
    return by_camera


def overlays_for_camera(camera_id: int) -> list[dict]:
    """The overlay list for one camera (what _StreamEncoder calls per frame)."""
    try:
        return overlays_by_camera().get(int(camera_id), [])
    except Exception:
        return []


def invalidate_overlays() -> None:
    """Force the next overlay read to re-query — call after a shutter write so
    a redrawn ROI or a toggled `enabled` shows up on the feed immediately."""
    global _overlay_cache
    with _overlay_lock:
        _overlay_cache = ({}, 0.0)


# ── helpers ──────────────────────────────────────────────────────────────────

def verdict_distance(tr: _Tracked) -> float:
    """Best distance from the last verdict, for a rough confidence figure."""
    v = tr.last_verdict
    if v is None:
        return 1.0
    best = min(v.d_open, v.d_closed)
    return best if np.isfinite(best) else 1.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(value: str) -> float:
    if not value:
        return 0.0
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _human_duration(secs: float) -> str:
    secs = int(max(0, secs))
    if secs < 60:
        return f"{secs}s"
    mins, s = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m" if s == 0 else f"{mins}m {s}s"
    hours, m = divmod(mins, 60)
    return f"{hours}h" if m == 0 else f"{hours}h {m}m"


# ── module-level singleton, started from lifespan() ──────────────────────────

_monitor: Optional[ShutterMonitor] = None


def start(hooks: ShutterHooks) -> ShutterMonitor:
    global _monitor
    if _monitor is not None and _monitor.is_alive():
        return _monitor
    _monitor = ShutterMonitor(hooks)
    _monitor.start()
    return _monitor


def stop() -> None:
    global _monitor
    if _monitor is not None:
        _monitor.stop()
        _monitor = None


def current() -> Optional[ShutterMonitor]:
    return _monitor
