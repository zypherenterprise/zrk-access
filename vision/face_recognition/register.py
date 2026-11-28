from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import cv2
import numpy as np

from core.pose import estimate_pose
from core.utils import EMBEDDINGS_DIR, FACES_DIR, align_face
from face_detection.yunet import FaceDetector, INPUT_WIDTH, INPUT_HEIGHT
from face_recognition.recognize import (
    FaceRecognizer,
    ENROLL_CONFLICT_THRESHOLD,
    ENROLL_MIN_REGISTER_SCORE,
    ENROLL_MIN_SHARPNESS,
)

ENROLL_MIN_DET_CONF = float(os.getenv("CAPTURE_MIN_DET_CONF", "0.88"))


def _sharpness(img: np.ndarray) -> float:
    if img is None or img.size == 0:
        return 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


class FaceRegistrar:
    def __init__(self, detector: FaceDetector, recognizer: FaceRecognizer) -> None:
        self._detector   = detector
        self._recognizer = recognizer

    def evaluate_enrollment(
        self,
        image: np.ndarray,
        min_det_conf: float | None = None,
        pick_largest_on_multiple: bool = False,
        min_sharpness: float | None = None,
    ) -> tuple[bool, str, float, np.ndarray | None, np.ndarray | None, np.ndarray | None]:
        """Returns (ok, msg, score, embedding, aligned_112, landmarks_detspace).

        The landmarks are in the detection space (INFER_WIDTH×INFER_HEIGHT) so
        callers can bin the pose via core.pose.estimate_pose without re-detecting.

        pick_largest_on_multiple: when True, a background false-positive doesn't
        block the frame — the largest (nearest) face is used. The guided webcam
        wizard sets this; targeted enrol keeps the stricter single-face rule.

        min_sharpness: optional Laplacian floor (defaults to ENROLL_MIN_SHARPNESS).
        The wizard passes a higher bar so auto-capture rejects soft frames.
        """
        faces = self._detector.detect(image)
        if not faces:
            return False, "No face detected.", 0.0, None, None, None
        if len(faces) > 1:
            if not pick_largest_on_multiple:
                return False, "Multiple faces detected.", 0.0, None, None, None
            faces = [max(faces, key=lambda f: float(f["bbox"][2]) * float(f["bbox"][3]))]

        face = faces[0]
        conf = float(face.get("confidence", 0.0))
        det_floor = ENROLL_MIN_DET_CONF if min_det_conf is None else float(min_det_conf)
        if conf < det_floor:
            return False, f"Detection confidence too low ({conf:.2f}).", 0.0, None, None, None

        # Align from the UNDISTORTED ORIGINAL image (true camera aspect) so the
        # embedding carries the real face proportions — matching the live path
        # (core.pipeline.process_frame), which also aligns from the original.
        # YuNet detects on an INPUT_WIDTH×INPUT_HEIGHT frame and returns landmarks
        # in that (squashed) space, so we scale them back into image space before
        # warping. Do NOT resize the image to INPUT_WIDTH×INPUT_HEIGHT first — that
        # 4:3 squash is exactly the distortion this design removes. All embedding
        # paths must stay on this geometry, or re-enrol everyone (see CLAUDE.md).
        landmarks = np.array(face["landmarks"], dtype=np.float32)  # detection space
        h, w = image.shape[:2]
        lm_img = landmarks * np.array(
            [w / float(INPUT_WIDTH), h / float(INPUT_HEIGHT)], dtype=np.float32)

        aligned = align_face(image, lm_img)
        if aligned is None:
            return False, "Could not align face.", 0.0, None, None, None
        embedding = self._recognizer.get_embedding(aligned)
        if embedding is None:
            return False, "Could not generate embedding.", 0.0, None, None, None

        sharp_floor = ENROLL_MIN_SHARPNESS if min_sharpness is None else float(min_sharpness)
        sharp = _sharpness(aligned)
        if sharp < sharp_floor:
            return False, f"Image too blurry (sharpness {sharp:.0f}).", 0.0, None, None, None

        sharp_score = min(1.0, sharp / 160.0)
        score       = round(0.35 * conf + 0.65 * sharp_score, 4)
        score       = min(1.0, max(0.0, score))
        return True, "ok", score, embedding, aligned, landmarks

    def prepare_embedding(
        self, image: np.ndarray,
    ) -> tuple[bool, str, np.ndarray | None, np.ndarray | None]:
        ok, msg, _, emb, aligned, _ = self.evaluate_enrollment(image)
        if not ok:
            return False, msg, None, None
        return True, "ok", emb, aligned

    @staticmethod
    def _pose_bin_for(landmarks: np.ndarray | None):
        """(yaw_bin, pitch_bin, yaw_deg, pitch_deg) from 640×480 landmarks, or Nones."""
        if landmarks is None:
            return None, None, None
        try:
            p = estimate_pose(landmarks, (INPUT_WIDTH, INPUT_HEIGHT))
            return p.bin, p.yaw_deg, p.pitch_deg
        except Exception:
            return None, None, None

    def _find_enrollment_conflict(
        self, embedding: np.ndarray, exclude_name: str | None = None,
    ) -> tuple[str | None, float]:
        best_name, best_score = self._recognizer.best_similarity(embedding, exclude_name)
        if best_name is not None and best_score >= ENROLL_CONFLICT_THRESHOLD:
            return best_name, best_score
        return None, best_score

    def register(self, name: str, image: np.ndarray) -> tuple[bool, str]:
        name = name.strip()
        if not name:
            return False, "Name cannot be empty."

        safe_name = _sanitize_name(name)

        ok, msg, score, embedding, aligned, landmarks = self.evaluate_enrollment(image)
        if not ok or embedding is None or aligned is None:
            return False, msg
        if score < ENROLL_MIN_REGISTER_SCORE:
            pct = int(ENROLL_MIN_REGISTER_SCORE * 100)
            return False, (
                f"Enrolment quality too low ({score:.0%}). "
                f"Use a sharp, frontal photo with good lighting (≥{pct}%)."
            )

        conflict_name, conflict_score = self._find_enrollment_conflict(embedding)
        if conflict_name:
            return False, (
                f"This face is too similar to existing employee "
                f"'{conflict_name}' ({conflict_score:.0%}). "
                f"Re-enrol with a clearer photo or remove the duplicate."
            )

        pose_bin, yaw_deg, pitch_deg = self._pose_bin_for(landmarks)
        self._recognizer.add_embedding(
            safe_name, embedding, pose_bin=pose_bin, score=score,
            source="photo", display_crop=aligned, yaw_deg=yaw_deg, pitch_deg=pitch_deg,
        )
        return True, f"'{name}' registered successfully."

    def rename(self, old_name: str, new_name: str) -> tuple[bool, str, str]:
        """Rename a person's on-disk identity key (the safe_name directory).

        This is NOT a cosmetic field — `safe_name` is the primary key every
        other table joins on (employee_zones, employee_designations,
        access_logs.employee_key — see CLAUDE.md "Where identity is stored").
        The caller (backend/main.py) is responsible for cascading the rename
        into those DB rows; this method only moves the biometric data itself.
        """
        old_name = (old_name or "").strip()
        new_name = (new_name or "").strip()
        if not old_name or not new_name:
            return False, "Name cannot be empty.", ""

        old_safe = _sanitize_name(old_name)
        new_safe = _sanitize_name(new_name)

        old_dir      = EMBEDDINGS_DIR / old_safe
        old_face_dir = FACES_DIR / old_safe
        old_legacy   = EMBEDDINGS_DIR / f"{old_safe}.npy"
        if not old_dir.exists() and not old_face_dir.exists() and not old_legacy.exists():
            return False, f"'{old_name}' not found in the system.", ""

        if old_safe == new_safe:
            # Sanitizes to the same key (e.g. just a display-casing tweak) —
            # nothing on disk to move.
            return True, f"'{new_name}' saved.", new_safe

        new_dir      = EMBEDDINGS_DIR / new_safe
        new_face_dir = FACES_DIR / new_safe
        new_legacy   = EMBEDDINGS_DIR / f"{new_safe}.npy"
        if new_dir.exists() or new_face_dir.exists() or new_legacy.exists():
            return False, f"'{new_name}' already exists — choose a different name.", ""

        if old_dir.exists():
            old_dir.rename(new_dir)
        if old_face_dir.exists():
            old_face_dir.rename(new_face_dir)
        if old_legacy.exists():
            old_legacy.rename(new_legacy)

        self._recognizer.reload_embeddings()
        return True, f"'{old_name}' renamed to '{new_name}'.", new_safe

    def delete(self, name: str) -> tuple[bool, str]:
        if not name:
            return False, "No name provided."
        safe_name = _sanitize_name(name.strip())
        npy_path  = EMBEDDINGS_DIR / f"{safe_name}.npy"
        person_dir = EMBEDDINGS_DIR / safe_name
        face_dir  = FACES_DIR / safe_name
        removed   = []
        if npy_path.exists():
            npy_path.unlink()
            removed.append("embedding")
        if person_dir.exists():
            shutil.rmtree(person_dir)
            removed.append("embeddings")
        if face_dir.exists():
            shutil.rmtree(face_dir)
            removed.append("face images")
        if not removed:
            return False, f"'{name}' not found in the system."
        self._recognizer.reload_embeddings()
        return True, f"'{name}' removed ({', '.join(removed)})."


def _sanitize_name(name: str) -> str:
    return re.sub(r"[^\w\-]", "_", name).lower()
