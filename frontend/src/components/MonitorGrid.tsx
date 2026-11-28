"use client";

/**
 * MonitorGrid, the live monitor's "all cameras at once" view.
 *
 * One tile per camera the operator has enabled for the grid. Each tile owns its
 * own client-paced LiveFeed and its own result poll, so a dead camera degrades
 * only its own tile instead of the whole wall.
 *
 * Deliberately quiet compared to the single-camera view: tiles render a compact
 * status strip (latest face state / vehicle decision / relay), never the big
 * IdentityCard, and they do NOT play sounds or speak. Several cameras all
 * announcing over each other on one wall screen is noise, not information , 
 * the single-camera view stays the place that speaks.
 */

import { useEffect, useRef, useState } from "react";
import { ShieldCheck, ShieldX, UserX, Car, Forklift, WifiOff } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { LiveFeed } from "@/components/LiveFeed";
import type { AccessState } from "@/components/IdentityCard";
import type { VehicleDecision } from "@/components/VehicleCard";
import type { LifterDecision } from "@/components/LifterCard";

/* ── Types ──────────────────────────────────────────────────────────────── */

export interface GridCam {
  id:         number;
  name:       string;
  gate_label: string;
  device_id:  string;
}

interface TileFace {
  name:         string;
  access_state: AccessState;
  confidence:   number;
}

interface TileVehicle {
  plate_display: string;
  decision:      VehicleDecision;
}

interface TileLifter {
  tag_number: string;
  decision:   LifterDecision;
}

interface TileResult {
  faces?:     TileFace[];
  vehicles?:  TileVehicle[];
  lifters?:   TileLifter[];
  relay_on?:  boolean;
}

/* Poll each tile slower than the single view (250 ms): N tiles multiply this,
   and a tile only needs to show a badge, not drive a card + audio. */
const TILE_POLL_MS   = 700;
/* The overlay lingers a moment so a single-frame detection is still readable. */
const TILE_HOLD_MS   = 5000;
/* Grid feeds are smaller on screen than the single view, so they stay
   capped below it: N tiles multiply both the request rate AND the bytes on
   the link. They still request `view=live` so the encoder uses the kiosk
   width/quality; this number only limits how often each tile fetches. */
const TILE_MAX_FPS   = 15;

const ACCESS_PRIORITY: Record<AccessState, number> = {
  missing:      0,
  unauthorized: 1,
  authorized:   2,
};

const VEHICLE_PRIORITY: Record<VehicleDecision, number> = {
  unauthorized:    0,
  review_required: 1,
  denied:          2,
  authorized:      3,
};

const LIFTER_PRIORITY: Record<LifterDecision, number> = {
  unauthorized:    0,
  zone_violation:  1,
  review_required: 2,
  denied:          3,
  authorized:      4,
};

const FACE_CFG: Record<AccessState, { accent: string; label: string; Icon: React.ElementType }> = {
  authorized:   { accent: "#059669", label: "AUTHORIZED",     Icon: ShieldCheck },
  unauthorized: { accent: "#D97706", label: "ZONE VIOLATION", Icon: ShieldX },
  missing:      { accent: "#DC2626", label: "UNREGISTERED",   Icon: UserX },
};

const VEHICLE_CFG: Record<VehicleDecision, { accent: string; label: string }> = {
  authorized:      { accent: "#059669", label: "ENTRY ALLOWED" },
  denied:          { accent: "#D97706", label: "ENTRY DENIED" },
  review_required: { accent: "#CA8A04", label: "REVIEW" },
  unauthorized:    { accent: "#DC2626", label: "NOT REGISTERED" },
};

const LIFTER_CFG: Record<LifterDecision, { accent: string; label: string }> = {
  authorized:      { accent: "#059669", label: "ZONE CLEARED" },
  zone_violation:  { accent: "#EA580C", label: "ZONE VIOLATION" },
  denied:          { accent: "#D97706", label: "DENIED" },
  review_required: { accent: "#CA8A04", label: "REVIEW" },
  unauthorized:    { accent: "#DC2626", label: "NOT REGISTERED" },
};

/** Keep tiles roughly square-ish: more cameras -> more columns. */
function columnsFor(count: number): number {
  if (count <= 1) return 1;
  if (count <= 4) return 2;
  if (count <= 9) return 3;
  return 4;
}

function prettyName(raw: string): string {
  return raw.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

/* ── One tile ───────────────────────────────────────────────────────────── */

function MonitorGridTile({ cam, onOpen }: { cam: GridCam; onOpen: () => void }) {
  const [status,  setStatus]  = useState<"connecting" | "live" | "offline">("connecting");
  const [relayOn, setRelayOn] = useState(false);
  const [face,    setFace]    = useState<TileFace | null>(null);
  const [vehicle, setVehicle] = useState<TileVehicle | null>(null);
  const [lifter,  setLifter]  = useState<TileLifter | null>(null);

  const faceTimer    = useRef<ReturnType<typeof setTimeout> | null>(null);
  const vehicleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lifterTimer  = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let alive = true;

    const tick = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/stream/result/${cam.device_id}`, LIVE_FETCH);
        if (!res.ok) throw new Error();
        const data: TileResult = await res.json();
        if (!alive) return;
        setStatus("live");
        setRelayOn(Boolean(data.relay_on));

        const faces = (data.faces ?? []).filter((f) => f.access_state !== undefined);
        if (faces.length > 0) {
          const top = [...faces].sort(
            (a, b) => ACCESS_PRIORITY[a.access_state] - ACCESS_PRIORITY[b.access_state]
          )[0];
          setFace(top);
          if (faceTimer.current) clearTimeout(faceTimer.current);
          faceTimer.current = setTimeout(() => setFace(null), TILE_HOLD_MS);
        }

        const vehicles = data.vehicles ?? [];
        if (vehicles.length > 0) {
          const top = [...vehicles].sort(
            (a, b) => VEHICLE_PRIORITY[a.decision] - VEHICLE_PRIORITY[b.decision]
          )[0];
          setVehicle(top);
          if (vehicleTimer.current) clearTimeout(vehicleTimer.current);
          vehicleTimer.current = setTimeout(() => setVehicle(null), TILE_HOLD_MS);
        }

        const lifters = data.lifters ?? [];
        if (lifters.length > 0) {
          const top = [...lifters].sort(
            (a, b) => LIFTER_PRIORITY[a.decision] - LIFTER_PRIORITY[b.decision]
          )[0];
          setLifter(top);
          if (lifterTimer.current) clearTimeout(lifterTimer.current);
          lifterTimer.current = setTimeout(() => setLifter(null), TILE_HOLD_MS);
        }
      } catch {
        if (!alive) return;
        setStatus("offline");
        setRelayOn(false);
        setFace(null);
        setVehicle(null);
        setLifter(null);
      }
    };

    tick();
    const id = setInterval(tick, TILE_POLL_MS);
    return () => {
      alive = false;
      clearInterval(id);
      if (faceTimer.current) clearTimeout(faceTimer.current);
      if (vehicleTimer.current) clearTimeout(vehicleTimer.current);
      if (lifterTimer.current) clearTimeout(lifterTimer.current);
    };
  }, [cam.device_id]);

  const faceCfg = face ? FACE_CFG[face.access_state] : null;
  const FaceIcon = faceCfg?.Icon;

  return (
    <button
      type="button"
      onClick={onOpen}
      title={`Open ${cam.name} full screen`}
      className="group relative aspect-video w-full min-h-0 overflow-hidden rounded-lg bg-black border border-white/10 hover:border-white/35 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      style={faceCfg ? { boxShadow: `0 0 0 2px ${faceCfg.accent}, 0 0 22px 2px ${faceCfg.accent}55` } : undefined}
    >
      {status === "live" ? (
        <LiveFeed
          deviceId={cam.device_id}
          view="live"
          maxFps={TILE_MAX_FPS}
          className="absolute inset-0 w-full h-full object-contain bg-black"
          onError={() => setStatus("offline")}
        />
      ) : (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-white/45">
          <WifiOff size={22} strokeWidth={1.5} />
          <span className="text-[10px] font-semibold uppercase tracking-wider">
            {status === "connecting" ? "Connecting…" : "Offline"}
          </span>
        </div>
      )}

      {/* Header, camera name + live dot + relay */}
      <div className="absolute top-0 inset-x-0 flex items-center gap-1.5 p-1.5 sm:p-2 bg-gradient-to-b from-black/75 to-transparent">
        <span className={
          status === "live" ? "dot-live" : status === "connecting" ? "dot-connecting" : "dot-offline"
        } />
        <span className="text-white text-[10px] sm:text-xs font-medium truncate">
          {cam.gate_label || cam.name}
        </span>
        {relayOn && (
          <span className="ml-auto shrink-0 rounded bg-success/90 px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wider text-white">
            Unlocked
          </span>
        )}
      </div>

      {/* Status strip, face takes the row, vehicle/lifter stack under it */}
      {(face || vehicle || lifter) && (
        <div className="absolute bottom-0 inset-x-0 flex flex-col">
          {face && faceCfg && FaceIcon && (
            <div
              className="flex items-center gap-1.5 px-2 py-1.5 text-left"
              style={{ background: faceCfg.accent }}
            >
              <FaceIcon size={14} strokeWidth={2.5} className="shrink-0 text-white" />
              <span className="min-w-0 flex-1 truncate text-[11px] font-bold text-white">
                {face.access_state === "missing" ? "Unknown" : prettyName(face.name)}
              </span>
              <span className="shrink-0 text-[9px] font-semibold uppercase tracking-wider text-white/85">
                {faceCfg.label}
              </span>
            </div>
          )}
          {vehicle && (
            <div
              className="flex items-center gap-1.5 px-2 py-1.5 text-left"
              style={{ background: VEHICLE_CFG[vehicle.decision].accent }}
            >
              <Car size={14} strokeWidth={2.5} className="shrink-0 text-white" />
              <span className="min-w-0 flex-1 truncate font-mono text-[11px] font-bold text-white">
                {vehicle.plate_display}
              </span>
              <span className="shrink-0 text-[9px] font-semibold uppercase tracking-wider text-white/85">
                {VEHICLE_CFG[vehicle.decision].label}
              </span>
            </div>
          )}
          {lifter && (
            <div
              className="flex items-center gap-1.5 px-2 py-1.5 text-left"
              style={{ background: LIFTER_CFG[lifter.decision].accent }}
            >
              <Forklift size={14} strokeWidth={2.5} className="shrink-0 text-white" />
              <span className="min-w-0 flex-1 truncate font-mono text-[11px] font-bold text-white">
                #{lifter.tag_number}
              </span>
              <span className="shrink-0 text-[9px] font-semibold uppercase tracking-wider text-white/85">
                {LIFTER_CFG[lifter.decision].label}
              </span>
            </div>
          )}
        </div>
      )}
    </button>
  );
}

/* ── Grid ───────────────────────────────────────────────────────────────── */

export function MonitorGrid({
  cameras,
  onOpenCamera,
}: {
  cameras: GridCam[];
  onOpenCamera: (deviceId: string) => void;
}) {
  const cols = columnsFor(cameras.length);

  return (
    <div className="absolute inset-0 overflow-y-auto px-2 pb-3 pt-24 sm:px-3 sm:pt-[4.75rem]">
      <div
        className="grid gap-2 sm:gap-3"
        style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
      >
        {cameras.map((cam) => (
          <MonitorGridTile
            key={cam.id}
            cam={cam}
            onOpen={() => onOpenCamera(cam.device_id)}
          />
        ))}
      </div>
    </div>
  );
}
