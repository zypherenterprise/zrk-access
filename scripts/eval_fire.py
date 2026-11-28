from __future__ import annotations
"""
Calibrate the fire/smoke confidence threshold against real footage
═══════════════════════════════════════════════════════════════════════════════

Why this exists
───────────────
mAP tells you how the model ranks boxes. It does not tell you the thing an
operator cares about: **how often will this wake me up for nothing?**

Ultralytics' default conf=0.25 is tuned to maximise COCO mAP. For an always-on
alarm it is far too low — and a guard who dismisses three false alarms stops
reading the fourth. So pick the threshold from a curve measured on YOUR site.

Two modes
─────────
1. NEGATIVE footage (default) — a recording of normal, boring operation with no
   fire. Everything detected is a false positive. Reports **false alarms per
   hour** at each threshold, both raw per-frame and after temporal confirmation.

       python scripts/eval_fire.py --video normal_shift.mp4

2. POSITIVE footage (--expect-fire) — a recording that DOES contain fire/smoke.
   Reports whether each threshold still catches it, and how long it took.

       python scripts/eval_fire.py --video fire_test.mp4 --expect-fire

Run both. The threshold you want is the highest one that still detects in (2),
which is usually far above the one that looks fine in (1) alone.

The confirmed columns apply fire_detection.confirm at its configured settings,
so what you read here is what the running system would actually have done.
"""

import argparse
import os
import sys
import time
from pathlib import Path

import cv2

# Import the real detector/confirmer so calibration matches production exactly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vision"))

DEFAULT_SWEEP = [0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.70, 0.80]


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True, help="video file, or a directory of frames")
    ap.add_argument("--weights", default=None, help="override model path")
    ap.add_argument("--sweep", type=float, nargs="*", default=DEFAULT_SWEEP)
    ap.add_argument("--fps", type=float, default=1.0,
                    help="sample rate in Hz — match VISION_FIRE_INTERVAL (default 1.0)")
    ap.add_argument("--expect-fire", action="store_true",
                    help="footage CONTAINS fire/smoke: measure detection, not false alarms")
    ap.add_argument("--imgsz", type=int, default=None)
    args = ap.parse_args()

    # Force-enable so the factory returns a real detector regardless of .env,
    # and set the sweep floor as the model conf so we can filter upward per-run.
    os.environ["VISION_ENABLE_FIRE"] = "1"
    os.environ["VISION_FIRE_CONF"] = str(min(args.sweep))
    if args.imgsz:
        os.environ["VISION_FIRE_IMGSZ"] = str(args.imgsz)

    from fire_detection.detect import create_fire_detector, NullFireDetector, fire_weights_path
    from fire_detection.confirm import FireConfirmer, CONFIRM_K, CONFIRM_WINDOW

    if args.weights:
        weights = Path(args.weights)
        if not weights.is_file():
            print(f"error: {weights} not found")
            return 1
        from fire_detection.detect import FireDetector
        detector = FireDetector(weights)
    else:
        detector = create_fire_detector()
        if isinstance(detector, NullFireDetector):
            print(f"error: no weights found (looked for {fire_weights_path()}). "
                  f"Pass --weights explicitly.")
            return 1

    frames = list(_iter_frames(args.video, args.fps))
    if not frames:
        print(f"error: no frames read from {args.video}")
        return 1

    duration_h = len(frames) / args.fps / 3600.0
    print(f"\n  {len(frames)} frames sampled at {args.fps} Hz "
          f"= {duration_h * 60:.1f} min of footage")
    print(f"  confirmation: {CONFIRM_K} hits within {CONFIRM_WINDOW:.0f}s\n")

    # Run inference ONCE at the lowest threshold, then filter per-threshold.
    # Re-running the model per sweep point would be 11x the work for the same
    # numbers — detections above 0.8 are a subset of those above 0.2.
    print("  running inference...", flush=True)
    t0 = time.perf_counter()
    per_frame = []
    for i, (ts, frame) in enumerate(frames):
        if i % 50 == 0:
            print(f"    {i}/{len(frames)}", flush=True)
        per_frame.append((ts, detector.detect(frame)))
    elapsed = time.perf_counter() - t0
    print(f"  done in {elapsed:.1f}s "
          f"({elapsed / len(frames) * 1000:.0f} ms/frame on this machine)\n")

    _report(per_frame, args.sweep, duration_h, args.expect_fire, FireConfirmer)
    return 0


def _iter_frames(source: str, fps: float):
    """Yield (timestamp_seconds, frame) sampled at `fps` from a video or image dir."""
    p = Path(source)
    if p.is_dir():
        for i, img_path in enumerate(sorted(p.iterdir())):
            if img_path.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
                frame = cv2.imread(str(img_path))
                if frame is not None:
                    yield i / fps, frame
        return

    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        return
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(src_fps / fps)))
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            yield idx / src_fps, frame
        idx += 1
    cap.release()


def _report(per_frame, sweep, duration_h, expect_fire, ConfirmerCls) -> None:
    print("=" * 78)
    if expect_fire:
        print("  POSITIVE footage - higher detection is better, watch time-to-alarm")
        print("=" * 78)
        print(f"  {'conf':>6} | {'frames w/ det':>13} | {'confirmed events':>16} | {'1st alarm':>10}")
        print("  " + "-" * 74)
    else:
        print("  NEGATIVE footage - every detection is a FALSE ALARM. Lower is better.")
        print("=" * 78)
        print(f"  {'conf':>6} | {'raw frames':>10} | {'raw FP/hr':>10} | "
              f"{'confirmed':>9} | {'ALARMS/HR':>9}")
        print("  " + "-" * 74)

    for thr in sorted(sweep):
        confirmer = ConfirmerCls()
        raw_frames = 0
        confirmed = 0
        first_alarm = None

        for ts, dets in per_frame:
            kept = [d for d in dets if d.confidence >= thr]
            if kept:
                raw_frames += 1
            events = confirmer.update(kept, now=ts)
            if events:
                confirmed += len(events)
                if first_alarm is None:
                    first_alarm = ts

        if expect_fire:
            fa = f"{first_alarm:.0f}s" if first_alarm is not None else "NEVER"
            flag = "" if confirmed else "   ← MISSED"
            print(f"  {thr:>6.2f} | {raw_frames:>13} | {confirmed:>16} | {fa:>10}{flag}")
        else:
            raw_hr = raw_frames / duration_h if duration_h else 0.0
            conf_hr = confirmed / duration_h if duration_h else 0.0
            flag = "   ← clean" if confirmed == 0 else ""
            print(f"  {thr:>6.2f} | {raw_frames:>10} | {raw_hr:>10.1f} | "
                  f"{confirmed:>9} | {conf_hr:>9.2f}{flag}")

    print("=" * 78)
    if expect_fire:
        print("  Pick the HIGHEST conf that still alarms, then sanity-check it against")
        print("  a negative run. Time-to-alarm should stay within a few seconds.")
    else:
        print("  Compare 'raw FP/hr' vs 'ALARMS/HR' to see what temporal confirmation")
        print("  buys you. Target ~0 confirmed alarms/hr on genuinely quiet footage.")
        print("  Then re-run with --expect-fire to confirm you did not overshoot.")
    print(f"\n  Apply with:  VISION_FIRE_CONF=<value>\n")


if __name__ == "__main__":
    sys.exit(main())
