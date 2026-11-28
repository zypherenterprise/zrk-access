"""
Caption one clip (or any JPEG) with the local VLM - dev/bring-up CLI.
===============================================================================

This is where the prompt gets calibrated. Run it against REAL gate footage
before enabling the feature: a prompt tuned on stock imagery tends to
over-describe an empty doorway, and the only way to find that out is to look at
what the model says about your actual camera angle.

    # caption a stored clip by id, print latency, do NOT touch the DB
    python scripts/caption_clip.py 42

    # store the result on the clip row
    python scripts/caption_clip.py 42 --save

    # try any image, and iterate on the prompt without a code change
    python scripts/caption_clip.py --image backend/captured_faces/clips/clip_42.jpg
    python scripts/caption_clip.py 42 --prompt "List only what each person is carrying."

    # point at a remote GPU box, or try the documented step-up model
    python scripts/caption_clip.py 42 --url http://192.168.1.50:11434
    python scripts/caption_clip.py 42 --model qwen2.5vl:3b

    # what does the pending backlog look like
    python scripts/caption_clip.py --list

This CLI is the ONE place a caption may be printed. Model output is not
guaranteed ASCII and Windows crashes with UnicodeEncodeError when stdout is a
redirected pipe (cp1252) - so stdout is reconfigured to UTF-8 below. The
backend itself only ever logs a caption's LENGTH and elapsed ms.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Reconfigure BEFORE anything can print. This is what earns this file the right
# to display model output at all (see the module docstring).
try:
    sys.stdout.reconfigure(encoding="utf-8")       # type: ignore[union-attr]
except Exception:
    pass

_REPO_ROOT   = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "backend"
sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(_BACKEND_DIR))

import env_loader  # noqa: F401 - loads .env so VISION_CAPTION_* match the backend

import database                                    # noqa: E402
from caption_worker import CLIPS_DIR, CaptionWorker  # noqa: E402
from vlm_client import VlmClient                   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Caption a clip poster with the local VLM.")
    ap.add_argument("clip_id", nargs="?", type=int, help="clips.id to caption")
    ap.add_argument("--image", help="caption this image file instead of a clip poster")
    ap.add_argument("--save", action="store_true",
                    help="store the caption on the clip row (requires clip_id)")
    ap.add_argument("--list", action="store_true",
                    help="show clips awaiting a caption and exit")
    ap.add_argument("--url", help="override VISION_CAPTION_URL")
    ap.add_argument("--model", help="override VISION_CAPTION_MODEL")
    ap.add_argument("--prompt", help="override the caption prompt for this run")
    ap.add_argument("--max-px", type=int, help="override the long-side downscale")
    args = ap.parse_args()

    kwargs = {}
    if args.url:
        kwargs["base_url"] = args.url.rstrip("/")
    if args.model:
        kwargs["model"] = args.model
    if args.prompt:
        kwargs["prompt"] = args.prompt
    if args.max_px:
        kwargs["max_px"] = args.max_px
    client = VlmClient(**kwargs)

    cfg = client.config()
    print(f"url    : {cfg['url']}")
    print(f"model  : {cfg['model']}")
    reachable, detail = client.health()
    print(f"health : {'OK' if reachable else 'UNAVAILABLE'} - {detail}")
    if not reachable:
        # Not fatal: /api/generate may still work if only the tag lookup was
        # odd. Say so and try anyway rather than refusing on a health heuristic.
        print("         (attempting anyway)")

    if args.list:
        database.init_db()
        rows = database.clips_awaiting_caption(50)
        print(f"\npending: {database.count_clips_awaiting_caption()}")
        for r in rows:
            print(f"  clip {r['id']:>6}  {r['start_ts']}  poster={r['poster'] or '-'}")
        return 0

    if args.image:
        path = Path(args.image)
        if not path.is_file():
            print(f"ERROR: no such file: {path}")
            return 2
        jpeg = path.read_bytes()
        print(f"\nimage  : {path}  ({len(jpeg) / 1024:.0f} KB)")
        result = client.caption(jpeg)
        if not result.ok:
            print(f"FAILED : {result.error}")
            return 1
        print(f"latency: {result.elapsed_ms} ms")
        print(f"caption: {result.text}")
        return 0

    if args.clip_id is None:
        ap.error("give a clip_id, --image, or --list")

    database.init_db()

    if args.save:
        # Go through the worker so the DB write, the status transitions and the
        # retry policy are byte-for-byte what the background thread does.
        worker = CaptionWorker(client=client, clips_dir=CLIPS_DIR, enabled=True)
        result = worker.caption_clip(args.clip_id, force=True)
        print(f"\nclip {args.clip_id}: status={result.get('status')}")
        if result.get("caption"):
            print(f"latency: {result.get('caption_ms')} ms")
            print(f"caption: {result['caption']}  [saved]")
        else:
            print(f"detail : {result.get('detail', '-')}")
        return 0 if result.get("status") == "ready" else 1

    row = database.get_clip(args.clip_id)
    if row is None:
        print(f"ERROR: no clip {args.clip_id}")
        return 2

    # Same resolution the worker uses - clean snapshot first, poster fallback -
    # so what you tune here is what production will actually caption.
    worker = CaptionWorker(client=client, clips_dir=CLIPS_DIR, enabled=True)
    jpeg, source = worker._resolve_image(args.clip_id, (row.get("poster") or "").strip())
    if jpeg is None:
        print(f"ERROR: clip {args.clip_id} has no readable image "
              f"(status={row.get('status')})")
        return 2

    print(f"\nclip   : {args.clip_id}  ({row.get('start_ts')})")
    print(f"source : {source}  ({len(jpeg) / 1024:.0f} KB)"
          + ("" if source == "snapshot" else "   <- boxed stream frame, expect worse output"))
    result = client.caption(jpeg)
    if not result.ok:
        print(f"FAILED : {result.error}")
        return 1
    print(f"latency: {result.elapsed_ms} ms")
    print(f"caption: {result.text}")
    print("\n(not saved - re-run with --save to store it)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
