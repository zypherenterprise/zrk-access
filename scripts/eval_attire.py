"""
Calibrate a clothing/uniform question against real gate footage - dev CLI.
===============================================================================

This repo's rule for the VLM layer is MEASUREMENT, NOT TASTE. vlm_client.py
documents a candidate prompt that looked perfect on two images and then refused
outright on 4 of 8; docs/hazard-flagging.md S10 turns that into a protocol, and
this script is that protocol made repeatable for the attire question.

    # the two rates, over a labelled corpus of clips
    python scripts/eval_attire.py vlm_example_videos --url http://127.0.0.1:11434

    # one candidate question, more frames per clip, bigger upload
    python scripts/eval_attire.py vlm_example_videos --prompt "What are the people wearing?" \
        --frames 5 --max-px 768

    # re-analyse a finished run without paying for inference again
    python scripts/eval_attire.py --report runs/attire-eval.json

WHAT IT MEASURES. Two rates, reported separately, because one without the other
is meaningless:

  * RECALL       - on `uniform/` footage, how often the answer names something
                   the uniform matcher recognizes.
  * FALSE ALARM  - on `no-uniform/` footage, how often it does so anyway.

A question that finds every uniform and also reports three that are not there
is worse than no question at all.

GROUND TRUTH COMES FROM THE DIRECTORY NAME. Point it at a tree of
`<label>/<clip>.mp4`, where label is `uniform` or `no-uniform`. Frames are
sampled evenly across each clip, so one lucky frame cannot carry a verdict.

! Model output is printed here. That is allowed in scripts/ and nowhere else -
  replies are not guaranteed ASCII and CLAUDE.md documents UnicodeEncodeError
  on Windows when stdout is a redirected pipe, so stdout is reconfigured to
  UTF-8 below. The backend itself logs only lengths and elapsed ms.

! A run is EXPENSIVE on CPU (~28 s per call on the dev box, `ollama ps` showing
  size_vram=0). 15 frames x 3 prompts is ~20 minutes. Every answer is written
  to the JSON sidecar as it arrives, so an interrupted run keeps its work and
  --report can re-analyse it with a different matcher for free.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

# Reconfigure BEFORE anything can print - this is what earns the file the right
# to display model output (see the module docstring).
try:
    sys.stdout.reconfigure(encoding="utf-8")       # type: ignore[union-attr]
except Exception:
    pass

_REPO_ROOT   = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "backend"
sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(_BACKEND_DIR))

import cv2                                          # noqa: E402

from vlm_client import DEFAULT_PROMPT, VlmClient    # noqa: E402

VIDEO_SUFFIXES = (".mp4", ".webp", ".avi", ".mkv", ".mov")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")


# ── Candidate questions ──────────────────────────────────────────────────────
#
# Every candidate must obey the two failure modes measured in vlm_client.py:
#
#   1. NO OUTPUT-FORMAT DIRECTIVE. "Reply yes or no", "answer in one word" and
#      friends collapse moondream to a two-token reply. A uniform question can
#      therefore never ASK for a classification - it asks what is visible and
#      the matcher below does the classifying.
#   2. NO PRESUPPOSITION. A prompt that assumes a person makes the model invent
#      one on an empty frame. `neutral` is the safe shape; `people` deliberately
#      breaks the rule so the cost of breaking it is measured rather than
#      assumed - watch its answers on any person-free frame.
CANDIDATES: dict[str, str] = {
    # The shipped appearance prompt. Baseline: if it already names clothing
    # reliably, a second question is not needed at all.
    "baseline": DEFAULT_PROMPT,
    # Asks about clothing without asserting that anyone is wearing any.
    "neutral":  "Describe the clothing visible in this image.",
    # Presupposes people. Expected to score better on crowds and worse on empty
    # frames - the trade this run exists to quantify.
    "people":   "What are the people in this image wearing?",
}


# ── The matcher under test ───────────────────────────────────────────────────
#
# Deliberately the SAME shape as backend/hazard_flags.py: whole-word terms over
# free text, grouped into labels. The model describes; this classifies. Uniform
# is site-specific (a white shirt and tie is a uniform at this school and is
# just office wear elsewhere), so the vocabulary has to be operator-editable
# configuration in the real feature - here it is a constant so a run is
# reproducible.
UNIFORM_TERMS: tuple[str, ...] = (
    "uniform", "uniforms", "uniformed",
    "school uniform", "matching",
    "white shirt", "white shirts", "white dress shirt",
    "dress shirt", "dress shirts", "collared shirt",
    "tie", "ties", "necktie", "neckties",
    "blazer", "blazers", "khaki", "khakis",
    # Industrial variants, present so the vocabulary is not silently overfitted
    # to this one school gate.
    "hi-vis", "high-visibility", "safety vest", "reflective vest",
    "hard hat", "helmet", "coverall", "coveralls", "overalls", "scrubs",
)

# Any garment at all. Separates "the model did not see clothing" from "the model
# saw clothing and it was not a uniform" - two very different failures that a
# single uniform rate would hide.
GARMENT_TERMS: tuple[str, ...] = UNIFORM_TERMS + (
    "shirt", "shirts", "trousers", "pants", "jeans", "jacket", "jackets",
    "coat", "hoodie", "sweater", "sweatshirt", "vest", "dress", "skirt",
    "clothing", "clothes", "outfit", "attire", "wearing", "worn",
    "turban", "shalwar", "kameez", "kurta", "robe", "scarf", "shawl",
    "cap", "hat", "headscarf", "sandals", "shoes", "backpack", "bag",
)

# Words that mean the reply is about a person at all. On a person-free frame a
# hit here is a FABRICATION, which is the worst failure available on a security
# record (vlm_client.py failure 2).
PERSON_TERMS: tuple[str, ...] = (
    "man", "men", "woman", "women", "person", "people", "boy", "boys",
    "girl", "girls", "child", "children", "student", "students",
    "individual", "individuals", "someone", "guy", "lady", "figure",
)


def _compile(terms: tuple[str, ...]) -> re.Pattern:
    """Whole-word alternation, longest first so 'white shirt' wins over 'shirt'."""
    ordered = sorted(set(terms), key=len, reverse=True)
    return re.compile(r"\b(" + "|".join(re.escape(t) for t in ordered) + r")\b",
                      re.IGNORECASE)


_UNIFORM_RE = _compile(UNIFORM_TERMS)
_GARMENT_RE = _compile(GARMENT_TERMS)
_PERSON_RE  = _compile(PERSON_TERMS)


def classify(text: str) -> dict:
    """Matcher verdict for one answer. Pure text, no inference, no state."""
    return {
        "uniform_hits": sorted({m.group(0).lower() for m in _UNIFORM_RE.finditer(text)}),
        "garment_hits": sorted({m.group(0).lower() for m in _GARMENT_RE.finditer(text)}),
        "person_hits":  sorted({m.group(0).lower() for m in _PERSON_RE.finditer(text)}),
    }


# ── Corpus ───────────────────────────────────────────────────────────────────

@dataclass
class Frame:
    """One sampled still, with the ground-truth label from its directory."""
    key:    str
    label:  str
    source: str
    index:  int
    jpeg:   bytes = field(repr=False, default=b"")


def sample_frames(path: Path, per_clip: int) -> list[Frame]:
    """Evenly-spaced stills from every clip under `path`, labelled by directory.

    Even spacing rather than "the poster frame": a gate clip opens on pre-roll
    (LOG_CLIP_PREROLL) where the subject has not arrived yet, so the first frame
    is systematically the least informative one in the file.
    """
    frames: list[Frame] = []
    files = sorted(
        p for p in path.rglob("*")
        if p.suffix.lower() in VIDEO_SUFFIXES + IMAGE_SUFFIXES
    )
    if not files:
        raise SystemExit(f"ERROR: no clips or images under {path}")

    for f in files:
        # <label>/<clip>.mp4 - the parent directory IS the ground truth.
        label = f.parent.name if f.parent != path else "unlabelled"
        if f.suffix.lower() in IMAGE_SUFFIXES:
            frames.append(Frame(key=f"{label}/{f.stem}", label=label,
                                source=str(f), index=0, jpeg=f.read_bytes()))
            continue

        cap = cv2.VideoCapture(str(f))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            print(f"  ! unreadable, skipped: {f}")
            continue
        # Inside the middle 80%: the tail of a clip is post-roll for the same
        # reason the head is pre-roll.
        picks = {int(total * (0.15 + 0.7 * i / max(1, per_clip - 1)))
                 for i in range(per_clip)} if per_clip > 1 else {total // 2}

        idx = 0
        while True:
            ok, img = cap.read()
            if not ok:
                break
            if idx in picks:
                enc_ok, buf = cv2.imencode(".jpg", img,
                                           [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                if enc_ok:
                    frames.append(Frame(
                        key=f"{label}/{f.stem}#{idx}", label=label,
                        source=str(f), index=idx, jpeg=buf.tobytes(),
                    ))
            idx += 1
        cap.release()
    return frames


# ── Reporting ────────────────────────────────────────────────────────────────

def _pct(n: int, d: int) -> str:
    return f"{(100.0 * n / d):5.1f}%" if d else "    - "


def report(rows: list[dict]) -> None:
    """The two rates, per prompt, split by ground-truth label."""
    prompts = sorted({r["prompt_name"] for r in rows})
    labels  = sorted({r["label"] for r in rows})

    print("\n" + "=" * 78)
    print("RATES  (recall on uniform/, false alarm on no-uniform/)")
    print("=" * 78)
    head = f"{'prompt':<10} {'label':<12} {'n':>3} {'usable':>7} {'person':>7} " \
           f"{'garment':>8} {'UNIFORM':>8} {'mean ms':>8}"
    print(head)
    print("-" * len(head))
    for name in prompts:
        for label in labels:
            sub = [r for r in rows if r["prompt_name"] == name and r["label"] == label]
            if not sub:
                continue
            n      = len(sub)
            usable = [r for r in sub if r["ok"]]
            uni    = [r for r in usable if r["uniform_hits"]]
            gar    = [r for r in usable if r["garment_hits"]]
            per    = [r for r in usable if r["person_hits"]]
            mean   = int(sum(r["elapsed_ms"] for r in sub) / max(1, n))
            print(f"{name:<10} {label:<12} {n:>3} {_pct(len(usable), n):>7} "
                  f"{_pct(len(per), len(usable)):>7} {_pct(len(gar), len(usable)):>8} "
                  f"{_pct(len(uni), len(usable)):>8} {mean:>8}")
        print()

    print("=" * 78)
    print("VERDICT PER PROMPT  (uniform recall - no-uniform false alarm)")
    print("=" * 78)
    for name in prompts:
        pos = [r for r in rows if r["prompt_name"] == name
               and r["label"] == "uniform" and r["ok"]]
        neg = [r for r in rows if r["prompt_name"] == name
               and r["label"] == "no-uniform" and r["ok"]]
        hit = len([r for r in pos if r["uniform_hits"]])
        fp  = len([r for r in neg if r["uniform_hits"]])
        print(f"  {name:<10} recall {_pct(hit, len(pos))} ({hit}/{len(pos)})"
              f"    false alarm {_pct(fp, len(neg))} ({fp}/{len(neg)})")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Measure a clothing/uniform question over labelled clips.")
    ap.add_argument("corpus", nargs="?", help="directory of <label>/<clip> files")
    ap.add_argument("--report", help="re-analyse a saved JSON run and exit")
    ap.add_argument("--frames", type=int, default=3, help="stills per clip (default 3)")
    ap.add_argument("--prompt", action="append", default=[],
                    help="custom question; repeatable. Overrides the built-ins.")
    ap.add_argument("--only", action="append", default=[],
                    help=f"built-in candidate(s) to run: {', '.join(CANDIDATES)}")
    ap.add_argument("--url", help="override VISION_CAPTION_URL")
    ap.add_argument("--model", help="override VISION_CAPTION_MODEL")
    ap.add_argument("--max-px", type=int, help="override the long-side downscale")
    ap.add_argument("--out", default="", help="write results JSON here")
    args = ap.parse_args()

    # Re-analysis path: a run costs ~20 minutes of CPU inference, so changing
    # the matcher must never mean paying for it twice.
    if args.report:
        saved = json.loads(Path(args.report).read_text(encoding="utf-8"))
        rows = saved["rows"] if isinstance(saved, dict) else saved
        for r in rows:
            r.update(classify(r.get("text", "")))
        report(rows)
        return 0

    if not args.corpus:
        ap.error("give a corpus directory, or --report a saved run")

    prompts: list[tuple[str, str]]
    if args.prompt:
        prompts = [(f"custom{i+1}", p) for i, p in enumerate(args.prompt)]
    elif args.only:
        missing = [k for k in args.only if k not in CANDIDATES]
        if missing:
            ap.error(f"unknown candidate(s): {', '.join(missing)}")
        prompts = [(k, CANDIDATES[k]) for k in args.only]
    else:
        prompts = list(CANDIDATES.items())

    kwargs = {}
    if args.url:
        kwargs["base_url"] = args.url.rstrip("/")
    if args.model:
        kwargs["model"] = args.model
    if args.max_px:
        kwargs["max_px"] = args.max_px
    client = VlmClient(**kwargs)

    cfg = client.config()
    reachable, detail = client.health()
    print(f"url    : {cfg['url']}")
    print(f"model  : {cfg['model']}   max_px={cfg['max_px']}")
    print(f"health : {'OK' if reachable else 'UNAVAILABLE'} - {detail}")
    if not reachable:
        print("ERROR: nothing to measure against.")
        return 2
    rt = client.runtime()
    print(f"runtime: {rt['processor']} - {rt['detail']}")

    frames = sample_frames(Path(args.corpus), max(1, args.frames))
    labels: dict[str, int] = {}
    for fr in frames:
        labels[fr.label] = labels.get(fr.label, 0) + 1
    total_calls = len(frames) * len(prompts)
    print(f"\ncorpus : {len(frames)} frames "
          f"({', '.join(f'{k}={v}' for k, v in sorted(labels.items()))})")
    print(f"prompts: {len(prompts)} -> {total_calls} calls")
    if rt["processor"] == "cpu":
        print(f"         ~{total_calls * 28 / 60:.0f} min at CPU speed. "
              f"Results stream to the JSON as they land.")

    out_path = Path(args.out) if args.out else \
        _REPO_ROOT / "runs" / f"attire-eval-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    done = 0
    for name, prompt in prompts:
        print("\n" + "=" * 78)
        print(f"PROMPT {name}: {prompt!r}")
        print("=" * 78)
        # One client per prompt: `prompt` is constructor state on VlmClient, and
        # caption() also owns the FALLBACK_PROMPT retry we explicitly want here
        # (a refusal that only the fallback rescues is a real property of the
        # candidate, not something to hide).
        run_client = VlmClient(prompt=prompt, **kwargs)
        for fr in frames:
            done += 1
            result = run_client.caption(fr.jpeg)
            row = {
                "prompt_name": name, "prompt": prompt,
                "key": fr.key, "label": fr.label, "source": fr.source,
                "index": fr.index, "ok": result.ok, "text": result.text,
                "error": result.error, "elapsed_ms": result.elapsed_ms,
                "model": result.model, "max_px": cfg["max_px"],
                **classify(result.text),
            }
            rows.append(row)
            mark = "U" if row["uniform_hits"] else ("g" if row["garment_hits"] else ".")
            body = result.text if result.ok else f"FAILED: {result.error}"
            print(f"[{done:>3}/{total_calls}] {mark} {fr.key:<28} "
                  f"{result.elapsed_ms:>6} ms  {body}")
            # Written every row, not at the end: an interrupted 20-minute run
            # must keep everything it already paid for.
            out_path.write_text(
                json.dumps({"config": {**cfg, "corpus": str(args.corpus),
                                       "frames_per_clip": args.frames},
                            "rows": rows}, indent=1),
                encoding="utf-8",
            )

    report(rows)
    print(f"saved: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
