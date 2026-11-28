"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Building2, Upload, Trash2, CheckCircle, AlertCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { API_BASE as API } from "@/lib/api";
import { useBranding } from "@/lib/branding";

/**
 * The DEPLOYMENT's name and logo, what appears in the sidebar, on the login
 * screens and on the kiosk. This is the facility or company identity, not the
 * signed-in person's (that is ProfileCard). Administrator only.
 */
export function BrandingCard() {
  const brand = useBranding();
  const fileRef = useRef<HTMLInputElement>(null);

  const [name, setName]       = useState("");
  const [tagline, setTagline] = useState("");
  const [saving, setSaving]   = useState(false);
  const [busyLogo, setBusy]   = useState(false);
  const [msg, setMsg]         = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  useEffect(() => { setName(brand.name); setTagline(brand.tagline); }, [brand.name, brand.tagline]);

  function flash(kind: "ok" | "err", text: string) {
    setMsg({ kind, text });
    setTimeout(() => setMsg(null), 4000);
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const r = await fetch(`${API}/api/branding`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, tagline }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not save.");
      await brand.refresh();          // sidebar updates immediately
      flash("ok", "Site name updated.");
    } catch (err) {
      flash("err", err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function uploadLogo(file: File) {
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch(`${API}/api/branding/logo`, {
        method: "POST", credentials: "include", body: fd,
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Upload failed.");
      await brand.refresh();
      flash("ok", "Logo updated.");
    } catch (err) {
      flash("err", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function removeLogo() {
    setBusy(true);
    try {
      await fetch(`${API}/api/branding/logo`, { method: "DELETE", credentials: "include" });
      await brand.refresh();
      flash("ok", "Logo removed, the default mark is back.");
    } catch {
      flash("err", "Could not remove the logo.");
    } finally {
      setBusy(false);
    }
  }

  const dirty = name.trim() !== brand.name || tagline.trim() !== brand.tagline;

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm font-semibold flex items-center gap-2">
          <Building2 size={16} strokeWidth={1.5} className="text-primary" />
          Site branding
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        <p className="text-sm text-muted leading-relaxed">
          The name and logo shown at the top of the sidebar, on the sign-in screens,
          on the gate kiosk, as the browser tab icon, and as the Install-app /
          Add-to-Home-Screen mark. Use your facility or company identity, this is
          seen by everyone, unlike your personal profile above.
        </p>

        {/* Live preview mirroring the sidebar brand block, so an admin can see
            how a wide wordmark or a long name will actually sit there. */}
        <div className="inline-flex items-center gap-2.5 min-w-0 max-w-[15rem] p-3 rounded-lg border border-border bg-accent/40">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={brand.logoUrl || "/logos/logo.webp"}
            alt=""
            className="w-8 h-8 rounded-md object-contain shrink-0"
          />
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground leading-tight truncate">
              {name || "ZRK Access"}
            </p>
            {tagline && <p className="text-[10px] text-muted leading-tight truncate">{tagline}</p>}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileRef}
            type="file"
            accept="image/png,image/jpeg"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) uploadLogo(f);
            }}
          />
          <Button
            variant="outline" size="sm" className="gap-1.5"
            disabled={busyLogo}
            onClick={() => fileRef.current?.click()}
          >
            <Upload size={13} strokeWidth={1.5} />
            {brand.logoUrl ? "Replace logo" : "Upload logo"}
          </Button>
          {brand.logoUrl && (
            <Button
              variant="ghost" size="sm" className="gap-1.5 text-muted hover:text-destructive"
              disabled={busyLogo}
              onClick={removeLogo}
            >
              <Trash2 size={13} strokeWidth={1.5} />
              Remove
            </Button>
          )}
          <p className="w-full text-[11px] text-muted">
            PNG (transparency preserved) or JPEG, up to 2 MB. Scaled down to fit
            512 px, the aspect ratio is kept, so wordmarks stay readable. A tablet
            that already installed the app keeps the old home-screen icon until
            you remove the shortcut and install again.
          </p>
        </div>

        <form onSubmit={save} className="space-y-3 max-w-sm">
          <div>
            <label htmlFor="brand-name" className="block text-xs font-semibold text-foreground mb-1.5">
              Site name
            </label>
            <Input
              id="brand-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={60}
              placeholder="ZRK Access"
            />
          </div>
          <div>
            <label htmlFor="brand-tagline" className="block text-xs font-semibold text-foreground mb-1.5">
              Tagline <span className="font-normal text-muted">(optional)</span>
            </label>
            <Input
              id="brand-tagline"
              value={tagline}
              onChange={(e) => setTagline(e.target.value)}
              maxLength={60}
              placeholder="Access Control"
            />
          </div>
          <Button type="submit" disabled={saving || !dirty || !name.trim()}>
            {saving ? "Saving…" : "Save branding"}
          </Button>
        </form>

        {msg && (
          <div className={`flex items-center gap-2 text-sm ${msg.kind === "ok" ? "text-success" : "text-destructive"}`}>
            {msg.kind === "ok" ? <CheckCircle size={14} /> : <AlertCircle size={14} />}
            {msg.text}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
