from __future__ import annotations
"""
plate_detection — the vision half of the ANPR pipeline (detector + OCR +
temporal aggregation + authorization). `plate_recognition/` (top-level
package) owns the pure string logic (normalization/format validation); this
package owns everything that touches pixels and models.

See CLAUDE.md "Vehicle authorization (ANPR)" for the full pipeline and the
phase-by-phase build order.
"""

from .config import (
    PLATE_CONF_THRESHOLD,
    PLATE_INPUT_SIZE,
    PLATE_MIN_BOX_PX,
)
from .detect import (
    PlateDetection,
    PlateDetector,
    NullPlateDetector,
    create_plate_detector,
    plate_detector_ready,
    plate_weights_path,
)
from .preprocess import crop_plate, preprocess_plate
from .ocr import OcrReading, PlateOCR, NullPlateOCR, create_plate_ocr
from .aggregate import PlateReading, PlateAggregator
from .authorize import AuthDecision, VehicleAuthorization, VehicleAuthorizer

__all__ = [
    "PLATE_CONF_THRESHOLD",
    "PLATE_INPUT_SIZE",
    "PLATE_MIN_BOX_PX",
    "PlateDetection",
    "PlateDetector",
    "NullPlateDetector",
    "create_plate_detector",
    "plate_detector_ready",
    "plate_weights_path",
    "crop_plate",
    "preprocess_plate",
    "OcrReading",
    "PlateOCR",
    "NullPlateOCR",
    "create_plate_ocr",
    "PlateReading",
    "PlateAggregator",
    "AuthDecision",
    "VehicleAuthorization",
    "VehicleAuthorizer",
]
