from __future__ import annotations
"""
lifter_detection — the vision half of the lifter (forklift) zone-
authorization pipeline (QR decode + tag-number detector/OCR/temporal
aggregation + zone-aware authorization). Mirrors plate_detection/'s split
of "pixels and models here, pure string logic in normalize.py" exactly.

See CLAUDE.md "Lifter zone authorization" for the full pipeline, the
fail-closed zone rule, and the tag-OCR channel's uncalibrated-accuracy
caveat.
"""

from .normalize import QR_PAYLOAD_PREFIX, normalize_lifter_tag, qr_payload_for
from .config import (
    LIFTER_CONF_THRESHOLD,
    LIFTER_TAG_INPUT_SIZE,
    LIFTER_MIN_BOX_PX,
    LIFTER_OCR_MIN_CONF,
    LIFTER_MIN_CONSISTENT_FRAMES,
    LIFTER_AGGREGATE_MIN_AGREEMENT,
    LIFTER_TRACK_IOU,
    LIFTER_TRACK_TTL,
    LIFTER_EVENT_COOLDOWN_SECS,
    LIFTER_INFER_INTERVAL,
    LIFTER_CARD_DECAY_SECS,
)
from .qr import QrReader, QrReading, get_qr_reader
from .detect import (
    LifterTagDetection,
    LifterTagDetector,
    NullLifterTagDetector,
    create_lifter_tag_detector,
    lifter_tag_detector_ready,
    lifter_tag_weights_path,
)
from .aggregate import LifterTagReading, LifterAggregator
from .authorize import LifterDecision, LifterAuthorization, LifterAuthorizer

__all__ = [
    "QR_PAYLOAD_PREFIX",
    "normalize_lifter_tag",
    "qr_payload_for",
    "LIFTER_CONF_THRESHOLD",
    "LIFTER_TAG_INPUT_SIZE",
    "LIFTER_MIN_BOX_PX",
    "LIFTER_OCR_MIN_CONF",
    "LIFTER_MIN_CONSISTENT_FRAMES",
    "LIFTER_AGGREGATE_MIN_AGREEMENT",
    "LIFTER_TRACK_IOU",
    "LIFTER_TRACK_TTL",
    "LIFTER_EVENT_COOLDOWN_SECS",
    "LIFTER_INFER_INTERVAL",
    "LIFTER_CARD_DECAY_SECS",
    "QrReader",
    "QrReading",
    "get_qr_reader",
    "LifterTagDetection",
    "LifterTagDetector",
    "NullLifterTagDetector",
    "create_lifter_tag_detector",
    "lifter_tag_detector_ready",
    "lifter_tag_weights_path",
    "LifterTagReading",
    "LifterAggregator",
    "LifterDecision",
    "LifterAuthorization",
    "LifterAuthorizer",
]
