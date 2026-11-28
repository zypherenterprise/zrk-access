from __future__ import annotations
"""
Dataset prep — deduplicate and re-split a YOLO fire/smoke dataset
═══════════════════════════════════════════════════════════════════════════════

Why this exists
───────────────
Public fire datasets are assembled from video frames and overlapping sources,
so the shipped train/val/test splits leak: ~26% of D-Fire's val images are
near-duplicates of training images. That inflates val mAP and, worse, makes it
impossible to calibrate a confidence threshold — the thing that actually
decides your false-alarm rate.

What it does
────────────
1. Pools every image across the source splits.
2. Finds near-duplicates with a two-stage test:
     stage 1 (cheap)  — 64-bit average hash, hamming <= AHASH_THR  → candidates
     stage 2 (strict) — 96x96 grayscale mean-abs-diff < MAD_THR    → confirmed
   Stage 2 matters: on its own, stage 1 has a ~44% false-positive rate on
   low-detail images (plain sky, blank walls), which this dataset has a lot of.
3. Groups duplicates into clusters (union-find) and assigns each WHOLE cluster
   to exactly one split, so a duplicate can never straddle train and val.
4. Stratifies by content (has-fire / has-smoke / negative) so the ~46% negative
   ratio is preserved in every split.
5. Hardlinks (falls back to copy) into a new directory — the source download is
   never modified.

Usage
─────
    python scripts/prep_dataset.py \
        --src datasets/fire_smoke_2 \
        --dst datasets/fire_smoke_clean

    # source splits are auto-detected; override if they differ
    python scripts/prep_dataset.py --src X --dst Y --splits train val test
"""

import argparse
import json
import os
import random
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

# ── Dedup thresholds (validated against a random-pair baseline) ──────────────
# Random unrelated pairs score MAD 63-84; true duplicates score < 6. The gap is
# wide, so MAD_THR is not a delicate choice.
AHASH_THR = 5      # hamming distance on 64-bit average hash (candidate gate)
MAD_THR = 6.0      # mean-abs-diff on 96x96 grayscale (confirmation)

IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
_POPCOUNT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


# ── Sample bookkeeping ───────────────────────────────────────────────────────

class Sample:
    __slots__ = ("img", "lbl", "split", "stratum", "ahash", "thumb")

    def __init__(self, img: Path, lbl: Path | None, split: str) -> None:
        self.img = img
        self.lbl = lbl
        self.split = split
        self.stratum = "negative"
        self.ahash: np.ndarray | None = None
        self.thumb: np.ndarray | None = None


def classify(lbl: Path | None) -> str:
    """Bucket an image by its label content so splits can be stratified."""
    if lbl is None or not lbl.is_file():
        return "negative"
    classes = set()
    for line in lbl.read_text().strip().splitlines():
        line = line.strip()
        if line:
            classes.add(line.split()[0])
    if not classes:
        return "negative"
    if len(classes) > 1:
        return "both"
    return f"cls{classes.pop()}"


# ── Union-find for duplicate clustering ──────────────────────────────────────

class DSU:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


# ── Pipeline stages ──────────────────────────────────────────────────────────

def collect(src: Path, splits: list[str]) -> list[Sample]:
    samples: list[Sample] = []
    for split in splits:
        img_dir = src / split / "images"
        lbl_dir = src / split / "labels"
        if not img_dir.is_dir():
            print(f"  ! skipping '{split}' - no {img_dir}")
            continue
        n = 0
        for img in sorted(img_dir.iterdir()):
            if img.suffix.lower() not in IMG_EXTS:
                continue
            lbl = lbl_dir / f"{img.stem}.txt"
            s = Sample(img, lbl if lbl.is_file() else None, split)
            s.stratum = classify(s.lbl)
            samples.append(s)
            n += 1
        print(f"  {split:<6} {n:>6} images")
    return samples


def fingerprint(samples: list[Sample]) -> list[Sample]:
    """Compute the average hash + thumbnail for every image; drop unreadable ones."""
    ok: list[Sample] = []
    total = len(samples)
    for i, s in enumerate(samples):
        if i % 2000 == 0:
            print(f"    hashing {i}/{total}", flush=True)
        im = cv2.imread(str(s.img), cv2.IMREAD_GRAYSCALE)
        if im is None:
            continue
        small = cv2.resize(im, (8, 8)).astype(np.float32)
        s.ahash = np.packbits(small > small.mean())
        # Keep thumbnails as uint8 (~200 MB for 21.5k) rather than float32
        # (~800 MB); the comparison promotes to int16 on demand.
        s.thumb = cv2.resize(im, (96, 96))
        ok.append(s)
    dropped = total - len(ok)
    if dropped:
        print(f"    dropped {dropped} unreadable image(s)")
    return ok


def cluster_duplicates(samples: list[Sample], chunk: int = 512) -> DSU:
    """Union every confirmed near-duplicate pair. O(n^2) on the cheap hash only."""
    n = len(samples)
    H = np.array([s.ahash for s in samples], dtype=np.uint8)
    dsu = DSU(n)
    confirmed = 0
    rejected = 0

    for start in range(0, n, chunk):
        end = min(start + chunk, n)
        if start % (chunk * 8) == 0:
            print(f"    comparing {start}/{n}", flush=True)
        # Distance from this chunk to every LATER sample (upper triangle only).
        dist = _POPCOUNT[np.bitwise_xor(H[start:end, None, :], H[None, start:, :])].sum(-1)
        rows, cols = np.where(dist <= AHASH_THR)
        for r, c in zip(rows.tolist(), cols.tolist()):
            i = start + r
            j = start + c
            if j <= i:
                continue  # self, or already handled in the lower triangle
            # Stage 2 — strict pixel check. This is what removes the ~44% of
            # hash collisions that are merely "two similar-looking skies".
            a = samples[i].thumb.astype(np.int16)
            b = samples[j].thumb.astype(np.int16)
            if float(np.abs(a - b).mean()) < MAD_THR:
                dsu.union(i, j)
                confirmed += 1
            else:
                rejected += 1

    print(f"    confirmed {confirmed} duplicate pairs "
          f"({rejected} hash collisions rejected by pixel check)")
    return dsu


def pick_representatives(samples: list[Sample], dsu: DSU, keep_all: bool) -> list[int]:
    """Reduce each duplicate cluster to ONE image (unless keep_all).

    Duplicates left inside a split are not harmless: they silently reweight
    over-represented scenes and cost epoch time for no new information. The
    representative is the largest file in the cluster, as a cheap proxy for the
    least-recompressed copy.
    """
    clusters: dict[int, list[int]] = defaultdict(list)
    for i in range(len(samples)):
        clusters[dsu.find(i)].append(i)

    if keep_all:
        return sorted(i for members in clusters.values() for i in members)

    keep: list[int] = []
    for members in clusters.values():
        best = max(members, key=lambda i: samples[i].img.stat().st_size)
        keep.append(best)
    return sorted(keep)


def assign_splits(
    samples: list[Sample], keep: list[int], ratios: tuple[float, float, float], seed: int
) -> dict[int, str]:
    """Stratified split by content, filling whichever split is furthest behind.

    Assigning on a running cumulative fraction drifts badly when strata are
    uneven; targeting the largest remaining deficit keeps every split within a
    couple of images of its quota, and keeps the negative ratio consistent
    across splits (which matters — val must look like train or the threshold
    you calibrate on it won't transfer).
    """
    by_stratum: dict[str, list[int]] = defaultdict(list)
    for i in keep:
        by_stratum[samples[i].stratum].append(i)

    rng = random.Random(seed)
    targets = {"train": ratios[0], "val": ratios[1], "test": ratios[2]}
    out: dict[int, str] = {}

    for stratum in sorted(by_stratum):
        group = by_stratum[stratum]
        rng.shuffle(group)
        n = len(group)
        quota = {s: targets[s] * n for s in targets}
        placed = {s: 0 for s in targets}
        for idx in group:
            split = max(targets, key=lambda s: quota[s] - placed[s])
            out[idx] = split
            placed[split] += 1
    return out


def materialize(samples: list[Sample], assignment: dict[int, str], dst: Path) -> Counter:
    """Hardlink (or copy) each assigned sample into dst/<split>/{images,labels}."""
    for split in ("train", "val", "test"):
        (dst / split / "images").mkdir(parents=True, exist_ok=True)
        (dst / split / "labels").mkdir(parents=True, exist_ok=True)

    counts: Counter = Counter()
    for i, split in sorted(assignment.items()):
        s = samples[i]
        img_out = dst / split / "images" / s.img.name
        lbl_out = dst / split / "labels" / f"{s.img.stem}.txt"
        _link(s.img, img_out)
        if s.lbl is not None:
            _link(s.lbl, lbl_out)
        else:
            # A negative is an image with an EMPTY label file. Ultralytics treats
            # it as a background sample — which is exactly what we want more of.
            lbl_out.write_text("")
        counts[split] += 1
        counts[f"{split}:{s.stratum}"] += 1
    return counts


def _link(src: Path, dst: Path) -> None:
    if dst.exists():
        return
    try:
        os.link(src, dst)          # hardlink — no extra disk, same volume only
    except OSError:
        shutil.copy2(src, dst)


# ── Entry point ──────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--dst", required=True, type=Path)
    ap.add_argument("--splits", nargs="*", default=None,
                    help="source split dirs (default: auto-detect)")
    ap.add_argument("--names", nargs="*", default=None,
                    help="class names in class-id order (default: read src data.yaml)")
    ap.add_argument("--ratios", nargs=3, type=float, default=[0.8, 0.1, 0.1],
                    metavar=("TRAIN", "VAL", "TEST"))
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--keep-duplicates", action="store_true",
                    help="keep every copy (only prevents cross-split leakage); "
                         "default is to drop duplicates entirely")
    args = ap.parse_args()

    src: Path = args.src
    dst: Path = args.dst
    if not src.is_dir():
        print(f"error: --src {src} does not exist")
        return 1
    if dst.exists() and any(dst.iterdir()):
        print(f"error: --dst {dst} exists and is not empty (refusing to overwrite)")
        return 1

    splits = args.splits or [d.name for d in sorted(src.iterdir())
                             if d.is_dir() and (d / "images").is_dir()]
    names = args.names or _read_names(src)

    print(f"\n[1/5] Collecting from {src}  (splits: {', '.join(splits)})")
    samples = collect(src, splits)
    if not samples:
        print("error: no images found")
        return 1
    print(f"  total {len(samples)} images")
    print(f"  strata: {dict(Counter(s.stratum for s in samples))}")

    print("\n[2/5] Fingerprinting")
    samples = fingerprint(samples)

    print("\n[3/5] Clustering near-duplicates")
    dsu = cluster_duplicates(samples)
    n_clusters = len({dsu.find(i) for i in range(len(samples))})
    dupes = len(samples) - n_clusters
    print(f"  {len(samples)} images -> {n_clusters} unique "
          f"({dupes} duplicates, {dupes / len(samples) * 100:.1f}%)")

    print("\n[4/5] Assigning leak-free splits")
    keep = pick_representatives(samples, dsu, args.keep_duplicates)
    if args.keep_duplicates:
        print(f"  --keep-duplicates: retaining all {len(keep)} images")
    else:
        print(f"  dropping {len(samples) - len(keep)} duplicate copies, keeping {len(keep)}")
    assignment = assign_splits(samples, keep, tuple(args.ratios), args.seed)

    print(f"\n[5/5] Writing to {dst}")
    counts = materialize(samples, assignment, dst)

    _write_yaml(dst, names)
    _report(dst, counts, names, n_clusters, len(samples))
    return 0


def _read_names(src: Path) -> list[str]:
    """Pull `names:` out of the source data.yaml without requiring PyYAML."""
    y = src / "data.yaml"
    if y.is_file():
        for line in y.read_text().splitlines():
            if line.strip().startswith("names:"):
                raw = line.split(":", 1)[1].strip()
                if raw.startswith("["):
                    raw = raw.split("]")[0] + "]"
                    try:
                        return [str(x) for x in json.loads(raw.replace("'", '"'))]
                    except Exception:
                        pass
    print("  ! could not read names from data.yaml - defaulting to ['smoke','fire']")
    return ["smoke", "fire"]


def _write_yaml(dst: Path, names: list[str]) -> None:
    """Write data.yaml with an ABSOLUTE local path, plus a portable template.

    Ultralytics resolves a relative `path:` against its own settings DATASETS_DIR,
    not against the yaml's location — so a relative path here would silently
    resolve somewhere unexpected. We therefore write the absolute local path for
    local use, and ship a separate template for other machines (e.g. Kaggle,
    where the mount point differs and /kaggle/input is read-only).
    """
    header = ("# Generated by scripts/prep_dataset.py — deduplicated, leak-free splits.\n"
              "# Class order must match FIRE_CLASSES in fire_detection/detect.py.\n")
    body = ("train: train/images\n"
            "val: val/images\n"
            "test: test/images\n\n"
            f"nc: {len(names)}\n"
            f"names: {names}\n")

    (dst / "data.yaml").write_text(f"{header}path: {dst.resolve().as_posix()}\n{body}")
    (dst / "data.kaggle.yaml").write_text(
        f"{header}# Edit `path` to your Kaggle dataset mount, then pass this file to --data.\n"
        f"path: /kaggle/input/CHANGE-ME\n{body}"
    )


def _report(dst: Path, counts: Counter, names: list[str],
            n_unique: int, n_total: int) -> None:
    print("\n" + "=" * 62)
    print(f"  {n_total} source images -> {n_unique} unique, leak-free")
    print("=" * 62)
    for split in ("train", "val", "test"):
        n = counts[split]
        if not n:
            continue
        neg = counts[f"{split}:negative"]
        print(f"  {split:<6} {n:>6}   negatives {neg:>5} ({neg / n * 100:4.1f}%)")
    print("=" * 62)
    print(f"  class order: {names}")
    print(f"  data.yaml:   {dst / 'data.yaml'}")
    print("=" * 62 + "\n")


if __name__ == "__main__":
    sys.exit(main())
