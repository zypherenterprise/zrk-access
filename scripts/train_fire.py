from __future__ import annotations
"""
Train the fire/smoke detector  (run this on a GPU — Kaggle, Colab, or rented)
═══════════════════════════════════════════════════════════════════════════════

⚠️  DO NOT RUN THIS ON THE DEPLOYMENT BOX. The project venv has a CPU-only
    torch build; 14k images x 100 epochs at 960px would take weeks. Kaggle's
    free P100/T4 (~30 h/week) finishes it in 2-4 hours.

Kaggle recipe
─────────────
  1. Upload datasets/fire_smoke_clean as a Kaggle Dataset (images + labels +
     data.yaml). Note its mount path, e.g. /kaggle/input/fire-smoke-clean.
  2. New Notebook -> Settings -> Accelerator: GPU P100.
  3. In a cell:

        !pip -q install ultralytics
        !python train_fire.py --data /kaggle/input/fire-smoke-clean/data.yaml \
                              --out /kaggle/working/fire

     (or just paste main() inline — it's a thin wrapper over the Ultralytics API)
  4. Download runs/.../weights/best.onnx and drop it at models/fire/fire_smoke.onnx.

Why these hyperparameters
─────────────────────────
imgsz=960   D-Fire's targets are small — median box is ~1.4% of frame area and
            ~45% are under 1%. Input resolution is what buys small-object recall;
            it matters more here than a larger model would.

model=11s   Fire/smoke is a 2-class, large-blob problem. The n->s jump buys real
            recall on thin smoke; s->m buys much less for 3x the inference cost.
            The bottleneck is data quality, not capacity.

hsv_h=0.0   Fire and smoke are defined largely BY their colour. Hue jitter would
            teach the model that a blue flame is the same as an orange one, which
            is exactly the invariance you do not want. Saturation/value jitter
            stays on (lighting varies); hue does not.

mosaic      Kept on — it synthesises additional context/scale variety, which
            helps small objects. Disabled for the last 10 epochs (close_mosaic)
            so the model finishes on realistic full frames.

fliplr=0.5  Horizontal flip is safe. vertical flip is NOT — smoke rises, and a
            vertically mirrored plume is a scene that cannot physically occur.
"""

import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="path to data.yaml")
    ap.add_argument("--model", default="yolo11s.pt")
    ap.add_argument("--imgsz", type=int, default=960)
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--batch", type=int, default=16, help="lower to 8 if CUDA OOM at 960")
    ap.add_argument("--out", default="runs/fire")
    ap.add_argument("--name", default="y11s_960")
    ap.add_argument("--device", default=0)
    ap.add_argument("--no-export", action="store_true")
    args = ap.parse_args()

    from ultralytics import YOLO
    import torch

    if not torch.cuda.is_available():
        print("\n" + "!" * 70)
        print("  No CUDA device. This will take WEEKS on CPU, not hours.")
        print("  Run this on Kaggle (free P100, ~30h/week) or Colab instead.")
        print("!" * 70 + "\n")
        return 2

    print(f"[Train] {args.model} | imgsz={args.imgsz} | {args.epochs} epochs "
          f"| batch={args.batch}")

    model = YOLO(args.model)
    model.train(
        data=args.data,
        imgsz=args.imgsz,
        epochs=args.epochs,
        batch=args.batch,
        device=args.device,
        project=args.out,
        name=args.name,
        # ── augmentation ──────────────────────────────────────────────
        hsv_h=0.0,      # never jitter hue — colour IS the signal (see docstring)
        hsv_s=0.7,
        hsv_v=0.4,
        fliplr=0.5,
        flipud=0.0,     # smoke rises; a vertical flip is physically impossible
        degrees=5.0,    # a fixed gate camera is near-level — keep rotation small
        scale=0.5,
        mosaic=1.0,
        close_mosaic=10,
        # ── schedule ──────────────────────────────────────────────────
        patience=25,
        cos_lr=True,
        # Save the checkpoint that maximises val mAP, not the last epoch.
        save_period=-1,
        plots=True,
    )

    best = Path(args.out) / args.name / "weights" / "best.pt"
    print(f"\n[Train] best weights: {best}")

    # Report per-class metrics — a single mAP number hides the case that matters.
    # Smoke is the harder and more important class (it precedes visible flame).
    metrics = model.val(data=args.data, imgsz=args.imgsz, split="val")
    try:
        names = model.names
        for i, ap50 in enumerate(metrics.box.ap50):
            print(f"  {names[i]:<8} AP50={ap50:.3f}")
    except Exception:
        pass

    if not args.no_export:
        print("\n[Export] ONNX (opset 12, static shape)")
        YOLO(str(best)).export(format="onnx", imgsz=args.imgsz, opset=12, simplify=True)
        print(f"[Export] -> {best.with_suffix('.onnx')}")
        print("\nCopy that file to  models/fire/fire_smoke.onnx  on the deployment box.")

    print("\nNEXT: calibrate the confidence threshold with scripts/eval_fire.py "
          "against real site footage before trusting the default.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
