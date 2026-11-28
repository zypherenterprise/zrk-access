"use client";

/**
 * Premium Face-ID-style guided enrolment (Phase 1).
 *
 * Sequential one-pose-at-a-time flow (5 cardinals + 4 easy corners). MediaPipe + uploads run
 * on a centre-cropped 960×540 canvas (no stretch), the SAME aspect-correct
 * 16:9 geometry the backend aligns in. Phone cameras are often portrait; we
 * crop, never squash, so enrolments still match the gate. Backend
 * /api/faces/enroll/* remains the source of truth for quality + pose windows.
 */

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useCallback, useEffect, useRef, useMemo } from "react";
import type { CSSProperties } from "react";
import {
  Camera, CheckCircle, XCircle, UserCheck, ChevronRight, ShieldAlert,
  ArrowUp, ArrowDown, ArrowLeft, ArrowRight,
  ArrowUpLeft, ArrowUpRight, ArrowDownLeft, ArrowDownRight,
} from "lucide-react";
import type { FaceLandmarker as FaceLandmarkerT } from "@mediapipe/tasks-vision";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE as API } from "@/lib/api";
import { cn } from "@/lib/utils";
import { DESIGNATION_OPTIONS, OTHER_DESIGNATION } from "@/lib/designations";

interface Zone { id: number; name: string; description: string; }
interface Props { open: boolean; onClose: () => void; onSuccess: () => void; }

type PoseSpec = { yaw_min: number; yaw_max: number; pitch_min: number; pitch_max: number };
type LivePose = { yaw: number; pitch: number; ok: boolean; cx: number; cy: number; ts: number };
type Step = "details" | "capture" | "review";
type GuidePhase =
  | "loading"
  | "looking_for_face"
  | "guide"
  | "hold"
  | "capturing"
  | "perfect"
  | "complete";

const SEQUENCE = [
  "center", "left", "right", "up", "down",
  "up-left", "up-right", "down-left", "down-right",
] as const;

// Aspect-correct 16:9 capture (matches the camera + backend detection geometry).
// Do NOT revert to 640×480, that reintroduces the horizontal squash the
// align-from-original fix removed, and enrolments would no longer match live.
const INFER_W = 960;
const INFER_H = 540;
const JPEG_Q = 0.92;             // keep more detail on phone JPEGs (backend still quality-gates)
const MP_INTERVAL_MS = 66;       // ~15 Hz MediaPipe
const IS_TOUCH = typeof window !== "undefined"
  && window.matchMedia("(pointer: coarse)").matches;
// Phone hands shake, shorter hold, slightly looser motion. Backend still
// rejects blur / wrong pose; we pick the sharpest frame in the hold window.
const HOLD_MS = IS_TOUCH ? 280 : 420;
const HOLD_MS_DIAG = IS_TOUCH ? 140 : 200;
const HOLD_MS_UP = IS_TOUCH ? 180 : 260;
const MOTION_MAX = IS_TOUCH ? 7.2 : 5.0;   // px/frame in 960×540 after EMA
const MOTION_MAX_DIAG = IS_TOUCH ? 10.0 : 8.0;
const MOTION_MAX_UP = IS_TOUCH ? 9.0 : 7.0;
// Client↔backend slack on the pose window. MediaPipe's landmarks and YuNet's
// disagree slightly (poseBias corrects the systematic part), so arm the capture a
// hair before the window rather than dead on its edge. Any wider and the client
// shoots poses the backend rejects, which is what made the status line thrash.
const WINDOW_SLACK = 0.03;
const WINDOW_SLACK_DIAG = 0.08;
// Up* pitch_max is the hard edge YuNet under-reports. Tight arming uses almost
// no pitch slack so we only fire when MediaPipe is clearly chin-up; hold uses
// a little so handheld shake doesn't drop the pose.
const WINDOW_SLACK_UP_PITCH = 0.008;
const WINDOW_SLACK_HOLD = 2.2;
const SHARP_MIN = 22;            // client Laplacian, reject only badly soft frames
const SHARP_GOOD_FRAMES = 2;     // consecutive OK frames after hold
const REJECT_COOLDOWN_MS = 350;
// Hard cap on one /frame round-trip. The backend evaluates under the shared
// FACE_MODEL_LOCK (every camera contends for it) and only gives up after 30 s;
// with no client-side bound the wizard sat in "capturing", meter full, buttons
// disabled, guidance loop parked, for as long as that request took. Abort and
// re-arm instead: the hold window is still valid, so the retry is near-instant.
const SHOT_TIMEOUT_MS = 10_000;
const ENCODE_TIMEOUT_MS = 3_000;
// Backend ENROLL_FRAME_MIN_INTERVAL (0.30 s) + slack. A rate-limited reply used
// to re-fire ~2 frames later, straight into the same limit.
const RATE_LIMIT_RETRY_MS = 340;
// A new secondary message must persist this long before it replaces the current
// one, AND the current one must have been visible at least MIN_SHOW. Together
// they put a hard floor on how fast the line can change.
const STATUS_DEBOUNCE_MS = 260;
const STATUS_MIN_SHOW_MS = 750;
const FLASH_MS = 280;
const SCRIPTED_INTERVAL_MS = 900;

const isDiag = (bin: string) => bin.includes("-");
const isCardinalTilt = (bin: string) => bin === "up" || bin === "down";
const isHardPose = (bin: string) => isCardinalTilt(bin) || isDiag(bin);
// Last-resort skip so a corner cannot trap someone; the backend accepts
// a small turn+chin on the first good shot, so this rarely fires.
const HARD_AUTO_SKIP_AFTER = 4;
const HARD_AUTO_SKIP_MS = 18_000;

const INSTRUCTIONS: Record<string, string> = {
  center: "Look straight ahead",
  left: "Slowly turn your head to the left",
  right: "Slowly turn your head to the right",
  up: "Raise your chin toward the ceiling",
  down: "Lower your chin slightly",
  "up-left": "Turn a little left and look slightly up",
  "up-right": "Turn a little right and look slightly up",
  "down-left": "Turn a little left and look slightly down",
  "down-right": "Turn a little right and look slightly down",
};

/**
 * Screen-space arrow on the CSS-mirrored preview (acts like a mirror):
 * "turn left" → point to the left side of the screen, etc.
 */
const ARROW: Record<string, { x: number; y: number }> = {
  center: { x: 0, y: 0 },
  left: { x: -1, y: 0 },
  right: { x: 1, y: 0 },
  up: { x: 0, y: -1 },
  down: { x: 0, y: 1 },
  "up-left": { x: -1, y: -1 },
  "up-right": { x: 1, y: -1 },
  "down-left": { x: -1, y: 1 },
  "down-right": { x: 1, y: 1 },
};

const ARROW_ICON: Record<string, typeof ArrowLeft> = {
  left: ArrowLeft,
  right: ArrowRight,
  up: ArrowUp,
  down: ArrowDown,
  "up-left": ArrowUpLeft,
  "up-right": ArrowUpRight,
  "down-left": ArrowDownLeft,
  "down-right": ArrowDownRight,
};

// Fallback only, /enroll/start serves the authoritative windows. Keep the yaw
// floors in step with backend `_enroll_pose_specs()`: below ~0.18 the left/right
// bins overlap the centre window and fire while the subject looks straight ahead.
const DEFAULT_SPECS: Record<string, PoseSpec> = {
  center: { yaw_min: -0.12, yaw_max: 0.12, pitch_min: -0.16, pitch_max: 0.16 },
  left: { yaw_min: 0.18, yaw_max: 2, pitch_min: -0.28, pitch_max: 0.28 },
  right: { yaw_min: -2, yaw_max: -0.18, pitch_min: -0.28, pitch_max: 0.28 },
  up: { yaw_min: -0.28, yaw_max: 0.28, pitch_min: -2, pitch_max: 0 },
  down: { yaw_min: -0.28, yaw_max: 0.28, pitch_min: 0.02, pitch_max: 2 },
  "up-left": { yaw_min: 0.06, yaw_max: 2, pitch_min: -2, pitch_max: 0 },
  "up-right": { yaw_min: -2, yaw_max: -0.06, pitch_min: -2, pitch_max: 0 },
  "down-left": { yaw_min: 0.06, yaw_max: 2, pitch_min: 0.008, pitch_max: 2 },
  "down-right": { yaw_min: -2, yaw_max: -0.06, pitch_min: 0.008, pitch_max: 2 },
};

function livePoseFrom(pts: { x: number; y: number }[]): LivePose | null {
  if (pts.length < 468) return null;
  const P = (i: number) => ({ x: pts[i].x * INFER_W, y: pts[i].y * INFER_H });
  const mid = (a: number, b: number) => {
    const p = P(a), q = P(b);
    return { x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 };
  };
  const e1 = mid(33, 133), e2 = mid(362, 263);
  const [re, le] = e1.x <= e2.x ? [e1, e2] : [e2, e1];
  const eyeDist = Math.hypot(le.x - re.x, le.y - re.y);
  if (eyeDist < 1e-3) return null;
  const eyeCx = (re.x + le.x) / 2, eyeCy = (re.y + le.y) / 2;
  // De-roll: measure nose/mouth in the eye-line frame (mirrors backend
  // estimate_pose(deroll=True)). Without this a head TILTED ear-to-shoulder
  // swings the nose, which sits below the eye line, sideways, and "tilt toward
  // the upper left" read as "turned right", so the arrow fought the user.
  const th = Math.atan2(le.y - re.y, le.x - re.x);
  const c = Math.cos(th), s = Math.sin(th);
  const deroll = (p: { x: number; y: number }) => {
    const dx = p.x - eyeCx, dy = p.y - eyeCy;
    return { x: eyeCx + dx * c + dy * s, y: eyeCy - dx * s + dy * c };
  };
  const nose = deroll(P(1)), mouth = deroll(mid(61, 291));
  const span = Math.max(mouth.y - eyeCy, 1e-3);
  return {
    yaw: (nose.x - eyeCx) / eyeDist,
    pitch: (nose.y - eyeCy) / span - 0.5,
    // Mouth still below eyes is enough, chin-up moves the nose above the eyes.
    ok: mouth.y > eyeCy,
    cx: eyeCx, cy: eyeCy,
    ts: performance.now(),
  };
}

/**
 * Is the live pose inside the bin's acceptance window (± slack)?
 *
 * This replaces a graded 0→1 "proximity" score that could not work: the windows
 * are half-open, with ±2 standing in for "no outer bound", so the normalizing
 * half-width came out ~1.0 and the falloff ~1.8 wide. Every pose then scored as
 * nearly-in-position, a dead-centre face scored 0.96 against the `left` window
 * (gate: 0.72), and a face turned fully the *other* way still scored 0.79. The
 * gate was a no-op, so the wizard captured frontal crops into the left/right
 * bins and let the backend do the rejecting.
 */
function inWindow(
  yaw: number, pitch: number, spec: PoseSpec,
  slack: number, pitchSlack?: number,
): boolean {
  const ps = pitchSlack ?? slack;
  return yaw >= spec.yaw_min - slack && yaw <= spec.yaw_max + slack
    && pitch >= spec.pitch_min - ps && pitch <= spec.pitch_max + ps;
}

/**
 * Live coaching text that matches backend `_pose_hint_for_label`.
 * The overlay arrow is NOT driven from this, it is locked to the target
 * pose (see DirectionHint) so it cannot hop as the face moves.
 *
 * For a CARDINAL target only the dominant-error axis is voiced. A diagonal
 * needs both (turn + chin).
 */
function poseCoach(yaw: number, pitch: number, spec: PoseSpec, diagonal: boolean, upTarget = false): {
  text: string; error: number;
} {
  const ey = yaw < spec.yaw_min ? spec.yaw_min - yaw
    : yaw > spec.yaw_max ? yaw - spec.yaw_max : 0;
  const ep = pitch < spec.pitch_min ? spec.pitch_min - pitch
    : pitch > spec.pitch_max ? pitch - spec.pitch_max : 0;
  const error = Math.hypot(ey, ep);
  if (ey === 0 && ep === 0) return { text: "Hold still…", error: 0 };

  const yawText = yaw < spec.yaw_min ? "Turn a bit more to your left" : "Turn a bit more to your right";
  const pitchText = pitch < spec.pitch_min
    ? "Lower your chin a little"
    : (upTarget ? "Raise your chin toward the ceiling" : "Raise your chin a little");

  const useYaw = ey > 0 && (diagonal || ey >= ep);
  const usePitch = ep > 0 && (diagonal || ep > ey);
  const parts: string[] = [];
  if (useYaw) parts.push(yawText);
  if (usePitch) parts.push(pitchText);
  return { text: parts.join(", then "), error };
}

/**
 * Pitch bins are relative to the centre shot (mirrors backend
 * `_effective_enroll_spec`): "up" means "at least `rel` above YOUR resting
 * pitch", not an absolute bound that depends on where the phone is held.
 */
function effectivePoseSpec(
  target: string, spec: PoseSpec,
  center: { yaw: number; pitch: number } | null,
  rel: { card: number; diag: number },
): PoseSpec {
  if (!center) return spec;
  const r = isDiag(target) ? rel.diag : rel.card;
  if (target.startsWith("up")) return { ...spec, pitch_max: center.pitch - r };
  if (target.startsWith("down")) return { ...spec, pitch_min: center.pitch + r };
  return spec;
}

/** Mirrors backend `_tilt_pose_close_enough` so corners fire on a small turn+chin. */
function tiltCloseEnough(
  yaw: number,
  pitch: number,
  target: string,
  center: { yaw: number; pitch: number } | null,
): boolean {
  if (!target.startsWith("up") && !target.startsWith("down")) return false;
  const cp = center?.pitch ?? 0;
  if (isDiag(target)) {
    if (target.includes("left") && yaw < 0.02) return false;
    if (target.includes("right") && yaw > -0.02) return false;
    if (target.startsWith("up")) return pitch <= (center ? cp - 0.004 : 0.08);
    return pitch >= (center ? cp + 0.004 : -0.02);
  }
  if (target === "up") return pitch <= (center ? cp - 0.006 : 0.05);
  return pitch >= (center ? cp + 0.006 : 0);
}

const clampAbs = (v: number, lim: number) => Math.max(-lim, Math.min(lim, v));

/**
 * Pull every FINITE bound of a window inward by `m` (open-ended ±2 bounds are
 * left alone). Used to demand a clearer pose after the backend has rejected a
 * shot the client thought was in-window, see armMarginRef.
 */
function shrinkSpec(spec: PoseSpec, m: number, opts?: { pitch?: boolean }): PoseSpec {
  if (m <= 0) return spec;
  const fin = (v: number) => Math.abs(v) < 1.5;
  const pitch = opts?.pitch !== false;
  return {
    yaw_min: fin(spec.yaw_min) ? spec.yaw_min + m : spec.yaw_min,
    yaw_max: fin(spec.yaw_max) ? spec.yaw_max - m : spec.yaw_max,
    pitch_min: pitch && fin(spec.pitch_min) ? spec.pitch_min + m : spec.pitch_min,
    pitch_max: pitch && fin(spec.pitch_max) ? spec.pitch_max - m : spec.pitch_max,
  };
}
// Per consecutive wrong_pose rejection on a target, and the cap.
const ARM_MARGIN_STEP = 0.015;
const ARM_MARGIN_MAX = 0.06;

/**
 * Centre-crop the webcam into the 16:9 infer box WITHOUT stretching.
 * Phone cameras are often 9:16 / 4:3; drawing that into 960×540 squashes
 * the face and makes every angle miss the backend window.
 */
function sourceCrop(vw: number, vh: number): { sx: number; sy: number; sw: number; sh: number } {
  const srcAspect = vw / vh;
  const dstAspect = INFER_W / INFER_H;
  if (srcAspect > dstAspect) {
    const sw = vh * dstAspect;
    return { sx: (vw - sw) / 2, sy: 0, sw, sh: vh };
  }
  const sh = vw / dstAspect;
  return { sx: 0, sy: (vh - sh) / 2, sw: vw, sh };
}

/** canvas.toBlob as a promise that cannot hang: rejects on null or after timeoutMs. */
function canvasToJpeg(canvas: HTMLCanvasElement, timeoutMs: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("encode_timeout")), timeoutMs);
    try {
      canvas.toBlob((b) => {
        clearTimeout(timer);
        if (b) resolve(b);
        else reject(new Error("encode_failed"));
      }, "image/jpeg", JPEG_Q);
    } catch (e) {
      clearTimeout(timer);
      reject(e);
    }
  });
}

/** Cheap centre-crop sharpness (Laplacian-ish variance) on the 960×540 canvas. */
function canvasSharpness(canvas: HTMLCanvasElement): number {
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return 0;
  const w = canvas.width, h = canvas.height;
  const cw = Math.max(32, Math.floor(w * 0.42));
  const ch = Math.max(40, Math.floor(h * 0.52));
  const sx = Math.floor((w - cw) / 2);
  const sy = Math.floor((h - ch) / 2);
  const { data } = ctx.getImageData(sx, sy, cw, ch);
  const gray = new Float32Array(cw * ch);
  for (let i = 0, j = 0; i < data.length; i += 4, j++) {
    gray[j] = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
  }
  let sum = 0, sumSq = 0, n = 0;
  for (let y = 1; y < ch - 1; y++) {
    for (let x = 1; x < cw - 1; x++) {
      const i = y * cw + x;
      const lap = (
        -4 * gray[i]
        + gray[i - 1] + gray[i + 1]
        + gray[i - cw] + gray[i + cw]
      );
      sum += lap;
      sumSq += lap * lap;
      n++;
    }
  }
  if (n < 1) return 0;
  const mean = sum / n;
  return sumSq / n - mean * mean;
}

function playCaptureBeep() {
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx();
    const o = ctx.createOscillator();
    const g = ctx.createGain();
    o.type = "sine";
    o.frequency.value = 880;
    g.gain.value = 0.04;
    o.connect(g);
    g.connect(ctx.destination);
    o.start();
    g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.12);
    o.stop(ctx.currentTime + 0.13);
    setTimeout(() => ctx.close().catch(() => {}), 200);
  } catch { /* optional */ }
}

/* ── Segmented progress ring around the face oval ─────────────────────────── */
function ProgressRing({ captured, total, pulse }: {
  captured: string[]; total: readonly string[]; pulse: boolean;
}) {
  const S = 280, C = S / 2;
  const RX = S * 0.30, RY = S * 0.38;
  const n = total.length;
  const gap = 0.012;
  const seg = (1 - gap * n) / n;
  let offset = 0;
  return (
    <svg viewBox={`0 0 ${S} ${S}`} className="absolute inset-0 w-full h-full pointer-events-none">
      <ellipse cx={C} cy={C} rx={RX} ry={RY} fill="none"
        stroke="rgba(255,255,255,0.18)" strokeWidth={2.5} />
      {total.map((bin) => {
        const done = captured.includes(bin);
        const dash = `${seg} ${1 - seg}`;
        const el = (
          <ellipse key={bin} cx={C} cy={C} rx={RX} ry={RY} fill="none"
            stroke={done ? "rgb(74,222,128)" : "rgba(255,255,255,0.12)"}
            strokeWidth={done ? 4 : 3}
            strokeLinecap="butt"
            pathLength={1}
            strokeDasharray={dash}
            strokeDashoffset={-offset}
            transform={`rotate(-90 ${C} ${C})`}
            style={{ transition: "stroke 0.35s ease" }}
          />
        );
        offset += seg + gap;
        return el;
      })}
      {pulse && (
        <ellipse cx={C} cy={C} rx={RX} ry={RY} fill="none"
          stroke="rgb(255,255,255)" strokeWidth={5} opacity={0.85}>
          <animate attributeName="opacity" values="0.9;0;0.9" dur="0.45s" repeatCount="1" />
        </ellipse>
      )}
    </svg>
  );
}

function DirectionHint({ target }: { target: string }) {
  const a = ARROW[target];
  const Icon = ARROW_ICON[target];
  if (!a || !Icon || (a.x === 0 && a.y === 0)) return null;
  const mag = Math.hypot(a.x, a.y) || 1;
  const nx = a.x / mag, ny = a.y / mag;
  // Pin to the oval rim in the TARGET direction. left/top % are relative to
  // the oval, so the arrow stays on the same compass point at every size , 
  // it must not follow live pose error (that is what made it hop).
  return (
    <div
      className="pointer-events-none absolute z-10 flex h-12 w-12 items-center justify-center rounded-full bg-white/95 shadow-lg"
      style={{
        left: `calc(50% + ${nx * 46}%)`,
        top: `calc(50% + ${ny * 46}%)`,
        transform: "translate(-50%, -50%)",
      }}
    >
      <Icon size={28} strokeWidth={3} className="text-red-600 drop-shadow-sm" />
    </div>
  );
}

/**
 * "Character" pose-demo avatar, a simple illustrated face whose features
 * shift toward the target direction (looping back to neutral) so a
 * non-technical person can watch the motion and copy it, rather than
 * interpret an abstract arrow alone. Pure inline SVG + CSS: no image
 * assets to ship or keep in sync with the pose list.
 */
function PoseAvatar({ target, done }: { target: string; done: boolean }) {
  const a = ARROW[target] ?? { x: 0, y: 0 };
  // Feature-shift amount (SVG user units), kept modest so the face still reads
  // as a face. No in-plane rotation, even for diagonals: the demo used to roll
  // the face 6 deg, which taught an ear-to-shoulder tilt, the one motion the
  // yaw/pitch bins cannot accept (see INSTRUCTIONS).
  const dx = a.x * 9;
  const dy = a.y * 7;
  const rot = 0;
  // Eyebrow lift communicates "up"/"down" better than translation alone.
  const browDy = target === "up" || target.startsWith("up-") ? -1.6
    : target === "down" || target.startsWith("down-") ? 1.2 : 0;

  return (
    <div className="flex flex-col items-center gap-2">
      <div
        className={cn(
          "relative w-24 h-24 rounded-full flex items-center justify-center transition-colors",
          done ? "bg-success/15 ring-2 ring-success/50" : "bg-sky-500/10 ring-2 ring-sky-400/40",
        )}
      >
        <svg viewBox="0 0 64 64" className="w-20 h-20">
          {/* Head */}
          <ellipse cx="32" cy="33" rx="20" ry="22" fill="hsl(var(--card))" stroke="hsl(var(--border))" strokeWidth="1.5" />
          {/* Ears */}
          <ellipse cx="11.5" cy="33" rx="2.6" ry="4.5" fill="hsl(var(--card))" stroke="hsl(var(--border))" strokeWidth="1.2" />
          <ellipse cx="52.5" cy="33" rx="2.6" ry="4.5" fill="hsl(var(--card))" stroke="hsl(var(--border))" strokeWidth="1.2" />
          {/* Hair */}
          <path d="M13 26 C14 12, 50 12, 51 26 C51 20, 32 15, 32 15 C32 15, 13 20, 13 26 Z" fill="hsl(var(--muted-foreground))" opacity="0.55" />
          {/* Moving facial features, this group is what animates toward the pose */}
          <g
            className="pose-demo-group"
            style={{
              "--pose-dx": `${dx}px`,
              "--pose-dy": `${dy}px`,
              "--pose-rot": `${rot}deg`,
            } as CSSProperties}
          >
            {/* Eyebrows */}
            <path d={`M22 ${26 + browDy} q4 -2.2 8 0`} stroke="hsl(var(--muted-foreground))" strokeWidth="1.6" fill="none" strokeLinecap="round" />
            <path d={`M34 ${26 + browDy} q4 -2.2 8 0`} stroke="hsl(var(--muted-foreground))" strokeWidth="1.6" fill="none" strokeLinecap="round" />
            {/* Eyes */}
            <circle cx="25" cy="31" r="2.4" fill="hsl(var(--foreground))" />
            <circle cx="39" cy="31" r="2.4" fill="hsl(var(--foreground))" />
            {/* Nose */}
            <path d="M32 33 L29.5 41 Q32 43 34.5 41 Z" fill="none" stroke="hsl(var(--muted-foreground))" strokeWidth="1.4" strokeLinejoin="round" />
            {/* Mouth */}
            <path d="M25 47 Q32 51 39 47" stroke="hsl(var(--foreground))" strokeWidth="2" fill="none" strokeLinecap="round" />
          </g>
        </svg>
        {done && (
          <div className="absolute -bottom-1 -right-1 w-7 h-7 rounded-full bg-success flex items-center justify-center ring-2 ring-card">
            <CheckCircle size={16} className="text-white" />
          </div>
        )}
      </div>
    </div>
  );
}

export default function EnrollWizard({ open, onClose, onSuccess }: Props) {
  const [step, setStep] = useState<Step>("details");
  const [name, setName] = useState("");
  const [zones, setZones] = useState<Zone[]>([]);
  const [selectedZones, setSelectedZones] = useState<number[]>([]);
  const [designation, setDesignation] = useState<string>(DESIGNATION_OPTIONS[0]);
  const [customDesignation, setCustomDesignation] = useState("");
  const [employeeCode, setEmployeeCode] = useState("");

  const [targets, setTargets] = useState<string[]>([...SEQUENCE]);
  const [minBins, setMinBins] = useState(1);
  const [poseSpecs, setPoseSpecs] = useState<Record<string, PoseSpec>>(DEFAULT_SPECS);
  const [targetIdx, setTargetIdx] = useState(0);
  const [captured, setCaptured] = useState<string[]>([]);
  const [phase, setPhase] = useState<GuidePhase>("loading");
  const [statusLine, setStatusLine] = useState("Getting ready…");
  const [flash, setFlash] = useState(false);
  const [camError, setCamError] = useState<string | null>(null);
  const [mpMode, setMpMode] = useState<"loading" | "live" | "scripted">("loading");
  const [committing, setCommitting] = useState(false);
  const [commitStatus, setCommitStatus] = useState<{ kind: "ok" | "retry"; msg: string } | null>(null);
  const [retryingCam, setRetryingCam] = useState(false);
  const [coach, setCoach] = useState<{ approach: number; hold: number }>({
    approach: 0, hold: 0,
  });

  const videoRef = useRef<HTMLVideoElement>(null);
  const inferCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const burstCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const burstSharpRef = useRef(-1);
  const streamRef = useRef<MediaStream | null>(null);
  const landmarkerRef = useRef<FaceLandmarkerT | null>(null);
  const rafRef = useRef<number | null>(null);
  const scriptedRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const sessionRef = useRef<string | null>(null);
  const busyRef = useRef(false);
  const lastMpRef = useRef(0);
  const holdStartRef = useRef<number | null>(null);
  const capturedRef = useRef<string[]>([]);
  const poseRef = useRef<LivePose | null>(null);
  const prevCentroidRef = useRef<{ x: number; y: number; ts: number } | null>(null);
  const motionRef = useRef(0);
  // MediaPipe→YuNet calibration. `base` is the systematic offset (camera
  // off-axis, landmark definitions) and is set outright by the accepted centre
  // shot, the one pose where both landmarkers are reliable. `per[target]` is a
  // residual learned only from that target's own shots. A single global bias
  // nudged by every shot let a few rejected chin-up frames (where YuNet's 5
  // points disagree with MediaPipe in a pose-specific way) skew the YAW bias , 
  // which then told the user to turn on "up" and swore they were already turned
  // on "up-left". Each is clamped so one bad shot cannot run guidance off-screen.
  const poseBiasRef = useRef<{
    base: { yaw: number; pitch: number };
    per: Record<string, { yaw: number; pitch: number }>;
  }>({ base: { yaw: 0, pitch: 0 }, per: {} });
  // Backend ratios of the accepted centre shot, the reference the relative
  // pitch bins are measured from (see effectivePoseSpec).
  const centerPoseRef = useRef<{ yaw: number; pitch: number } | null>(null);
  const pitchRelRef = useRef({ card: 0.028, diag: 0.012 });
  const poseMissesRef = useRef<Record<string, number>>({});
  const hardSinceRef = useRef<number | null>(null);
  // How much further inside the window a target must sit before we fire again,
  // grown by each consecutive wrong_pose rejection and cleared on accept. Breaks
  // the "Raise your chin… / Capturing…" loop: the client believed a pose was in
  // window, the backend said no, and nothing changed before the next shot.
  const armMarginRef = useRef<Record<string, number>>({});
  // Opposite of armMargin for up*: each wrong_pose WIDENs the client pitch
  // window so we keep firing while the backend grows its own slack.
  const pitchEaseRef = useRef<Record<string, number>>({});
  const targetIdxRef = useRef(0);
  const targetsRef = useRef<string[]>([...SEQUENCE]);
  const specsRef = useRef<Record<string, PoseSpec>>(DEFAULT_SPECS);
  const phaseRef = useRef<GuidePhase>("loading");
  const perfectUntilRef = useRef(0);
  const skippedRef = useRef<Set<string>>(new Set());
  const [skipped, setSkipped] = useState<string[]>([]);
  const sharpStreakRef = useRef(0);
  const rejectUntilRef = useRef(0);
  const statusDebounceRef = useRef<{ msg: string; since: number } | null>(null);
  const lastStatusRef = useRef("");
  const lastStatusAtRef = useRef(0);
  // Hysteresis latches, see updateGuidance.
  const inWindowRef = useRef(false);
  const stillRef = useRef(false);
  const coachSigRef = useRef("");

  const currentTarget = targets[targetIdx] ?? "center";
  const angleInstruction = INSTRUCTIONS[currentTarget] ?? "Follow the guide";

  useEffect(() => { targetIdxRef.current = targetIdx; }, [targetIdx]);
  useEffect(() => { targetsRef.current = targets; }, [targets]);
  useEffect(() => { specsRef.current = poseSpecs; }, [poseSpecs]);
  useEffect(() => { phaseRef.current = phase; }, [phase]);

  useEffect(() => {
    if (!open) return;
    setStep("details"); setName(""); setSelectedZones([]); setEmployeeCode("");
    setCommitStatus(null);
    setCaptured([]); capturedRef.current = [];
    skippedRef.current = new Set(); setSkipped([]);
    setTargetIdx(0); targetIdxRef.current = 0;
    setTargets([...SEQUENCE]); targetsRef.current = [...SEQUENCE];
    setPoseSpecs(DEFAULT_SPECS); specsRef.current = DEFAULT_SPECS;
    poseRef.current = null;
    poseBiasRef.current = { base: { yaw: 0, pitch: 0 }, per: {} };
    centerPoseRef.current = null;
    armMarginRef.current = {};
    pitchEaseRef.current = {};
    poseMissesRef.current = {};
    hardSinceRef.current = null;
    holdStartRef.current = null; prevCentroidRef.current = null; motionRef.current = 0;
    sharpStreakRef.current = 0; rejectUntilRef.current = 0;
    statusDebounceRef.current = null; lastStatusRef.current = "Getting ready…";
    lastStatusAtRef.current = 0;
    inWindowRef.current = false; stillRef.current = false;
    burstSharpRef.current = -1;
    coachSigRef.current = "";
    setCoach({ approach: 0, hold: 0 });
    setPhase("loading"); phaseRef.current = "loading";
    setStatusLine("Getting ready…");
    setFlash(false); setCamError(null); setMpMode("loading"); setCommitStatus(null);
    fetch(`${API}/api/zones`).then((r) => r.json())
      .then((d) => setZones(d.zones ?? [])).catch(() => {});
  }, [open]);

  const cleanup = useCallback((cancelSession: boolean) => {
    if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
    if (scriptedRef.current != null) clearInterval(scriptedRef.current);
    scriptedRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    try { landmarkerRef.current?.close(); } catch { /* */ }
    landmarkerRef.current = null;
    const sid = sessionRef.current;
    if (cancelSession && sid) {
      fetch(`${API}/api/faces/enroll/cancel`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid }), keepalive: true,
      }).catch(() => {});
    }
    sessionRef.current = null;
  }, []);

  useEffect(() => () => cleanup(true), [cleanup]);
  const close = useCallback(() => { cleanup(true); onClose(); }, [cleanup, onClose]);

  /**
   * Secondary status only, never overwrite the top angle instruction.
   *
   * Every write in the capture loop goes through here. `immediate` is for real
   * events (accepted shot, backend rejection, target advance); everything the
   * per-frame state machine emits is debounced AND floored by MIN_SHOW, so a
   * pose hovering on a threshold can no longer flip the line at frame rate.
   */
  const setStatusStable = useCallback((msg: string, immediate = false) => {
    const now = performance.now();
    if (lastStatusRef.current === msg) {
      statusDebounceRef.current = null;
      return;
    }
    if (immediate) {
      statusDebounceRef.current = null;
      lastStatusRef.current = msg;
      lastStatusAtRef.current = now;
      setStatusLine(msg);
      return;
    }
    const pending = statusDebounceRef.current;
    if (!pending || pending.msg !== msg) {
      statusDebounceRef.current = { msg, since: now };
      return;
    }
    if (now - pending.since < STATUS_DEBOUNCE_MS) return;
    // Let an event-driven message (a rejection hint) finish being read.
    if (now - lastStatusAtRef.current < STATUS_MIN_SHOW_MS) return;
    lastStatusRef.current = msg;
    lastStatusAtRef.current = now;
    setStatusLine(msg);
    statusDebounceRef.current = null;
  }, []);

  /** Total MediaPipe→YuNet offset to subtract for `target` (base + residual). */
  const biasFor = useCallback((target: string): { yaw: number; pitch: number } => {
    const { base, per } = poseBiasRef.current;
    let d = per[target];
    if (!d && isDiag(target)) {
      // Seed a diagonal from its cardinals: "up-left" starts where "up" (pitch)
      // and "left" (yaw) already converged instead of from zero.
      const [pc, yc] = target.split("-");
      d = { yaw: per[yc]?.yaw ?? 0, pitch: per[pc]?.pitch ?? 0 };
    }
    return { yaw: base.yaw + (d?.yaw ?? 0), pitch: base.pitch + (d?.pitch ?? 0) };
  }, []);

  /** Live pose in the backend's frame for `target` (null when no face). */
  const correctedPose = useCallback((target: string): LivePose | null => {
    const raw = poseRef.current;
    if (!raw) return null;
    const b = biasFor(target);
    return { ...raw, yaw: raw.yaw - b.yaw, pitch: raw.pitch - b.pitch };
  }, [biasFor]);

  /** The window to arm on for `target`, pitch re-based on the centre shot. */
  const specFor = useCallback((target: string): PoseSpec => {
    const spec = specsRef.current[target] ?? DEFAULT_SPECS[target];
    return effectivePoseSpec(target, spec, centerPoseRef.current, pitchRelRef.current);
  }, []);

  /**
   * Fold one backend measurement into the calibration. `raw` is the MediaPipe
   * pose at the moment of the shot; `measured` is what YuNet saw in it.
   */
  const learnBias = useCallback((
    target: string, raw: { yaw: number; pitch: number },
    measured: { yaw: number; pitch: number }, accepted: boolean,
  ) => {
    const st = poseBiasRef.current;
    const obs = { yaw: raw.yaw - measured.yaw, pitch: raw.pitch - measured.pitch };
    if (target === "center") {
      if (accepted) {
        // Anchor: adopt the offset outright, residuals now measure from it.
        st.base = { yaw: clampAbs(obs.yaw, 0.30), pitch: clampAbs(obs.pitch, 0.30) };
      } else {
        st.base = {
          yaw: clampAbs(st.base.yaw + 0.3 * (obs.yaw - st.base.yaw), 0.30),
          pitch: clampAbs(st.base.pitch + 0.3 * (obs.pitch - st.base.pitch), 0.30),
        };
      }
      return;
    }
    const cur = st.per[target] ?? (() => {
      const b = biasFor(target);
      return { yaw: b.yaw - st.base.yaw, pitch: b.pitch - st.base.pitch };
    })();
    const want = { yaw: obs.yaw - st.base.yaw, pitch: obs.pitch - st.base.pitch };
    // A rejection means the client's estimate was wrong by enough to matter , 
    // adopt most of the measured offset at once so the next frame already
    // reads out-of-window and guidance asks for the real move. An accept only
    // fine-tunes. (0.35 with a 0.15 clamp crept there over several shots, each
    // one a "Raise your chin… / Capturing…" flip while the user held still.)
    const g = accepted ? 0.35 : 0.7;
    st.per[target] = {
      yaw: clampAbs(cur.yaw + g * (want.yaw - cur.yaw), 0.30),
      // YuNet under-reports chin-up. Treating a rejection as "the client pitch
      // was too high" then subtracts a large residual, so the next live frame
      // reads as not-up-enough and the coach demands an impossible extra raise.
      pitch: (!accepted && (target.startsWith("up") || target.startsWith("down")))
        ? cur.pitch
        : clampAbs(cur.pitch + g * (want.pitch - cur.pitch), 0.30),
    };
  }, [biasFor]);

  const advanceTarget = useCallback((caps: string[]) => {
    const list = targetsRef.current;
    const next = list.findIndex(
      (b) => !caps.includes(b) && !skippedRef.current.has(b),
    );
    if (next < 0) {
      setPhase("complete");
      phaseRef.current = "complete";
      setStatusStable(
        caps.includes("center") ? "Enrollment complete" : "Centre pose still needed", true);
      setTargetIdx(Math.max(0, list.length - 1));
      targetIdxRef.current = Math.max(0, list.length - 1);
      return;
    }
    setTargetIdx(next);
    targetIdxRef.current = next;
    holdStartRef.current = null;
    sharpStreakRef.current = 0;
    burstSharpRef.current = -1;
    inWindowRef.current = false;
    stillRef.current = false;
    hardSinceRef.current = null;
    setPhase("guide");
    phaseRef.current = "guide";
    // Keep secondary status calm, the angle line at the top carries the instruction.
    setStatusStable("Move into position, then hold still", true);
  }, [setStatusStable]);

  const skipCurrent = useCallback(() => {
    if (busyRef.current || phaseRef.current === "capturing") return;
    const list = targetsRef.current;
    const target = list[targetIdxRef.current] ?? "center";
    if (target === "center") {
      setStatusStable("Centre pose is required, look straight ahead", true);
      setPhase("guide");
      phaseRef.current = "guide";
      return;
    }
    skippedRef.current.add(target);
    setSkipped([...skippedRef.current]);
    holdStartRef.current = null;
    setStatusStable("Skipped, next pose", true);
    advanceTarget(capturedRef.current);
  }, [advanceTarget, setStatusStable]);

  const drawInferCanvas = useCallback((): HTMLCanvasElement | null => {
    const video = videoRef.current;
    if (!video || !video.videoWidth) return null;
    let c = inferCanvasRef.current;
    if (!c) {
      c = document.createElement("canvas");
      c.width = INFER_W;
      c.height = INFER_H;
      inferCanvasRef.current = c;
    }
    const ctx = c.getContext("2d");
    if (!ctx) return null;
    const { sx, sy, sw, sh } = sourceCrop(video.videoWidth, video.videoHeight);
    ctx.drawImage(video, sx, sy, sw, sh, 0, 0, INFER_W, INFER_H);
    return c;
  }, []);

  const shoot = useCallback(async (forced = false) => {
    const sid = sessionRef.current;
    if (!sid || busyRef.current) return;
    if (performance.now() < rejectUntilRef.current) return;
    const canvas = drawInferCanvas();
    if (!canvas) return;

    const list = targetsRef.current;
    const idx = targetIdxRef.current;
    const target = list[idx] ?? "center";
    if (!forced && capturedRef.current.includes(target)) return;
    if (capturedRef.current.includes(target) || skippedRef.current.has(target)) return;

    const shotCanvas = (burstSharpRef.current > SHARP_MIN && burstCanvasRef.current)
      ? burstCanvasRef.current : canvas;

    // Soft client sharpness for centre/cardinals only (tilts look softer).
    // Manual "Take photo" skips this, the backend still quality-gates.
    if (!forced && !isHardPose(target) && canvasSharpness(shotCanvas) < SHARP_MIN) {
      setStatusStable("Hold still…");
      return;
    }

    busyRef.current = true;
    setPhase("capturing");
    phaseRef.current = "capturing";
    setStatusStable("Capturing…", true);

    // Raw MediaPipe pose at the moment of the shot (poseRef is uncorrected).
    const shotPose = poseRef.current
      ? { yaw: poseRef.current.yaw, pitch: poseRef.current.pitch }
      : null;

    // One deadline for the whole round-trip (encode + upload + evaluate + read).
    // The abort also cancels a half-read response body, so r.json() is bounded too.
    const ctrl = new AbortController();
    const deadline = setTimeout(() => ctrl.abort(), SHOT_TIMEOUT_MS);

    try {
      const blob = await canvasToJpeg(shotCanvas, ENCODE_TIMEOUT_MS);
      const fd = new FormData();
      fd.append("session_id", sid);
      fd.append("target_bin", target);
      fd.append("file", blob, "shot.jpg");
      const r = await fetch(`${API}/api/faces/enroll/frame`, {
        method: "POST", body: fd, signal: ctrl.signal,
      });
      if (!r.ok) {
        if (r.status === 404) {
          // Session pruned server-side (TTL). Retrying can never succeed , 
          // drop the id so auto-capture stops instead of looping on 404.
          sessionRef.current = null;
          setStatusStable("Session expired, close and start enrolment again", true);
        } else {
          setStatusStable("Couldn't capture, try again", true);
          rejectUntilRef.current = performance.now() + REJECT_COOLDOWN_MS;
        }
        setPhase("guide");
        phaseRef.current = "guide";
        return;
      }
      const d = await r.json();
      const measured = (typeof d.yaw_ratio === "number" && typeof d.pitch_ratio === "number")
        ? { yaw: d.yaw_ratio as number, pitch: d.pitch_ratio as number } : null;
      if (shotPose && measured) learnBias(target, shotPose, measured, !!d.accepted);
      if (d.accepted && measured && target === "center") {
        // Reference for the relative up/down windows (backend stores the same).
        centerPoseRef.current = measured;
      }
      if (d.accepted) {
        delete armMarginRef.current[target];
        delete pitchEaseRef.current[target];
      } else if (d.reject_code === "wrong_pose") {
        if (isHardPose(target)) {
          pitchEaseRef.current[target] = Math.min(
            0.10, (pitchEaseRef.current[target] ?? 0) + 0.025);
        } else {
          armMarginRef.current[target] = Math.min(
            ARM_MARGIN_MAX, (armMarginRef.current[target] ?? 0) + ARM_MARGIN_STEP);
        }
        const misses = (poseMissesRef.current[target] ?? 0) + 1;
        poseMissesRef.current[target] = misses;
        if (isHardPose(target) && misses >= HARD_AUTO_SKIP_AFTER) {
          setStatusStable("Skipping this angle, the others already cover it", true);
          setTimeout(() => skipCurrent(), 350);
          setPhase("guide");
          phaseRef.current = "guide";
          return;
        }
      }
      const caps: string[] = d.captured ?? capturedRef.current;
      capturedRef.current = caps;
      setCaptured(caps);

      if (d.accepted) {
        setFlash(true);
        playCaptureBeep();
        try { navigator.vibrate?.(40); } catch { /* optional */ }
        setPhase("perfect");
        phaseRef.current = "perfect";
        setStatusStable("Perfect!", true);
        perfectUntilRef.current = performance.now() + FLASH_MS;
        setTimeout(() => setFlash(false), FLASH_MS);
        setTimeout(() => advanceTarget(caps), FLASH_MS + 80);
      } else {
        const code = d.reject_code as string | undefined;
        // A rate-limited frame says nothing about the pose, the backend just
        // throttled us. Changing the line here only makes it flicker. Wait out
        // the backend's interval before re-firing: the hold window and burst
        // frame stay valid, so the retry lands as soon as the cooldown lifts.
        if (code === "rate_limit") {
          rejectUntilRef.current = performance.now() + RATE_LIMIT_RETRY_MS;
          setPhase("hold");
          phaseRef.current = "hold";
          return;
        }
        holdStartRef.current = null;
        sharpStreakRef.current = 0;
        burstSharpRef.current = -1;
        inWindowRef.current = false;
        rejectUntilRef.current = performance.now() + REJECT_COOLDOWN_MS;
        let line = "Hold steady, waiting for a clear shot";
        if (code === "too_blurry" || code === "hold_still") line = "Too blurry, hold still a moment longer";
        else if (code === "no_face") line = "Position your face in the outline";
        else if (code === "too_small") line = "Move a little closer";
        else if (code === "center_face") line = "Center your face in the outline";
        else if (code === "wrong_pose" && d.reason) line = d.reason;
        setStatusStable(line, true);
        setPhase("guide");
        phaseRef.current = "guide";
      }
    } catch (e) {
      const name = (e as { name?: string; message?: string })?.name ?? "";
      const msg = (e as { message?: string })?.message ?? "";
      if (name === "AbortError") {
        setStatusStable("Taking too long, trying again", true);
      } else if (msg.startsWith("encode_")) {
        setStatusStable("Couldn't read the camera frame, trying again", true);
      } else {
        setStatusStable("Connection issue, retrying", true);
      }
      setPhase("guide");
      phaseRef.current = "guide";
      rejectUntilRef.current = performance.now() + REJECT_COOLDOWN_MS;
    } finally {
      clearTimeout(deadline);
      busyRef.current = false;
      // Invariant: "capturing" lives only while this call is in flight. Every
      // branch above sets its own phase; this is the backstop so no path , 
      // present or future, can leave the guidance loop parked here.
      if (phaseRef.current === "capturing") {
        setPhase("guide");
        phaseRef.current = "guide";
      }
    }
  }, [drawInferCanvas, advanceTarget, setStatusStable, learnBias, skipCurrent]);

  const updateGuidance = useCallback((present: boolean) => {
    if (performance.now() < perfectUntilRef.current) return;
    if (phaseRef.current === "complete" || phaseRef.current === "capturing") return;
    if (busyRef.current) return;
    if (performance.now() < rejectUntilRef.current) return;

    const publishCoach = (next: { approach: number; hold: number }) => {
      const sig = `${Math.round(next.approach * 6)}:${Math.round(next.hold * 8)}`;
      if (sig === coachSigRef.current) return;
      coachSigRef.current = sig;
      setCoach(next);
    };

    const list = targetsRef.current;
    const idx = targetIdxRef.current;
    const target = list[idx] ?? "center";
    if (capturedRef.current.includes(target) || skippedRef.current.has(target)) {
      advanceTarget(capturedRef.current);
      return;
    }

    if (!present || !poseRef.current) {
      holdStartRef.current = null;
      sharpStreakRef.current = 0;
      burstSharpRef.current = -1;
      inWindowRef.current = false;
      stillRef.current = false;
      publishCoach({ approach: 0, hold: 0 });
      setPhase("looking_for_face");
      phaseRef.current = "looking_for_face";
      setStatusStable("Hold the phone at eye level, face in the outline");
      return;
    }

    if (isHardPose(target)) {
      const t0 = performance.now();
      if (hardSinceRef.current == null) hardSinceRef.current = t0;
      else if (t0 - hardSinceRef.current > HARD_AUTO_SKIP_MS) {
        skipCurrent();
        return;
      }
    }

    // Bias-corrected into the backend's frame for THIS target.
    const p = correctedPose(target)!;
    // Up poses intentionally break the strict nose-between-eyes geometry.
    const needsUp = target.includes("up");
    if (!p.ok && !needsUp) {
      holdStartRef.current = null;
      sharpStreakRef.current = 0;
      inWindowRef.current = false;
      setPhase("looking_for_face");
      phaseRef.current = "looking_for_face";
      setStatusStable("Center your face in the outline");
      return;
    }

    // Backend window, pulled inward by this target's rejection margin. Coach
    // and arming both use it so the text asks for the extra movement instead of
    // saying "Hold still…" over a pose we've decided not to fire on.
    const spec = shrinkSpec(
      specFor(target),
      armMarginRef.current[target] ?? 0,
      { pitch: !isHardPose(target) },
    );
    const diag = isDiag(target);
    const isUp = target.startsWith("up");
    const motionMax = diag ? MOTION_MAX_DIAG : (isCardinalTilt(target) ? MOTION_MAX_UP : MOTION_MAX);
    const holdNeed = diag ? HOLD_MS_DIAG : (isCardinalTilt(target) ? HOLD_MS_UP : HOLD_MS);
    const closeEnough = isHardPose(target)
      && tiltCloseEnough(p.yaw, p.pitch, target, centerPoseRef.current);
    const hint = closeEnough
      ? { text: "Hold still…", error: 0 }
      : poseCoach(p.yaw, p.pitch, spec, diag, isUp);

    // Enter on the tight window (must not be looser than the backend). Leave on a
    // looser one so handheld shake doesn't flip guide↔hold every frame. SHOOT only
    // when still inside the tight window, otherwise we upload a frame YuNet will
    // reject and the status line thrashes. Corners also arm on closeEnough (a
    // small turn+chin) so they match the backend's first-shot accept.
    const baseSlack = diag ? WINDOW_SLACK_DIAG : WINDOW_SLACK;
    const pitchSlack = isCardinalTilt(target)
      ? WINDOW_SLACK_UP_PITCH + (pitchEaseRef.current[target] ?? 0)
      : (diag
        ? WINDOW_SLACK_DIAG + (pitchEaseRef.current[target] ?? 0)
        : baseSlack);
    const inTight = closeEnough || inWindow(p.yaw, p.pitch, spec, baseSlack, pitchSlack);
    const inLoose = inWindow(
      p.yaw, p.pitch, spec,
      baseSlack * WINDOW_SLACK_HOLD,
      Math.max(pitchSlack, baseSlack) * WINDOW_SLACK_HOLD,
    );
    inWindowRef.current = inWindowRef.current ? inLoose : inTight;
    stillRef.current = motionRef.current < (stillRef.current ? motionMax * 1.6 : motionMax);
    const still = stillRef.current;
    const approach = Math.max(0, 1 - hint.error / 0.22);

    if (!inWindowRef.current) {
      holdStartRef.current = null;
      sharpStreakRef.current = 0;
      burstSharpRef.current = -1;
      publishCoach({ approach, hold: 0 });
      setPhase("guide");
      phaseRef.current = "guide";
      setStatusStable(hint.text);
      return;
    }

    if (!still) {
      sharpStreakRef.current = 0;
      if (holdStartRef.current != null && performance.now() - holdStartRef.current > 80) {
        if (motionRef.current > motionMax * 1.6) holdStartRef.current = null;
      }
      publishCoach({ approach: 1, hold: 0 });
      setPhase("hold");
      phaseRef.current = "hold";
      setStatusStable("Almost, hold still");
      return;
    }

    const now = performance.now();
    if (holdStartRef.current == null) {
      holdStartRef.current = now;
      burstSharpRef.current = -1;
    }
    const canvas = drawInferCanvas();
    if (canvas && inTight) {
      const sharp = canvasSharpness(canvas);
      if (sharp > burstSharpRef.current) {
        burstSharpRef.current = sharp;
        let b = burstCanvasRef.current;
        if (!b) {
          b = document.createElement("canvas");
          b.width = INFER_W;
          b.height = INFER_H;
          burstCanvasRef.current = b;
        }
        b.getContext("2d")?.drawImage(canvas, 0, 0);
      }
    }
    const held = now - holdStartRef.current;
    const holdFrac = Math.min(1, held / holdNeed);
    publishCoach({ approach: 1, hold: holdFrac });
    if (!inTight) {
      // Inside the loose latch but drifted off the tight window: still a hold
      // (arrows nudge them back), just not a shot. Flipping to "guide" here
      // toggled the ring/meter colour every frame on a pose resting on the edge.
      burstSharpRef.current = -1;
      sharpStreakRef.current = 0;
      setPhase("hold");
      phaseRef.current = "hold";
      setStatusStable(hint.text);
      return;
    }
    if (held < holdNeed) {
      setPhase("hold");
      phaseRef.current = "hold";
      setStatusStable("Hold still…");
      return;
    }

    // Light sharpness gate, skip for up/down/corners (crops look softer at tilt).
    if (!isHardPose(target)) {
      const sharp = burstSharpRef.current;
      if (sharp < SHARP_MIN) {
        sharpStreakRef.current = 0;
        setPhase("hold");
        phaseRef.current = "hold";
        setStatusStable("Hold still…");
        return;
      }
      sharpStreakRef.current += 1;
      if (sharpStreakRef.current < SHARP_GOOD_FRAMES) {
        setPhase("hold");
        phaseRef.current = "hold";
        setStatusStable("Hold still…");
        return;
      }
    }

    sharpStreakRef.current = 0;
    void shoot(false);
  }, [shoot, advanceTarget, skipCurrent, setStatusStable, drawInferCanvas, correctedPose, specFor]);

  const startLoop = useCallback(() => {
    const loop = () => {
      rafRef.current = requestAnimationFrame(loop);
      const video = videoRef.current;
      const lm = landmarkerRef.current;
      if (!video || !lm || !video.videoWidth) return;

      const now = performance.now();
      if (now - lastMpRef.current < MP_INTERVAL_MS) {
        // Still update guidance from last pose between MP ticks.
        updateGuidance(!!poseRef.current);
        return;
      }
      lastMpRef.current = now;

      // Run MediaPipe on the SAME 16:9 centre-crop we upload. Using the raw
      // <video> (often portrait on phones) made guidance disagree with YuNet.
      const canvas = drawInferCanvas();
      if (!canvas) return;
      let res;
      try {
        res = lm.detectForVideo(canvas, now);
      } catch {
        try {
          res = lm.detectForVideo(video, now);
        } catch { return; }
      }

      const marks = res?.faceLandmarks?.[0];
      const present = !!marks;
      if (marks) {
        const raw = livePoseFrom(marks);
        if (raw) {
          // Stored UNCORRECTED; correctedPose() applies the per-target bias at
          // read time, so a target change (different bias) can't leave a
          // transient in the EMA.
          const prev = poseRef.current;
          const a = prev && raw.ts - prev.ts < 250 ? 0.4 : 1;
          const smoothed: LivePose = {
            yaw: prev ? prev.yaw + a * (raw.yaw - prev.yaw) : raw.yaw,
            pitch: prev ? prev.pitch + a * (raw.pitch - prev.pitch) : raw.pitch,
            ok: raw.ok, cx: raw.cx, cy: raw.cy, ts: raw.ts,
          };
          poseRef.current = smoothed;

          const prevC = prevCentroidRef.current;
          if (prevC && raw.ts - prevC.ts > 0) {
            const dt = Math.max(raw.ts - prevC.ts, 1);
            const dist = Math.hypot(smoothed.cx - prevC.x, smoothed.cy - prevC.y);
            const speed = dist * (16.7 / dt); // normalize toward ~60fps units
            motionRef.current = motionRef.current * 0.55 + speed * 0.45;
          }
          prevCentroidRef.current = { x: smoothed.cx, y: smoothed.cy, ts: raw.ts };
        }
      } else {
        poseRef.current = null;
        prevCentroidRef.current = null;
        motionRef.current = 0;
      }

      updateGuidance(present);
    };
    rafRef.current = requestAnimationFrame(loop);
  }, [drawInferCanvas, updateGuidance]);

  const releaseBackendCamera = useCallback(async () => {
    try {
      await fetch(`${API}/api/cameras/release-local`, { method: "POST" });
    } catch { /* */ }
    await new Promise((r) => setTimeout(r, 800));
  }, []);

  const openBrowserCamera = useCallback(async () => {
    const tryOpen = (constraints: MediaStreamConstraints) =>
      navigator.mediaDevices.getUserMedia(constraints);
    const attempts: MediaStreamConstraints[] = [
      { video: { facingMode: { ideal: "user" }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false },
      { video: { facingMode: "user" }, audio: false },
      { video: true, audio: false },
    ];
    let stream: MediaStream | null = null;
    let lastErr: unknown;
    for (const c of attempts) {
      try {
        stream = await tryOpen(c);
        break;
      } catch (e) {
        lastErr = e;
      }
    }
    if (!stream) throw lastErr;
    streamRef.current = stream;
    const video = videoRef.current;
    if (video) {
      video.srcObject = stream;
      video.setAttribute("playsinline", "true");
      video.setAttribute("webkit-playsinline", "true");
      await video.play().catch(() => {});
    }
  }, []);

  const cameraErrorMessage = useCallback((e: unknown) => {
      const nm = (e as { name?: string })?.name ?? "";
      if (nm === "NotAllowedError" || nm === "SecurityError") {
      return "Camera blocked. Allow it in the browser, and make sure you're on "
            + "http://localhost:3000, a LAN IP over http blocks the webcam.";
    }
    if (nm === "NotReadableError" || nm === "TrackStartError" || nm === "AbortError") {
      return "Camera is busy, the backend live feed was still holding the webcam. "
        + "Use “Free camera & retry” below.";
    }
    if (nm === "NotFoundError" || nm === "OverconstrainedError" || nm === "DevicesNotFoundError") {
      return "No camera found. Plug one in and retry.";
    }
    return "Could not open the camera.";
  }, []);

  const startTracker = useCallback(async () => {
    try {
      const { FilesetResolver, FaceLandmarker } = await import("@mediapipe/tasks-vision");
      const fileset = await FilesetResolver.forVisionTasks("/mediapipe/wasm");
      let lm: FaceLandmarkerT;
      try {
        lm = await FaceLandmarker.createFromOptions(fileset, {
          baseOptions: { modelAssetPath: "/mediapipe/face_landmarker.task", delegate: "GPU" },
          runningMode: "VIDEO", numFaces: 1,
        });
      } catch {
        lm = await FaceLandmarker.createFromOptions(fileset, {
          baseOptions: { modelAssetPath: "/mediapipe/face_landmarker.task", delegate: "CPU" },
          runningMode: "VIDEO", numFaces: 1,
        });
      }
      landmarkerRef.current = lm;
      setMpMode("live");
      setPhase("looking_for_face");
      phaseRef.current = "looking_for_face";
      setStatusStable("Hold the phone at eye level, face in the outline", true);
      startLoop();
    } catch {
      // No MediaPipe, still auto-capture; backend validates each targeted still.
      setMpMode("scripted");
      setPhase("guide");
      phaseRef.current = "guide";
      setStatusStable("Move into position, then hold still", true);
      if (scriptedRef.current != null) clearInterval(scriptedRef.current);
      scriptedRef.current = setInterval(() => {
        if (busyRef.current) return;
        if (phaseRef.current === "complete" || phaseRef.current === "capturing") return;
        if (performance.now() < rejectUntilRef.current) return;
        void shoot(true);
      }, SCRIPTED_INTERVAL_MS);
    }
  }, [startLoop, shoot, setStatusStable]);

  const retryCamera = useCallback(async () => {
    setRetryingCam(true);
    setCamError(null);
    setStatusStable("Releasing backend camera…", true);
    try {
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
      await releaseBackendCamera();
      await openBrowserCamera();
      setStatusStable("Camera ready", true);
      if (mpMode === "loading" || !landmarkerRef.current) await startTracker();
      else if (mpMode === "live" && rafRef.current == null) startLoop();
    } catch (e) {
      setCamError(cameraErrorMessage(e));
    } finally {
      setRetryingCam(false);
    }
  }, [releaseBackendCamera, openBrowserCamera, cameraErrorMessage, mpMode, startTracker, startLoop,
      setStatusStable]);

  const beginCapture = useCallback(async () => {
    setStep("capture");
    setCamError(null);
    setMpMode("loading");
    setPhase("loading");
    phaseRef.current = "loading";
    setStatusStable("Preparing camera…", true);
    try {
      const r = await fetch(`${API}/api/faces/enroll/start`, { method: "POST" });
      const d = await r.json();
      sessionRef.current = d.session_id;
      setMinBins(d.min_bins ?? 1);
      const t: string[] = Array.isArray(d.targets) && d.targets.length ? d.targets : [...SEQUENCE];
      setTargets(t);
      targetsRef.current = t;
      setTargetIdx(0);
      targetIdxRef.current = 0;
      if (d.pose_specs && typeof d.pose_specs === "object") {
        setPoseSpecs(d.pose_specs);
        specsRef.current = d.pose_specs;
      }
      if (typeof d.pitch_rel_min === "number" && typeof d.pitch_rel_diag_min === "number") {
        pitchRelRef.current = { card: d.pitch_rel_min, diag: d.pitch_rel_diag_min };
      }
    } catch {
      setStatusStable("Could not start enrolment session.", true);
      return;
    }
    try {
      await openBrowserCamera();
    } catch (e) {
      setCamError(cameraErrorMessage(e));
      return;
    }
    await startTracker();
  }, [openBrowserCamera, cameraErrorMessage, startTracker, setStatusStable]);

  const hasCenter = captured.includes("center");
  const canCommit = hasCenter && captured.length >= minBins && name.trim().length > 0;
  const allDone = targets.every(
    (b) => captured.includes(b) || skipped.includes(b),
  );
  const canSkip = step === "capture" && !camError && currentTarget !== "center"
    && phase !== "complete" && phase !== "loading" && phase !== "capturing"
    && !captured.includes(currentTarget);
  const canManualShot = step === "capture" && !camError
    && phase !== "complete" && phase !== "loading" && phase !== "capturing"
    && phase !== "perfect" && !captured.includes(currentTarget);

  const commit = useCallback(async () => {
    const sid = sessionRef.current;
    if (!sid) return;
    setCommitting(true); setCommitStatus(null);
    try {
      const rawName = name.trim().toLowerCase().replace(/\s+/g, "_");
      const resolvedDesignation =
        designation === OTHER_DESIGNATION ? customDesignation.trim() : designation;
      const r = await fetch(`${API}/api/faces/enroll/commit`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sid, name: rawName, zone_ids: selectedZones,
          designation: resolvedDesignation,
          employee_code: employeeCode.trim(),
        }),
      });
      const d = await r.json();
      if (r.ok && d.success) {
        setCommitStatus({ kind: "ok", msg: d.message ?? "Enrolled." });
        cleanup(false);
        onSuccess();
        onClose();
      } else {
        setCommitStatus({ kind: "retry", msg: d.detail ?? d.message ?? "Enrolment failed." });
      }
    } catch {
      setCommitStatus({ kind: "retry", msg: "Cannot reach backend." });
    } finally { setCommitting(false); }
  }, [name, selectedZones, designation, customDesignation, employeeCode, cleanup, onSuccess, onClose]);

  const rawName = name.trim().toLowerCase().replace(/\s+/g, "_");

  const ringPulse = flash || phase === "perfect";
  const ovalAccent = useMemo(() => {
    if (phase === "hold" || phase === "capturing") return "ring-emerald-400/80";
    if (phase === "perfect" || phase === "complete") return "ring-emerald-400";
    if (phase === "looking_for_face") return "ring-white/30";
    return "ring-sky-400/50";
  }, [phase]);

  return (
    <Dialog open={open} onOpenChange={(v) => !v && close()}>
      <DialogContent className={cn(
        "overflow-y-auto transition-[max-width] duration-200",
        step === "capture"
          ? "max-sm:max-w-none max-w-3xl sm:max-h-[92vh] sm:w-[calc(100%-0.75rem)] sm:p-6 p-0 w-full max-h-[100dvh] h-[100dvh] sm:h-auto rounded-none sm:rounded-lg top-0 left-0 translate-x-0 translate-y-0 sm:left-1/2 sm:top-1/2 sm:-translate-x-1/2 sm:-translate-y-1/2"
          : "max-w-lg max-h-[92vh]",
      )}>
        <DialogHeader className={step === "capture" ? "mb-1 sm:mb-5 px-3 pt-3 sm:px-0 sm:pt-0" : undefined}>
          <DialogTitle className={step === "capture" ? "pr-8 text-base sm:text-lg" : undefined}>
            Enroll camera face
          </DialogTitle>
          <DialogDescription className={step === "capture" ? "hidden sm:block" : undefined}>
            {step === "details"
              ? "Guided webcam enrolment for ZRK Access face recognition. Fingerprint and ZK face are enrolled on the SpeedFace reader and harvested automatically."
              : step === "capture"
                ? "Look ahead, then left, right, up, down, and the four corners. A small turn is enough, we capture automatically."
                : "Review poses, then enrol."}
          </DialogDescription>
        </DialogHeader>

        {step === "details" && (
          <div className="space-y-4">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Full Name *</label>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Abdul Hanan" />
              <p className="text-[11px] text-muted mt-1">Stored as: <span className="font-mono">{rawName || "…"}</span></p>
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Employee ID <span className="font-normal">(optional, auto-assigned if blank)</span></label>
              <Input value={employeeCode} onChange={(e) => setEmployeeCode(e.target.value)} placeholder="EMP-0001" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Status / Designation</label>
              <div className="grid grid-cols-2 gap-1.5">
                {[...DESIGNATION_OPTIONS, OTHER_DESIGNATION].map((d) => {
                  const on = designation === d;
                  return (
                    <button
                      key={d}
                      type="button"
                      onClick={() => setDesignation(d)}
                      className={cn(
                        "px-2.5 py-2 rounded text-xs border text-left transition-colors",
                        on ? "bg-primary/10 border-primary/30 text-primary font-medium"
                           : "bg-card border-border text-foreground hover:bg-accent")}
                    >
                      {d}
                    </button>
                  );
                })}
              </div>
              {designation === OTHER_DESIGNATION && (
                <Input
                  className="mt-2"
                  value={customDesignation}
                  onChange={(e) => setCustomDesignation(e.target.value)}
                  placeholder="Enter designation, e.g. Lab Assistant"
                />
              )}
            </div>
            {zones.length > 0 && (
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">
                  Zone Access <span className="font-normal">(ZK readers need at least one zone)</span>
                </label>
                <div className="grid grid-cols-2 gap-1.5 p-3 bg-accent rounded-md border border-border">
                  {zones.map((z) => {
                    const on = selectedZones.includes(z.id);
                    return (
                      <label key={z.id} className={cn(
                        "flex items-center gap-2 px-2.5 py-2 rounded cursor-pointer text-xs border transition-colors",
                        on ? "bg-primary/10 border-primary/30 text-primary font-medium"
                           : "bg-card border-border text-foreground hover:bg-accent")}>
                        <input type="checkbox" checked={on} className="accent-primary w-3 h-3 shrink-0"
                          onChange={() => setSelectedZones((p) => on ? p.filter((x) => x !== z.id) : [...p, z.id])} />
                        {z.name}
                      </label>
                    );
                  })}
                </div>
              </div>
            )}
            <div className="flex gap-2 pt-1">
              <Button variant="outline" className="flex-1" onClick={close}>Cancel</Button>
              <Button
                className="flex-1 gap-1.5"
                onClick={beginCapture}
                disabled={!name.trim() || (designation === OTHER_DESIGNATION && !customDesignation.trim())}
              >
                <Camera size={14} /> Start Camera
              </Button>
            </div>
          </div>
        )}

        {step === "capture" && (
          <div className="flex flex-col gap-3 p-3 sm:p-0 min-h-0 sm:min-h-0 h-full sm:h-auto">
            {/* Stable angle instruction, only changes when the target pose advances */}
            <div className="text-center px-8 pt-1 sm:px-2 sm:pt-0.5 shrink-0">
              <p className="text-[11px] uppercase tracking-[0.18em] text-muted mb-1">
                {phase === "complete" ? "Done" : `Pose ${Math.min(targetIdx + 1, targets.length)} of ${targets.length}`}
              </p>
              <p className="text-lg font-semibold text-foreground tracking-tight leading-snug">
                {phase === "complete" ? "All set" : angleInstruction}
              </p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-[1fr_192px] gap-3 sm:gap-4 items-stretch min-h-0 flex-1">
              <div className="relative rounded-none sm:rounded-2xl overflow-hidden border-y sm:border border-border bg-black w-full aspect-video">
                {/* eslint-disable-next-line jsx-a11y/media-has-caption */}
                <video
                  ref={videoRef}
                  playsInline
                  muted
                  autoPlay
                  className="absolute inset-0 w-full h-full object-cover -scale-x-100"
                  onLoadedMetadata={(e) => { void e.currentTarget.play().catch(() => {}); }}
                />

                {!camError && (
                  <>
                    {/* Face guide sits in a 3:4 box so it is not stretched on 16:9 */}
                    <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                      <div className="relative h-[86%] max-h-full aspect-[3/4]">
                        <div className="absolute inset-0 rounded-[50%]"
                          style={{
                            boxShadow: "0 0 0 999px rgba(0,0,0,0.45)",
                          }} />
                        <div className={cn(
                          "absolute inset-0 rounded-[50%] ring-2 transition-colors duration-300",
                          ovalAccent,
                        )} />
                        <ProgressRing captured={captured} total={targets} pulse={ringPulse} />
                        {phase !== "complete" && phase !== "perfect" && phase !== "looking_for_face" && (
                          <DirectionHint target={currentTarget} />
                        )}
                      </div>
                    </div>
                    {/* Compact pose demo on phones (desktop keeps the side panel) */}
                    <div className="absolute top-2 left-2 md:hidden pointer-events-none scale-75 origin-top-left">
                      <PoseAvatar target={currentTarget} done={phase === "complete" || captured.includes(currentTarget)} />
                    </div>
                    {/* Approach / hold meter */}
                    {phase !== "complete" && phase !== "perfect" && (
                      <div className="absolute bottom-2 left-3 right-3 h-1.5 rounded-full bg-white/20 overflow-hidden pointer-events-none">
                        <div
                          className={cn(
                            "h-full rounded-full transition-[width] duration-150",
                            phase === "hold" || phase === "capturing" ? "bg-emerald-400" : "bg-sky-400",
                          )}
                          style={{ width: `${Math.round((phase === "hold" || phase === "capturing" ? Math.max(coach.approach, coach.hold) : coach.approach) * 100)}%` }}
                        />
                      </div>
                    )}
                    {flash && (
                      <div className="absolute inset-0 bg-white/70 pointer-events-none animate-pulse" />
                    )}
                    {(mpMode === "loading" || phase === "loading") && (
                      <div className="absolute inset-0 flex items-center justify-center bg-black/40 text-white text-sm">
                        Loading…
                      </div>
                    )}
                  </>
                )}

                {camError && (
                  <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/70 text-white text-center px-6">
                    <ShieldAlert size={22} />
                    <p className="text-sm">{camError}</p>
                    <Button size="sm" variant="secondary" className="gap-1.5"
                      onClick={retryCamera} disabled={retryingCam}>
                      {retryingCam ? (
                        <ZrkLoader size={16} onPrimary />
                      ) : (
                        <Camera size={13} />
                      )}
                      Free camera &amp; retry
                    </Button>
                  </div>
                )}
              </div>

              <div className="hidden md:flex flex-col items-center justify-center gap-3 rounded-2xl border border-border bg-accent/40 py-3 px-3">
                <p className="text-[10px] uppercase tracking-[0.14em] text-muted text-center">
                  Copy this pose
                </p>
                <PoseAvatar target={currentTarget} done={phase === "complete" || captured.includes(currentTarget)} />
                <p className="text-xs text-center text-foreground/80 leading-snug max-w-[160px]">
                  {phase === "looking_for_face"
                    ? "Hold the phone at eye level"
                    : phase === "complete" ? "All poses done" : angleInstruction}
                </p>
              </div>
            </div>

            <div className="text-center min-h-[1.75rem] flex items-center justify-center px-3 shrink-0">
              <p className={cn(
                "text-sm tracking-tight transition-colors",
                phase === "perfect" || phase === "complete" ? "text-success font-medium"
                  : "text-muted",
              )}>
                {statusLine}
              </p>
            </div>

            <div className="flex gap-2 pt-1 flex-wrap shrink-0 pb-[max(0.25rem,env(safe-area-inset-bottom))]">
              <Button variant="outline" size="sm" onClick={close}>Cancel</Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={!canSkip}
                onClick={skipCurrent}
                title={currentTarget === "center" ? "Centre pose cannot be skipped" : "Skip this angle"}
              >
                Skip
              </Button>
              <Button
                size="sm"
                className="gap-1.5 touch-manipulation"
                disabled={!canManualShot}
                onClick={() => void shoot(true)}
              >
                <Camera size={14} /> Take photo
              </Button>
              <Button size="sm" className={cn("ml-auto gap-1", (hasCenter || allDone) && "animate-pulse")}
                onClick={() => setStep("review")} disabled={!hasCenter}>
                {allDone ? "Review" : "Finish"} <ChevronRight size={13} />
              </Button>
            </div>
          </div>
        )}

        {step === "review" && (
          <div className="space-y-4">
            <div className="rounded-lg border border-border bg-card p-3">
              <p className="text-sm font-medium text-foreground mb-2 flex items-center gap-1.5">
                <UserCheck size={14} className="text-success" /> Captured poses
              </p>
              <div className="flex flex-wrap gap-1.5">
                {captured.length === 0 && skipped.length === 0 ? (
                  <span className="text-xs text-muted">No poses captured yet.</span>
                ) : (
                  <>
                    {captured.map((t) => (
                  <span key={t} className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-success/15 text-success text-[11px] font-medium">
                    <CheckCircle size={10} /> {t}
                  </span>
                ))}
                    {skipped.map((t) => (
                      <span key={`skip-${t}`} className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-muted/40 text-muted text-[11px] font-medium">
                        skipped {t}
                      </span>
                    ))}
                  </>
                )}
              </div>
              <p className="text-[11px] text-muted mt-2">
                Enrolling <span className="font-mono">{rawName}</span> from {captured.length} pose(s).
                {!hasCenter
                  ? ", look straight ahead first."
                  : captured.length < targets.length
                    ? " More angles improve accuracy; centre alone is enough to enrol."
                    : ""}
              </p>
            </div>

            {commitStatus && (
              <div className={cn("flex items-center gap-2 px-3 py-2.5 rounded-md text-sm",
                commitStatus.kind === "ok" ? "bg-success/10 border border-success/20 text-success"
                : "bg-destructive/10 border border-destructive/20 text-destructive")}>
                {commitStatus.kind === "ok" ? <CheckCircle size={14} /> : <XCircle size={14} />}
                {commitStatus.msg}
              </div>
            )}

            <div className="flex gap-2">
              <Button variant="outline" className="flex-1" onClick={() => setStep("capture")}>Back to capture</Button>
              <Button className="flex-1 gap-1.5" onClick={commit} disabled={!canCommit || committing}>
                {committing ? (
                  <span className="flex items-center gap-2">
                    <ZrkLoader size={16} onPrimary />
                    Enrolling…
                  </span>
                ) : (<><UserCheck size={14} /> Enrol</>)}
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
