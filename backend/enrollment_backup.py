"""Automatic enrollment backup (embeddings + faces + zone metadata).

Creates ``backend/backups/enrollments_backup.zip`` on first use and refreshes
it whenever enrollments change. Also builds a lighter roster export (centre
photos + employee data only) for admin download.
"""
from __future__ import annotations

import io
import json
import shutil
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from core.utils import EMBEDDINGS_DIR, FACES_DIR

BACKUP_DIR = Path(__file__).resolve().parent / "backups"
BACKUP_ZIP = BACKUP_DIR / "enrollments_backup.zip"
# Kept when the latest backup is rewritten — use this after an accidental delete
BACKUP_PREV_ZIP = BACKUP_DIR / "enrollments_backup.prev.zip"
BACKUP_VERSION = 1
BACKUP_HISTORY_KEEP = 5  # extra timestamped copies under backups/history/

_lock = threading.Lock()
_timer: threading.Timer | None = None
_DEBOUNCE_SECS = 1.5


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _display_name(safe_name: str) -> str:
    return safe_name.replace("_", " ").title()


def _person_names() -> list[str]:
    names: set[str] = set()
    if EMBEDDINGS_DIR.is_dir():
        for p in EMBEDDINGS_DIR.iterdir():
            if p.is_dir() and not p.name.startswith("."):
                names.add(p.name)
            elif p.is_file() and p.suffix == ".npy":
                names.add(p.stem)
    if FACES_DIR.is_dir():
        for p in FACES_DIR.iterdir():
            if p.is_dir() and not p.name.startswith("."):
                names.add(p.name)
    return sorted(names)


def _centre_photo(safe_name: str) -> Path | None:
    face_dir = FACES_DIR / safe_name
    profile = face_dir / "profile.jpg"
    if profile.is_file():
        return profile
    if face_dir.is_dir():
        images = sorted(face_dir.glob("*.jpg"))
        if images:
            return images[-1]
    return None


def build_employees_manifest() -> dict:
    """Employee metadata + zone names for restore / roster export."""
    import database  # local import — avoids circular import at module load

    employees: list[dict] = []
    for name in _person_names():
        emb_dir = EMBEDDINGS_DIR / name
        emb_count = len(list(emb_dir.glob("*.npy"))) if emb_dir.is_dir() else 0
        if emb_count == 0 and (EMBEDDINGS_DIR / f"{name}.npy").is_file():
            emb_count = 1
        zones = database.get_employee_zones(name)
        employees.append({
            "name": name,
            "display_name": _display_name(name),
            "zones": [z["name"] for z in zones],
            "designation": database.get_employee_designation(name),
            "embeddings": emb_count,
            "has_profile": (FACES_DIR / name / "profile.jpg").is_file(),
        })
    return {
        "version": BACKUP_VERSION,
        "created_at": _utc_now(),
        "employee_count": len(employees),
        "employees": employees,
    }


def _add_tree_to_zip(zf: zipfile.ZipFile, root: Path, arc_prefix: str) -> int:
    """Add every file under root into the zip. Returns file count."""
    if not root.is_dir():
        return 0
    count = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        # Skip junk
        if path.name.startswith(".") or path.name == ".gitkeep":
            continue
        arc = f"{arc_prefix}/{path.relative_to(root).as_posix()}"
        zf.write(path, arcname=arc)
        count += 1
    return count


def _rotate_existing_backup(dest: Path) -> None:
    """Keep the previous latest zip so an accidental delete can still be undone.

    Order: current → ``enrollments_backup.prev.zip``, plus a dated copy under
    ``backups/history/`` (oldest pruned).
    """
    if not dest.is_file() or dest.resolve() != BACKUP_ZIP.resolve():
        return
    try:
        shutil.copy2(dest, BACKUP_PREV_ZIP)
    except OSError as exc:
        print(f"[Backup] Could not save previous backup: {exc}")
        return

    history = BACKUP_DIR / "history"
    history.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    hist_path = history / f"enrollments_backup_{stamp}.zip"
    try:
        shutil.copy2(dest, hist_path)
        # Keep newest N history files
        old = sorted(history.glob("enrollments_backup_*.zip"), key=lambda p: p.name)
        for path in old[:-BACKUP_HISTORY_KEEP]:
            path.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[Backup] History copy failed: {exc}")


def write_enrollment_backup(dest: Path | None = None) -> Path:
    """Write a full backup zip (embeddings + faces + employees.json)."""
    dest = dest or BACKUP_ZIP
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    manifest = build_employees_manifest()

    tmp = dest.with_suffix(".zip.tmp")
    with _lock:
        try:
            _rotate_existing_backup(dest)
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "employees.json",
                    json.dumps(manifest, indent=2),
                    compress_type=zipfile.ZIP_DEFLATED,
                )
                emb_n = _add_tree_to_zip(zf, EMBEDDINGS_DIR, "embeddings")
                face_n = _add_tree_to_zip(zf, FACES_DIR, "faces")
            tmp.replace(dest)
            print(
                f"[Backup] Wrote {dest.name} — "
                f"{manifest['employee_count']} employee(s), "
                f"{emb_n} embedding file(s), {face_n} face file(s)"
            )
        except Exception as exc:
            print(f"[Backup] Failed to write backup: {exc}")
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
    return dest


def schedule_backup() -> None:
    """Debounced background refresh of the auto-backup file."""
    global _timer

    def _fire() -> None:
        global _timer
        _timer = None
        try:
            write_enrollment_backup()
        except Exception as exc:
            print(f"[Backup] Scheduled write failed: {exc}")

    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(_DEBOUNCE_SECS, _fire)
        _timer.daemon = True
        _timer.start()


def ensure_backup_on_startup() -> None:
    """Create the backup on first run, or refresh it so it matches disk."""
    try:
        write_enrollment_backup()
    except Exception as exc:
        print(f"[Backup] Startup backup failed: {exc}")


def build_roster_zip_bytes() -> bytes:
    """Zip of employees.json + centre photo per person (no embeddings)."""
    manifest = build_employees_manifest()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("employees.json", json.dumps(manifest, indent=2))
        # Also a flat CSV for easy spreadsheet use
        lines = ["name,display_name,designation,zones,embeddings,has_profile"]
        for emp in manifest["employees"]:
            zones = "|".join(emp.get("zones") or [])
            lines.append(
                f"{emp['name']},{emp['display_name']},{emp.get('designation', '')},"
                f"\"{zones}\",{emp['embeddings']},{emp['has_profile']}"
            )
        zf.writestr("employees.csv", "\n".join(lines) + "\n")
        for emp in manifest["employees"]:
            photo = _centre_photo(emp["name"])
            if photo is not None:
                zf.write(photo, arcname=f"photos/{emp['name']}.jpg")
    return buf.getvalue()


def _safe_extract_member(zf: zipfile.ZipFile, member: zipfile.ZipInfo, dest: Path) -> Path | None:
    """Extract one zip member under dest; reject path traversal."""
    name = member.filename.replace("\\", "/")
    if name.endswith("/") or ".." in name.split("/"):
        return None
    target = (dest / name).resolve()
    if not str(target).startswith(str(dest.resolve())):
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(member) as src, open(target, "wb") as out:
        shutil.copyfileobj(src, out)
    return target


def _clear_dir_contents(root: Path) -> None:
    """Delete everything *inside* root — never remove root itself.

    Required under Docker: ``embeddings`` / ``faces`` are volume mount points.
    ``shutil.rmtree(root)`` fails with Errno 16 (Device or resource busy).
    """
    root.mkdir(parents=True, exist_ok=True)
    for child in list(root.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[Backup] Could not remove {child}: {exc}")
            raise


def _replace_tree_contents(src: Path, dest: Path) -> None:
    """Clear dest contents, then copy src into dest (dest may be a mount)."""
    _clear_dir_contents(dest)
    for item in src.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)


def restore_from_zip(
    zip_path: Path,
    *,
    reload_fn: Callable[[], None] | None = None,
) -> dict:
    """Restore embeddings/, faces/, and zone assignments from a backup zip."""
    import database

    if not zipfile.is_zipfile(zip_path):
        raise ValueError("Uploaded file is not a valid ZIP backup.")

    with tempfile.TemporaryDirectory(prefix="enroll_restore_") as tmp:
        tmp_path = Path(tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            has_emb = any(n.replace("\\", "/").startswith("embeddings/") for n in names)
            has_faces = any(n.replace("\\", "/").startswith("faces/") for n in names)
            if not has_emb and not has_faces:
                raise ValueError(
                    "Backup is missing embeddings/ and faces/ — not a valid enrollment backup."
                )
            for info in zf.infolist():
                _safe_extract_member(zf, info, tmp_path)

        manifest_path = tmp_path / "employees.json"
        manifest: dict = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        src_emb = tmp_path / "embeddings"
        src_faces = tmp_path / "faces"

        # Replace live *contents* only — do not rmtree mount points (data/embeddings)
        with _lock:
            if src_emb.is_dir():
                _replace_tree_contents(src_emb, EMBEDDINGS_DIR)
            if src_faces.is_dir():
                _replace_tree_contents(src_faces, FACES_DIR)

        # Restore zone assignments by zone *name* (IDs may differ across installs)
        zone_by_name = {z["name"]: z["id"] for z in database.get_zones()}
        restored_zones = 0
        for emp in manifest.get("employees") or []:
            name = emp.get("name")
            if not name:
                continue
            zone_ids = [
                zone_by_name[zn]
                for zn in (emp.get("zones") or [])
                if zn in zone_by_name
            ]
            database.set_employee_zones(name, zone_ids)
            restored_zones += 1
            if emp.get("designation"):
                database.set_employee_designation(name, emp["designation"])

        if reload_fn is not None:
            reload_fn()

        # Refresh the on-disk auto-backup so it matches the restore
        try:
            write_enrollment_backup()
        except Exception as exc:
            print(f"[Backup] Post-restore rewrite failed: {exc}")

        count = len(manifest.get("employees") or _person_names())
        return {
            "success": True,
            "employees": count,
            "zones_restored": restored_zones,
            "message": f"Restored {count} employee(s) from backup.",
        }
