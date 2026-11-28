import fs from "node:fs";
import path from "node:path";

/** Repo root whether Next was started from frontend/ or the repository root. */
export function repoRoot(): string {
  const cwd = process.cwd();
  if (fs.existsSync(path.join(cwd, "backend")) && fs.existsSync(path.join(cwd, "data"))) return cwd;
  return path.resolve(cwd, "..");
}

export function backendDir(): string {
  return path.join(repoRoot(), "backend");
}

export function embeddingsDir(): string {
  return path.join(repoRoot(), "data", "embeddings");
}

export function facesDir(): string {
  return path.join(repoRoot(), "data", "faces");
}

export function augmentDir(): string {
  return path.join(backendDir(), "captured_faces", "augment");
}

/** Same rule as vision/face_recognition/register.py::_sanitize_name. */
export function sanitizeName(name: string): string {
  return name.replace(/[^\p{L}\p{N}_\-]/gu, "_").toLowerCase();
}

function exists(p: string): boolean {
  try {
    fs.accessSync(p);
    return true;
  } catch {
    return false;
  }
}

/** People with at least one stored embedding. Mirrors list_enrolled_names(). */
export function listEnrolledNames(): string[] {
  const root = embeddingsDir();
  if (!exists(root)) return [];
  const names = new Set<string>();
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    if (entry.isFile() && entry.name.endsWith(".npy")) names.add(entry.name.slice(0, -4));
    if (entry.isDirectory()) {
      const person = path.join(root, entry.name);
      if (fs.readdirSync(person).some((file) => file.endsWith(".npy"))) names.add(entry.name);
    }
  }
  return [...names].sort();
}

/**
 * Move one person's biometric folders the way FaceRegistrar.rename does.
 * Renames only the old directory or legacy file onto a path that does not exist yet.
 */
function insideDir(root: string, target: string): boolean {
  const rel = path.relative(path.resolve(root), path.resolve(target));
  return Boolean(rel) && !rel.startsWith("..") && !path.isAbsolute(rel);
}

export function moveIdentityFiles(
  oldSafe: string,
  newSafe: string,
  oldLabel: string,
  newLabel: string,
): { ok: true; message: string } | { ok: false; status: number; detail: string } {
  const emb = embeddingsDir();
  const faces = facesDir();
  const oldDir = path.join(emb, oldSafe);
  const oldFace = path.join(faces, oldSafe);
  const oldLegacy = path.join(emb, `${oldSafe}.npy`);
  if (!oldSafe || !newSafe || !insideDir(emb, oldDir) || !insideDir(faces, oldFace) || !insideDir(emb, oldLegacy)) {
    return { ok: false, status: 400, detail: "Name cannot be empty." };
  }
  if (!exists(oldDir) && !exists(oldFace) && !exists(oldLegacy)) {
    return { ok: false, status: 404, detail: `'${oldLabel}' not found in the system.` };
  }
  if (oldSafe === newSafe) {
    return { ok: true, message: "same" };
  }
  const newDir = path.join(emb, newSafe);
  const newFace = path.join(faces, newSafe);
  const newLegacy = path.join(emb, `${newSafe}.npy`);
  if (!insideDir(emb, newDir) || !insideDir(faces, newFace) || !insideDir(emb, newLegacy)) {
    return { ok: false, status: 400, detail: "Name cannot be empty." };
  }
  if (exists(newDir) || exists(newFace) || exists(newLegacy)) {
    return { ok: false, status: 409, detail: `'${newLabel}' already exists — choose a different name.` };
  }
  if (exists(oldDir)) fs.renameSync(oldDir, newDir);
  if (exists(oldFace)) fs.renameSync(oldFace, newFace);
  if (exists(oldLegacy)) fs.renameSync(oldLegacy, newLegacy);
  return { ok: true, message: "moved" };
}

export function undoIdentityMove(oldSafe: string, newSafe: string): void {
  if (oldSafe === newSafe) return;
  const emb = embeddingsDir();
  const faces = facesDir();
  const pairs: [string, string][] = [
    [path.join(emb, newSafe), path.join(emb, oldSafe)],
    [path.join(faces, newSafe), path.join(faces, oldSafe)],
    [path.join(emb, `${newSafe}.npy`), path.join(emb, `${oldSafe}.npy`)],
  ];
  for (const [from, to] of pairs) {
    if (exists(from) && !exists(to)) fs.renameSync(from, to);
  }
}

export function moveAugmentDir(oldSafe: string, newSafe: string): void {
  const root = augmentDir();
  const from = path.join(root, oldSafe);
  const to = path.join(root, newSafe);
  if (!insideDir(root, from) || !insideDir(root, to)) return;
  if (exists(from) && !exists(to)) fs.renameSync(from, to);
}
