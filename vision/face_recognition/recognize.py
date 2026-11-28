from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from core.async_io import disk_io
from core.device import get_onnx_providers, onnx_session_providers
from core.utils import (
    EMBEDDINGS_DIR, FACES_DIR, INSIGHTFACE_ROOT, INFER_WIDTH, INFER_HEIGHT,
)

SIMILARITY_THRESHOLD = float(os.getenv("VISION_SIMILARITY_THRESHOLD", "0.40"))
SIMILARITY_MARGIN = float(os.getenv("VISION_SIMILARITY_MARGIN", "0.05"))
ENROLL_CONFLICT_THRESHOLD = float(os.getenv("VISION_ENROLL_CONFLICT_THRESHOLD", "0.40"))
ENROLL_MIN_REGISTER_SCORE = float(os.getenv("VISION_ENROLL_MIN_SCORE", "0.82"))
ENROLL_MIN_SHARPNESS = float(os.getenv("VISION_ENROLL_MIN_SHARPNESS", "100"))
# Per-person gallery cap raised 5 → 12 for pose coverage (9 bins + headroom); the
# per-bin cap keeps the diverse-retention store from piling up frontal frames.
MAX_EMBEDDINGS_PER_PERSON = max(1, int(os.getenv("VISION_MAX_EMBEDDINGS_PER_PERSON", "12")))
MAX_EMBEDDINGS_PER_BIN = max(1, int(os.getenv("VISION_MAX_EMBEDDINGS_PER_BIN", "2")))
RECOG_MODEL = os.getenv("VISION_RECOG_MODEL", "buffalo_sc").strip() or "buffalo_sc"
EMBED_SIZE = 112
DISPLAY_CROP_SIZE = 256

# Embeddings with no pose sidecar (legacy single-vector / newest-5 galleries) are
# treated as the frontal bin and preserved — see §4.1/§11 of the design doc.
_LEGACY_BIN: tuple[str, str] = ("center", "center")
_LEGACY_SCORE = 0.5   # neutral score for untagged vectors during person-cap eviction

_DEBUG_RECOG = os.getenv("VISION_DEBUG_RECOG", "").strip() in ("1", "true", "True")
_NEAR_MISS_LOG_GAP = 2.0  # seconds between identical near-miss log lines
_last_near_miss_log: dict[str, float] = {}


# ── Pose-tagged embedding sidecars (§4.1) ─────────────────────────────────────
# Each embedding may carry a JSON sidecar next to its .npy with the pose bin,
# quality score, and provenance. Missing sidecar ⇒ legacy frontal (see above), so
# old galleries keep matching unchanged and no re-enrol is required.

def _embedding_meta_path(npy_path: Path) -> Path:
    return npy_path.with_name(npy_path.stem + ".meta.json")


def read_embedding_meta(npy_path: Path) -> dict:
    mp = _embedding_meta_path(npy_path)
    if not mp.exists():
        return {}
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_embedding_meta(
    npy_path: Path, *, pose_bin: tuple[str, str] | None, score: float | None,
    source: str, camera: str, yaw_deg: float | None, pitch_deg: float | None,
) -> None:
    yb, pb = pose_bin if pose_bin else _LEGACY_BIN
    meta = {
        "yaw_bin":   yb,
        "pitch_bin": pb,
        "score":     None if score is None else round(float(score), 4),
        "source":    source,
        "camera":    camera,
        "yaw_deg":   None if yaw_deg is None else round(float(yaw_deg), 1),
        "pitch_deg": None if pitch_deg is None else round(float(pitch_deg), 1),
        # Detection geometry this vector was produced under. YuNet emits
        # slightly different landmarks per input size, so an embedding is only
        # comparable to live faces detected at the SAME size — see
        # geometry_report() for why this is stamped rather than assumed.
        "infer_w":   int(INFER_WIDTH),
        "infer_h":   int(INFER_HEIGHT),
        "ts":        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _embedding_meta_path(npy_path).write_text(json.dumps(meta), encoding="utf-8")


def _meta_geometry_matches(meta: dict) -> bool:
    """Was this vector enrolled at the geometry we are running now?

    An unstamped sidecar (or none at all) predates the stamp, which means it
    also predates the align-from-original fix — treat it as mismatched rather
    than assume, because that is exactly the silent-failure case.
    """
    if not meta:
        return False
    w, h = meta.get("infer_w"), meta.get("infer_h")
    if w is None or h is None:
        return False
    return int(w) == int(INFER_WIDTH) and int(h) == int(INFER_HEIGHT)


def _meta_bin(meta: dict) -> tuple[str, str]:
    if not meta:
        return _LEGACY_BIN
    return (meta.get("yaw_bin", "center"), meta.get("pitch_bin", "center"))


# Filename hints for the detector model shipped inside every buffalo_* bundle.
# Only used to ORDER load attempts (see FaceRecognizer._load_model) — the
# authoritative test is the model's own `taskname`, so a bundle that names its
# files differently still works, it just constructs one extra session first.
_DETECTOR_STEM_HINTS = ("det_", "det-", "detection", "scrfd", "retinaface")


def _looks_like_detector(path: Path) -> bool:
    stem = path.stem.lower()
    return any(hint in stem for hint in _DETECTOR_STEM_HINTS)


def _to_display_crop(img: np.ndarray) -> np.ndarray:
    """Aligned face → 256×256 visible thumbnail (the crop that produced the vector)."""
    if img.shape[0] == DISPLAY_CROP_SIZE and img.shape[1] == DISPLAY_CROP_SIZE:
        return img
    return cv2.resize(
        img, (DISPLAY_CROP_SIZE, DISPLAY_CROP_SIZE), interpolation=cv2.INTER_LANCZOS4,
    )


def _delete_embedding_triple(npy_path: Path, safe_name: str) -> None:
    """Remove an embedding's .npy, its .meta.json sidecar, and paired thumbnail."""
    stem = npy_path.stem
    npy_path.unlink(missing_ok=True)
    _embedding_meta_path(npy_path).unlink(missing_ok=True)
    (FACES_DIR / safe_name / f"{stem}.jpg").unlink(missing_ok=True)


def _prune_person_gallery(person_dir: Path) -> None:
    """Diverse retention (§4.2): keep the best-scoring samples per pose bin, then
    enforce the per-person cap by evicting the lowest-score sample from the
    most-populated bin — so no single bin starves the others.

    Legacy (untagged) vectors are exempt from the per-bin cap and preserved, so
    upgrading never silently collapses an existing frontal-only gallery; they
    still count toward the per-person cap. Evicted embeddings are removed as a
    full triple (.npy + .meta.json + paired faces/<name>/<stem>.jpg).
    """
    safe_name = person_dir.name
    entries: list[dict] = []
    for npy_path in person_dir.glob("*.npy"):
        meta = read_embedding_meta(npy_path)
        try:
            mtime = npy_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        raw_score = meta.get("score") if meta else None
        entries.append({
            "path":   npy_path,
            "bin":    _meta_bin(meta),
            "tagged": bool(meta),
            "score":  _LEGACY_SCORE if raw_score is None else float(raw_score),
            "mtime":  mtime,
        })

    if not entries:
        return

    evict: set[Path] = set()

    # 1) Per-bin cap among TAGGED embeddings only (legacy vectors are exempt).
    tagged_by_bin: dict[tuple[str, str], list[dict]] = {}
    for e in entries:
        if e["tagged"]:
            tagged_by_bin.setdefault(e["bin"], []).append(e)
    for lst in tagged_by_bin.values():
        lst.sort(key=lambda e: (e["score"], e["mtime"]), reverse=True)
        for e in lst[MAX_EMBEDDINGS_PER_BIN:]:
            evict.add(e["path"])

    # 2) Per-person cap: evict lowest-score sample from the most-populated bin,
    #    repeating until within cap (never below one surviving embedding).
    survivors = [e for e in entries if e["path"] not in evict]
    while len(survivors) > MAX_EMBEDDINGS_PER_PERSON and len(survivors) > 1:
        counts = Counter(e["bin"] for e in survivors)
        top_bin, _ = counts.most_common(1)[0]
        cand = [e for e in survivors if e["bin"] == top_bin]
        cand.sort(key=lambda e: (e["score"], e["mtime"]))   # lowest score / oldest first
        victim = cand[0]
        evict.add(victim["path"])
        survivors.remove(victim)

    for npy_path in evict:
        _delete_embedding_triple(npy_path, safe_name)


@dataclass
class AuthorizationResult:
    name: str
    confidence: float
    is_authorized: bool
    margin: float = 0.0   # best − second-best cosine (unambiguity of the match)

    @classmethod
    def unknown(cls) -> "AuthorizationResult":
        return cls(name="Unknown", confidence=0.0, is_authorized=False, margin=0.0)


def _normalize_embedding(emb: np.ndarray) -> np.ndarray | None:
    emb = emb.astype(np.float32).flatten()
    norm = np.linalg.norm(emb)
    if norm < 1e-6:
        return None
    return emb / norm


def _load_embedding_file(path: Path) -> np.ndarray | None:
    try:
        return _normalize_embedding(np.load(str(path)))
    except Exception as e:
        print(f"[Recognizer] Failed to load {path.name}: {e}")
        return None


def list_enrolled_names() -> list[str]:
    """Return all people with at least one stored embedding."""
    names: set[str] = set()
    EMBEDDINGS_DIR.mkdir(parents=True, exist_ok=True)
    for npy in EMBEDDINGS_DIR.glob("*.npy"):
        names.add(npy.stem)
    for sub in EMBEDDINGS_DIR.iterdir():
        if sub.is_dir() and any(sub.glob("*.npy")):
            names.add(sub.name)
    return sorted(names)


def count_enrolled_people() -> int:
    return len(list_enrolled_names())


class FaceRecognizer:
    """
    InsightFace recognition model with file-backed multi-embedding store.

    Each person may have up to MAX_EMBEDDINGS_PER_PERSON vectors; matching uses
    the best cosine score across all stored embeddings for that person.
    """

    def __init__(self) -> None:
        self._rec_model = self._load_model()
        self._embeddings: dict[str, list[np.ndarray]] = {}
        # Per-person pose-bin occupancy, rebuilt on every reload from the sidecars.
        # Phase 2 reads this (O(1)) to decide which bins still need filling.
        self._bin_counts: dict[str, Counter] = {}
        # Per-person count of vectors enrolled under a different detection
        # geometry than the one running now (see _warn_stale_geometry).
        self._stale_geom: dict[str, int] = {}
        self._lock = threading.RLock()
        self.reload_embeddings()

    def _load_model(self):
        """Load ONLY the ArcFace recognition session from the model bundle.

        This deliberately does NOT go through `insightface.app.FaceAnalysis`.
        FaceAnalysis loads every `.onnx` in the bundle directory, which for
        `buffalo_*` means the SCRFD detector (`det_500m.onnx`) as well — a
        session nothing in this system has ever called, because YuNet does all
        the detection here. On CPU that was only wasted RAM. On a GPU shared
        with the captioning VLM it is wasted VRAM plus a second CUDA arena, in
        a budget that has no room for either.

        `allowed_modules=["recognition"]` is the obvious fix and does not work:
        `FaceAnalysis.__init__` ends with `assert 'detection' in self.models`,
        so asking it for recognition alone raises an AssertionError with no
        message. Hence loading the one model directly.
        """
        from insightface import model_zoo
        from insightface.utils.storage import ensure_available

        names, _ = get_onnx_providers()
        providers, ctx_id = onnx_session_providers()
        primary = names[0].replace("ExecutionProvider", "")
        if primary == "CUDA":
            print(f"[Recognizer] Device: GPU (CUDA), model={RECOG_MODEL}")
        elif primary == "Dml":
            print(f"[Recognizer] Device: GPU (DirectML), model={RECOG_MODEL}")
        else:
            print(f"[Recognizer] Device: CPU, model={RECOG_MODEL}")

        # Keeps the existing auto-download behaviour for a missing bundle.
        model_dir = Path(ensure_available("models", RECOG_MODEL, root=INSIGHTFACE_ROOT))
        onnx_files = sorted(model_dir.glob("*.onnx"))
        if not onnx_files:
            raise RuntimeError(
                f"[Recognizer] No .onnx files in {model_dir} - the "
                f"'{RECOG_MODEL}' bundle failed to download or is corrupt."
            )

        # Try the files that are NOT obviously detectors first, so in the normal
        # case the SCRFD session is never constructed at all. The taskname check
        # below is what actually decides — this ordering is an optimisation, not
        # the correctness test, so an unexpectedly named bundle still resolves.
        likely = [p for p in onnx_files if not _looks_like_detector(p)]
        for candidate in likely + [p for p in onnx_files if p not in likely]:
            try:
                model = model_zoo.get_model(str(candidate), providers=providers)
            except Exception as e:
                print(f"[Recognizer] Skipping {candidate.name}: {type(e).__name__}: {e}")
                continue
            if model is None:
                continue
            if getattr(model, "taskname", None) == "recognition":
                model.prepare(ctx_id)
                print(f"[Recognizer] Loaded {candidate.name} (recognition only)")
                return model
            del model   # releases the session — and on CUDA, its device memory

        raise RuntimeError(
            f"[Recognizer] No recognition model in {model_dir} - expected a "
            f"w600k_*.onnx alongside det_*.onnx."
        )

    def reload_embeddings(self) -> None:
        """Scan embeddings/ and load all vectors grouped by person.

        Also rebuilds the per-person pose-bin occupancy map from the `.meta.json`
        sidecars (missing sidecar ⇒ legacy frontal). Only `*.npy` are matched;
        `*.meta.json` are ignored by the glob.
        """
        EMBEDDINGS_DIR.mkdir(parents=True, exist_ok=True)
        new_embeddings: dict[str, list[np.ndarray]] = {}
        new_bin_counts: dict[str, Counter] = {}
        new_stale_geom: dict[str, int] = {}

        # Legacy single-vector layout: embeddings/<name>.npy (frontal bin).
        for npy_file in sorted(EMBEDDINGS_DIR.glob("*.npy")):
            emb = _load_embedding_file(npy_file)
            if emb is not None:
                new_embeddings.setdefault(npy_file.stem, []).append(emb)
                new_bin_counts.setdefault(npy_file.stem, Counter())[_LEGACY_BIN] += 1
                new_stale_geom[npy_file.stem] = new_stale_geom.get(npy_file.stem, 0) + 1

        # Multi-embedding layout: embeddings/<name>/<stem>.npy (+ optional sidecar).
        for person_dir in sorted(EMBEDDINGS_DIR.iterdir()):
            if not person_dir.is_dir():
                continue
            for npy_file in sorted(person_dir.glob("*.npy")):
                emb = _load_embedding_file(npy_file)
                if emb is not None:
                    new_embeddings.setdefault(person_dir.name, []).append(emb)
                    meta = read_embedding_meta(npy_file)
                    b = _meta_bin(meta)
                    new_bin_counts.setdefault(person_dir.name, Counter())[b] += 1
                    if not _meta_geometry_matches(meta):
                        new_stale_geom[person_dir.name] = \
                            new_stale_geom.get(person_dir.name, 0) + 1

        with self._lock:
            self._embeddings = new_embeddings
            self._bin_counts = new_bin_counts
            self._stale_geom = new_stale_geom

        total = sum(len(v) for v in new_embeddings.values())
        print(f"[Recognizer] {len(new_embeddings)} people, {total} embedding(s) loaded.")
        self._warn_stale_geometry(new_embeddings, new_stale_geom)

    @staticmethod
    def _warn_stale_geometry(
        embeddings: dict[str, list[np.ndarray]], stale: dict[str, int],
    ) -> None:
        """Shout when the gallery was built at a different detection geometry.

        This is the failure mode that looks like nothing is wrong: the pipeline
        runs, faces are detected, scores just land a little lower than they used
        to and enrolled people quietly start reading as Unknown. Silence here
        costs hours of debugging, so it is worth a few lines at startup.
        """
        if not stale:
            return
        # Only people whose ENTIRE gallery is stale can no longer match at all;
        # a mixed gallery still has a comparable vector to match against.
        fully = [n for n, c in stale.items() if c >= len(embeddings.get(n, []))]
        total_stale = sum(stale.values())
        print(
            f"[Recognizer] ! {total_stale} embedding(s) across {len(stale)} "
            f"person(s) were enrolled at a DIFFERENT detection geometry than "
            f"the current {INFER_WIDTH}x{INFER_HEIGHT}."
        )
        if fully:
            shown = ", ".join(sorted(fully)[:10])
            more = "" if len(fully) <= 10 else f" (+{len(fully) - 10} more)"
            print(
                f"[Recognizer] ! These people have NO embedding at the current "
                f"geometry and will read as Unknown until re-enrolled: {shown}{more}"
            )

    def bin_coverage(self, safe_name: str) -> dict[tuple[str, str], int]:
        """How many embeddings this person has per pose bin (legacy ⇒ frontal)."""
        with self._lock:
            return dict(self._bin_counts.get(safe_name, Counter()))

    def geometry_report(self) -> dict:
        """Who still needs re-enrolling after a detection-geometry change.

        `needs_reenrol` lists people with no vector at the current geometry —
        they cannot match and will read as Unknown.
        """
        with self._lock:
            stale = dict(self._stale_geom)
            sizes = {n: len(v) for n, v in self._embeddings.items()}
        return {
            "infer_size":    f"{INFER_WIDTH}x{INFER_HEIGHT}",
            "stale_total":   sum(stale.values()),
            "needs_reenrol": sorted(
                n for n, c in stale.items() if c >= sizes.get(n, 0)
            ),
        }

    @staticmethod
    def ensure_embed_size(aligned_face: np.ndarray) -> np.ndarray:
        """Resize to 112×112 when needed — same size used by live recognition."""
        h, w = aligned_face.shape[:2]
        if h == EMBED_SIZE and w == EMBED_SIZE:
            return aligned_face
        return cv2.resize(
            aligned_face, (EMBED_SIZE, EMBED_SIZE), interpolation=cv2.INTER_AREA,
        )

    def get_embedding(self, aligned_face: np.ndarray) -> np.ndarray | None:
        try:
            aligned_face = self.ensure_embed_size(aligned_face)
            # _rec_model IS the ArcFace model now, not a FaceAnalysis bundle.
            embedding = self._rec_model.get_feat([aligned_face])
            return _normalize_embedding(np.array(embedding))
        except Exception as e:
            print(f"[Recognizer] Embedding error: {e}")
            return None

    def _best_match_scores(
        self, embedding: np.ndarray,
    ) -> list[tuple[str, float]]:
        scores: list[tuple[str, float]] = []
        with self._lock:
            for name, stored_embs in self._embeddings.items():
                best = max(float(np.dot(embedding, emb)) for emb in stored_embs)
                scores.append((name, best))
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores

    def _match_embedding(self, embedding: np.ndarray | None) -> AuthorizationResult:
        """Match one L2-normalized embedding against the store (threshold + margin)."""
        if embedding is None:
            return AuthorizationResult.unknown()
        with self._lock:
            if not self._embeddings:
                return AuthorizationResult.unknown()

        scores = self._best_match_scores(embedding)
        best_name, best_score = scores[0]
        second_score = scores[1][1] if len(scores) > 1 else -1.0
        margin = best_score - second_score

        matched = (
            best_score >= SIMILARITY_THRESHOLD and margin >= SIMILARITY_MARGIN
        )
        if not matched and best_score >= SIMILARITY_THRESHOLD - 0.12:
            # Rate-limited trail for "face clear but not authorized" cases.
            now = time.time()
            last = _last_near_miss_log.get(best_name, 0.0)
            if _DEBUG_RECOG or (now - last) >= _NEAR_MISS_LOG_GAP:
                _last_near_miss_log[best_name] = now
                reason = "low-score" if best_score < SIMILARITY_THRESHOLD else "low-margin"
                print(
                    f"[Recognizer] near-miss {best_name} score={best_score:.3f} "
                    f"margin={margin:.3f} need>={SIMILARITY_THRESHOLD:.2f}/"
                    f"{SIMILARITY_MARGIN:.2f} ({reason})"
                )
        elif _DEBUG_RECOG:
            print(
                f"[Recognizer] best={best_name} score={best_score:.3f} "
                f"margin={margin:.3f} -> {'MATCH' if matched else 'unknown'}"
            )

        if matched:
            return AuthorizationResult(
                name=best_name,
                confidence=round(best_score, 4),
                is_authorized=True,
                margin=round(margin, 4),
            )
        return AuthorizationResult(
            name="Unknown",
            confidence=round(best_score, 4),
            is_authorized=False,
            margin=round(margin, 4),
        )

    def recognize(self, aligned_face: np.ndarray) -> AuthorizationResult:
        return self._match_embedding(self.get_embedding(aligned_face))

    def get_embeddings(self, aligned_faces: list[np.ndarray]) -> list[np.ndarray | None]:
        """
        Embed several aligned faces in a SINGLE model call. InsightFace's
        get_feat() accepts a batch, so N faces in one frame cost one ONNX
        session run plus one Python round-trip instead of N — the win grows with
        crowd size. Returns one (possibly None) embedding per input, in order.
        """
        if not aligned_faces:
            return []
        try:
            sized = [self.ensure_embed_size(f) for f in aligned_faces]
            feats = np.asarray(self._rec_model.get_feat(sized))
            if feats.ndim == 1:
                feats = feats.reshape(1, -1)
            return [_normalize_embedding(row) for row in feats]
        except Exception as e:
            print(f"[Recognizer] Batch embedding error: {e}")
            return [None] * len(aligned_faces)

    def recognize_batch(self, aligned_faces: list[np.ndarray]) -> list[AuthorizationResult]:
        """Recognize a batch of aligned faces (one embed call for the whole frame)."""
        return [self._match_embedding(e) for e in self.get_embeddings(aligned_faces)]

    def best_similarity(
        self, embedding: np.ndarray, exclude_name: str | None = None,
    ) -> tuple[str | None, float]:
        best_name: str | None = None
        best_score = -1.0
        with self._lock:
            for name, stored_embs in self._embeddings.items():
                if exclude_name and name == exclude_name:
                    continue
                for stored_emb in stored_embs:
                    score = float(np.dot(embedding, stored_emb))
                    if score > best_score:
                        best_score = score
                        best_name = name
        return best_name, best_score

    def add_embedding(
        self,
        safe_name: str,
        embedding: np.ndarray,
        *,
        pose_bin: tuple[str, str] | None = None,
        score: float | None = None,
        source: str = "photo",
        camera: str = "",
        display_crop: np.ndarray | None = None,
        yaw_deg: float | None = None,
        pitch_deg: float | None = None,
        stem: str | None = None,
        reload: bool = True,
    ) -> str:
        """Persist a new embedding as a shared-stem triple and prune to policy.

        Writes ``embeddings/<name>/<stem>.npy`` (+ ``.meta.json`` sidecar) and,
        when a display crop is supplied, the paired visible thumbnail
        ``faces/<name>/<stem>.jpg`` (256×256, off the hot path via disk_io). All
        three share one ``<stem>`` so a single embedding can be shown and deleted
        as a unit (§4.4). Retention is best-per-bin (§4.2), not newest-N.

        Returns the shared stem. The old ``add_embedding(name, emb)`` call still
        works — pose/score/source default to a legacy-frontal, untagged vector.
        """
        person_dir = EMBEDDINGS_DIR / safe_name
        person_dir.mkdir(parents=True, exist_ok=True)
        stem = stem or datetime.now().strftime("%Y%m%d_%H%M%S_%f")

        npy_path = person_dir / f"{stem}.npy"
        np.save(str(npy_path), embedding.astype(np.float32))
        _write_embedding_meta(
            npy_path, pose_bin=pose_bin, score=score, source=source,
            camera=camera, yaw_deg=yaw_deg, pitch_deg=pitch_deg,
        )

        # Drop the legacy single-vector file now that a per-person dir exists.
        (EMBEDDINGS_DIR / f"{safe_name}.npy").unlink(missing_ok=True)

        # Prune BEFORE writing the thumbnail: if this vector lands in an already
        # full bin it is evicted here, and we must not leave an orphan .jpg (the
        # disk_io write is async and would otherwise land after the eviction).
        _prune_person_gallery(person_dir)
        if (display_crop is not None and display_crop.size > 0 and npy_path.exists()):
            face_dir = FACES_DIR / safe_name
            face_dir.mkdir(parents=True, exist_ok=True)
            disk_io.submit(
                cv2.imwrite, str(face_dir / f"{stem}.jpg"),
                _to_display_crop(display_crop),
                [cv2.IMWRITE_JPEG_QUALITY, 92],
            )

        if reload:
            self.reload_embeddings()
        return stem

    # -- Gallery inspection / editing (backs the per-employee gallery UI) ------

    def list_embeddings(self, safe_name: str) -> list[dict]:
        """Every stored embedding for a person, newest first, with its metadata.

        Reads from disk (admin action, not the hot path). Legacy vectors report
        source ``legacy`` / bin ``center,center`` and ``has_thumb=False``.
        """
        person_dir = EMBEDDINGS_DIR / safe_name
        out: list[dict] = []

        def _emit(npy_path: Path, legacy_single: bool) -> None:
            meta = read_embedding_meta(npy_path)
            yb, pb = _meta_bin(meta)
            stem = npy_path.stem
            thumb = (FACES_DIR / safe_name / f"{stem}.jpg")
            try:
                mtime = npy_path.stat().st_mtime
            except OSError:
                mtime = 0.0
            out.append({
                "stem":      stem,
                "source":    meta.get("source", "legacy") if meta else "legacy",
                "yaw_bin":   yb,
                "pitch_bin": pb,
                "score":     meta.get("score"),
                "camera":    meta.get("camera", "") if meta else "",
                "date":      meta.get("ts") if meta else "",
                "has_thumb": thumb.is_file(),
                "mtime":     mtime,
                "legacy_single": legacy_single,
            })

        legacy = EMBEDDINGS_DIR / f"{safe_name}.npy"
        if legacy.exists():
            _emit(legacy, True)
        if person_dir.is_dir():
            for npy_path in person_dir.glob("*.npy"):
                _emit(npy_path, False)

        out.sort(key=lambda d: d["mtime"], reverse=True)
        return out

    def _embedding_count(self, safe_name: str) -> int:
        with self._lock:
            return len(self._embeddings.get(safe_name, []))

    def delete_embedding(
        self, safe_name: str, stem: str, *, force: bool = False,
    ) -> tuple[bool, str]:
        """Delete one embedding (npy + sidecar + paired thumbnail).

        Refuses to remove a person's *last* embedding unless force=True — a
        zero-embedding person silently stops being recognized.
        """
        person_dir = EMBEDDINGS_DIR / safe_name
        npy_path = person_dir / f"{stem}.npy"
        legacy_single = EMBEDDINGS_DIR / f"{safe_name}.npy"
        target = npy_path if npy_path.exists() else (
            legacy_single if (legacy_single.exists() and legacy_single.stem == stem) else None
        )
        if target is None:
            return False, "Embedding not found."
        if self._embedding_count(safe_name) <= 1 and not force:
            return False, "Refusing to delete the person's only embedding."

        _delete_embedding_triple(target, safe_name)
        self.reload_embeddings()
        return True, "Embedding removed."

    def delete_embeddings_by_source(
        self, safe_name: str, source: str, *, force: bool = False,
    ) -> tuple[bool, str, int]:
        """Bulk-remove every embedding with a given source (e.g. gate_augment)."""
        person_dir = EMBEDDINGS_DIR / safe_name
        if not person_dir.is_dir():
            return True, "Nothing to remove.", 0
        victims = [
            p for p in person_dir.glob("*.npy")
            if read_embedding_meta(p).get("source") == source
        ]
        if not victims:
            return True, "Nothing to remove.", 0
        remaining = self._embedding_count(safe_name) - len(victims)
        if remaining <= 0 and not force:
            return False, "Refusing to remove every embedding for this person.", 0
        for p in victims:
            _delete_embedding_triple(p, safe_name)
        self.reload_embeddings()
        return True, f"Removed {len(victims)} '{source}' embedding(s).", len(victims)

    @property
    def registered_names(self) -> list[str]:
        with self._lock:
            return list(self._embeddings.keys())
