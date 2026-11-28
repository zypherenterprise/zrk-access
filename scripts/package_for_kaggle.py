from __future__ import annotations
"""
Package a prepared dataset into a single zip for Kaggle upload.

Kaggle auto-extracts zips on upload, and one 1.5 GB zip uploads far faster and
more reliably than 26,000 individual files through the web UI.

    python scripts/package_for_kaggle.py --src datasets/fire_smoke_clean

Writes <src>.zip next to the dataset. Refuses to start if free disk is under
the estimated archive size — this box runs close to full.
"""

import argparse
import shutil
import sys
import zipfile
from pathlib import Path

IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--yes", action="store_true", help="skip the disk-space prompt")
    args = ap.parse_args()

    src: Path = args.src.resolve()   # .anchor is empty on a relative path
    if not src.is_dir():
        print(f"error: {src} not found")
        return 1
    out: Path = args.out or src.with_suffix(".zip")
    if out.exists():
        print(f"error: {out} already exists (refusing to overwrite)")
        return 1

    files = [p for p in src.rglob("*") if p.is_file()]
    raw = sum(p.stat().st_size for p in files)
    # JPEGs are already compressed — expect ~0.95x, not a real saving.
    est = int(raw * 0.97)
    free = shutil.disk_usage(src.anchor).free

    print(f"  {len(files)} files, {raw / 1e9:.2f} GB")
    print(f"  estimated zip: {est / 1e9:.2f} GB")
    print(f"  free disk:     {free / 1e9:.2f} GB")

    if free < est * 1.15:
        print("\n  ! Not enough headroom. Free up space first - deleting a discarded")
        print("    dataset (e.g. datasets/fire_smoke) is the easiest win.")
        if not args.yes:
            return 1

    print(f"\n  writing {out} ...")
    written = 0
    # ZIP_STORED: the payload is JPEG, already compressed. DEFLATE would burn
    # minutes of CPU for ~2% and is not worth it.
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for i, p in enumerate(files):
            if i % 2000 == 0:
                print(f"    {i}/{len(files)}", flush=True)
            zf.write(p, p.relative_to(src).as_posix())
            written += 1

    print(f"\n  done: {out}  ({out.stat().st_size / 1e9:.2f} GB, {written} files)")
    print("\n  Upload at https://www.kaggle.com/datasets -> New Dataset -> drop this zip.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
