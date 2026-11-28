"""Structured one-line JSON logs for the door backend.

Keeps every field ASCII-safe for Windows consoles (cp1252 pipes). Prefer this
over bare ``print()`` for anything an operator or log aggregator will grep.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value.encode("ascii", "replace").decode("ascii")
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return str(value).encode("ascii", "replace").decode("ascii")


def _emit(level: str, message: str, **context: Any) -> None:
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": level,
        "message": _safe(message),
    }
    for key, value in context.items():
        if value is not None:
            payload[key] = _safe(value)
    line = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    stream = sys.stderr if level in ("error", "warn") else sys.stdout
    print(line, file=stream, flush=True)


def info(message: str, **context: Any) -> None:
    _emit("info", message, **context)


def warn(message: str, **context: Any) -> None:
    _emit("warn", message, **context)


def error(message: str, **context: Any) -> None:
    _emit("error", message, **context)


def debug(message: str, **context: Any) -> None:
    import os
    if os.environ.get("VISION_DEBUG_LOG", "0").lower() in ("1", "true", "yes"):
        _emit("debug", message, **context)
