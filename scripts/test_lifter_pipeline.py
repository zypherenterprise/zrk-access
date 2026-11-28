"""
Standalone lifter (forklift) detection smoke test — no backend, no camera worker.
===============================================================================

Mirrors scripts/test_plate_pipeline.py's shape exactly, but exercises BOTH
lifter identity channels against a webcam or a single image:

  1. QR  — cv2.QRCodeDetector via lifter_detection.qr.QrReader. Exact or
           nothing; only payloads starting with "VAI-LFT:" are reported.
  2. Tag — the painted-number-card channel: lifter_detection.detect (YOLO,
           falling back to the shared vehicle PlateDetector when no
           dedicated lifter model exists — see that module's docstring)
           -> plate_detection.preprocess (deskew/CLAHE/sharpen, reused
           as-is) -> the shared PlateOCR -> digits-only filter ->
           lifter_detection.normalize.normalize_lifter_tag.

⚠️  The tag channel is UNCALIBRATED out of the box — it reuses the generic
    vehicle plate detector as a zero-VRAM placeholder until a dedicated
    "models/lifter/lifter_tag_detector.{onnx,pt}" is trained (see
    lifter_detection/detect.py and CLAUDE.md "Lifter zone authorization").
    Use this script to see for yourself whether it finds anything useful
    on a real printed tag before trusting it for authorization; treat QR
    as the primary channel until then.

Usage
─────
    # webcam, device 0, live preview window, press 'q' to quit
    python scripts/test_lifter_pipeline.py --webcam 0

    # a single photo
    python scripts/test_lifter_pipeline.py --image path/to/photo.jpg

    # skip the tag-number YOLO+OCR pass entirely (QR only, fast, no model load)
    python scripts/test_lifter_pipeline.py --webcam 0 --qr-only

Every reading is printed (both modes) and drawn on the preview/annotated
image, tagged with which channel produced it, along with the resolved
`tag_normalized` identity so you can compare directly against what
`POST /api/lifters` would register.

If OCR reports "not installed", run `pip install -r requirements.txt` first
(paddleocr/paddlepaddle are optional — see that file's comment on them).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")       # type: ignore[union-attr]
except Exception:
    pass

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "vision"))

import cv2  # noqa: E402

from lifter_detection.qr import get_qr_reader  # noqa: E402
from lifter_detection.detect import create_lifter_tag_detector, lifter_tag_weights_path  # noqa: E402
from lifter_detection.body import (  # noqa: E402
    create_lifter_body_detector, lifter_body_weights_path,
    bbox_center, point_in_expanded_bbox,
)
from lifter_detection.config import (  # noqa: E402
    LIFTER_MIN_BOX_PX, LIFTER_OCR_MIN_CONF, LIFTER_BODY_MARGIN_PX,
)
from lifter_detection.normalize import normalize_lifter_tag, qr_payload_for  # noqa: E402
from plate_detection.detect import create_plate_detector, plate_weights_path  # noqa: E402
from plate_detection.preprocess import crop_plate, preprocess_plate  # noqa: E402
from plate_detection.ocr import create_plate_ocr  # noqa: E402


def _on_body(bbox, bodies) -> bool:
    if not bodies:
        return False
    center = bbox_center(bbox)
    return any(point_in_expanded_bbox(center, b.bbox, LIFTER_BODY_MARGIN_PX) for b in bodies)


def _process_frame(frame, qr_reader, tag_detector, ocr, body_detector, qr_only: bool):
    """Runs QR + tag + body against one frame.

    Returns (id_results, body_dets). id_results is a list of
    (bbox_xywh, channel, tag_normalized, confidence, raw_text, on_body).
    """
    bodies = body_detector.detect(frame) if body_detector is not None else []
    results = []

    for reading in qr_reader.read(frame):
        results.append((
            reading.bbox, "qr", reading.tag_normalized, 1.0, reading.payload,
            _on_body(reading.bbox, bodies),
        ))

    if qr_only or tag_detector is None:
        return results, bodies

    for det in tag_detector.detect(frame):
        x, y, w, h = det.bbox
        on_body = _on_body(det.bbox, bodies)
        if w < LIFTER_MIN_BOX_PX or h < LIFTER_MIN_BOX_PX:
            results.append((det.bbox, "tag", None, det.confidence, None, on_body))
            continue
        crop = crop_plate(frame, det.bbox)
        pre = preprocess_plate(crop) if crop is not None else None
        reading = ocr.read(pre) if pre is not None else None
        if reading is None or reading.confidence < LIFTER_OCR_MIN_CONF:
            results.append((det.bbox, "tag", None, det.confidence, None, on_body))
            continue
        digits = "".join(c for c in reading.text if c.isdigit())
        normalized = normalize_lifter_tag(digits) if digits else ""
        if normalized:
            results.append((det.bbox, "tag", normalized, reading.confidence, reading.text, on_body))
        else:
            results.append((det.bbox, "tag", None, det.confidence, reading.text, on_body))

    return results, bodies


def _draw(frame, results, bodies):
    for det in bodies:
        x, y, w, h = det.bbox
        cv2.rectangle(frame, (x, y), (x + w, y + h), (255, 80, 0), 2)
        cv2.putText(frame, f"body:{det.label} {det.confidence:.0%}",
                    (x, max(0, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 80, 0), 2)
    for (x, y, w, h), channel, tag, conf, _raw, on_body in results:
        color = (0, 255, 0) if on_body else (0, 0, 255)
        cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
        gate = "ON-BODY" if on_body else "NO-BODY"
        if tag:
            label = f"[{channel}/{gate}] #{tag} ({conf:.0%})"
        else:
            label = f"[{channel}/{gate}] det {conf:.0%} - unreadable"
        cv2.putText(frame, label, (x, max(0, y + h + 16)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
    return frame


def _build_detectors(qr_only: bool):
    body = create_lifter_body_detector()
    if qr_only:
        return None, None, body
    fallback = create_plate_detector()
    detector = create_lifter_tag_detector(fallback=fallback)
    return detector, create_plate_ocr(), body


def run_webcam(index: int, qr_only: bool) -> int:
    print(f"[TestLifter] dedicated tag weights: {lifter_tag_weights_path()}")
    print(f"[TestLifter] body weights: {lifter_body_weights_path()}")
    if not qr_only:
        print(f"[TestLifter] fallback plate weights (used if no dedicated lifter model): "
              f"{plate_weights_path()}")
    qr_reader = get_qr_reader()
    tag_detector, ocr, body_detector = _build_detectors(qr_only)

    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        print(f"[TestLifter] Could not open webcam index {index}.")
        return 1

    print("[TestLifter] Press 'q' to quit. Green = QR/tag ON a detected forklift body; red = code with no body.")
    last_print = 0.0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[TestLifter] Frame grab failed.")
                break
            results, bodies = _process_frame(frame, qr_reader, tag_detector, ocr, body_detector, qr_only)
            now = time.time()
            if (results or bodies) and (now - last_print) > 1.0:
                last_print = now
                for det in bodies:
                    print(f"[TestLifter] [body] {det.label} conf={det.confidence:.2f} bbox={det.bbox}")
                for _, channel, tag, conf, raw, on_body in results:
                    gate = "ON-BODY" if on_body else "NO-BODY"
                    if tag:
                        print(f"[TestLifter] [{channel}/{gate}] tag='{tag}' conf={conf:.2f} "
                              f"raw={raw!r} qr_payload={qr_payload_for(tag)!r}")
                    else:
                        print(f"[TestLifter] [{channel}/{gate}] detected conf={conf:.2f} but unreadable")
            cv2.imshow("Lifter pipeline test - press q to quit", _draw(frame, results, bodies))
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()
    return 0


def run_image(path: str, qr_only: bool) -> int:
    frame = cv2.imread(path)
    if frame is None:
        print(f"[TestLifter] Could not read image: {path}")
        return 1
    print(f"[TestLifter] dedicated tag weights: {lifter_tag_weights_path()}")
    print(f"[TestLifter] body weights: {lifter_body_weights_path()}")
    if not qr_only:
        print(f"[TestLifter] fallback plate weights (used if no dedicated lifter model): "
              f"{plate_weights_path()}")
    qr_reader = get_qr_reader()
    tag_detector, ocr, body_detector = _build_detectors(qr_only)

    results, bodies = _process_frame(frame, qr_reader, tag_detector, ocr, body_detector, qr_only)
    if not results and not bodies:
        print("[TestLifter] No forklift body, QR code, or tag candidate detected.")
        return 0
    for det in bodies:
        print(f"[TestLifter] [body] {det.label} conf={det.confidence:.2f} bbox={det.bbox}")
    for (x, y, w, h), channel, tag, conf, raw, on_body in results:
        gate = "ON-BODY" if on_body else "NO-BODY"
        print(f"[TestLifter] [{channel}/{gate}] bbox=({x},{y},{w},{h}) conf={conf:.2f}")
        if tag:
            print(f"           tag='{tag}' raw={raw!r} qr_payload={qr_payload_for(tag)!r}")
        else:
            print("           unreadable (below confidence floor, too small, or OCR unavailable)")
    out_path = str(Path(path).with_suffix("")) + "_annotated.jpg"
    cv2.imwrite(out_path, _draw(frame, results, bodies))
    print(f"[TestLifter] Annotated image written to {out_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Smoke-test the lifter QR + tag-number pipeline against a webcam or image."
    )
    ap.add_argument("--webcam", type=int, help="webcam device index (e.g. 0)")
    ap.add_argument("--image", help="path to a single image instead of a webcam")
    ap.add_argument("--qr-only", action="store_true",
                     help="skip the tag-number YOLO+OCR pass (no model load, QR channel only)")
    args = ap.parse_args()

    if args.image:
        return run_image(args.image, args.qr_only)
    if args.webcam is not None:
        return run_webcam(args.webcam, args.qr_only)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
