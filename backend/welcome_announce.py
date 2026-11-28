from __future__ import annotations
"""
Welcome announcement — "Welcome <name>" when an enrolled person is authorized
═══════════════════════════════════════════════════════════════════════════════

The switch lives in Settings > Detection (`system_settings.welcome_announce_enabled`).
Off by default so a pull does not start talking on a live site.

Speech is played by THIS process on the host speakers when that is possible
(Windows SAPI, or espeak on a bare-metal Linux box). That is what a localhost
dashboard test actually hears. The Live Monitor still speaks in the browser
ONLY when the backend has no audio (Docker) — otherwise the kiosk and the
PC would greet the same person twice.

Nothing here runs under INFERENCE_LOCK. enqueue() is a non-blocking put;
a full queue drops the line rather than stalling the door.
"""

import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from backend import database

SETTING_KEY = "welcome_announce_enabled"
CACHE_TTL = 2.0
_DEBOUNCE_SECS = 15.0
_QUEUE_MAX = 2

_lock = threading.Lock()
_cached: tuple[bool | None, float] = (None, 0.0)
_last_spoken: dict[str, float] = {}
_q: queue.Queue[str | None] = queue.Queue(maxsize=_QUEUE_MAX)
_stop = threading.Event()
_thread: threading.Thread | None = None
_host_ok: bool | None = None


def is_enabled(force: bool = False) -> bool:
    """Cached on/off. Fail closed (off) if the settings table is unavailable."""
    global _cached
    now = time.time()
    with _lock:
        value, read_at = _cached
        if not force and value is not None and (now - read_at) < CACHE_TTL:
            return value

    try:
        raw = (database.get_setting(SETTING_KEY) or "").strip().lower()
    except Exception:
        raw = ""
    enabled = raw in ("1", "true", "yes", "on")

    with _lock:
        _cached = (enabled, now)
    return enabled


def set_enabled(enabled: bool) -> bool:
    """Persist the switch and refresh the cache. Returns the stored value."""
    database.set_setting(SETTING_KEY, "1" if enabled else "0")
    global _cached
    with _lock:
        _cached = (bool(enabled), time.time())
    return bool(enabled)


def spoken_name(raw: str) -> str:
    titled = (raw or "").replace("_", " ").title().strip()
    cleaned = re.sub(r"[^A-Za-z0-9 '\-.]", " ", titled)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or cleaned.lower() == "unknown":
        return ""
    return cleaned[:48]


def in_docker() -> bool:
    return Path("/.dockerenv").exists()


def host_can_speak() -> bool:
    """True when this process can reach a real speaker. Cached — PATH/SAPI
    do not change at runtime, and the monitor polls this every tick."""
    global _host_ok
    if _host_ok is not None:
        return _host_ok
    if in_docker():
        _host_ok = False
        return False
    if sys.platform == "win32":
        _host_ok = True
        return True
    _host_ok = bool(
        shutil.which("espeak-ng") or shutil.which("espeak") or shutil.which("spd-say")
    )
    return _host_ok


def enqueue(raw_name: str) -> None:
    """Non-blocking. Safe to call from a CameraWorker after a log debounce."""
    if not is_enabled():
        return
    name = spoken_name(raw_name)
    if not name:
        return
    now = time.time()
    with _lock:
        last = _last_spoken.get(name.lower(), 0.0)
        if (now - last) < _DEBOUNCE_SECS:
            return
        _last_spoken[name.lower()] = now
    try:
        _q.put_nowait(f"Welcome {name}")
    except queue.Full:
        pass


def enqueue_vehicle(plate_display: str) -> None:
    """Non-blocking "Vehicle Entered" companion to enqueue() above (Phase 7 of
    the ANPR pipeline) — same on/off switch, same queue/thread/pinned female
    voice, its own debounce key (prefixed so a person and a vehicle
    announced back-to-back never share, and therefore never falsely reset,
    each other's cooldown window). Callers only enqueue on an AUTHORIZED
    decision — an unauthorized/denied/review vehicle is a silent alert, not
    something to announce out loud."""
    if not is_enabled():
        return
    plate = (plate_display or "").strip()
    if not plate:
        return
    key = f"vehicle:{plate.lower()}"
    now = time.time()
    with _lock:
        last = _last_spoken.get(key, 0.0)
        if (now - last) < _DEBOUNCE_SECS:
            return
        _last_spoken[key] = now
    try:
        _q.put_nowait("Vehicle Entered")
    except queue.Full:
        pass


def enqueue_lifter(display: str) -> None:
    """Non-blocking "Lifter Entered" companion to enqueue_vehicle() above —
    same on/off switch, same queue/thread/pinned female voice, its own
    debounce key (prefixed so a lifter and a person/vehicle announced
    back-to-back never share, and therefore never falsely reset, each
    other's cooldown window). Callers only enqueue on an AUTHORIZED
    decision — a zone-violating/unregistered/disabled lifter is a silent
    alert, not something to announce out loud."""
    if not is_enabled():
        return
    name = (display or "").strip()
    if not name:
        return
    key = f"lifter:{name.lower()}"
    now = time.time()
    with _lock:
        last = _last_spoken.get(key, 0.0)
        if (now - last) < _DEBOUNCE_SECS:
            return
        _last_spoken[key] = now
    try:
        _q.put_nowait("Lifter Entered")
    except queue.Full:
        pass


def speak_test() -> bool:
    """Settings 'Test voice' — ignores the per-name debounce."""
    if not is_enabled():
        return False
    try:
        _q.put_nowait("Welcome")
        return True
    except queue.Full:
        return False


def start() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="welcome-announce", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
    try:
        _q.put_nowait(None)
    except queue.Full:
        pass


def _loop() -> None:
    while not _stop.is_set():
        try:
            text = _q.get(timeout=1.0)
        except queue.Empty:
            continue
        if text is None:
            return
        try:
            _speak(text)
        except Exception as exc:
            print(f"[Welcome] speak failed: {type(exc).__name__}")


def _speak(text: str) -> None:
    # One voice, always female — a mixed male/female roster at a door is
    # confusing ("who's talking?"); a single consistent, clear voice is what
    # was asked for. Preference order per platform: a named voice known to be
    # clear (Windows: Zira; Linux: espeak's own female variant), falling back
    # to a gender hint/flag so this still degrades gracefully on a box that
    # only has one installed voice.
    if sys.platform == "win32":
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "try { $s.SelectVoice('Microsoft Zira Desktop') } "
            "catch { try { $s.SelectVoiceByHints('Female') } catch {} } "
            "$s.Volume = 100; "
            f"$s.Speak({json.dumps(text)})"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            timeout=20,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        return
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if exe:
        # en+f3: espeak's clearest female variant. -a 200 is max amplitude
        # (loud, as asked) — the door announcement must be heard, not subtle.
        subprocess.run(
            [exe, "-v", "en+f3", "-a", "200", "-s", "155", text],
            timeout=20,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    if shutil.which("spd-say"):
        subprocess.run(
            ["spd-say", "-t", "female3", "-V", "100", "-w", text],
            timeout=20,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
