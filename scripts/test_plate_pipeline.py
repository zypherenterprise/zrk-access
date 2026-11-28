"""
Standalone plate-detection + OCR smoke test — no backend, no camera worker.
===============================================================================

Point a webcam (or an image file) at this before anything in Part B is wired
into a CameraWorker. This is the checkpoint the plan calls for: validate that
the generic pretrained detector actually finds a real plate held up to a real
camera, and that PaddleOCR's reading is close enough to be worth building the
temporal voter (aggregate.py) on top of, BEFORE writing any more code.

Usage
─────
    # webcam, device 0, live preview window, press 'q' to quit
    python scripts/test_plate_pipeline.py --webcam 0

    # a single photo (e.g. a phone screen showing a plate, or a printed one)
    python scripts/test_plate_pipeline.py --image path/to/photo.jpg

Every detected plate box is drawn on the preview (webcam mode) or printed
(image mode) along with the OCR reading, its confidence, and the normalized
form (plate_recognition.normalize_ocr_reading) so you can compare directly
against what the registry would need for authorization to match.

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

from plate_detection.detect import create_plate_detector, plate_weights_path  # noqa: E402
from plate_detection.preprocess import crop_plate, preprocess_plate  # noqa: E402
from plate_detection.ocr import create_plate_ocr  # noqa: E402
from plate_recognition.normalize import normalize_ocr_reading, display_plate  # noqa: E402


def _process_frame(frame, detector, ocr):
    """Detect + OCR every plate in one frame. Returns a list of
    (bbox_xywh, confidence, ocr_text, ocr_conf, normalized) tuples."""
    results = []
    for det in detector.detect(frame):
        crop = crop_plate(frame, det.bbox)
        pre = preprocess_plate(crop) if crop is not None else None
        reading = ocr.read(pre) if pre is not None else None
        if reading:
            norm = normalize_ocr_reading(reading.text)
            results.append((det.bbox, det.confidence, reading.text, reading.confidence, norm))
        else:
            results.append((det.bbox, det.confidence, None, 0.0, None))
    return results


def _draw(frame, results):
    for (x, y, w, h), det_conf, text, ocr_conf, norm in results:
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
        label = f"{display_plate(norm)} ({ocr_conf:.0%})" if norm else f"det {det_conf:.0%} - unreadable"
        cv2.putText(frame, label, (x, max(0, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
    return frame


def run_webcam(index: int) -> int:
    print(f"[TestPlate] weights: {plate_weights_path()}")
    detector = create_plate_detector()
    ocr = create_plate_ocr()

    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        print(f"[TestPlate] Could not open webcam index {index}.")
        return 1

    print("[TestPlate] Press 'q' to quit.")
    last_print = 0.0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[TestPlate] Frame grab failed.")
                break
            results = _process_frame(frame, detector, ocr)
            now = time.time()
            if results and (now - last_print) > 1.0:
                last_print = now
                for _, det_conf, text, ocr_conf, norm in results:
                    if norm:
                        print(f"[TestPlate] detected conf={det_conf:.2f} "
                              f"ocr='{text}' ocr_conf={ocr_conf:.2f} normalized='{norm}' "
                              f"display='{display_plate(norm)}'")
                    else:
                        print(f"[TestPlate] detected conf={det_conf:.2f} but unreadable")
            cv2.imshow("Plate pipeline test - press q to quit", _draw(frame, results))
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()
    return 0


def run_image(path: str) -> int:
    frame = cv2.imread(path)
    if frame is None:
        print(f"[TestPlate] Could not read image: {path}")
        return 1
    print(f"[TestPlate] weights: {plate_weights_path()}")
    detector = create_plate_detector()
    ocr = create_plate_ocr()
    results = _process_frame(frame, detector, ocr)
    if not results:
        print("[TestPlate] No plate detected.")
        return 0
    for (x, y, w, h), det_conf, text, ocr_conf, norm in results:
        print(f"[TestPlate] bbox=({x},{y},{w},{h}) det_conf={det_conf:.2f}")
        if norm:
            print(f"           ocr='{text}' ocr_conf={ocr_conf:.2f} "
                  f"normalized='{norm}' display='{display_plate(norm)}'")
        else:
            print("           OCR: unreadable (below confidence floor, or OCR unavailable)")
    out_path = str(Path(path).with_suffix("")) + "_annotated.jpg"
    cv2.imwrite(out_path, _draw(frame, results))
    print(f"[TestPlate] Annotated image written to {out_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Smoke-test the plate detector + OCR against a webcam or image.")
    ap.add_argument("--webcam", type=int, help="webcam device index (e.g. 0)")
    ap.add_argument("--image", help="path to a single image instead of a webcam")
    args = ap.parse_args()

    if args.image:
        return run_image(args.image)
    if args.webcam is not None:
        return run_webcam(args.webcam)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
