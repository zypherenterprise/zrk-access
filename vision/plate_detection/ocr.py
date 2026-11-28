from __future__ import annotations
"""
PaddleOCR wrapper for reading a preprocessed plate crop.

Lazy-loaded, same reasoning as every other model in this backend: importing
paddleocr/paddle at module scope would make it a hard dependency for a
deployment that never enables vehicle detection, and PaddleOCR's first call
downloads its detection+recognition weights on demand — that download must
happen on the FIRST reading, not at backend startup, or it silently adds
tens of seconds to every boot on a site that never uses this feature.

`paddleocr`/`paddlepaddle` are optional, heavy dependencies (see
requirements.txt) — `create_plate_ocr()` degrades to `NullPlateOCR` when
they aren't installed, mirroring how a missing weights file degrades
`create_plate_detector()` (Null-object pattern used throughout this backend
so a camera with vehicle_enabled=1 never crashes the worker, it just reads
nothing until the dependency/model is actually present).
"""

import os
from dataclasses import dataclass

import numpy as np

from .config import PLATE_OCR_MIN_CONF

# PaddleOCR's recognizer expects roughly this alphabet for a plate; anything
# else (dashes it sometimes hallucinates at low resolution, stray punctuation)
# is stripped by plate_recognition.normalize before comparison, but filtering
# obviously-wrong characters HERE too means a bad read is easier to spot in
# logs before it ever reaches the normalizer.
_PLATE_ALPHABET = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")

# A real Pakistani plate almost always carries printed text that is NOT part
# of the registration number — the province/territory name (see
# plate_recognition.formats._ALL_PROVINCES) stamped on the coloured strip,
# plus common government/format words. Because these are pure letters, the
# alphabet filter above lets them through untouched, and PaddleOCR reads them
# as their own text line — left in, "PUNJAB" + "LEB" + "5700" glues into one
# wrong string every single frame, which is not just a wrong reading but an
# UNSTABLE one: a different, differently-ordered garbage string each frame
# means PlateAggregator's majority vote (VISION_PLATE_AGGREGATE_MIN_AGREEMENT)
# never converges and NOTHING is ever reported, not even a wrong one. A whole
# recognized text line matching one of these (after alphabet-filtering) is
# dropped before it ever reaches the concatenated reading.
_NON_PLATE_WORDS = {
    "PUNJAB", "SINDH", "ISLAMABAD", "ICT", "KPK", "KHYBER", "PAKHTUNKHWA",
    "KHYBERPAKHTUNKHWA", "BALOCHISTAN", "GILGIT", "BALTISTAN",
    "GILGITBALTISTAN", "AJK", "KASHMIR", "PAKISTAN", "GOVT", "GOVERNMENT",
    "POLICE", "EXCISE", "MOTOR", "TRANSPORT", "REPUBLIC", "ISLAMIC",
}

# Two text lines belong to the same physical row of the plate when their
# vertical centres are within this fraction of the OCR crop's height of each
# other — loose enough to tolerate the crop's own residual skew/tilt, tight
# enough that a genuinely different row (top series code vs. bottom number,
# ~40-50% of crop height apart) is never merged into it.
_ROW_GROUP_FRAC = 0.35

# New-format Pakistani plates (2020+, Punjab among them) print a small 1-2
# digit registration-year/series code beside the letter prefix, on the SAME
# row as the letters but as its own separate text fragment — distinct from
# the big main number on the row below. A real plate's letter-prefix row is
# either letters-only or one glued letters+digits block; a row that instead
# splits into a letters fragment PLUS a short (<= this many digits) numeric
# fragment is exactly that year/code stamp, and it is dropped — confirmed
# against this deployment's real plate: OCR reliably reads letters="LEB" and
# a short digit fragment ("06") as two separate boxes on the top row, with
# the actual 4-digit serial ("5700") arriving as its own row below.
_YEAR_CODE_MAX_DIGITS = 2


@dataclass
class OcrReading:
    text: str          # raw text as read, alphabet-filtered but NOT normalized
    confidence: float  # PaddleOCR's own per-read confidence (0-1)


class PlateOCR:
    """Thin wrapper — one PaddleOCR instance per process (it is not
    thread-safe to call concurrently from multiple camera workers, but every
    call site holds `OCR_MODEL_LOCK` in backend/main.py, so this is never
    entered from two threads at once).

    That lock is deliberately SEPARATE from the face and YOLO locks: OCR runs
    on the CPU while detection runs on the GPU, so serializing them against
    each other would only make a plate read block the door. It is not separate
    from itself — every camera's vehicle tick still queues on this one lock,
    which is what the non-thread-safety above requires.

    PaddleOCR stays on CPU on purpose even after the GPU migration: adding
    paddlepaddle-gpu would put a THIRD independent memory pool (alongside ONNX
    Runtime's arena and PyTorch's caching allocator) on a card already shared
    with the captioning VLM, for a model that reads a postage-stamp crop on a
    0.5 s throttle. See CLAUDE.md "GPU inference & the VRAM budget"."""

    def __init__(self) -> None:
        from paddleocr import PaddleOCR

        # PaddleOCR 3.x replaced the 2.x constructor kwargs entirely:
        # `show_log` was removed outright (ValueError: Unknown argument) and
        # `use_angle_cls` was renamed `use_textline_orientation`. Both doc
        # modules are irrelevant to an already-deskewed plate crop (plates
        # arrive pre-corrected by preprocess.py, and there is no page to
        # un-warp), so all three are off — that also skips loading their
        # weights, which is pure latency for a crop this small.
        # `enable_mkldnn=False` works around a real bug (not a config choice):
        # PaddlePaddle 3.3.x's PIR executor cannot convert an ArrayAttribute
        # through its oneDNN instruction path, so every CPU inference throws
        # `NotImplementedError: ConvertPirAttribute2RuntimeAttribute not
        # support [pir::ArrayAttribute<...>]` — confirmed a framework bug
        # (PaddlePaddle/Paddle#77340, PaddlePaddle/PaddleOCR#18119/#18162),
        # not something specific to this crop or model. This backend is
        # CPU-only anyway (see CLAUDE.md's device policy), so plain oneDNN-off
        # inference is the only code path that ever runs here — no GPU
        # regression to worry about. Revisit once a paddlepaddle release
        # ships the upstream fix (Paddle PR #77430) and drop this if so.
        self._ocr = PaddleOCR(
            lang="en",
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            enable_mkldnn=False,
        )
        print("[PlateOCR] PaddleOCR loaded (lang=en, mkldnn disabled - see comment).")

    def read(self, crop: np.ndarray) -> OcrReading | None:
        if crop is None or crop.size == 0:
            return None
        try:
            results = self._ocr.predict(crop)
        except Exception as e:
            print(f"[PlateOCR] inference failed: {type(e).__name__}: {e}")
            return None

        if not results:
            return None
        res = results[0]
        rec_texts = res.get("rec_texts") or []
        rec_scores = res.get("rec_scores") or []
        rec_boxes = res.get("rec_boxes")
        if not rec_texts:
            return None

        # `rec_boxes` is (n, 4) [x_min, y_min, x_max, y_max] int16, aligned
        # by index with rec_texts/rec_scores. A single-row plate needs only a
        # left-to-right sort, but a two-row plate (common in Pakistan — see
        # _NON_PLATE_WORDS above) needs rows grouped top-to-bottom FIRST, or
        # a top-right fragment and a bottom-left fragment sharing a similar
        # x can interleave into a scrambled string.
        n = len(rec_texts)
        have_boxes = rec_boxes is not None and len(rec_boxes) == n

        # Alphabet-filter every fragment up front so the row-level year-code
        # check below can classify by content (letters-only vs. short digits)
        # before anything gets concatenated.
        filtered_by_i: dict[int, str] = {}
        for i in range(n):
            f = "".join(ch for ch in rec_texts[i].upper() if ch in _PLATE_ALPHABET)
            if f and f not in _NON_PLATE_WORDS:
                filtered_by_i[i] = f

        if have_boxes:
            crop_h = float(np.max(rec_boxes[:, 3])) or 1.0
            row_gap = crop_h * _ROW_GROUP_FRAC
            order = sorted(range(n), key=lambda i: float(rec_boxes[i][1]))  # by y_min
            rows: list[list[int]] = []
            last_y = None
            for i in order:
                y_center = (float(rec_boxes[i][1]) + float(rec_boxes[i][3])) / 2.0
                if last_y is None or (y_center - last_y) > row_gap:
                    rows.append([i])
                else:
                    rows[-1].append(i)
                last_y = y_center
            for row in rows:
                row.sort(key=lambda i: float(rec_boxes[i][0]))

            for row in rows:
                row_letters = [i for i in row if filtered_by_i.get(i, "").isalpha()]
                row_short_digits = [
                    i for i in row
                    if filtered_by_i.get(i, "").isdigit()
                    and len(filtered_by_i[i]) <= _YEAR_CODE_MAX_DIGITS
                ]
                if row_letters and row_short_digits:
                    for i in row_short_digits:
                        filtered_by_i.pop(i, None)

            indices = [i for row in rows for i in row]
        else:
            indices = list(range(n))

        texts, confs = [], []
        for i in indices:
            filtered = filtered_by_i.get(i)
            if not filtered:
                continue
            conf = float(rec_scores[i]) if i < len(rec_scores) else 0.0
            texts.append(filtered)
            confs.append(conf)
        if not texts:
            return None

        text = "".join(texts)
        confidence = sum(confs) / len(confs)
        if confidence < PLATE_OCR_MIN_CONF:
            return None
        return OcrReading(text=text, confidence=round(confidence, 4))


class NullPlateOCR:
    """No-op OCR — used when paddleocr/paddlepaddle aren't installed."""

    def read(self, crop: np.ndarray) -> OcrReading | None:
        return None


_OCR_UNAVAILABLE_WARNED = False


def create_plate_ocr() -> "PlateOCR | NullPlateOCR":
    global _OCR_UNAVAILABLE_WARNED
    try:
        return PlateOCR()
    except ImportError:
        if not _OCR_UNAVAILABLE_WARNED:
            print("[PlateOCR] ! paddleocr/paddlepaddle not installed "
                  "(pip install -r requirements.txt) - vehicle OCR is inert; "
                  "plates will be detected but not read.")
            _OCR_UNAVAILABLE_WARNED = True
        return NullPlateOCR()
    except Exception as e:
        print(f"[PlateOCR] ! Failed to load: {type(e).__name__}: {e} - vehicle OCR is inert.")
        return NullPlateOCR()
