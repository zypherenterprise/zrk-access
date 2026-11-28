from __future__ import annotations
"""
Inspect what the fire model actually sees in a single frame.

Prints the weights' own class names (the authoritative check that the class
order contract holds) and every raw detection above a low floor, so you can see
WHAT fired, WHERE, and at what confidence — rather than inferring it from a
label on the monitor page.

    python scripts/inspect_fire.py --image frame.jpg
    python scripts/inspect_fire.py --image frame.jpg --conf 0.05 --save out.jpg
    python scripts/inspect_fire.py --webcam 0
"""

import argparse
import os
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vision"))


def main() -> int:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="path to a still frame")
    src.add_argument("--webcam", type=int, help="camera index, grabs one frame")
    ap.add_argument("--conf", type=float, default=0.05,
                    help="floor for reporting (default 0.05 — deliberately low)")
    ap.add_argument("--save", help="write an annotated copy here")
    args = ap.parse_args()

    os.environ["VISION_ENABLE_FIRE"] = "1"
    os.environ["VISION_FIRE_CONF"] = str(args.conf)

    from fire_detection.detect import (
        create_fire_detector, NullFireDetector, FIRE_CLASSES, FIRE_INPUT_SIZE,
    )

    detector = create_fire_detector()
    if isinstance(detector, NullFireDetector):
        print("error: no weights loaded — check models/fire/")
        return 1

    # ── The authoritative class-order check ──────────────────────────────
    print("\n" + "=" * 66)
    print("  CLASS ORDER")
    print("=" * 66)
    names = getattr(detector._model, "names", None)
    print(f"  weights report : {dict(names) if names else 'NO METADATA'}")
    print(f"  code expects   : {FIRE_CLASSES}")
    if names and {int(k): str(v).lower() for k, v in dict(names).items()} != FIRE_CLASSES:
        print("  !! MISMATCH - every label is inverted. Fix FIRE_CLASSES.")
    elif names:
        print("  OK - contract holds.")
    else:
        print("  ONNX dropped the metadata; re-check against the .pt to be sure.")

    # ── Frame ────────────────────────────────────────────────────────────
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            print(f"error: cannot read {args.image}")
            return 1
    else:
        cap = cv2.VideoCapture(args.webcam)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            print(f"error: cannot read webcam {args.webcam}")
            return 1

    h, w = frame.shape[:2]
    print("\n" + "=" * 66)
    print(f"  DETECTIONS   frame {w}x{h}, inferred at {FIRE_INPUT_SIZE}, conf floor {args.conf}")
    print("=" * 66)

    dets = detector.detect(frame)
    if not dets:
        print("  (nothing above the floor)")
    for d in sorted(dets, key=lambda x: -x.confidence):
        x, y, bw, bh = d.bbox
        area_pct = (bw * bh) / (w * h) * 100
        print(f"  {d.label:<6} conf={d.confidence:.3f}  "
              f"box=({x:>4},{y:>4}) {bw:>4}x{bh:<4}  "
              f"= {area_pct:5.1f}% of frame")

    print("=" * 66)
    print("  A detection covering most of the frame is the model reacting to the")
    print("  WHOLE SCENE (haze/texture/low contrast), not to a localized object.")
    print("  That is the signature of a domain mismatch, not a threshold problem.\n")

    if args.save and dets:
        for d in dets:
            x, y, bw, bh = d.bbox
            color = (40, 90, 255) if d.label == "fire" else (200, 200, 200)
            cv2.rectangle(frame, (x, y), (x + bw, y + bh), color, 2)
            cv2.putText(frame, f"{d.label} {d.confidence:.2f}", (x, max(14, y - 6)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
        cv2.imwrite(args.save, frame)
        print(f"  annotated -> {args.save}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
