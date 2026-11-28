from __future__ import annotations
"""Shutter open/closed state detection.

Deliberately model-free: the camera and the container are both static, so the
shutter's LOCATION is known at configuration time and only its STATE has to be
decided per tick. See docs/shutter-monitoring.md.
"""

from shutter_detection.classify import (
    RoiFeatures,
    ShutterReference,
    STATE_CLOSED,
    STATE_OPEN,
    STATE_UNCLEAR,
    STATE_UNKNOWN,
    Verdict,
    classify,
    extract_features,
    warp_quad,
)
from shutter_detection.confirm import ShutterConfirmer, StateChange

__all__ = [
    "RoiFeatures",
    "ShutterReference",
    "STATE_CLOSED",
    "STATE_OPEN",
    "STATE_UNCLEAR",
    "STATE_UNKNOWN",
    "Verdict",
    "classify",
    "extract_features",
    "warp_quad",
    "ShutterConfirmer",
    "StateChange",
]
