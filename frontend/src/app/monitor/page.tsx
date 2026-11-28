"use client";

/**
 * Public kiosk / live-monitor screen. NO admin chrome (no sidebar, no navbar).
 * Full-screen on a wall-mounted monitor near the gate. Route: /monitor (public).
 *
 * Two views, toggled in the top bar and remembered per device:
 *  - single: one camera fills the screen, its results drive the IdentityCard /
 *    VehicleCard overlay and the alert sounds.
 *  - grid:   every camera the operator enabled for the grid, side by side, each
 *    tile with its own feed and a compact status strip (see MonitorGrid).
 *
 * Which cameras appear in the grid is an operator choice (a wall screen rarely
 * wants every registered camera), stored in localStorage because it is a
 * per-screen preference, not site configuration.
 */

import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowLeft, Video, Volume2, VolumeX, WifiOff, Lock,
  LayoutGrid, Maximize2, SlidersHorizontal, Check, X,
} from "lucide-react";
import IdentityCard, { type AccessState } from "@/components/IdentityCard";
import VehicleCard, { type VehicleDecision } from "@/components/VehicleCard";
import LifterCard, { type LifterDecision } from "@/components/LifterCard";
import { AppLogo } from "@/components/AppLogo";
import { BrandName } from "@/components/BrandName";
import { API_BASE } from "@/lib/api";
import { LiveFeed } from "@/components/LiveFeed";
import { MonitorGrid } from "@/components/MonitorGrid";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { MONITOR_LOCK_EVENT } from "@/components/AccessGate";
import { playAccessSound, speakLifterEntered, speakVehicleEntered, speakWelcome, unlockAudio } from "@/lib/sound";
import { isStandalonePwa } from "@/lib/pwa";

const POLL_MS         = 250;
const CARD_DISMISS_MS = 7000;

/** Per-screen view preferences. Kiosk-local, never site configuration. */
const VIEW_STORAGE_KEY = "vision.monitor.view";
const GRID_STORAGE_KEY = "vision.monitor.gridCameras";

type ViewMode = "single" | "grid";

interface FaceMeta {
  name:             string;
  access_state:     AccessState;
  confidence:       number;
  capture_score?:   number;
  authorized_zones: string[];
  camera_zone:      string;
  authorized:       boolean;
  face_image?:      string;
}

interface VehicleMeta {
  plate_display:    string;
  plate_normalized: string;
  decision:         VehicleDecision;
  owner_name?:      string;
  vehicle_type?:    string;
  confidence?:      number;
  image?:           string;
  is_new_event?:    boolean;
}

interface LifterMeta {
  tag_number:   string;
  name?:        string;
  lifter_type?: string;
  decision:     LifterDecision;
  channel?:     "qr" | "tag";
  confidence?:  number;
  image?:       string;
  is_new_event?: boolean;
}

interface ResultMeta {
  faces?:             FaceMeta[];
  vehicles?:          VehicleMeta[];
  lifters?:           LifterMeta[];
  relay_on?:          boolean;
  welcome_announce?:    boolean;
  welcome_on_backend?:  boolean;
}

interface CamOption {
  id:         number;
  name:       string;
  gate_label: string;
  device_id:  string;
  active?:    boolean;
}

interface EnrolledFace { name: string; preview: string | null; }

interface CardData {
  state:           AccessState;
  name:            string;
  cameraZone:      string;
  photoUrl:        string | null;
  confidence:      number;
  captureScore?:   number;
  authorizedZones: string[];
  employeeCode?:   string | null;
  entryTime?:      string | null;
  method?:         string | null;
}

interface VehicleCardData {
  decision:     VehicleDecision;
  plateDisplay: string;
  ownerName?:   string;
  vehicleType?: string;
  photoUrl:     string | null;
  confidence?:  number;
}

interface LifterCardData {
  decision:    LifterDecision;
  tagDisplay:  string;
  name?:       string;
  lifterType?: string;
  photoUrl:    string | null;
  confidence?: number;
}

const ACCESS_PRIORITY: Record<AccessState, number> = {
  missing:      0,
  unauthorized: 1,
  authorized:   2,
};

const VEHICLE_PRIORITY: Record<VehicleDecision, number> = {
  unauthorized:     0,
  review_required:  1,
  denied:           2,
  authorized:       3,
};

const LIFTER_PRIORITY: Record<LifterDecision, number> = {
  unauthorized:     0,
  zone_violation:   1,
  review_required:  2,
  denied:           3,
  authorized:       4,
};

export default function MonitorPage() {
  const router = useRouter();
  const [status,   setStatus]   = useState<"connecting" | "live" | "offline">("connecting");
  const [relayOn,  setRelayOn]  = useState(false);
  const [card,     setCard]     = useState<CardData | null>(null);
  const [vehicleCard, setVehicleCard] = useState<VehicleCardData | null>(null);
  const [lifterCard, setLifterCard] = useState<LifterCardData | null>(null);
  const [isAdmin,  setIsAdmin]  = useState(false);
  const [cameras,  setCameras]  = useState<CamOption[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [soundOn,  setSoundOn]  = useState(true);
  const [streamKey, setStreamKey] = useState(0);
  const [isKiosk,  setIsKiosk]  = useState(false);
  const [view,     setView]     = useState<ViewMode>("single");
  /** null until the stored selection is read; null means "all cameras". */
  const [gridIds,  setGridIds]  = useState<string[] | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);

  // Installed PWA is a locked-down kiosk surface, never offer a path to the
  // dashboard from it, even if an admin session cookie happens to be valid.
  useEffect(() => { setIsKiosk(isStandalonePwa()); }, []);

  // Restore the view preferences. localStorage can throw (private mode, a
  // browser set to block site data), so every read/write is guarded.
  useEffect(() => {
    try {
      const storedView = localStorage.getItem(VIEW_STORAGE_KEY);
      if (storedView === "grid" || storedView === "single") setView(storedView);
      const storedGrid = localStorage.getItem(GRID_STORAGE_KEY);
      if (storedGrid) {
        const parsed = JSON.parse(storedGrid);
        if (Array.isArray(parsed)) setGridIds(parsed.filter((v) => typeof v === "string"));
      }
    } catch {}
  }, []);

  const persistView = useCallback((next: ViewMode) => {
    setView(next);
    try { localStorage.setItem(VIEW_STORAGE_KEY, next); } catch {}
  }, []);

  const persistGridIds = useCallback((next: string[]) => {
    setGridIds(next);
    try { localStorage.setItem(GRID_STORAGE_KEY, JSON.stringify(next)); } catch {}
  }, []);

  const facesRef     = useRef<Record<string, string | null>>({});
  const dismissTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const vehicleDismissTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lifterDismissTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSigRef   = useRef<string>("");
  const lastVehicleSigRef = useRef<string>("");
  const lastLifterSigRef = useRef<string>("");
  const lastZkSigRef = useRef<string>("");
  const zkHoldUntil  = useRef(0);
  const soundOnRef   = useRef(true);

  useEffect(() => { soundOnRef.current = soundOn; }, [soundOn]);

  const clearLiveState = useCallback(() => {
    setCard(null);
    setVehicleCard(null);
    setLifterCard(null);
    setRelayOn(false);
    lastSigRef.current = "";
    lastVehicleSigRef.current = "";
    lastLifterSigRef.current = "";
    lastZkSigRef.current = "";
    zkHoldUntil.current = 0;
    if (dismissTimer.current) clearTimeout(dismissTimer.current);
    if (vehicleDismissTimer.current) clearTimeout(vehicleDismissTimer.current);
    if (lifterDismissTimer.current) clearTimeout(lifterDismissTimer.current);
  }, []);

  useEffect(() => {
    const goOffline = () => {
      setStatus("offline");
      clearLiveState();
    };
    const goOnline = () => {
      setStatus("connecting");
      setStreamKey((k) => k + 1);
    };
    window.addEventListener("offline", goOffline);
    window.addEventListener("online", goOnline);
    return () => {
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("online", goOnline);
    };
  }, [clearLiveState]);

  useEffect(() => {
    if (status === "offline") clearLiveState();
  }, [status, clearLiveState]);

  useEffect(() => {
    fetch(`${API_BASE}/api/auth/check`, { credentials: "include" })
      .then((r) => setIsAdmin(r.ok))
      .catch(() => setIsAdmin(false));
  }, []);

  useEffect(() => {
    const unlock = () => unlockAudio();
    window.addEventListener("pointerdown", unlock, { once: true });
    window.addEventListener("keydown", unlock, { once: true });
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
  }, []);

  useEffect(() => {
    const loadCameras = async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/cameras`, LIVE_FETCH);
        const data = await res.json();
        // Inactive cameras have no worker (see CLAUDE.md "Camera active/
        // inactive"), no capture thread, no /video/frame, nothing to poll,
        // which is what read as a permanent black tile. `active` comes
        // straight off the SQLite column as a raw 0/1, NOT a JS boolean, so
        // a strict `c.active !== false` comparison never actually matched , 
        // `0 !== false` is true (no type coercion), which let every
        // inactive camera straight through. Falsy-check it instead, and
        // treat a genuinely missing field (older API shape) as active.
        const cams: CamOption[] = (data.cameras ?? []).filter(
          (c: CamOption) => c.active === undefined || c.active === null || Boolean(c.active)
        );
        setCameras(cams);
        setSelected((prev) => {
          if (prev && cams.some((c) => c.device_id === prev)) return prev;
          return cams.length ? cams[0].device_id : null;
        });
      } catch {}
    };
    loadCameras();
    // A kiosk tablet stays open indefinitely, poll so a camera deactivated
    // (or reactivated) elsewhere disappears/reappears here without a reload.
    const id = setInterval(loadCameras, 15_000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const load = async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/faces`, LIVE_FETCH);
        const data = await res.json();
        const map: Record<string, string | null> = {};
        (data.faces ?? []).forEach((f: EnrolledFace) => { map[f.name] = f.preview; });
        facesRef.current = map;
      } catch {}
    };
    load();
    const id = setInterval(load, 60_000);
    return () => clearInterval(id);
  }, []);

  const handleResult = useCallback((data: ResultMeta) => {
    setRelayOn(Boolean(data.relay_on));

    const vehicles = data.vehicles ?? [];
    if (vehicles.length > 0) {
      const v = [...vehicles].sort(
        (a, b) => VEHICLE_PRIORITY[a.decision] - VEHICLE_PRIORITY[b.decision]
      )[0];

      setVehicleCard({
        decision:    v.decision,
        plateDisplay: v.plate_display,
        ownerName:   v.owner_name,
        vehicleType: v.vehicle_type,
        photoUrl:    v.image ? `${API_BASE}/api/captured-faces/${v.image}` : null,
        confidence:  v.confidence,
      });

      const vSig = `${v.decision}:${v.plate_normalized}`;
      if (vSig !== lastVehicleSigRef.current) {
        lastVehicleSigRef.current = vSig;
        if (soundOnRef.current) playAccessSound(v.decision === "authorized" ? "authorized" : "unauthorized");
      }

      if (
        v.is_new_event
        && v.decision === "authorized"
        && data.welcome_announce
        && !data.welcome_on_backend
        && soundOnRef.current
      ) {
        speakVehicleEntered(v.plate_display);
      }

      if (vehicleDismissTimer.current) clearTimeout(vehicleDismissTimer.current);
      vehicleDismissTimer.current = setTimeout(() => {
        setVehicleCard(null);
        lastVehicleSigRef.current = "";
      }, CARD_DISMISS_MS);
    }

    const lifters = data.lifters ?? [];
    if (lifters.length > 0) {
      const l = [...lifters].sort(
        (a, b) => LIFTER_PRIORITY[a.decision] - LIFTER_PRIORITY[b.decision]
      )[0];

      setLifterCard({
        decision:    l.decision,
        tagDisplay:  `#${l.tag_number}`,
        name:        l.name,
        lifterType:  l.lifter_type,
        photoUrl:    l.image ? `${API_BASE}/api/captured-faces/${l.image}` : null,
        confidence:  l.confidence,
      });

      const lSig = `${l.decision}:${l.tag_number}`;
      if (lSig !== lastLifterSigRef.current) {
        lastLifterSigRef.current = lSig;
        if (soundOnRef.current) playAccessSound(l.decision === "authorized" ? "authorized" : "unauthorized");
      }

      if (
        l.is_new_event
        && l.decision === "authorized"
        && data.welcome_announce
        && !data.welcome_on_backend
        && soundOnRef.current
      ) {
        speakLifterEntered(l.name || `Lifter ${l.tag_number}`);
      }

      if (lifterDismissTimer.current) clearTimeout(lifterDismissTimer.current);
      lifterDismissTimer.current = setTimeout(() => {
        setLifterCard(null);
        lastLifterSigRef.current = "";
      }, CARD_DISMISS_MS);
    }

    const faces = (data.faces ?? []).filter((f) => f.access_state !== undefined);
    if (faces.length === 0) return;
    if (Date.now() < zkHoldUntil.current) return;

    const f = [...faces].sort(
      (a, b) => ACCESS_PRIORITY[a.access_state] - ACCESS_PRIORITY[b.access_state]
    )[0];

    const displayName =
      f.access_state === "missing"
        ? "Unknown"
        : f.name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

    const photoUrl =
      f.access_state === "missing"
        ? (f.face_image ? `${API_BASE}/api/captured-faces/${f.face_image}` : null)
        : (facesRef.current[f.name] ?? null);

    setCard({
      state:           f.access_state,
      name:            displayName,
      cameraZone:      f.camera_zone || "Main Entrance",
      photoUrl,
      confidence:      f.confidence,
      captureScore:    f.capture_score,
      authorizedZones: f.authorized_zones ?? [],
      method:          "Camera",
    });

    const sig = `${f.access_state}:${f.name}:${f.face_image ?? ""}`;
    if (sig !== lastSigRef.current) {
      lastSigRef.current = sig;
      if (soundOnRef.current) playAccessSound(f.access_state);
    }

    // Browser TTS is the Docker/kiosk fallback. On a Windows host the
    // backend already speaks through the PC speakers, do not double it.
    if (
      data.welcome_announce
      && !data.welcome_on_backend
      && soundOnRef.current
    ) {
      for (const face of faces) {
        if (face.access_state === "authorized" && face.name) {
          speakWelcome(face.name);
        }
      }
    }

    if (dismissTimer.current) clearTimeout(dismissTimer.current);
    dismissTimer.current = setTimeout(() => {
      setCard(null);
      lastSigRef.current = "";
    }, CARD_DISMISS_MS);
  }, []);

  // Grid tiles poll their own results, so the page-level poll (which also
  // drives the cards and the sounds) belongs to the single-camera view only.
  useEffect(() => {
    if (!selected || view !== "single") return;
    let alive = true;
    setStatus("connecting");

    const tick = async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/stream/result/${selected}`, LIVE_FETCH);
        if (!res.ok) throw new Error();
        const data = await res.json();
        if (!alive) return;
        if (!navigator.onLine) throw new Error("offline");
        setStatus("live");
        handleResult(data);
      } catch {
        if (alive) {
          setStatus("offline");
          clearLiveState();
        }
      }
    };

    tick();
    const id = setInterval(tick, POLL_MS);
    return () => {
      alive = false;
      clearInterval(id);
      if (dismissTimer.current) clearTimeout(dismissTimer.current);
    };
  }, [selected, view, handleResult, clearLiveState]);

  useEffect(() => {
    let alive = true;
    let since = Date.now() / 1000 - 15;
    const tick = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/hrm/live-events?since=${since}`, LIVE_FETCH);
        if (!res.ok) return;
        const data = await res.json();
        const events: Array<{
          ts: number; name: string; employee_code?: string; method?: string;
          punched_at?: string; zone?: string; photo_url?: string; safe_name?: string;
          state?: string;
        }> = data.events ?? [];
        if (!alive || events.length === 0) return;
        const ev = events[0];
        since = Math.max(since, ev.ts || since);
        const punched = ev.punched_at
          ? new Date(ev.punched_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
          : new Date((ev.ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
        const photoUrl = ev.photo_url
          ? (ev.photo_url.startsWith("http") ? ev.photo_url : `${API_BASE}${ev.photo_url}`)
          : (ev.safe_name ? (facesRef.current[ev.safe_name] ?? null) : null);
        zkHoldUntil.current = Date.now() + CARD_DISMISS_MS;
        setCard({
          state: ev.state === "missing" ? "missing" : "authorized",
          name: ev.name,
          cameraZone: ev.zone || "ZKTeco",
          photoUrl,
          confidence: 1,
          authorizedZones: ev.zone ? [ev.zone] : [],
          employeeCode: ev.employee_code || null,
          entryTime: punched,
          method: ev.method || "ZKTeco",
        });
        const sig = `zk:${ev.employee_code || ev.name}:${ev.punched_at || ev.ts}`;
        if (sig !== lastZkSigRef.current) {
          lastZkSigRef.current = sig;
          lastSigRef.current = sig;
          if (soundOnRef.current) playAccessSound(ev.state === "missing" ? "missing" : "authorized");
        }
        if (dismissTimer.current) clearTimeout(dismissTimer.current);
        dismissTimer.current = setTimeout(() => {
          setCard(null);
          lastSigRef.current = "";
          lastZkSigRef.current = "";
          zkHoldUntil.current = 0;
        }, CARD_DISMISS_MS);
      } catch {}
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  // Leaving the single view must not leave a stale card frozen on screen.
  useEffect(() => {
    if (view === "grid") clearLiveState();
  }, [view, clearLiveState]);

  const activeCam = cameras.find((c) => c.device_id === selected);

  /** No stored selection yet -> every camera is in the grid. */
  const gridCameras = useMemo(
    () => (gridIds === null ? cameras : cameras.filter((c) => gridIds.includes(c.device_id))),
    [cameras, gridIds]
  );

  function toggleGridCamera(deviceId: string) {
    const current = gridIds === null ? cameras.map((c) => c.device_id) : gridIds;
    persistGridIds(
      current.includes(deviceId)
        ? current.filter((d) => d !== deviceId)
        : [...current, deviceId]
    );
  }

  function openCameraFullScreen(deviceId: string) {
    setSelected(deviceId);
    setPickerOpen(false);
    persistView("single");
  }

  /**
   * One "go back" affordance, two destinations. An admin got here by
   * navigating from the dashboard, so browser back returns them there. The
   * public/kiosk surface has no dashboard to return to, home is the only
   * sensible destination, and is what the pre-existing public "Back" button
   * already did.
   */
  function goBack() {
    if (isAdmin && !isKiosk) router.back();
    else router.push("/");
  }

  async function lockSession() {
    try {
      await fetch(`${API_BASE}/api/auth/logout-monitor`, { method: "POST", credentials: "include" });
    } catch {}
    window.dispatchEvent(new Event(MONITOR_LOCK_EVENT));
  }

  return (
    <div className="relative w-full h-[100dvh] overflow-hidden bg-black select-none touch-manipulation">
      {view === "single" && selected && status === "live" && (
        <LiveFeed
          key={`${selected}-${streamKey}`}
          deviceId={selected}
          view="live"
          className="absolute inset-0 w-full h-full object-contain bg-black"
          onError={() => {
            setStatus("offline");
            clearLiveState();
          }}
        />
      )}

      {view === "grid" && (
        gridCameras.length > 0 ? (
          <MonitorGrid cameras={gridCameras} onOpenCamera={openCameraFullScreen} />
        ) : (
          <div className="absolute inset-0 z-[5] flex flex-col items-center justify-center bg-black p-6 text-center text-white">
            <LayoutGrid size={40} strokeWidth={1.5} className="mb-4 text-white/40" />
            <p className="text-sm font-semibold uppercase tracking-wider text-white/80">
              No cameras in the grid
            </p>
            <p className="mt-2 max-w-xs text-xs leading-relaxed text-white/60">
              {cameras.length === 0
                ? "No cameras are registered yet."
                : "Use “Grid cameras” above to choose which cameras appear here."}
            </p>
          </div>
        )
      )}

      {view === "single" && status !== "live" && (
        <div className="absolute inset-0 z-[5] flex flex-col items-center justify-center bg-black text-white p-6 text-center">
          <WifiOff size={40} strokeWidth={1.5} className="text-white/40 mb-4" />
          <p className="text-sm font-semibold uppercase tracking-wider text-white/80">
            {status === "connecting" ? "Connecting…" : "Gate Offline"}
          </p>
          <h2 className="text-lg font-semibold mt-2 max-w-sm">
            {status === "connecting"
              ? "Establishing live connection to the access system"
              : "No live access data, reconnecting automatically"}
          </h2>
          <p className="text-xs text-white/60 mt-3 max-w-xs leading-relaxed">
            Authorization status is hidden while offline. A cached &ldquo;Authorized&rdquo; state is never shown.
          </p>
        </div>
      )}

      {view === "single" && (
        <div
          className="absolute inset-0 pointer-events-none"
          style={{ background: "radial-gradient(ellipse at center, transparent 40%, rgba(0,0,0,0.28) 100%)" }}
        />
      )}

      {/* Top bar, stacks on narrow screens */}
      <div className="absolute top-0 inset-x-0 z-10 flex flex-col gap-2 p-3 sm:p-4 pt-[max(0.75rem,env(safe-area-inset-top))] pointer-events-none">
        <div className="flex items-start justify-between gap-2 pointer-events-auto">
          {/* Go back / status + camera name */}
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 min-w-0 max-w-[72%]">
            <button
              onClick={goBack}
              className="flex items-center gap-1.5 bg-black/65 backdrop-blur-sm text-white/90 text-[11px] sm:text-xs px-2.5 sm:px-3 py-2 rounded-md hover:bg-black/80 transition-colors touch-target shrink-0"
              aria-label={isAdmin && !isKiosk ? "Go back" : "Back to home"}
            >
              <ArrowLeft size={14} strokeWidth={1.5} />
              Back
            </button>
            {view === "single" ? (
              <div className="flex items-center gap-1.5 sm:gap-2 bg-black/65 backdrop-blur-sm px-2.5 sm:px-3 py-1.5 sm:py-2 rounded-md">
                <span className={
                  status === "live" ? "dot-live" : status === "connecting" ? "dot-connecting" : "dot-offline"
                } />
                <span className="text-white text-[10px] sm:text-xs font-mono font-semibold tracking-wider">
                  {status === "live" ? "LIVE" : status === "connecting" ? "…" : "OFFLINE"}
                </span>
              </div>
            ) : (
              <div className="flex items-center gap-1.5 sm:gap-2 bg-black/65 backdrop-blur-sm px-2.5 sm:px-3 py-1.5 sm:py-2 rounded-md">
                <LayoutGrid size={12} strokeWidth={1.5} className="text-white/70" />
                <span className="text-white text-[10px] sm:text-xs font-mono font-semibold tracking-wider">
                  {gridCameras.length} {gridCameras.length === 1 ? "CAMERA" : "CAMERAS"}
                </span>
              </div>
            )}

            {view === "single" && activeCam && (
              <div className="bg-black/55 backdrop-blur-sm px-2.5 sm:px-3 py-1.5 sm:py-2 rounded-md min-w-0">
                <span className="text-white/80 text-[10px] sm:text-xs font-medium tracking-wide truncate block max-w-[140px] sm:max-w-none">
                  {activeCam.name}
                </span>
              </div>
            )}

            {relayOn && (
              <div className="bg-success/85 backdrop-blur-sm px-2.5 sm:px-3 py-1.5 sm:py-2 rounded-md">
                <span className="text-white text-[10px] sm:text-xs font-bold uppercase tracking-wider">UNLOCKED</span>
              </div>
            )}
          </div>

          {/* View toggle + grid picker + lock + sound + brand */}
          <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
            {cameras.length > 1 && (
              <>
                <div className="flex items-center gap-0.5 rounded-md bg-black/65 p-0.5 backdrop-blur-sm">
                  <button
                    onClick={() => persistView("single")}
                    className={`flex items-center gap-1.5 rounded px-2 py-1.5 text-[11px] font-medium transition-colors touch-target sm:text-xs ${
                      view === "single" ? "bg-primary text-primary-foreground" : "text-white/70 hover:text-white"
                    }`}
                    title="Single camera"
                    aria-pressed={view === "single"}
                  >
                    <Maximize2 size={14} strokeWidth={1.5} />
                    <span className="hidden sm:inline">Single</span>
                  </button>
                  <button
                    onClick={() => persistView("grid")}
                    className={`flex items-center gap-1.5 rounded px-2 py-1.5 text-[11px] font-medium transition-colors touch-target sm:text-xs ${
                      view === "grid" ? "bg-primary text-primary-foreground" : "text-white/70 hover:text-white"
                    }`}
                    title="All cameras (grid)"
                    aria-pressed={view === "grid"}
                  >
                    <LayoutGrid size={14} strokeWidth={1.5} />
                    <span className="hidden sm:inline">Grid</span>
                  </button>
                </div>

                <button
                  onClick={() => setPickerOpen((v) => !v)}
                  className={`flex items-center gap-1.5 rounded-md px-2.5 py-2 text-[11px] backdrop-blur-sm transition-colors touch-target sm:px-3 sm:text-xs ${
                    pickerOpen ? "bg-primary text-primary-foreground" : "bg-black/65 text-white/90 hover:bg-black/80"
                  }`}
                  title="Choose which cameras appear in the grid"
                  aria-expanded={pickerOpen}
                >
                  <SlidersHorizontal size={14} strokeWidth={1.5} />
                  <span className="hidden sm:inline">Grid cameras</span>
                </button>
              </>
            )}
            <button
              onClick={lockSession}
              className="flex items-center gap-1.5 bg-black/65 backdrop-blur-sm text-white/90 text-[11px] sm:text-xs px-2.5 sm:px-3 py-2 rounded-md hover:bg-black/80 transition-colors touch-target"
              aria-label="Lock monitor"
              title="Lock monitor"
            >
              <Lock size={14} strokeWidth={1.5} />
              <span className="hidden sm:inline">Lock</span>
            </button>
            <button
              onClick={() => { unlockAudio(); setSoundOn((v) => !v); }}
              className="flex items-center justify-center bg-black/50 backdrop-blur-sm p-2.5 sm:p-2 rounded-md text-white/70 hover:text-white hover:bg-black/70 transition-colors touch-target"
              title={soundOn ? "Mute alerts" : "Enable alert sounds"}
              aria-label={soundOn ? "Mute alerts" : "Enable alert sounds"}
            >
              {soundOn ? <Volume2 size={16} strokeWidth={1.5} className="sm:w-3.5 sm:h-3.5" /> : <VolumeX size={16} strokeWidth={1.5} className="sm:w-3.5 sm:h-3.5" />}
            </button>
            <div className="hidden sm:flex items-center gap-1.5 sm:gap-2 bg-black/50 backdrop-blur-sm px-2.5 sm:px-3 py-1.5 sm:py-2 rounded-md">
              <AppLogo size={20} className="rounded-sm" />
              <BrandName className="text-white/80 text-[10px] sm:text-xs font-semibold tracking-wide" />
            </div>
          </div>
        </div>

        {/* Grid camera picker, which cameras the grid view shows */}
        {pickerOpen && cameras.length > 1 && (
          <div className="pointer-events-auto self-end w-[min(100%,20rem)] rounded-lg border border-white/15 bg-black/85 p-2 backdrop-blur-sm">
            <div className="flex items-center justify-between px-1.5 pb-1.5">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-white/60">
                Cameras in grid view
              </span>
              <button
                onClick={() => setPickerOpen(false)}
                className="rounded p-0.5 text-white/50 transition-colors hover:text-white"
                aria-label="Close"
              >
                <X size={14} strokeWidth={1.5} />
              </button>
            </div>

            <div className="max-h-[40dvh] overflow-y-auto">
              {cameras.map((c) => {
                const on = gridIds === null || gridIds.includes(c.device_id);
                return (
                  <button
                    key={c.id}
                    onClick={() => toggleGridCamera(c.device_id)}
                    className="flex w-full items-center gap-2 rounded px-1.5 py-2 text-left transition-colors hover:bg-white/10 touch-target"
                    role="checkbox"
                    aria-checked={on}
                  >
                    <span
                      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border ${
                        on ? "border-primary bg-primary text-primary-foreground" : "border-white/35"
                      }`}
                    >
                      {on && <Check size={11} strokeWidth={3} />}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-xs text-white/90">
                      {c.gate_label || c.name}
                    </span>
                    <span className="shrink-0 font-mono text-[10px] text-white/40">
                      {c.device_id}
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="flex gap-1.5 border-t border-white/10 px-1.5 pt-2">
              <button
                onClick={() => persistGridIds(cameras.map((c) => c.device_id))}
                className="rounded bg-white/10 px-2 py-1 text-[11px] text-white/80 transition-colors hover:bg-white/20"
              >
                Select all
              </button>
              <button
                onClick={() => persistGridIds([])}
                className="rounded bg-white/10 px-2 py-1 text-[11px] text-white/80 transition-colors hover:bg-white/20"
              >
                Clear
              </button>
            </div>
          </div>
        )}

        {/* Camera selector, horizontal scroll on mobile */}
        {view === "single" && cameras.length > 1 && (
          <div className="flex gap-1.5 overflow-x-auto pb-1 -mx-1 px-1 pointer-events-auto">
            {cameras.map((c) => {
              const active = c.device_id === selected;
              return (
                <button
                  key={c.id}
                  onClick={() => setSelected(c.device_id)}
                  className={`flex items-center gap-1.5 px-3 py-2 rounded-md text-[11px] sm:text-xs font-medium backdrop-blur-sm transition-colors shrink-0 touch-target ${
                    active
                      ? "bg-primary text-primary-foreground"
                      : "bg-black/50 text-white/70 hover:bg-black/70"
                  }`}
                >
                  <Video size={12} strokeWidth={1.5} />
                  {c.gate_label || c.name}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {(card || vehicleCard || lifterCard) && status === "live" && (
        <div className="absolute inset-x-0 bottom-0 z-20 flex flex-col items-center gap-3 px-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] sm:inset-x-auto sm:right-4 sm:bottom-4 sm:top-auto sm:max-h-[82dvh] sm:w-[min(100%,520px)] sm:items-end sm:px-0 sm:pb-[max(1rem,env(safe-area-inset-bottom))] animate-slide-up pointer-events-auto overflow-y-auto">
          {card && (
            <IdentityCard
              state={card.state}
              name={card.name}
              cameraZone={card.cameraZone}
              photoUrl={card.photoUrl}
              confidence={card.confidence}
              captureScore={card.captureScore}
              authorizedZones={card.authorizedZones}
              employeeCode={card.employeeCode}
              entryTime={card.entryTime}
              method={card.method}
              onDismiss={() => {
                if (dismissTimer.current) clearTimeout(dismissTimer.current);
                setCard(null);
              }}
            />
          )}
          {vehicleCard && (
            <VehicleCard
              decision={vehicleCard.decision}
              plateDisplay={vehicleCard.plateDisplay}
              ownerName={vehicleCard.ownerName}
              vehicleType={vehicleCard.vehicleType}
              photoUrl={vehicleCard.photoUrl}
              confidence={vehicleCard.confidence}
              onDismiss={() => {
                if (vehicleDismissTimer.current) clearTimeout(vehicleDismissTimer.current);
                setVehicleCard(null);
              }}
            />
          )}
          {lifterCard && (
            <LifterCard
              decision={lifterCard.decision}
              tagDisplay={lifterCard.tagDisplay}
              name={lifterCard.name}
              lifterType={lifterCard.lifterType}
              photoUrl={lifterCard.photoUrl}
              confidence={lifterCard.confidence}
              onDismiss={() => {
                if (lifterDismissTimer.current) clearTimeout(lifterDismissTimer.current);
                setLifterCard(null);
              }}
            />
          )}
        </div>
      )}
    </div>
  );
}
