/**
 * Audio notifications for recognition events (Live Monitor).
 *
 * Tones are synthesized with the Web Audio API so no binary audio assets are
 * needed. Each access state gets a distinct, instantly recognizable cue:
 *   authorized   → pleasant rising two-note chime
 *   unauthorized → harsh low double-buzz (warning)
 *   missing      → neutral single mid beep (attention)
 *
 * Browsers block audio until the user interacts with the page. Call
 * `unlockAudio()` once from a user gesture (click / keypress / touch) to enable
 * playback on kiosk displays.
 */

import type { AccessState } from "@/components/IdentityCard";

let ctx: AudioContext | null = null;

function getCtx(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (!ctx) {
    const AC = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AC) return null;
    ctx = new AC();
  }
  return ctx;
}

/** Resume the AudioContext from a user gesture so later playback is allowed. */
export function unlockAudio(): void {
  const c = getCtx();
  if (c && c.state === "suspended") c.resume().catch(() => {});
  try {
    if (window.speechSynthesis) {
      // Some browsers (Chrome) populate the voice list asynchronously , 
      // resolve the one female voice as soon as it's ready, and again on
      // the (possibly late) "voiceschanged" event.
      pickFemaleVoice();
      window.speechSynthesis.onvoiceschanged = () => pickFemaleVoice();
      // Chrome only unlocks TTS inside a user gesture. An empty utterance
      // here is what lets later poll-driven speaks actually play.
      const prime = new SpeechSynthesisUtterance(" ");
      prime.volume = 0;
      window.speechSynthesis.speak(prime);
    }
  } catch {
    /* speech is optional, chimes still work */
  }
}

interface Note {
  freq:  number;
  start: number;   // seconds offset from now
  dur:   number;   // seconds
  type:  OscillatorType;
  gain:  number;
}

function playNotes(notes: Note[]): void {
  const c = getCtx();
  if (!c) return;
  if (c.state === "suspended") c.resume().catch(() => {});
  const t0 = c.currentTime;

  for (const n of notes) {
    const osc  = c.createOscillator();
    const gain = c.createGain();
    osc.type            = n.type;
    osc.frequency.value = n.freq;

    const s = t0 + n.start;
    const e = s + n.dur;
    // Short attack + exponential release for a clean, non-clicky envelope.
    gain.gain.setValueAtTime(0.0001, s);
    gain.gain.exponentialRampToValueAtTime(n.gain, s + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, e);

    osc.connect(gain).connect(c.destination);
    osc.start(s);
    osc.stop(e + 0.02);
  }
}

const SOUNDS: Record<AccessState, Note[]> = {
  // Rising major-third chime, friendly "granted".
  authorized: [
    { freq: 660, start: 0.0,  dur: 0.13, type: "sine", gain: 0.22 },
    { freq: 880, start: 0.13, dur: 0.20, type: "sine", gain: 0.24 },
  ],
  // Low harsh double buzz, "denied / wrong zone".
  unauthorized: [
    { freq: 200, start: 0.0,  dur: 0.16, type: "square", gain: 0.16 },
    { freq: 200, start: 0.22, dur: 0.16, type: "square", gain: 0.16 },
  ],
  // Single neutral mid beep, "unknown person, attention".
  missing: [
    { freq: 440, start: 0.0, dur: 0.28, type: "triangle", gain: 0.20 },
  ],
};

/** Play the notification tone for a given access state. */
export function playAccessSound(state: AccessState): void {
  const notes = SOUNDS[state];
  if (notes) playNotes(notes);
}

// ── Spoken welcome (Settings > Detection) ───────────────────────────────────
//
// Played on the Live Monitor only. Same user-gesture unlock as the chimes.
// Debounced per person so a linger / card-dismiss / re-detect does not
// re-greet every few seconds. Unknown / empty names are never spoken.

const WELCOME_DEBOUNCE_MS = 15_000;
const WELCOME_MAX_NAME = 48;
const WELCOME_DELAY_MS = 400; // let the authorized chime finish first
const _lastWelcome = new Map<string, number>();

// The Web Speech API has no structured gender field, voice.name is the only
// signal browsers expose, so matching is by name against known female
// voices across Chrome/Edge/Safari/Firefox on Windows/macOS/Android. Ordered
// so a well-known clear voice (Zira, Samantha) wins over a generic match.
const FEMALE_VOICE_HINTS: RegExp[] = [
  /zira/i, /samantha/i, /jenny/i, /aria/i, /hazel/i, /susan/i, /karen/i,
  /moira/i, /tessa/i, /fiona/i, /kate\b/i, /serena/i, /allison/i, /ava\b/i,
  /salli/i, /joanna/i, /kimberly/i, /ivy\b/i, /victoria/i, /eva\b/i,
  /female/i,
];

let _femaleVoice: SpeechSynthesisVoice | null = null;

/** Pick one consistent female voice and cache it, never a random default,
 * and never a mix of voices across events (that reads as multiple people). */
function pickFemaleVoice(): SpeechSynthesisVoice | null {
  if (typeof window === "undefined" || !window.speechSynthesis) return null;
  const voices = window.speechSynthesis.getVoices();
  if (!voices.length) return _femaleVoice; // not populated yet, retry later

  const english = voices.filter((v) => v.lang?.toLowerCase().startsWith("en"));
  const pool = english.length ? english : voices;
  for (const hint of FEMALE_VOICE_HINTS) {
    const match = pool.find((v) => hint.test(v.name));
    if (match) return (_femaleVoice = match);
  }
  return (_femaleVoice = null);
}

/** "john_doe" → "John Doe". Rejects Unknown and anything that is not a name. */
export function spokenWelcomeName(raw: string): string {
  const titled = raw
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
  const cleaned = titled.replace(/[^a-zA-Z0-9 '\-.]/g, " ").replace(/\s+/g, " ").trim();
  if (!cleaned || /^unknown$/i.test(cleaned)) return "";
  return cleaned.slice(0, WELCOME_MAX_NAME);
}

/** Speak "Welcome <name>" if this person has not been greeted recently. */
export function speakWelcome(rawName: string): void {
  if (typeof window === "undefined" || !window.speechSynthesis) return;
  const name = spokenWelcomeName(rawName);
  if (!name) return;

  const key = name.toLowerCase();
  const now = Date.now();
  if (now - (_lastWelcome.get(key) ?? 0) < WELCOME_DEBOUNCE_MS) return;
  if (window.speechSynthesis.pending) return;
  _lastWelcome.set(key, now);

  const speak = () => {
    try {
      const u = new SpeechSynthesisUtterance(`Welcome ${name}`);
      // Always the same one female voice when the browser has one, a mixed
      // roster (whatever the OS defaults to per-call) reads as multiple
      // different greeters. Falls back to the system default voice, never
      // to silence, if no female voice is installed.
      const voice = _femaleVoice ?? pickFemaleVoice();
      if (voice) u.voice = voice;
      u.rate = 1;
      u.pitch = 1;
      u.volume = 1;
      window.speechSynthesis.speak(u);
    } catch {
      /* no system voice, stay silent, same as a blocked chime */
    }
  };
  if (WELCOME_DELAY_MS > 0) window.setTimeout(speak, WELCOME_DELAY_MS);
  else speak();
}

// ── Spoken "Vehicle Entered" (ANPR, Phase 7) ────────────────────────────────
//
// Same browser-fallback rule as speakWelcome: the backend speaks on the host
// speaker when it has one (see backend/welcome_announce.py::enqueue_vehicle),
// and the kiosk only speaks for itself when the backend has none (Docker) , 
// stream_result's `welcome_on_backend` flag decides which, same field the
// person-welcome path already reads. Its own debounce key so a person and a
// vehicle greeted back-to-back never share a cooldown.

const _lastVehicleWelcome = new Map<string, number>();

/** Speak "Vehicle Entered" if this exact plate has not been announced recently. */
export function speakVehicleEntered(plateDisplay: string): void {
  if (typeof window === "undefined" || !window.speechSynthesis) return;
  const plate = (plateDisplay || "").trim();
  if (!plate) return;

  const key = plate.toLowerCase();
  const now = Date.now();
  if (now - (_lastVehicleWelcome.get(key) ?? 0) < WELCOME_DEBOUNCE_MS) return;
  if (window.speechSynthesis.pending) return;
  _lastVehicleWelcome.set(key, now);

  const speak = () => {
    try {
      const u = new SpeechSynthesisUtterance("Vehicle Entered");
      const voice = _femaleVoice ?? pickFemaleVoice();
      if (voice) u.voice = voice;
      u.rate = 1;
      u.pitch = 1;
      u.volume = 1;
      window.speechSynthesis.speak(u);
    } catch {
      /* no system voice, stay silent, same as a blocked chime */
    }
  };
  if (WELCOME_DELAY_MS > 0) window.setTimeout(speak, WELCOME_DELAY_MS);
  else speak();
}

// ── Spoken "Lifter Entered" (Lifter zone authorization) ─────────────────────
//
// Same browser-fallback rule as speakVehicleEntered: the backend speaks on
// the host speaker when it has one (see
// backend/welcome_announce.py::enqueue_lifter), and the kiosk only speaks
// for itself when the backend has none (Docker). Its own debounce key so a
// person/vehicle/lifter greeted back-to-back never share a cooldown.

const _lastLifterWelcome = new Map<string, number>();

/** Speak "Lifter Entered" if this exact lifter has not been announced recently. */
export function speakLifterEntered(display: string): void {
  if (typeof window === "undefined" || !window.speechSynthesis) return;
  const name = (display || "").trim();
  if (!name) return;

  const key = name.toLowerCase();
  const now = Date.now();
  if (now - (_lastLifterWelcome.get(key) ?? 0) < WELCOME_DEBOUNCE_MS) return;
  if (window.speechSynthesis.pending) return;
  _lastLifterWelcome.set(key, now);

  const speak2 = () => {
    try {
      const u = new SpeechSynthesisUtterance("Lifter Entered");
      const voice = _femaleVoice ?? pickFemaleVoice();
      if (voice) u.voice = voice;
      u.rate = 1;
      u.pitch = 1;
      u.volume = 1;
      window.speechSynthesis.speak(u);
    } catch {
      /* no system voice, stay silent, same as a blocked chime */
    }
  };
  if (WELCOME_DELAY_MS > 0) window.setTimeout(speak2, WELCOME_DELAY_MS);
  else speak2();
}
