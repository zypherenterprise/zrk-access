"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { X, ZoomIn, ZoomOut, RotateCcw, Download } from "lucide-react";
import { Button } from "@/components/ui/button";

const ZOOM_MIN = 0.5;
const ZOOM_MAX = 4;
const ZOOM_STEP = 0.25;

interface MediaViewerProps {
  src: string | null;
  onClose: () => void;
  title?: string;
  downloadName?: string;
  mediaType?: "image" | "video";
}

async function downloadFile(url: string, filename: string) {
  try {
    const res = await fetch(url, { credentials: "include" });
    if (!res.ok) throw new Error("Download failed");
    const blob = await res.blob();
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(objectUrl);
  } catch {
    window.open(url, "_blank");
  }
}

function mediaExtension(src: string, mediaType: "image" | "video") {
  const fromUrl = src.split(".").pop()?.split("?")[0]?.toLowerCase();
  if (fromUrl && ["mp4", "webm", "webp", "jpg", "jpeg", "png"].includes(fromUrl)) return fromUrl;
  return mediaType === "video" ? "mp4" : "jpg";
}

export function MediaViewer({
  src,
  onClose,
  title,
  downloadName = "media",
  mediaType = "image",
}: MediaViewerProps) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const dragging = useRef(false);
  const dragStart = useRef({ x: 0, y: 0, panX: 0, panY: 0 });
  // Where the pointer went down, for the backdrop-dismiss check below.
  const pressAt = useRef<{ x: number; y: number } | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (src) {
      setZoom(1);
      setPan({ x: 0, y: 0 });
    }
  }, [src]);

  const clampZoom = (z: number) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));

  const handleZoomIn  = () => setZoom((z) => clampZoom(z + ZOOM_STEP));
  const handleZoomOut = () => setZoom((z) => clampZoom(z - ZOOM_STEP));
  const handleReset   = () => { setZoom(1); setPan({ x: 0, y: 0 }); };

  const handleWheel = useCallback((e: WheelEvent) => {
    e.preventDefault();
    setZoom((z) => clampZoom(z + (e.deltaY < 0 ? ZOOM_STEP : -ZOOM_STEP)));
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!src || !el) return;
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [src, handleWheel]);

  useEffect(() => {
    if (!src) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
      if (e.key === "+" || e.key === "=") handleZoomIn();
      if (e.key === "-") handleZoomOut();
      if (e.key === "0") handleReset();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [src, onClose]);

  function onPointerDown(e: React.PointerEvent) {
    pressAt.current = { x: e.clientX, y: e.clientY };
    if (zoom <= 1) return;
    dragging.current = true;
    dragStart.current = { x: e.clientX, y: e.clientY, panX: pan.x, panY: pan.y };
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);
  }

  function onPointerMove(e: React.PointerEvent) {
    if (!dragging.current) return;
    setPan({
      x: dragStart.current.panX + (e.clientX - dragStart.current.x),
      y: dragStart.current.panY + (e.clientY - dragStart.current.y),
    });
  }

  function onPointerUp() {
    dragging.current = false;
  }

  /**
   * Click on the empty space around the media closes the viewer.
   *
   * Two guards: `target === currentTarget` means only the padding/backdrop
   * counts (never the image, the video, or its controls), and the travel check
   * means a drag that happens to release over the backdrop, panning a zoomed
   * image, or a sloppy click, is not treated as a dismiss.
   */
  function onBackdropClick(e: React.MouseEvent) {
    if (e.target !== e.currentTarget) return;
    const start = pressAt.current;
    pressAt.current = null;
    if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 8) return;
    onClose();
  }

  if (!src) return null;

  const ext = mediaExtension(src, mediaType);
  const transformStyle = {
    transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
    cursor: zoom > 1 ? (dragging.current ? "grabbing" : "grab") : "default",
  } as const;

  return (
    <div className="fixed inset-0 z-[100] flex flex-col bg-black/95">
      <div className="flex items-center gap-2 px-3 sm:px-5 py-3 border-b border-white/10 shrink-0">
        <p className="text-sm font-medium text-white truncate flex-1 min-w-0">
          {title || "Preview"}
        </p>
        <div className="flex items-center gap-1 shrink-0">
          <Button
            variant="ghost"
            size="sm"
            onClick={handleZoomOut}
            disabled={zoom <= ZOOM_MIN}
            className="h-8 w-8 p-0 text-white/80 hover:text-white hover:bg-white/10"
            title="Zoom out"
          >
            <ZoomOut size={16} strokeWidth={1.5} />
          </Button>
          <span className="text-xs text-white/60 w-10 text-center tabular-nums">
            {Math.round(zoom * 100)}%
          </span>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleZoomIn}
            disabled={zoom >= ZOOM_MAX}
            className="h-8 w-8 p-0 text-white/80 hover:text-white hover:bg-white/10"
            title="Zoom in"
          >
            <ZoomIn size={16} strokeWidth={1.5} />
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleReset}
            className="h-8 w-8 p-0 text-white/80 hover:text-white hover:bg-white/10 hidden sm:flex"
            title="Reset zoom"
          >
            <RotateCcw size={15} strokeWidth={1.5} />
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => downloadFile(src, `${downloadName}.${ext}`)}
            className="h-8 gap-1.5 px-2.5 text-white/80 hover:text-white hover:bg-white/10 text-xs"
            title="Download"
          >
            <Download size={15} strokeWidth={1.5} />
            <span className="hidden sm:inline">Download</span>
          </Button>
          {/* Deliberately not a ghost button like the zoom controls, this is
              the way out, and it has to read as such against a black backdrop. */}
          <Button
            variant="ghost"
            size="sm"
            onClick={onClose}
            className="h-9 w-9 p-0 ml-2 rounded-full bg-white/15 text-white ring-1 ring-white/30 hover:bg-destructive hover:text-white hover:ring-destructive shadow-lg transition-colors"
            title="Close (Esc)"
            aria-label="Close preview"
          >
            <X size={20} strokeWidth={2.5} />
          </Button>
        </div>
      </div>

      <div
        ref={containerRef}
        className="flex-1 min-h-0 overflow-hidden flex items-center justify-center touch-none select-none p-3 sm:p-6 cursor-zoom-out"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onClick={onBackdropClick}
      >
        {mediaType === "video" ? (
          <video
            src={src}
            controls
            autoPlay
            loop
            playsInline
            className="max-w-full max-h-full object-contain transition-transform duration-100"
            style={transformStyle}
            onDoubleClick={() => (zoom === 1 ? handleZoomIn() : handleReset())}
          />
        ) : (
          /* eslint-disable-next-line @next/next/no-img-element */
          <img
            src={src}
            alt={title || "Media preview"}
            draggable={false}
            className="max-w-full max-h-full object-contain transition-transform duration-100"
            style={transformStyle}
            onDoubleClick={() => (zoom === 1 ? handleZoomIn() : handleReset())}
          />
        )}
      </div>

      <p className="text-center text-[11px] text-white/40 pb-3 shrink-0 px-4">
        {mediaType === "video"
          ? "Use video controls to play/pause · Scroll or +/- to zoom · "
          : "Scroll or +/- to zoom · Double-click to toggle · Drag when zoomed · "}
        Click outside or press Esc to close
      </p>
    </div>
  );
}
