"use client";

import { useEffect, useState } from "react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";

interface EventRow {
  id: string;
  label: string;
  group: string;
  send_in_app: boolean;
}

export default function NotificationSettingsPage() {
  const [events, setEvents] = useState<EventRow[]>([]);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    apiFetch(`${API_BASE}/api/notification-settings`)
      .then((r) => r.json())
      .then((d) => setEvents(d.events ?? []))
      .catch(() => setMessage("Could not load notification settings."));
  }, []);

  const groups = [...new Set(events.map((e) => e.group))];

  async function save() {
    setSaving(true);
    setMessage("");
    try {
      const res = await apiFetch(`${API_BASE}/api/notification-settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          events: events.map((e) => ({ event_type: e.id, send_in_app: e.send_in_app })),
        }),
      });
      if (!res.ok) throw new Error("Save failed");
      const data = await res.json();
      setEvents(data.events ?? events);
      setMessage("Saved.");
    } catch {
      setMessage("Could not save.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <h2 className="text-base font-semibold">Notifications</h2>
        <p className="text-sm text-muted mt-1">
          Choose which events appear in the header inbox. Alerts stay on the Activity page either way.
        </p>
      </div>
      {groups.map((group) => (
        <section key={group} className="border border-border rounded-lg divide-y divide-border">
          <h3 className="px-4 py-2 text-xs font-semibold uppercase tracking-wide text-muted">{group}</h3>
          {events.filter((e) => e.group === group).map((event) => (
            <label key={event.id} className="flex items-center justify-between gap-4 px-4 py-3">
              <span className="text-sm">{event.label}</span>
              <Switch
                checked={event.send_in_app}
                onCheckedChange={(on) => {
                  setEvents((rows) => rows.map((row) => (
                    row.id === event.id ? { ...row, send_in_app: on } : row
                  )));
                }}
              />
            </label>
          ))}
        </section>
      ))}
      <div className="flex items-center gap-3">
        <Button type="button" onClick={save} disabled={saving || events.length === 0}>
          {saving ? "Saving…" : "Save"}
        </Button>
        {message && <p className="text-sm text-muted">{message}</p>}
      </div>
    </div>
  );
}
