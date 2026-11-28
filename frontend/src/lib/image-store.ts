import fs from "node:fs/promises";
import path from "node:path";
import { backendDir } from "@/lib/repo-paths";

const PHOTO_PX = 640;
const THUMB_QUALITY = 78;
export const MEDIA_CACHE = "public, max-age=604800, immutable";
const PHOTO_CACHE = "private, max-age=300";

async function loadSharp(): Promise<any | null> {
  try {
    const mod = await import(/* webpackIgnore: true */ "sharp") as { default?: any };
    return mod.default ?? mod;
  } catch {
    return null;
  }
}

function contentType(filePath: string): string {
  const ext = path.extname(filePath).toLowerCase();
  if (ext === ".png") return "image/png";
  if (ext === ".webp") return "image/webp";
  if (ext === ".gif") return "image/gif";
  if (ext === ".jpg" || ext === ".jpeg") return "image/jpeg";
  return "application/octet-stream";
}

export function imageMagic(raw: Buffer): "jpg" | "png" | null {
  if (raw.length >= 3 && raw[0] === 0xff && raw[1] === 0xd8 && raw[2] === 0xff) return "jpg";
  if (
    raw.length >= 8 &&
    raw[0] === 0x89 && raw[1] === 0x50 && raw[2] === 0x4e && raw[3] === 0x47 &&
    raw[4] === 0x0d && raw[5] === 0x0a && raw[6] === 0x1a && raw[7] === 0x0a
  ) return "png";
  return null;
}

export function photoMaxBytes(envName: string): number {
  const n = Number(process.env[envName] || "");
  return Number.isFinite(n) && n > 0 ? n : 4 * 1024 * 1024;
}

/** Id-derived filename only. `dir` is chosen by the caller, never from the request. */
export function photoPath(dir: string, id: number, ext: string): string {
  return path.join(dir, `${id}.${ext}`);
}

export async function findPhoto(dir: string, id: number): Promise<string | null> {
  for (const ext of ["jpg", "png"]) {
    const file = photoPath(dir, id, ext);
    try {
      const st = await fs.stat(file);
      if (st.isFile()) return file;
    } catch {
      /* missing */
    }
  }
  return null;
}

async function removeBoth(dir: string, id: number): Promise<void> {
  for (const ext of ["jpg", "png"]) {
    try {
      await fs.unlink(photoPath(dir, id, ext));
    } catch {
      /* already gone */
    }
  }
}

export async function storeRosterPhoto(
  dir: string,
  id: number,
  raw: Buffer,
  maxBytes: number,
): Promise<{ ok: true; ext: string } | { ok: false; status: number; detail: string }> {
  if (!raw.length) return { ok: false, status: 400, detail: "Empty file." };
  if (raw.length > maxBytes) {
    return { ok: false, status: 400, detail: `Image is too large (max ${Math.floor(maxBytes / (1024 * 1024))} MB).` };
  }
  await fs.mkdir(dir, { recursive: true });
  const sharp = await loadSharp();
  if (sharp) {
    try {
      const img = sharp(raw, { failOn: "none" });
      const meta = await img.metadata();
      const width = meta.width || 0;
      const height = meta.height || 0;
      if (!width || !height) return { ok: false, status: 400, detail: "That file is not a readable image." };
      const side = Math.min(width, height);
      const encoded = await img
        .extract({ left: Math.floor((width - side) / 2), top: Math.floor((height - side) / 2), width: side, height: side })
        .resize(PHOTO_PX, PHOTO_PX, { fit: "fill" })
        .jpeg({ quality: 90 })
        .toBuffer();
      await removeBoth(dir, id);
      await fs.writeFile(photoPath(dir, id, "jpg"), encoded);
      return { ok: true, ext: "jpg" };
    } catch {
      return { ok: false, status: 400, detail: "That file is not a readable image." };
    }
  }
  const ext = imageMagic(raw);
  if (!ext) return { ok: false, status: 400, detail: "That file is not a readable image." };
  await removeBoth(dir, id);
  await fs.writeFile(photoPath(dir, id, ext), raw);
  return { ok: true, ext };
}

export async function deleteRosterPhoto(dir: string, id: number): Promise<void> {
  await removeBoth(dir, id);
}

/**
 * A stored event path may be served only when it resolves inside backend/ and has no `..`.
 * Relative names are tried under backend/ and backend/captured_faces/.
 */
export async function resolveBackendFile(stored: string): Promise<string | null> {
  if (!stored || stored.includes("..")) return null;
  const root = path.resolve(backendDir());
  const candidates = path.isAbsolute(stored)
    ? [path.resolve(stored)]
    : [path.resolve(root, stored), path.resolve(root, "captured_faces", stored)];
  for (const abs of candidates) {
    const rel = path.relative(root, abs);
    if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) continue;
    try {
      const st = await fs.stat(abs);
      if (st.isFile()) return abs;
    } catch {
      /* try the next candidate */
    }
  }
  return null;
}

async function thumbPath(src: string, width: number): Promise<string | null> {
  const sharp = await loadSharp();
  if (!sharp) return null;
  const clamped = Math.max(32, Math.min(width, 960));
  const out = path.join(path.dirname(src), ".thumbs", `${path.parse(src).name}_w${clamped}.jpg`);
  try {
    const [srcStat, outStat] = await Promise.all([fs.stat(src), fs.stat(out).catch(() => null)]);
    if (outStat && outStat.mtimeMs >= srcStat.mtimeMs) return out;
    await fs.mkdir(path.dirname(out), { recursive: true });
    await sharp(src).resize({ width: clamped, withoutEnlargement: true }).jpeg({ quality: THUMB_QUALITY }).toFile(out);
    return out;
  } catch {
    return null;
  }
}

export async function imageResponse(
  filePath: string,
  width: number,
  cache: string,
): Promise<Response> {
  let serve = filePath;
  let type = contentType(filePath);
  if (width > 0) {
    const thumb = await thumbPath(filePath, width);
    if (thumb) {
      serve = thumb;
      type = "image/jpeg";
      cache = MEDIA_CACHE;
    }
  }
  const bytes = await fs.readFile(serve);
  return new Response(bytes, { headers: { "Content-Type": type, "Cache-Control": cache } });
}

export function photoCache(): string {
  return PHOTO_CACHE;
}

export function vehiclePhotoDir(): string {
  return path.join(backendDir(), "vehicle_photos");
}

export function lifterPhotoDir(): string {
  return path.join(backendDir(), "lifter_photos");
}
