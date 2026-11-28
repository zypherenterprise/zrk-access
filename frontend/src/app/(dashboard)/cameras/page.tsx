"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useEffect, useCallback } from "react";
import Link from "next/link";
import {
  Camera, CameraOff, Plus, RefreshCw, Pencil, Trash2,
  CheckCircle, XCircle, Wifi, MapPin, ArrowUpRight, QrCode, AlertTriangle,
  Radar, Eye, EyeOff, DoorOpen, ScanFace, Flame, Car, Power, PowerOff, Forklift,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE } from "@/lib/api";
import { LiveFeed } from "@/components/LiveFeed";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { DeviceCodeScanner } from "@/components/DeviceCodeScanner";
import { ShuttersDialog } from "@/components/ShuttersDialog";
import { DetectionRoiDialog } from "@/components/DetectionRoiDialog";
import {
  parseDeviceCode, buildRtspUrl, rtspNeedsPath, deviceIdFor, describeScan,
  type ScannedDevice,
} from "@/lib/cameraCode";

/** Drop a saved camera password. The host and username stay visible. */
function stripRtspPassword(url: string): string {
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*:\/\/)([^/?#]*)(.*)$/.exec(url.trim());
  if (!m) return url;
  const scheme = m[1];
  const authority = m[2];
  const tail = m[3];
  const at = authority.lastIndexOf("@");
  if (at < 0) return url;
  const userinfo = authority.slice(0, at);
  const host = authority.slice(at + 1);
  const colon = userinfo.indexOf(":");
  if (colon < 0) return url;
  const user = userinfo.slice(0, colon);
  if (!user) return url;
  return `${scheme}${user}@${host}${tail}`;
}

/* ── Types ─────────────────────────────────────────────────────────────── */

// Legacy tri-state, still returned by the API for any caller that hasn't
// moved off it, see backend/database.py::_derive_detection_mode(). The UI
// no longer reads it; face_enabled/fire_enabled/vehicle_enabled below are
// the source of truth.
type DetectionMode = "face" | "fire" | "off";

interface CamRow {
  id:              number;
  name:            string;
  location:        string;
  gate_label:      string;
  device_id:       string;
  zone_name:       string;
  zone_id:         number | null;
  rtsp_url:        string | null;
  status:          "online" | "offline";
  last_seen:       string;
  created_at:      string;
  detection_mode:  DetectionMode;
  face_enabled:    boolean;
  fire_enabled:    boolean;
  vehicle_enabled: boolean;
  lifter_enabled:  boolean;
  detection_roi:   [number, number][];
  relay_id:        number | null;
  auth_mode:       string;
  access_point_id: number | null;
  active:          boolean;
}

interface Zone { id: number; name: string; description: string; }
interface RelayOption { id: number; name: string; backend: string; host: string; }

// The five independent per-camera capabilities. Only face/fire are mutually
// exclusive (enforced server-side in database.py's _check_capability_flags) , 
// shutter, vehicle and lifter combine freely with anything, including each
// other and fire. Shutter isn't a plain boolean here: it's a convenience over
// each configured shutter row's own `enabled` flag (see ShuttersDialog), so
// it's rendered separately in CameraFormDialog rather than through this map.
type Capability = "face" | "fire" | "vehicle" | "lifter";

const CAPABILITY_INFO: Record<Capability, { label: string; blurb: string; Icon: typeof ScanFace }> = {
  face: {
    label: "Face Recognition",
    blurb: "Recognizes enrolled employees and can unlock the door for cleared zones.",
    Icon: ScanFace,
  },
  fire: {
    label: "Fire & Smoke",
    blurb: "Watches for fire and smoke. Raises alerts and records clips, never unlocks the door. Cannot run together with Face Recognition on the same camera.",
    Icon: Flame,
  },
  vehicle: {
    label: "Vehicle / Plate",
    blurb: "Detects and authorizes vehicle license plates at this gate. Can run together with Face Recognition.",
    Icon: Car,
  },
  lifter: {
    label: "Lifter",
    blurb: "Reads a forklift's QR tag or painted number and checks it against this zone. Deny-by-default: a lifter with no assigned zone is denied everywhere. Never unlocks the door.",
    Icon: Forklift,
  },
};

/* ── Scan result summary ────────────────────────────────────────────────── */

/**
 * What the label actually said, and what was done with it. Shown after every
 * scan, including a failed one, so the operator never has to guess whether
 * the scan worked or which field it touched.
 */
function ScanResult({
  scan, filled, onDismiss,
}: { scan: ScannedDevice; filled: string[]; onDismiss: () => void }) {
  const rows = describeScan(scan);

  if (scan.unknown) {
    return (
      <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2.5 text-xs space-y-1">
        <p className="flex items-center gap-1.5 font-medium text-warning">
          <AlertTriangle size={12} strokeWidth={2} /> Code read, but no device details in it
        </p>
        <p className="text-muted">
          Many labels only carry a support link or a plain serial. Copy what you
          need from the raw value and fill the fields in manually.
        </p>
        <p className="font-mono break-all text-foreground bg-card border border-border rounded px-2 py-1">
          {scan.raw || "(empty)"}
        </p>
        <button type="button" onClick={onDismiss} className="text-muted hover:text-foreground underline">
          Dismiss
        </button>
      </div>
    );
  }

  return (
    <div className="rounded-md border border-success/30 bg-success/5 px-3 py-2.5 text-xs space-y-1.5">
      <p className="flex items-center gap-1.5 font-medium text-success">
        <CheckCircle size={12} strokeWidth={2} /> Device code read
      </p>
      <dl className="space-y-0.5">
        {rows.map((r) => (
          <div key={r.label} className="flex gap-2">
            <dt className="text-muted w-20 shrink-0">{r.label}</dt>
            <dd className="font-mono text-foreground break-all">{r.value}</dd>
          </div>
        ))}
      </dl>
      {filled.length > 0 && (
        <p className="text-muted">Filled in: {filled.join(", ")}.</p>
      )}
      {rtspNeedsPath(scan) && (
        <p className="flex items-start gap-1.5 text-warning">
          <AlertTriangle size={12} strokeWidth={2} className="mt-px shrink-0" />
          The label gave an address but no stream path. Add the vendor path and
          credentials to the URL below (Hikvision:{" "}
          <span className="font-mono">/Streaming/Channels/101</span>, Dahua:{" "}
          <span className="font-mono">/cam/realmonitor?channel=1&amp;subtype=0</span>), then use
          Test Connection.
        </p>
      )}
      <button type="button" onClick={onDismiss} className="text-muted hover:text-foreground underline">
        Dismiss
      </button>
    </div>
  );
}

/* ── Camera Form Dialog ─────────────────────────────────────────────────── */

interface CamFormProps {
  open:      boolean;
  onClose:   () => void;
  onSaved:   () => void;
  initial?:  CamRow | null;
}

type VendorPreset = "auto" | "hikvision" | "dahua" | "custom";
type NetDevice = { ip: string; rtsp_open: boolean; http_open: boolean; already_added?: boolean };

const VENDOR_PATH: Record<VendorPreset, string> = {
  auto: "/",
  hikvision: "/Streaming/Channels/101",
  dahua: "/cam/realmonitor?channel=1&subtype=0",
  custom: "",
};

function CameraFormDialog({ open, onClose, onSaved, initial }: CamFormProps) {
  // Shared
  const [location,  setLocation]  = useState("");
  const [zoneId, setZoneId] = useState("");
  const [faceEnabled,    setFaceEnabled]    = useState(true);
  const [fireEnabled,    setFireEnabled]    = useState(false);
  const [vehicleEnabled, setVehicleEnabled] = useState(false);
  const [lifterEnabled,  setLifterEnabled]  = useState(false);
  // Shutter is a convenience over the per-shutter `enabled` rows (see
  // ShuttersDialog), fetched on open for Edit only; Add has no camera id
  // yet so there is nothing to fetch.
  const [shutterRowCount, setShutterRowCount] = useState(0);
  const [shutterAnyOn,    setShutterAnyOn]    = useState(false);
  const [shutterBusy,     setShutterBusy]     = useState(false);
  const [zones,     setZones]     = useState<Zone[]>([]);
  const [zonesLoaded, setZonesLoaded] = useState(false);
  const [relays,    setRelays]    = useState<RelayOption[]>([]);
  const [relayId,   setRelayId]   = useState<number | "">("");
  const [authMode,  setAuthMode]  = useState("camera_relay");
  const [roiOpen,   setRoiOpen]   = useState(false);
  const [detectionRoi, setDetectionRoi] = useState<[number, number][]>([]);
  const [saving,    setSaving]    = useState(false);
  const [err,       setErr]       = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [verifyMsg, setVerifyMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [preTest, setPreTest] = useState<"idle" | "testing" | "ok" | "fail">("idle");
  const [preTestMsg, setPreTestMsg] = useState<string | null>(null);
  const [scanOpen,  setScanOpen]  = useState(false);
  const [scan,      setScan]      = useState<ScannedDevice | null>(null);
  const [scanFilled, setScanFilled] = useState<string[]>([]);

  // Edit mode only, full technical field set, unchanged from before.
  const [name,      setName]      = useState("");
  const [gateLabel, setGateLabel] = useState("Main Entrance");
  const [deviceId,  setDeviceId]  = useState("");
  const [rtspUrl,   setRtspUrl]   = useState("");

  // Add mode only, simplified: IP + credentials, no jargon fields.
  const [useLocalCam, setUseLocalCam] = useState(false);
  const [ip,         setIp]         = useState("");
  const [username,   setUsername]   = useState("");
  const [password,   setPassword]   = useState("");
  const [showPass,   setShowPass]   = useState(false);
  const [port,       setPort]       = useState("554");
  const [vendor,     setVendor]     = useState<VendorPreset>("auto");
  const [customPath, setCustomPath] = useState("");
  const [netOpen,    setNetOpen]    = useState(false);
  const [netScanning, setNetScanning] = useState(false);
  const [netSubnet,  setNetSubnet]  = useState("");
  const [netDevices, setNetDevices] = useState<NetDevice[]>([]);
  const [netError,   setNetError]   = useState<string | null>(null);
  const [netTried,   setNetTried]   = useState(false);

  const editing = !!initial;

  useEffect(() => {
    if (open) {
      setName(initial?.name       ?? "");
      setLocation(initial?.location   ?? "");
      setGateLabel(initial?.gate_label ?? "Main Entrance");
      setDeviceId(initial?.device_id  ?? "");
      setZoneId(initial?.zone_id != null ? String(initial.zone_id) : "");
      setRtspUrl(stripRtspPassword(initial?.rtsp_url ?? ""));
      setFaceEnabled(initial ? initial.face_enabled : true);
      setFireEnabled(initial ? initial.fire_enabled : false);
      setVehicleEnabled(initial ? initial.vehicle_enabled : false);
      setLifterEnabled(initial ? initial.lifter_enabled : false);
      setRelayId(initial?.relay_id ?? "");
      setAuthMode(initial?.auth_mode || "camera_relay");
      setDetectionRoi(initial?.detection_roi ?? []);
      fetch(`${API_BASE}/api/relays`)
        .then((r) => r.json())
        .then((d) => setRelays(d.relays ?? []))
        .catch(() => setRelays([]));
      setShutterRowCount(0);
      setShutterAnyOn(false);
      if (initial) {
        fetch(`${API_BASE}/api/shutters?camera_id=${initial.id}`)
          .then((r) => r.json())
          .then((d) => {
            const rows: { enabled: boolean }[] = d.shutters ?? [];
            setShutterRowCount(rows.length);
            setShutterAnyOn(rows.some((s) => s.enabled));
          })
          .catch(() => {});
      }
      setUseLocalCam(false);
      setIp(""); setUsername(""); setPassword(""); setShowPass(false);
      setPort("554"); setVendor("auto"); setCustomPath("");
      setNetOpen(false); setNetDevices([]); setNetError(null); setNetTried(false);
      setErr(null);
      setVerifying(false);
      setVerifyMsg(null);
      setPreTest("idle");
      setPreTestMsg(null);
      setScanOpen(false);
      setScan(null);
      setScanFilled([]);
      setZonesLoaded(false);
      fetch(`${API_BASE}/api/zones`)
        .then((r) => r.json())
        .then((d) => {
          const list: Zone[] = d.zones ?? [];
          setZones(list);
          if (initial && initial.zone_id == null && initial.zone_name) {
            const match = list.find((z) => z.name === initial.zone_name);
            if (match) setZoneId(String(match.id));
          }
        })
        .catch(() => setZones([]))
        .finally(() => setZonesLoaded(true));
    }
  }, [open, initial]);

  useEffect(() => {
    setPreTest("idle");
    setPreTestMsg(null);
  }, [ip, username, password, port, vendor, customPath, useLocalCam, rtspUrl]);

  /** Pull a bare host (and, if present, an embedded port) out of whatever the
   * IP field contains, tolerates a pasted "192.168.1.64:8554", a full
   * "rtsp://192.168.1.64/..." URL, or stray whitespace, all of which would
   * otherwise get baked verbatim into a broken combined URL. Returns null
   * when nothing usable is left. */
  function sanitizeHost(raw: string): { host: string; port: string | null } | null {
    let s = raw.trim();
    if (!s) return null;
    s = s.replace(/^[a-z][a-z0-9+.-]*:\/\//i, ""); // strip an accidental rtsp://, http://, ...
    s = s.split(/[/?#]/, 1)[0];                     // drop any path/query the user pasted along
    s = s.replace(/^[^@]*@/, "");                   // drop embedded user:pass@ if pasted whole
    if (!s) return null;
    const m = s.match(/^(\[[0-9a-fA-F:]+\]|[^:]+):(\d+)$/); // "host:port" (IPv6 in brackets)
    if (m) return { host: m[1].replace(/^\[|\]$/g, ""), port: m[2] };
    return { host: s, port: null };
  }

  /** Characters that cannot survive inside an RTSP userinfo segment at all , 
   * '/', '?' and '#' are what FFmpeg's own URL parser (and the browser's/
   * Python's) use to find where the path/query starts, so a literal one in a
   * username or password truncates the credential no matter how it's typed.
   * Returns a human reason, or null when the value is safe to embed as-is. */
  function credentialIssue(value: string, fieldLabel: string): string | null {
    if (/[/?#\s]/.test(value)) {
      return `${fieldLabel} can't contain a slash, "?", "#", or space, the camera's RTSP URL has no way to escape those. Change it on the camera if possible.`;
    }
    return null;
  }

  /** Combine the split IP/credentials/vendor fields into one RTSP URL, the
   * single place this happens, so manual typing, a network-scan pick, and a
   * label scan all funnel through the same construction logic.
   *
   * Username/password are inserted RAW, deliberately NOT percent-encoded.
   * FFmpeg's RTSP protocol handler (what cv2.VideoCapture ultimately calls)
   * splits credentials from the host using the LAST '@' and the FIRST ':'
   * in the userinfo segment, and sends whatever bytes it finds, it does
   * NOT percent-decode them first. So a password like "zrk@123456" must
   * appear in the URL exactly as "zrk@123456"; encoding the '@' to "%40"
   * makes FFmpeg send the literal 5 characters "%40" as part of the
   * password, which the camera then rejects. Backend re-validates the
   * result (see _normalize_rtsp_url in main.py) so a typo that slips past
   * this is still caught with a clear error, not a camera that silently
   * never comes online. */
  function combineRtsp(): string | null {
    if (useLocalCam) return null;
    const parsed = sanitizeHost(ip);
    if (!parsed) return null;
    const cred = username.trim()
      ? `${username.trim()}${password ? `:${password}` : ""}@`
      : "";
    const rawPath = vendor === "custom" ? customPath.trim() : VENDOR_PATH[vendor];
    const path = rawPath ? (rawPath.startsWith("/") ? rawPath : `/${rawPath}`) : "/";
    const p = (parsed.port || port.trim() || "554").trim();
    return `rtsp://${cred}${parsed.host}:${p}${path}`;
  }

  /** Read-only preview of the exact URL that will be sent, password masked
   * so it's safe to leave on screen, this is what makes "the backend
   * combines them for you" visible and checkable before saving. Mirrors
   * combineRtsp() exactly (same raw, unencoded credentials) so what's shown
   * really is what gets sent, character for character. */
  const rtspPreview = (() => {
    if (useLocalCam) return null;
    const parsed = sanitizeHost(ip);
    if (!parsed) return null;
    const cred = username.trim()
      ? `${username.trim()}${password ? ":••••••" : ""}@`
      : "";
    const rawPath = vendor === "custom" ? customPath.trim() : VENDOR_PATH[vendor];
    const path = rawPath ? (rawPath.startsWith("/") ? rawPath : `/${rawPath}`) : "/";
    const p = (parsed.port || port.trim() || "554").trim();
    return `rtsp://${cred}${parsed.host}:${p}${path}`;
  })();

  const credentialError =
    credentialIssue(username, "Username") ||
    credentialIssue(password, "Password") ||
    (password.trim() && !username.trim()
      ? "A password was entered without a username, it would be silently dropped from the stream URL. Enter the username too."
      : null);

  /**
   * Apply a scanned label to the form.
   *
   * Edit mode keeps the old single-URL behaviour. Add mode decomposes the
   * scan into the same IP/username/password/vendor-path fields a manual
   * entry uses, so a scanned label and a hand-typed IP are indistinguishable
   * once captured, one combine function, no duplicate URL-building logic.
   */
  function applyScan(raw: string) {
    const d = parseDeviceCode(raw);
    const filled: string[] = [];

    if (editing) {
      const url = buildRtspUrl(d);
      if (url) { setRtspUrl(url); filled.push("Stream URL"); }
      const id = deviceIdFor(d);
      if (id) { setDeviceId(id); filled.push("Device ID"); }
    } else {
      if (d.ip)       { setIp(d.ip); filled.push("IP address"); }
      if (d.username) { setUsername(d.username); filled.push("Username"); }
      if (d.password) { setPassword(d.password); filled.push("Password"); }
      if (d.port)      { setPort(String(d.port)); filled.push("Port"); }
      if (d.rtspUrl) {
        try {
          const u = new URL(d.rtspUrl);
          if ((u.pathname && u.pathname !== "/") || u.search) {
            setVendor("custom");
            setCustomPath(u.pathname + u.search);
            filled.push("Stream path");
          }
        } catch { /* not a parseable URL, ip/user/pass above still apply */ }
      }
      setUseLocalCam(false);
    }

    setScan(d);
    setScanFilled(filled);
    setScanOpen(false);
    if (!d.unknown) setErr(null);
  }

  async function scanNetwork() {
    setNetScanning(true); setNetError(null); setNetTried(true);
    try {
      const qs = netSubnet.trim() ? `?subnet=${encodeURIComponent(netSubnet.trim())}` : "";
      const r = await fetch(`${API_BASE}/api/cameras/discover${qs}`);
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      setNetDevices(d.devices ?? []);
      if (!netSubnet.trim() && d.subnet) setNetSubnet(d.subnet);
    } catch (e) {
      setNetError(String(e));
    } finally {
      setNetScanning(false);
    }
  }

  function pickNetDevice(d: NetDevice) {
    setIp(d.ip);
    setUseLocalCam(false);
    if (d.already_added) {
      setNetError("This IP is already registered as a camera, check the camera list before adding a duplicate.");
    } else if (!d.rtsp_open && d.http_open) {
      setErr(null);
      setNetError("This device answered on a web port but not RTSP (554), check it's a camera, not a router or another PC.");
    } else {
      setNetError(null);
    }
  }

  async function testCredentials() {
    if (!editing && !useLocalCam && credentialError) {
      setErr(credentialError);
      return;
    }
    if (!editing && !useLocalCam && !sanitizeHost(ip)) {
      setErr("Enter the camera's IP address, scan its label, or choose the webcam option below.");
      return;
    }
    const rtsp = editing ? (rtspUrl.trim() || null) : (useLocalCam ? null : combineRtsp());
    setPreTest("testing");
    setPreTestMsg(null);
    setErr(null);
    try {
      const r = await fetch(`${API_BASE}/api/cameras/probe`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rtsp_url: rtsp }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : `HTTP ${r.status}`);
      if (d.success) {
        setPreTest("ok");
        setPreTestMsg("Stream connected. Username, password and path are correct, you can add the camera.");
      } else {
        setPreTest("fail");
        setPreTestMsg(d.error || "Could not get a video frame. Check the IP, username, password, and camera brand.");
      }
    } catch (e) {
      setPreTest("fail");
      setPreTestMsg(e instanceof Error ? e.message : String(e));
    }
  }

  async function save() {
    if (editing && !name.trim()) { setErr("Camera name is required."); return; }
    if (!editing && !useLocalCam && !sanitizeHost(ip)) {
      setErr("Enter the camera's IP address, scan its label, or choose the webcam option below.");
      return;
    }
    if (!editing && !useLocalCam && credentialError) {
      setErr(credentialError);
      return;
    }
    setSaving(true); setErr(null); setVerifyMsg(null);
    try {
      const method = editing ? "PATCH" : "POST";
      const url    = editing
        ? `${API_BASE}/api/cameras/${initial!.id}`
        : `${API_BASE}/api/cameras`;
      const rtspForNewCam = combineRtsp();
      const body = editing
        ? {
            name:       name.trim(),
            location,
            gate_label: gateLabel,
            device_id:  deviceId,
            zone_id: zoneId === "" ? null : Number(zoneId),
            rtsp_url:   rtspUrl.trim() || null,
            face_enabled:    faceEnabled,
            fire_enabled:    fireEnabled,
            vehicle_enabled: vehicleEnabled,
            lifter_enabled:  lifterEnabled,
            relay_id:   relayId === "" ? null : relayId,
            auth_mode:  authMode,
          }
        : {
            // name/device_id intentionally omitted, the backend assigns
            // both automatically so a non-technical admin never has to.
            location,
            zone_id: zoneId === "" ? null : Number(zoneId),
            rtsp_url:   rtspForNewCam,
            face_enabled:    faceEnabled,
            fire_enabled:    fireEnabled,
            vehicle_enabled: vehicleEnabled,
            lifter_enabled:  lifterEnabled,
            relay_id:   relayId === "" ? null : relayId,
            auth_mode:  authMode,
          };
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify(body),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${res.status}`);
      }
      const saved = await res.json().catch(() => null);
      onSaved();

      // Prove the combined URL actually opens the camera before declaring
      // victory, a 400 from _normalize_rtsp_url only catches malformed
      // syntax, not wrong credentials/IP/vendor path, and those are exactly
      // what a non-technical installer is most likely to get wrong. Skip for
      // the local webcam and for Edit (which reuses the unchanged flow) , 
      // this check exists for the simplified Add path specifically.
      if (!editing && !useLocalCam && rtspForNewCam && saved?.id != null) {
        setVerifying(true);
        try {
          const r = await fetch(`${API_BASE}/api/cameras/${saved.id}/test`);
          const d = await r.json().catch(() => ({}));
          setVerifyMsg(
            d.success
              ? { ok: true, text: "Camera added and the stream connected successfully." }
              : { ok: false, text: `Camera saved, but it did not connect${d.error ? `: ${d.error}` : ""}. Check the IP, credentials, and camera brand, then use Test Connection on its card.` },
          );
        } catch {
          setVerifyMsg({ ok: false, text: "Camera saved, but the connection check failed to run. Use Test Connection on its card." });
        } finally {
          setVerifying(false);
        }
        return; // leave the dialog open so the result above is visible
      }
      onClose();
    } catch (e) {
      setErr(String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{editing ? "Edit Camera" : "Add Camera"}</DialogTitle>
          <DialogDescription>
            {editing
              ? "Update the camera details."
              : "Point it at your camera and we'll take care of the rest."}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          {/* Scan the label instead of typing the network details by hand */}
          {scanOpen ? (
            <DeviceCodeScanner onDetected={applyScan} onCancel={() => setScanOpen(false)} />
          ) : (
            <Button
              type="button"
              variant="outline"
              className="w-full gap-1.5"
              onClick={() => { setScan(null); setScanFilled([]); setScanOpen(true); }}
            >
              <QrCode size={14} strokeWidth={1.5} />
              Scan device code
            </Button>
          )}

          {scan && <ScanResult scan={scan} filled={scanFilled} onDismiss={() => setScan(null)} />}

          {editing ? (
            <>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">Camera Name *</label>
                <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Main Entrance Camera" />
              </div>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">Location</label>
                <Input value={location} onChange={(e) => setLocation(e.target.value)} placeholder="Building A – Ground Floor" />
              </div>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">Gate / Door Label</label>
                <Input value={gateLabel} onChange={(e) => setGateLabel(e.target.value)} placeholder="Main Entrance" />
              </div>
            </>
          ) : (
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Location <span className="font-normal">(optional)</span></label>
              <Input value={location} onChange={(e) => setLocation(e.target.value)} placeholder="e.g. Front Door" />
            </div>
          )}

          {/* Zone allocation */}
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Zone <span className="font-normal">(controls which employees are authorised here)</span>
            </label>
            {!zonesLoaded ? (
              <div className="flex h-9 items-center"><ZrkLoader size={16} /></div>
            ) : zones.length === 0 ? (
              <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2.5 text-xs text-foreground">
                <p className="flex items-center gap-1.5 font-medium text-warning">
                  <MapPin size={12} strokeWidth={2} /> No zones defined yet
                </p>
                <p className="text-muted mt-1">
                  Add a zone first, then allocate it to this camera.
                </p>
                <Link
                  href="/zones"
                  className="inline-flex items-center gap-1 mt-1.5 text-primary font-medium hover:underline"
                >
                  Go to Zones <ArrowUpRight size={12} />
                </Link>
              </div>
            ) : (
              <select
                value={zoneId}
                onChange={(e) => setZoneId(e.target.value)}
                className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
              >
                <option value="">Unrestricted (all employees)</option>
                {zones.map((z) => (
                  <option key={z.id} value={String(z.id)}>{z.name}</option>
                ))}
              </select>
            )}
          </div>

          {/* What this camera actually runs, five INDEPENDENT toggles, not
              one exclusive mode. Only Face vs Fire is mutually exclusive
              (selecting one turns the other off); Shutter, Vehicle and
              Lifter combine freely with anything. Saves CPU on a camera that
              doesn't need a given capability. */}
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Detection capabilities</label>
            <div className="grid grid-cols-2 gap-1.5">
              {(["face", "fire"] as Capability[]).map((cap) => {
                const { label, Icon } = CAPABILITY_INFO[cap];
                const isActive = cap === "face" ? faceEnabled : fireEnabled;
                return (
                  <button
                    key={cap}
                    type="button"
                    onClick={() => {
                      if (cap === "face") { setFaceEnabled((v) => !v); if (!faceEnabled) setFireEnabled(false); }
                      else { setFireEnabled((v) => !v); if (!fireEnabled) setFaceEnabled(false); }
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                      isActive ? "bg-primary/10 border-primary/30 text-primary" : "bg-card border-border text-muted hover:bg-accent"
                    }`}
                  >
                    <Icon size={13} strokeWidth={2} />
                    {label}
                  </button>
                );
              })}
              <button
                type="button"
                onClick={() => setVehicleEnabled((v) => !v)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                  vehicleEnabled ? "bg-primary/10 border-primary/30 text-primary" : "bg-card border-border text-muted hover:bg-accent"
                }`}
              >
                <Car size={13} strokeWidth={2} />
                {CAPABILITY_INFO.vehicle.label}
              </button>
              <button
                type="button"
                onClick={() => setLifterEnabled((v) => !v)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                  lifterEnabled ? "bg-primary/10 border-primary/30 text-primary" : "bg-card border-border text-muted hover:bg-accent"
                }`}
              >
                <Forklift size={13} strokeWidth={2} />
                {CAPABILITY_INFO.lifter.label}
              </button>
              {editing ? (
                <button
                  type="button"
                  disabled={shutterBusy}
                  onClick={async () => {
                    if (shutterRowCount === 0) return; // nothing to toggle, use the Shutters button on the card
                    setShutterBusy(true);
                    try {
                      const next = !shutterAnyOn;
                      const r = await fetch(`${API_BASE}/api/cameras/${initial!.id}/shutters-enabled`, {
                        method: "PATCH",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ enabled: next }),
                      });
                      if (r.ok) setShutterAnyOn(next);
                    } finally {
                      setShutterBusy(false);
                    }
                  }}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors disabled:opacity-60 ${
                    shutterAnyOn ? "bg-primary/10 border-primary/30 text-primary" : "bg-card border-border text-muted hover:bg-accent"
                  }`}
                >
                  {shutterBusy ? <ZrkLoader size={13} /> : <DoorOpen size={13} strokeWidth={2} />}
                  Shutter
                </button>
              ) : (
                <button
                  type="button"
                  disabled
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-border bg-card text-muted text-xs font-medium opacity-50 cursor-not-allowed"
                  title="Configure after adding the camera"
                >
                  <DoorOpen size={13} strokeWidth={2} />
                  Shutter
                </button>
              )}
            </div>
            <p className="text-xs text-muted mt-1.5">
              {faceEnabled && CAPABILITY_INFO.face.blurb}
              {fireEnabled && CAPABILITY_INFO.fire.blurb}
              {vehicleEnabled && ` ${CAPABILITY_INFO.vehicle.blurb}`}
              {lifterEnabled && ` ${CAPABILITY_INFO.lifter.blurb}`}
              {editing && shutterRowCount === 0 && " No shutter configured yet, use the Shutters button on the camera card."}
              {!faceEnabled && !fireEnabled && !vehicleEnabled && !lifterEnabled && (!editing || shutterRowCount === 0 || !shutterAnyOn) &&
                "No detection runs on this camera, live view only. Saves CPU on a camera that doesn't need inference."}
            </p>
          </div>

          {/* How this camera participates in physical access. ZK / surveillance
              never pulse a relay, they watch for bypass. */}
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Access mode
            </label>
            <select
              value={authMode}
              onChange={(e) => setAuthMode(e.target.value)}
              className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
            >
              <option value="camera_relay">Camera + relay (this camera unlocks the door)</option>
              <option value="zkteco">ZKTeco gate (reader unlocks; camera only watches)</option>
              <option value="surveillance">Surveillance only</option>
            </select>
          </div>

          {/* HW-584 / ESP boards live on /hardware. Assign one here so this
              camera opens that gate. ZK readers fire their own lock. */}
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Relay / gate hardware <span className="font-normal">(which door this camera opens)</span>
            </label>
            {authMode !== "camera_relay" ? (
              <div className="rounded-md border border-border bg-accent/40 px-3 py-2 text-xs text-muted">
                A ZKTeco reader opens the door wired to it. This camera does not pulse a relay.
              </div>
            ) : relays.length === 0 ? (
              <div className="rounded-md border border-border bg-accent/40 px-3 py-2 text-xs text-muted">
                No relay boards yet, this camera will use the site&apos;s default door.
                Add a board on the <Link href="/hardware" className="text-primary font-medium hover:underline">Hardware</Link> page, then assign it here.
              </div>
            ) : (
              <select
                value={relayId}
                onChange={(e) => setRelayId(e.target.value ? Number(e.target.value) : "")}
                className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
              >
                <option value="">Default door (no specific hardware assigned)</option>
                {relays.map((r) => (
                  <option key={r.id} value={r.id}>{r.name}: {r.backend.toUpperCase()} {r.host}</option>
                ))}
              </select>
            )}
          </div>

          {/* Detection area (ROI), confines face/fire/vehicle detection to
              part of the frame, mirroring the Shutter region idea. Needs a
              live device_id/stream, so, like Shutter, only available once
              the camera exists. */}
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Detection area <span className="font-normal">(restrict where detection runs on this camera)</span>
            </label>
            {editing ? (
              <Button type="button" variant="outline" size="sm" className="gap-1.5" onClick={() => setRoiOpen(true)}>
                <MapPin size={13} strokeWidth={1.5} />
                {detectionRoi.length >= 3 ? "Edit detection area" : "Set detection area (currently: whole frame)"}
              </Button>
            ) : (
              <p className="text-xs text-muted">Configure after adding the camera.</p>
            )}
          </div>

          {editing ? (
            <>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">Device ID</label>
                <Input value={deviceId} onChange={(e) => setDeviceId(e.target.value)} placeholder="CAM-02 or A4:CF:12:83:5E:2A" className="font-mono" />
              </div>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">RTSP Stream URL (optional)</label>
                <Input
                  value={rtspUrl}
                  onChange={(e) => setRtspUrl(e.target.value)}
                  placeholder="rtsp://username:password@192.168.1.x:554/stream1"
                  className="font-mono text-xs"
                />
                <p className="text-xs text-muted mt-1">
                  Leave blank to use the local webcam. A saved password is not shown.
                  Leave it out of the URL to keep it. Type a new password in the URL
                  only when you want to replace it. Type it exactly, including any @
                  or :, do not percent-encode it.
                </p>
              </div>
            </>
          ) : (
            <>
              {/* Find on network, a SADP-style device picker */}
              <div className="rounded-md border border-border overflow-hidden">
                <button
                  type="button"
                  onClick={() => setNetOpen((v) => !v)}
                  className="w-full flex items-center justify-between gap-2 px-3 py-2 text-xs font-medium text-foreground bg-accent/60 hover:bg-accent transition-colors"
                >
                  <span className="flex items-center gap-1.5"><Radar size={13} strokeWidth={1.5} /> Find camera on network</span>
                  <span className="text-muted font-normal">{netOpen ? "Hide" : "Show"}</span>
                </button>
                {netOpen && (
                  <div className="p-3 space-y-2 text-xs">
                    <div className="flex gap-1.5">
                      <Input
                        value={netSubnet}
                        onChange={(e) => setNetSubnet(e.target.value)}
                        placeholder="Auto-detect (e.g. 192.168.1.0/24)"
                        className="font-mono text-xs h-8"
                      />
                      <Button type="button" size="sm" variant="outline" className="gap-1.5 shrink-0" onClick={scanNetwork} disabled={netScanning}>
                        {netScanning ? <ZrkLoader size={12} /> : <Radar size={12} />}
                        Scan
                      </Button>
                    </div>
                    {netError && (
                      <p className="text-warning flex items-start gap-1.5"><AlertTriangle size={12} className="mt-px shrink-0" /> {netError}</p>
                    )}
                    {netScanning && <p className="text-muted">Scanning… this takes a couple of seconds.</p>}
                    {!netScanning && netTried && netDevices.length === 0 && !netError && (
                      <p className="text-muted">
                        No devices found. If this server runs in Docker, network scanning
                        needs LAN access (host networking), enter the IP manually instead.
                      </p>
                    )}
                    {netDevices.length > 0 && (
                      <div className="space-y-1 max-h-40 overflow-y-auto">
                        {netDevices.map((d) => (
                          <button
                            key={d.ip}
                            type="button"
                            onClick={() => pickNetDevice(d)}
                            className={cameraCardBtnCls(ip === d.ip)}
                          >
                            <span className="font-mono">{d.ip}</span>
                            <span className="flex items-center gap-1 text-[10px]">
                              {d.already_added && <span className="px-1.5 py-0.5 rounded bg-accent text-muted">Added</span>}
                              {d.rtsp_open && <span className="px-1.5 py-0.5 rounded bg-success/15 text-success">RTSP</span>}
                              {d.http_open && <span className="px-1.5 py-0.5 rounded bg-primary/10 text-primary">HTTP</span>}
                            </span>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <label className="flex items-center gap-2 px-1 text-xs text-foreground cursor-pointer">
                <input
                  type="checkbox"
                  checked={useLocalCam}
                  onChange={(e) => setUseLocalCam(e.target.checked)}
                  className="accent-primary w-3.5 h-3.5"
                />
                No network camera, use this computer&apos;s webcam instead
              </label>

              {!useLocalCam && (
                <>
                  <div>
                    <label className="block text-xs font-medium text-muted mb-1.5">Camera IP address *</label>
                    <Input value={ip} onChange={(e) => setIp(e.target.value)} placeholder="192.168.1.64" className="font-mono" />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="block text-xs font-medium text-muted mb-1.5">Username</label>
                      <Input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="admin" />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-muted mb-1.5">Password</label>
                      <div className="relative">
                        <Input
                          type={showPass ? "text" : "password"}
                          value={password}
                          onChange={(e) => setPassword(e.target.value)}
                          placeholder="••••••••"
                          className="pr-8"
                        />
                        <button
                          type="button"
                          onClick={() => setShowPass((v) => !v)}
                          className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
                          tabIndex={-1}
                        >
                          {showPass ? <EyeOff size={13} /> : <Eye size={13} />}
                        </button>
                      </div>
                    </div>
                  </div>
                  {credentialError && (
                    <p className="text-xs text-warning flex items-start gap-1.5">
                      <AlertTriangle size={12} strokeWidth={2} className="mt-px shrink-0" /> {credentialError}
                    </p>
                  )}
                  <div>
                    <label className="block text-xs font-medium text-muted mb-1.5">Camera brand</label>
                    <select
                      value={vendor}
                      onChange={(e) => setVendor(e.target.value as VendorPreset)}
                      className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
                    >
                      <option value="auto">Not sure / other</option>
                      <option value="hikvision">Hikvision</option>
                      <option value="dahua">Dahua</option>
                      <option value="custom">Custom stream path…</option>
                    </select>
                    {vendor === "custom" && (
                      <Input
                        className="mt-1.5 font-mono text-xs"
                        value={customPath}
                        onChange={(e) => setCustomPath(e.target.value)}
                        placeholder="/Streaming/Channels/101"
                      />
                    )}
                    <p className="text-xs text-muted mt-1">
                      Not sure which brand? Leave &quot;Not sure / other&quot;, use Test
                      below to confirm the username and password before adding.
                    </p>
                  </div>
                  <details className="text-xs">
                    <summary className="cursor-pointer text-muted hover:text-foreground select-none">Advanced (port)</summary>
                    <div className="mt-1.5">
                      <Input value={port} onChange={(e) => setPort(e.target.value)} placeholder="554" className="font-mono w-24" />
                    </div>
                  </details>

                  {/* Exactly what will be sent, proof the fields above really
                      do combine into one working stream URL. */}
                  {rtspPreview && (
                    <div className="rounded-md border border-border bg-accent/30 px-2.5 py-2">
                      <p className="text-[10px] font-medium text-muted uppercase tracking-wide mb-0.5">
                        Combined stream URL
                      </p>
                      <p className="font-mono text-[11px] text-foreground break-all">{rtspPreview}</p>
                    </div>
                  )}
                </>
              )}
            </>
          )}

          <div className="space-y-2">
            <Button
              type="button"
              variant="outline"
              className={`w-full gap-1.5 ${
                preTest === "ok" ? "border-success/40 text-success" :
                preTest === "fail" ? "border-destructive/40 text-destructive" : ""
              }`}
              disabled={saving || verifying || preTest === "testing"}
              onClick={testCredentials}
            >
              {preTest === "testing" && <ZrkLoader size={14} />}
              {preTest === "ok" && <CheckCircle size={14} />}
              {preTest === "fail" && <XCircle size={14} />}
              {(preTest === "idle") && <Wifi size={14} strokeWidth={1.5} />}
              {preTest === "testing" ? "Testing connection…" :
               preTest === "ok" ? "Connected" :
               preTest === "fail" ? "Test again" :
               "Test connection"}
            </Button>
            {preTestMsg && (
              <div className={`rounded-md border px-3 py-2.5 text-xs flex items-start gap-1.5 ${
                preTest === "ok"
                  ? "border-success/30 bg-success/5 text-success"
                  : "border-warning/30 bg-warning/5 text-foreground"
              }`}>
                {preTest === "ok"
                  ? <CheckCircle size={13} className="mt-px shrink-0" />
                  : <AlertTriangle size={13} className="mt-px shrink-0 text-warning" />}
                <span>{preTestMsg}</span>
              </div>
            )}
          </div>

          {err && (
            <p className="text-xs text-destructive flex items-center gap-1.5">
              <XCircle size={13} /> {err}
            </p>
          )}

          {verifying && (
            <p className="text-xs text-muted flex items-center gap-1.5">
              <ZrkLoader size={13} /> Camera saved, checking that it actually connects…
            </p>
          )}

          {verifyMsg && (
            <div className={`rounded-md border px-3 py-2.5 text-xs flex items-start gap-1.5 ${
              verifyMsg.ok
                ? "border-success/30 bg-success/5 text-success"
                : "border-warning/30 bg-warning/5 text-warning"
            }`}>
              {verifyMsg.ok ? <CheckCircle size={13} className="mt-px shrink-0" /> : <AlertTriangle size={13} className="mt-px shrink-0" />}
              <span className={verifyMsg.ok ? "" : "text-foreground"}>{verifyMsg.text}</span>
            </div>
          )}

          <div className="flex gap-2 pt-1">
            {verifyMsg ? (
              <Button className="flex-1" onClick={onClose}>
                <CheckCircle size={14} /> Done
              </Button>
            ) : (
              <>
                <Button variant="outline" className="flex-1" onClick={onClose} disabled={saving || verifying}>Cancel</Button>
                <Button className="flex-1" onClick={save} disabled={saving || verifying}>
                  {saving || verifying
                    ? <><ZrkLoader size={16} onPrimary /> {verifying ? "Connecting…" : "Saving…"}</>
                    : <><CheckCircle size={14} /> {editing ? "Save Changes" : "Add Camera"}</>
                  }
                </Button>
              </>
            )}
          </div>
        </div>
      </DialogContent>

      {editing && initial && (
        <DetectionRoiDialog
          open={roiOpen}
          onClose={() => setRoiOpen(false)}
          cameraId={initial.id}
          deviceId={initial.device_id}
          initialRoi={detectionRoi}
          onSaved={(roi) => setDetectionRoi(roi)}
        />
      )}
    </Dialog>
  );
}

function cameraCardBtnCls(active: boolean): string {
  return [
    "w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-md border transition-colors",
    active
      ? "bg-primary/10 border-primary/30 text-primary font-medium"
      : "bg-card border-border text-foreground hover:bg-accent",
  ].join(" ");
}

/* ── Camera Card ───────────────────────────────────────────────────────── */

type TestState = "idle" | "testing" | "success" | "error";

interface CardProps {
  cam:      CamRow;
  onEdit:   (c: CamRow) => void;
  onDelete: (id: number) => void;
  onToggleActive: (c: CamRow) => void;
  deleting: boolean;
  togglingActive: boolean;
}

function CameraCard({ cam, onEdit, onDelete, onToggleActive, deleting, togglingActive }: CardProps) {
  const [testState, setTestState] = useState<TestState>("idle");
  const [testMsg,   setTestMsg]   = useState<string>("");
  const [confirmDel, setConfirmDel] = useState(false);
  const [shuttersOpen, setShuttersOpen] = useState(false);

  async function testConnection() {
    setTestState("testing");
    setTestMsg("");
    try {
      const res  = await fetch(`${API_BASE}/api/cameras/${cam.id}/test`);
      const data = await res.json();
      setTestState(data.success ? "success" : "error");
      if (!data.success && data.error) setTestMsg(data.error);
    } catch {
      setTestState("error");
      setTestMsg("Network error");
    }
    setTimeout(() => setTestState("idle"), 3000);
  }

  const rtsp = stripRtspPassword(cam.rtsp_url?.trim() || "");
  const rtspShort = rtsp.length > 28 ? rtsp.slice(0, 28) + "…" : rtsp;

  const testBtnCls =
    testState === "success" ? "border-success/40 text-success bg-success/5" :
    testState === "error"   ? "border-destructive/40 text-destructive bg-destructive/5" :
    "border-border text-muted hover:text-foreground hover:bg-accent";

  return (
    <div className={`bg-card rounded-lg border border-border shadow-card overflow-hidden ${
      cam.active ? "" : "opacity-60"
    }`}>
      {/* Thumbnail */}
      <div className="relative h-40 bg-gray-900 flex items-center justify-center overflow-hidden">
        {!cam.active ? (
          // No worker runs for an inactive camera at all (see CLAUDE.md
          // "Camera active/inactive"), polling LiveFeed here would just
          // hit an empty /video/frame forever, so don't even try.
          <div className="flex flex-col items-center gap-2 text-gray-600">
            <PowerOff size={28} strokeWidth={1} />
            <span className="text-xs">Inactive</span>
          </div>
        ) : cam.status === "online" ? (
          /* Small preview tile, 8 fps is plenty and keeps N cameras cheap. */
          <LiveFeed
            deviceId={cam.device_id}
            alt={cam.name}
            maxFps={8}
            className="w-full h-full object-cover"
          />
        ) : (
          <div className="flex flex-col items-center gap-2 text-gray-600">
            <CameraOff size={28} strokeWidth={1} />
            <span className="text-xs">Offline</span>
          </div>
        )}

        {/* Status pill */}
        <div className="absolute top-2 right-2">
          <span className={`inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full font-medium ${
            !cam.active ? "bg-muted/90 text-white" :
            cam.status === "online" ? "bg-success/90 text-white" : "bg-destructive/90 text-white"
          }`}>
            {!cam.active
              ? "INACTIVE"
              : cam.status === "online"
                ? <><span className="dot-live w-1.5 h-1.5" style={{ background: "white" }} /> LIVE</>
                : "OFFLINE"}
          </span>
        </div>

        {/* Device ID chip */}
        {cam.device_id && (
          <div className="absolute top-2 left-2">
            <span className="bg-black/60 text-white text-[10px] px-1.5 py-0.5 rounded font-mono">
              {cam.device_id}
            </span>
          </div>
        )}
      </div>

      {/* Capability badges, what this camera is actually spending CPU on,
          at a glance, without opening Edit. Several can be active together
          now (only face/fire are ever mutually exclusive). */}
      {(() => {
        const active: Capability[] = [
          ...(cam.face_enabled ? (["face"] as Capability[]) : []),
          ...(cam.fire_enabled ? (["fire"] as Capability[]) : []),
          ...(cam.vehicle_enabled ? (["vehicle"] as Capability[]) : []),
          ...(cam.lifter_enabled ? (["lifter"] as Capability[]) : []),
        ];
        if (active.length === 0) {
          return (
            <div className="flex items-center gap-1.5 px-4 py-1.5 text-[11px] font-medium border-b border-border bg-accent text-muted">
              No detection, live view only
            </div>
          );
        }
        return (
          <div className="flex items-center gap-1.5 px-4 py-1.5 border-b border-border bg-accent/40 flex-wrap">
            {active.map((cap) => {
              const { label, Icon } = CAPABILITY_INFO[cap];
              return (
                <span
                  key={cap}
                  className={`inline-flex items-center gap-1 text-[11px] font-medium px-1.5 py-0.5 rounded ${
                    cap === "fire" ? "bg-warning/10 text-warning" : "bg-primary/10 text-primary"
                  }`}
                >
                  <Icon size={11} strokeWidth={2} />
                  {label}
                </span>
              );
            })}
          </div>
        );
      })()}

      {/* Info */}
      <div className="p-4">
        <div className="flex items-start justify-between mb-2">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground truncate">{cam.name}</p>
            <p className="text-xs text-muted truncate">{cam.location || "-"}</p>
          </div>
          <div className="flex items-center gap-1 shrink-0 ml-2">
            <button
              onClick={() => onToggleActive(cam)}
              disabled={togglingActive}
              className={`p-1.5 rounded-md transition-colors disabled:opacity-50 ${
                cam.active
                  ? "text-muted hover:text-foreground hover:bg-accent"
                  : "text-muted hover:text-success hover:bg-success/10"
              }`}
              title={cam.active ? "Deactivate, stop this camera's worker entirely" : "Activate, start watching this camera again"}
            >
              {togglingActive
                ? <ZrkLoader size={14} />
                : cam.active
                  ? <Power size={13} strokeWidth={1.5} />
                  : <PowerOff size={13} strokeWidth={1.5} />}
            </button>
            <button
              onClick={() => onEdit(cam)}
              className="p-1.5 rounded-md text-muted hover:text-foreground hover:bg-accent transition-colors"
              title="Edit"
            >
              <Pencil size={13} strokeWidth={1.5} />
            </button>
            <button
              onClick={() => {
                if (confirmDel) { onDelete(cam.id); setConfirmDel(false); }
                else { setConfirmDel(true); setTimeout(() => setConfirmDel(false), 3000); }
              }}
              disabled={deleting}
              className={`p-1.5 rounded-md transition-colors disabled:opacity-50 ${
                confirmDel
                  ? "text-white bg-destructive hover:bg-destructive/90"
                  : "text-muted hover:text-destructive hover:bg-destructive/10"
              }`}
              title={confirmDel ? "Click again to confirm" : "Remove"}
            >
              {deleting
                ? <ZrkLoader size={14} />
                : <Trash2 size={13} strokeWidth={1.5} />}
            </button>
          </div>
        </div>

        {/* Info grid */}
        <div className="grid grid-cols-2 gap-2 mt-3 pt-3 border-t border-border text-xs">
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Gate</p>
            <p className="font-medium text-foreground mt-0.5 truncate">{cam.gate_label}</p>
          </div>
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Access</p>
            <p className="font-medium text-foreground mt-0.5 truncate">
              {cam.auth_mode === "zkteco" ? "ZKTeco gate" : cam.auth_mode === "surveillance" ? "Surveillance" : "Camera + relay"}
            </p>
          </div>
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Zone</p>
            <p className="font-medium text-foreground mt-0.5 truncate flex items-center gap-1">
              {cam.zone_name ? (
                <><MapPin size={10} strokeWidth={1.5} className="text-primary shrink-0" />{cam.zone_name}</>
              ) : (
                <span className="text-muted italic">Unrestricted</span>
              )}
            </p>
          </div>
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Last Seen</p>
            <p className="font-mono text-foreground mt-0.5">
              {cam.last_seen
                ? new Date(cam.last_seen + "Z").toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" })
                : "-"}
            </p>
          </div>
          <div className="col-span-2">
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Stream Source</p>
            {rtsp ? (
              <p className="font-mono text-xs text-foreground mt-0.5 truncate" title={rtsp}>
                {rtspShort}
              </p>
            ) : (
              <p className="text-xs text-muted italic mt-0.5">Local USB · index 0</p>
            )}
          </div>
        </div>

        {/* Test connection button */}
        <button
          onClick={testConnection}
          disabled={testState === "testing"}
          title={testMsg || undefined}
          className={`mt-3 w-full flex items-center justify-center gap-1.5 py-1.5 rounded-md border text-xs transition-colors disabled:opacity-70 ${testBtnCls}`}
        >
          {testState === "testing" && <><ZrkLoader size={12} /> Testing…</>}
          {testState === "success" && <><CheckCircle size={12} strokeWidth={1.5} /> Stream reachable</>}
          {testState === "error"   && <><XCircle size={12} strokeWidth={1.5} /> Cannot connect</>}
          {testState === "idle"    && <><Wifi size={12} strokeWidth={1.5} /> Test Connection</>}
        </button>

        {/* Shutters live on the camera card because defining one needs THIS
            camera's live view to drag a region over, it is not site-wide
            configuration, so it does not belong in Settings. */}
        <button
          onClick={() => setShuttersOpen(true)}
          className="mt-2 w-full flex items-center justify-center gap-1.5 py-1.5 rounded-md border
                     border-border bg-card text-foreground hover:bg-accent text-xs transition-colors"
        >
          <DoorOpen size={12} strokeWidth={1.5} /> Shutters
        </button>
      </div>

      <ShuttersDialog
        open={shuttersOpen}
        onClose={() => setShuttersOpen(false)}
        cameraId={cam.id}
        cameraName={cam.name}
        deviceId={cam.device_id || `CAM-${cam.id}`}
      />
    </div>
  );
}

/* ── Page ──────────────────────────────────────────────────────────────── */

export default function CamerasPage() {
  const { query: search } = usePageSearch();
  const [cameras,  setCameras]  = useState<CamRow[]>([]);
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing,  setEditing]  = useState<CamRow | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [togglingActive, setTogglingActive] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      const res  = await fetch(`${API_BASE}/api/cameras`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setCameras(data.cameras ?? []);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function toggleActive(cam: CamRow) {
    setTogglingActive(cam.id);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/cameras/${cam.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ active: !cam.active }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setError(d.detail || "Could not update camera.");
        return;
      }
      await load();
    } catch {
      setError("Network error while updating camera.");
    } finally {
      setTogglingActive(null);
    }
  }

  async function deleteCamera(id: number) {
    setDeleting(id);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/cameras/${id}`, { method: "DELETE" });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setError(d.detail || "Could not delete camera.");
        return;
      }
      await load();
    } catch {
      setError("Network error while deleting camera.");
    } finally {
      setDeleting(null);
    }
  }

  const filtered = cameras.filter((c) => {
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      c.name.toLowerCase().includes(q)
      || c.location.toLowerCase().includes(q)
      || c.gate_label.toLowerCase().includes(q)
      || c.zone_name.toLowerCase().includes(q)
      || c.device_id.toLowerCase().includes(q)
    );
  });

  // Status only means something for a camera with a running worker, an
  // inactive camera's `status` column is just whatever it was the moment it
  // was deactivated, so counting it as "offline" would be misleading.
  const online   = cameras.filter((c) => c.active && c.status === "online").length;
  const offline  = cameras.filter((c) => c.active && c.status === "offline").length;
  const inactive = cameras.filter((c) => !c.active).length;

  return (
    <div className="page-shell">
      {/* Header */}
      <div className="page-header">
        <div>
          <h1 className="page-title">Cameras</h1>
          <p className="page-subtitle">
            {loading ? "Loading…" : (
              <>
                <span className="text-success font-medium">{online} online</span>
                {offline > 0 && <> · <span className="text-destructive font-medium">{offline} offline</span></>}
                {inactive > 0 && <> · <span className="text-muted font-medium">{inactive} inactive</span></>}
                {" "},  {cameras.length} registered
              </>
            )}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
            <RefreshCw size={13} strokeWidth={1.5} />
            Refresh
          </Button>
          <Button size="sm" onClick={() => { setEditing(null); setFormOpen(true); }} className="gap-1.5">
            <Plus size={14} strokeWidth={1.5} />
            Add Camera
          </Button>
        </div>
      </div>

      {!loading && (
        <ListToolbar placeholder="Search cameras by name, location, gate, or zone…" />
      )}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      {/* Camera grid */}
      {loading ? (
        <PageLoading />
      ) : cameras.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <Camera size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          <p className="text-sm font-semibold text-foreground">No cameras registered</p>
          <p className="text-xs text-muted mt-1">Click &quot;Add Camera&quot; to register your first device.</p>
        </div>
      ) : filtered.length === 0 ? (
        <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
          <p className="text-sm text-muted">No cameras match &ldquo;{search}&rdquo;.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((cam) => (
            <CameraCard
              key={cam.id}
              cam={cam}
              onEdit={(c) => { setEditing(c); setFormOpen(true); }}
              onDelete={deleteCamera}
              onToggleActive={toggleActive}
              deleting={deleting === cam.id}
              togglingActive={togglingActive === cam.id}
            />
          ))}
        </div>
      )}

      <CameraFormDialog
        open={formOpen}
        onClose={() => setFormOpen(false)}
        onSaved={load}
        initial={editing}
      />
    </div>
  );
}
