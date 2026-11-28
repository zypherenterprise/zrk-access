"use client";

/**
 * Client-paced live camera view.
 *
 * Instead of holding a continuous MJPEG multipart stream open, this fetches
 * one JPEG frame at a time from /video/frame/{deviceId} and only requests the
 * NEXT frame after the previous one has rendered. That makes display lag
 * physically impossible to accumulate:
 *
 *  - MJPEG stream: the server pushes frames as fast as it encodes them. Any
 *    intermediary that buffers (the Next.js rewrite proxy, socket buffers on
 *    a congested link, a slow client) queues those frames, and the viewer
 *    drifts seconds → minutes behind real time while access logs stay
 *    current (the recognition path reads live frames directly).
 *  - Chained frames: the client's own consumption paces the flow. A slow
 *    link degrades to a lower frame rate, never to a growing delay, every
 *    frame shown is the newest one the backend has.
 *
 * `view="live"` is the kiosk. It tells the backend to encode this camera at
 * STREAM_LIVE_* (full capture width, higher fps/quality) instead of the
 * dashboard preview rate. Dashboard tiles must omit it, or every camera
 * card would pay the kiosk bill.
 *
 * Duplicate frames are skipped: the backend returns 204 when the ETag still
 * matches, and holds briefly for a newer JPEG so we do not download the
 * same bytes twice.
 */

import { useEffect, useRef } from "react";
import { STREAM_BASE } from "@/lib/api";

interface LiveFeedProps {
  deviceId: string;
  className?: string;
  alt?: string;
  /**
   * Upper bound on request rate; actual fps also limited by the link.
   *
   * This is the real pacer, not STREAM_TARGET_FPS: because the client only asks
   * for the next frame after the previous one rendered, raising the backend's
   * encode rate above this does nothing except burn encodes nobody fetches.
   * Keep the two roughly in step, live default tracks STREAM_LIVE_FPS.
   */
  maxFps?: number;
  /** `live` lifts encode size/fps on the backend. Default is dashboard preview. */
  view?: "live" | "preview";
  /** Called once after several consecutive frame failures (feed lost). */
  onError?: () => void;
}

const FAILURES_BEFORE_ERROR = 5;

export function LiveFeed({
  deviceId,
  className,
  alt = "Live camera feed",
  maxFps,
  view = "preview",
  onError,
}: LiveFeedProps) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  const fps = maxFps ?? (view === "live" ? 25 : 12);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let prevUrl: string | null = null;
    let etag: string | null = null;
    let failures = 0;
    const minIntervalMs = 1000 / Math.max(1, fps);
    const qs = view === "live" ? "?view=live" : "";

    const tick = async () => {
      if (!alive) return;
      const started = performance.now();
      try {
        const headers: Record<string, string> = {};
        if (etag) headers["If-None-Match"] = etag;
        const res = await fetch(`${STREAM_BASE}/video/frame/${deviceId}${qs}`, {
          cache: "no-store",
          credentials: "include",
          headers,
        });
        if (res.status === 204 || res.status === 304) {
          failures = 0;
        } else {
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const blob = await res.blob();
          if (!alive) return;
          const url = URL.createObjectURL(blob);
          const img = imgRef.current;
          if (img) {
            img.src = url;
            // Wait for decode so pacing reflects true render time; ignore
            // decode errors (a torn frame just gets replaced by the next).
            try { await img.decode(); } catch {}
          }
          if (prevUrl) URL.revokeObjectURL(prevUrl);
          prevUrl = url;
          etag = res.headers.get("ETag");
          failures = 0;
        }
      } catch {
        failures += 1;
        etag = null;
        if (failures === FAILURES_BEFORE_ERROR) onErrorRef.current?.();
      }
      if (!alive) return;
      const elapsed = performance.now() - started;
      const wait = failures > 0
        ? Math.min(3000, 500 * failures)              // back off while down
        : Math.max(0, minIntervalMs - elapsed);       // pace to maxFps
      timer = setTimeout(tick, wait);
    };

    tick();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      if (prevUrl) URL.revokeObjectURL(prevUrl);
    };
  }, [deviceId, fps, view]);

  /* eslint-disable-next-line @next/next/no-img-element */
  return <img ref={imgRef} alt={alt} className={className} draggable={false} />;
}
