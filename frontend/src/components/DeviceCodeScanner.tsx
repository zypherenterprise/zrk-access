"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useRef, useState } from "react";
import { QrCode, XCircle, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { IScannerControls } from "@zxing/browser";

/**
 * Reads the QR / barcode printed on a camera's label, live, through the
 * machine's camera, decoded entirely in JavaScript.
 *
 * The browser's native `BarcodeDetector` looked tempting (zero bundle cost)
 * but it is NOT implemented on Windows or Linux Chrome/Edge, only macOS,
 * ChromeOS and Android ship the underlying platform detector, so on the
 * Windows box this actually runs on it silently did nothing. `@zxing/browser`
 * decodes frames itself via canvas + `getUserMedia`, so it works identically
 * on every desktop OS and every Chromium/Firefox browser.
 *
 * This is deliberately the *only* input path (no photo upload, no typed
 * code), scanning is meant to be a one-glance action: open the panel, hold
 * the label up, done.
 */

type ScanState = "starting" | "scanning" | "error";

const DEVICE_KEY = "vision.scan.cameraId";

/**
 * Virtual webcams are usually enumerated first and, with nothing attached,
 * emit a placeholder frame. DroidCam's "Start DroidCam" splash, OBS's black
 * frame, which is indistinguishable from a broken scanner. Skip them when
 * choosing the default so the real camera wins; the operator can still pick
 * one explicitly from the dropdown.
 */
const VIRTUAL_CAM_RE = /droidcam|\bobs\b|manycam|snap ?camera|xsplit|epoccam|iriun|virtual|vcam|screen capture|\bndi\b/i;

function pickDefaultDevice(devices: MediaDeviceInfo[]): string | undefined {
  if (devices.length === 0) return undefined;
  let remembered: string | null = null;
  try { remembered = window.localStorage.getItem(DEVICE_KEY); } catch { /* private mode */ }
  if (remembered && devices.some((d) => d.deviceId === remembered)) return remembered;
  const real = devices.find((d) => !VIRTUAL_CAM_RE.test(d.label));
  return (real ?? devices[0]).deviceId;
}

function rememberDevice(deviceId: string) {
  try { window.localStorage.setItem(DEVICE_KEY, deviceId); } catch { /* private mode */ }
}

interface DeviceCodeScannerProps {
  /** Called once with the raw decoded string; parsing happens in the caller. */
  onDetected: (raw: string) => void;
  onCancel: () => void;
  /** Panel heading. Camera add and SpeedFace add share this component. */
  title?: string;
  hint?: string;
}

export function DeviceCodeScanner({
  onDetected, onCancel,
  title = "Scan device code",
  hint = "Hold the label steady inside the frame, filling as much of it as possible. It captures automatically the moment it reads a code.",
}: DeviceCodeScannerProps) {
  const videoRef    = useRef<HTMLVideoElement>(null);
  const controlsRef = useRef<IScannerControls | null>(null);
  const detectedRef = useRef(false);
  const mountedRef  = useRef(true);
  /**
   * Start-up is a chain of awaits (dynamic import, permission, enumerate,
   * open device). Anything that supersedes it, a camera switch, React's
   * dev-mode double mount, unmounting, bumps this, and the stale run bails
   * at its next checkpoint. Without it two decoders end up fighting over one
   * <video>, which surfaces as "play() was interrupted by a new load request".
   */
  const runRef = useRef(0);

  const [state,   setState]   = useState<ScanState>("starting");
  const [error,   setError]   = useState<string | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState<string | undefined>(undefined);

  const activeLabel = devices.find((d) => d.deviceId === deviceId)?.label ?? "";
  const isVirtual   = !!activeLabel && VIRTUAL_CAM_RE.test(activeLabel);

  const stop = useCallback(() => {
    controlsRef.current?.stop();
    controlsRef.current = null;
  }, []);

  const describeFailure = (e: unknown): string => {
    const name = (e as DOMException)?.name;
    if (name === "NotAllowedError")
      return "Camera permission was denied. Allow camera access for this site in the browser's address-bar settings, then try again.";
    if (name === "NotFoundError")
      return "No camera was found on this machine.";
    if (name === "NotReadableError")
      return "That camera is already in use by another app or browser tab. Close it, or pick a different camera below.";
    return "Could not start the camera.";
  };

  const start = useCallback(async (requested?: string) => {
    stop();
    const run = ++runRef.current;
    const live = () => mountedRef.current && runRef.current === run;
    detectedRef.current = false;
    setState("starting");
    setError(null);
    try {
      // Both packages are code-split out of the main bundle, most sessions
      // never open this dialog, let alone use it.
      const [zxBrowser, zxLibrary] = await Promise.all([
        import("@zxing/browser"),
        import("@zxing/library"),
      ]);
      if (!live()) return;
      const { BrowserMultiFormatReader, BrowserCodeReader } = zxBrowser;
      const { BarcodeFormat, DecodeHintType } = zxLibrary;

      // Device labels stay blank until camera permission has been granted at
      // least once, so take permission first, then enumerate, then choose.
      let chosen = requested;
      if (!chosen) {
        const probe = await navigator.mediaDevices.getUserMedia({ video: true });
        probe.getTracks().forEach((t) => t.stop());
        if (!live()) return;
        const cams = await BrowserCodeReader.listVideoInputDevices();
        if (!live()) return;
        setDevices(cams);
        chosen = pickDefaultDevice(cams);
      }
      setDeviceId(chosen);
      if (chosen) rememberDevice(chosen);

      // Restrict to the symbologies camera labels actually use. Cuts wasted
      // per-frame decode attempts and avoids a stray 1-D misread on formats
      // (e.g. UPC) that never appear on this kind of label.
      const hints = new Map();
      hints.set(DecodeHintType.POSSIBLE_FORMATS, [
        BarcodeFormat.QR_CODE, BarcodeFormat.DATA_MATRIX, BarcodeFormat.AZTEC, BarcodeFormat.PDF_417,
        BarcodeFormat.CODE_128, BarcodeFormat.CODE_39, BarcodeFormat.CODE_93, BarcodeFormat.ITF,
        BarcodeFormat.CODABAR, BarcodeFormat.EAN_13,
      ]);

      const reader = new BrowserMultiFormatReader(hints, { delayBetweenScanAttempts: 150 });
      const video = videoRef.current;
      if (!video || !live()) return;

      const controls = await reader.decodeFromVideoDevice(chosen, video, (result) => {
        if (!result || detectedRef.current || runRef.current !== run) return;
        detectedRef.current = true;
        controlsRef.current?.stop();
        controlsRef.current = null;
        onDetected(result.getText().trim());
      });
      if (!live()) { controls.stop(); return; }
      controlsRef.current = controls;
      setState("scanning");

      // Permission is definitely granted by now, so labels are readable even
      // when this run started from a remembered id and skipped enumeration.
      BrowserCodeReader.listVideoInputDevices()
        .then((cams) => { if (live()) setDevices(cams); })
        .catch(() => {});
    } catch (e) {
      if (!live()) return;
      setError(describeFailure(e));
      setState("error");
    }
  }, [onDetected, stop]);

  useEffect(() => {
    mountedRef.current = true;
    start();
    return () => {
      mountedRef.current = false;
      runRef.current++;
      stop();
    };
    // Only ever run once per mount, this panel is unmounted and remounted
    // each time it's opened, which is exactly when it should (re)start.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="rounded-md border border-border bg-accent/40 p-3 space-y-2.5">
      <div className="flex items-center gap-2">
        <QrCode size={14} className="text-primary shrink-0" />
        <p className="text-xs font-semibold text-foreground flex-1">{title}</p>
        <button
          type="button"
          onClick={() => { stop(); onCancel(); }}
          className="text-xs text-muted hover:text-foreground"
        >
          Cancel
        </button>
      </div>

      <div className="relative rounded-md overflow-hidden bg-black aspect-[4/3]">
        <video ref={videoRef} muted playsInline className="w-full h-full object-cover" />

        {state !== "error" && (
          <>
            {/* Framing guide */}
            <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
              <div className="w-1/2 aspect-square border-2 border-white/80 rounded-lg shadow-[0_0_0_9999px_rgba(0,0,0,0.3)]" />
            </div>
            <span className="absolute bottom-2 left-2 inline-flex items-center gap-1.5 rounded bg-black/70 px-2 py-0.5 text-[10px] text-white">
              <ZrkLoader size={10} />
              {state === "starting" ? "Starting camera…" : "Scanning…"}
            </span>
          </>
        )}

        {state === "error" && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center bg-black/85">
            <XCircle size={20} className="text-destructive shrink-0" />
            <p className="text-xs text-white/90">{error}</p>
          </div>
        )}
      </div>

      {/* Camera picker, virtual webcams (DroidCam, OBS) show a placeholder
          frame when idle, so switching source has to be one click away. With
          only one camera the name is still shown, because "which camera am I
          looking through" is the first question a blank preview raises. */}
      {devices.length > 1 ? (
        <select
          value={deviceId ?? ""}
          onChange={(e) => { setDeviceId(e.target.value); start(e.target.value); }}
          className="w-full h-8 rounded-md border border-border bg-card px-2 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
          aria-label="Camera source"
        >
          {devices.map((d, i) => (
            <option key={d.deviceId} value={d.deviceId}>
              {d.label || `Camera ${i + 1}`}
            </option>
          ))}
        </select>
      ) : activeLabel ? (
        <p className="text-[11px] text-muted truncate">Using: {activeLabel}</p>
      ) : null}

      {isVirtual && state !== "error" && (
        <p className="text-[11px] text-warning">
          {activeLabel} is a virtual camera, it shows a placeholder image until its
          companion app is running.
          {devices.length > 1 ? " Pick a real camera above." : " Start it, or plug in a webcam."}
        </p>
      )}

      {state === "error" ? (
        <Button type="button" variant="outline" size="sm" className="w-full gap-1.5" onClick={() => start(deviceId)}>
          <RefreshCw size={13} strokeWidth={1.5} />
          Try again
        </Button>
      ) : (
        <p className="text-[11px] text-muted">{hint}</p>
      )}
    </div>
  );
}
