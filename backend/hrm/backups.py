"""Device backup snapshots on disk (gzip JSON)."""
from __future__ import annotations

from pathlib import Path
from gzip import compress, decompress

_BACKEND = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND / "private" / "hrm-device-backups"


def save_backup(serial: str, json_text: str) -> dict:
    import time
    folder = _ROOT / serial
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"backup-{int(time.time() * 1000)}.json.gz"
    blob = compress(json_text.encode("utf-8"))
    path = folder / filename
    path.write_bytes(blob)
    rel = f"private/hrm-device-backups/{serial}/{filename}"
    return {"storage_path": rel, "byte_size": len(blob), "filename": filename}


def read_backup_json(storage_path: str) -> str:
    abs_path = (_BACKEND.parent / storage_path) if not Path(storage_path).is_absolute() else Path(storage_path)
    # storage_path is relative to backend/ (private/...)
    candidate = _BACKEND / storage_path
    if candidate.exists():
        abs_path = candidate
    raw = Path(abs_path).read_bytes()
    if str(storage_path).endswith(".gz"):
        return decompress(raw).decode("utf-8")
    return raw.decode("utf-8")
