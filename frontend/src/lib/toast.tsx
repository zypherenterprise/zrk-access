"use client";

import {
  createContext, useCallback, useContext, useEffect, useMemo, useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { CheckCircle, X, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";

export type ToastKind = "success" | "error" | "info";

export interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
}

type ToastApi = {
  push: (kind: ToastKind, message: string) => void;
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
};

const ToastContext = createContext<ToastApi | null>(null);

let _id = 0;
let _external: ToastApi | null = null;

/** Fire a toast from anywhere (pages, helpers). No-op until Toaster mounts. */
export const toast: ToastApi = {
  push(kind, message) {
    _external?.push(kind, message);
  },
  success(message) {
    _external?.success(message);
  },
  error(message) {
    _external?.error(message);
  },
  info(message) {
    _external?.info(message);
  },
};

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  return ctx ?? toast;
}

const TTL_MS = 5500;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);

  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const push = useCallback((kind: ToastKind, message: string) => {
    const text = (message || "").trim();
    if (!text) return;
    const id = ++_id;
    setItems((prev) => [...prev.slice(-4), { id, kind, message: text }]);
    window.setTimeout(() => dismiss(id), TTL_MS);
  }, [dismiss]);

  const api = useMemo<ToastApi>(() => ({
    push,
    success: (m) => push("success", m),
    error: (m) => push("error", m),
    info: (m) => push("info", m),
  }), [push]);

  useEffect(() => {
    _external = api;
    return () => {
      if (_external === api) _external = null;
    };
  }, [api]);

  return (
    <ToastContext.Provider value={api}>
      {children}
      <ToasterViewport items={items} onDismiss={dismiss} />
    </ToastContext.Provider>
  );
}

function ToasterViewport({
  items, onDismiss,
}: {
  items: ToastItem[];
  onDismiss: (id: number) => void;
}) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  if (!mounted || typeof document === "undefined") return null;

  return createPortal(
    <div
      className="pointer-events-none fixed inset-x-0 bottom-0 z-[100] flex flex-col items-end gap-2 p-4 sm:p-6"
      aria-live="polite"
    >
      {items.map((t) => (
        <div
          key={t.id}
          role="status"
          className={cn(
            "pointer-events-auto flex w-full max-w-sm items-start gap-2.5 rounded-lg border px-3.5 py-3 text-sm shadow-card",
            "bg-card text-foreground",
            t.kind === "success" && "border-success/30",
            t.kind === "error" && "border-destructive/30",
            t.kind === "info" && "border-border",
          )}
        >
          {t.kind === "success" && (
            <CheckCircle size={16} className="mt-0.5 shrink-0 text-success" />
          )}
          {t.kind === "error" && (
            <XCircle size={16} className="mt-0.5 shrink-0 text-destructive" />
          )}
          <p className="min-w-0 flex-1 break-words leading-snug">{t.message}</p>
          <button
            type="button"
            className="shrink-0 rounded p-0.5 text-muted hover:bg-accent hover:text-foreground"
            aria-label="Dismiss"
            onClick={() => onDismiss(t.id)}
          >
            <X size={14} />
          </button>
        </div>
      ))}
    </div>,
    document.body,
  );
}
