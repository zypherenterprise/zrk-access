"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Bell } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";

interface Note {
  id: number;
  type: string;
  title: string;
  message: string;
  is_read: number;
  created_at: string;
}

const HREF: Record<string, string> = {
  unknown_person: "/activity?tab=alerts",
  zone_violation: "/activity?tab=alerts",
  fire: "/activity?tab=alerts",
  smoke: "/activity?tab=alerts",
  shutter_open: "/activity?tab=alerts",
  camera_offline: "/cameras",
  account_request: "/users",
};

export function NotificationBell() {
  const router = useRouter();
  const root = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [notes, setNotes] = useState<Note[]>([]);
  const [unread, setUnread] = useState(0);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch(`${API_BASE}/api/notifications?limit=8`);
      if (!res.ok) return;
      const data = await res.json();
      setNotes(data.notifications ?? []);
      setUnread(Number(data.unread) || 0);
    } catch {
      /* bell is cosmetic next to the activity list */
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 20_000);
    return () => clearInterval(id);
  }, [load]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  async function openNote(note: Note) {
    setOpen(false);
    if (!note.is_read) {
      await apiFetch(`${API_BASE}/api/notifications/read`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: [note.id] }),
      });
      load();
    }
    router.push(HREF[note.type] ?? "/activity?tab=alerts");
  }

  async function markAll() {
    await apiFetch(`${API_BASE}/api/notifications/read`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    load();
  }

  return (
    <div className="relative" ref={root}>
      <button
        type="button"
        onClick={() => { setOpen((v) => !v); if (!open) load(); }}
        className="relative p-2 rounded-md text-[var(--shell-text-muted)] hover:bg-[var(--shell-hover)] hover:text-[var(--shell-text)] transition-colors"
        aria-label={unread > 0 ? `${unread} notifications` : "Notifications"}
        title="Notifications"
      >
        <Bell size={17} strokeWidth={1.5} />
        {unread > 0 && (
          <span className="absolute top-1 right-1 min-w-[14px] h-[14px] bg-destructive rounded-full text-white text-[9px] font-semibold flex items-center justify-center px-0.5">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 top-full mt-2 w-80 bg-card border border-border rounded-lg shadow-card-hover z-50 overflow-hidden">
          <div className="flex items-center justify-between px-3 py-2 border-b border-border">
            <p className="text-sm font-semibold">Notifications</p>
            {unread > 0 && (
              <button type="button" onClick={markAll} className="text-xs text-primary hover:underline">
                Mark all read
              </button>
            )}
          </div>
          <div className="max-h-80 overflow-y-auto">
            {notes.length === 0 && (
              <p className="px-3 py-6 text-sm text-muted text-center">No notifications</p>
            )}
            {notes.map((note) => (
              <button
                key={note.id}
                type="button"
                onClick={() => openNote(note)}
                className={`w-full text-left px-3 py-2.5 border-b border-border last:border-0 hover:bg-accent ${note.is_read ? "opacity-70" : ""}`}
              >
                <p className="text-sm font-medium text-foreground">{note.title}</p>
                {note.message && (
                  <p className="text-xs text-muted mt-0.5 line-clamp-2">{note.message}</p>
                )}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
