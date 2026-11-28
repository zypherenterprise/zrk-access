"""List-view image previews (disk-cached). Full originals stay for lightbox."""
from __future__ import annotations

from pathlib import Path

import cv2
from fastapi.responses import FileResponse

# Filenames are unique → long cache is safe
MEDIA_CACHE = "public, max-age=604800, immutable"
THUMB_JPEG_QUALITY = 78


def _thumb_path(src: Path, width: int) -> Path:
    # Always store thumbs as JPEG for consistent decode/size
    return src.parent / ".thumbs" / f"{src.stem}_w{width}.jpg"


def ensure_thumb(src: Path, width: int) -> Path:
    """Return a JPEG ≤ ``width`` px wide; generate once next to the source."""
    width = max(32, min(int(width), 960))
    out = _thumb_path(src, width)
    try:
        if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
            return out
    except OSError:
        pass

    img = cv2.imread(str(src))
    if img is None:
        return src
    h, w = img.shape[:2]
    if w > width:
        nh = max(1, int(h * (width / w)))
        img = cv2.resize(img, (width, nh), interpolation=cv2.INTER_AREA)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    cv2.imwrite(str(tmp), img, [cv2.IMWRITE_JPEG_QUALITY, THUMB_JPEG_QUALITY])
    tmp.replace(out)
    return out


def file_response(path: Path, media_type: str = "image/jpeg", *, width: int | None = None) -> FileResponse:
    serve = path
    if width and width > 0 and media_type.startswith("image/"):
        try:
            serve = ensure_thumb(path, width)
        except Exception as exc:
            print(f"[Thumbs] fallback to original for {path.name}: {exc}")
            serve = path
    return FileResponse(
        str(serve),
        media_type=media_type,
        headers={"Cache-Control": MEDIA_CACHE},
    )
