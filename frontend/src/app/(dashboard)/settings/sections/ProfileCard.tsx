"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { User, Upload, Trash2, CheckCircle, AlertCircle, ShieldCheck, KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { API_BASE as API } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { bundleLabel } from "@/lib/permissions";

/** The caller's own account: display name, picture, and login credentials. */
export function ProfileCard() {
  const auth = useAuth();
  const fileRef = useRef<HTMLInputElement>(null);

  const [name, setName]       = useState("");
  const [saving, setSaving]   = useState(false);
  const [msg, setMsg]         = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busyAvatar, setBusy] = useState(false);
  /** Cache-buster: the avatar URL is stable, so without this the browser keeps
   *  showing the old picture after an upload. */
  const [avatarNonce, setNonce] = useState(0);

  const [loginEmail, setLoginEmail] = useState("");
  const [userPw, setUserPw]       = useState("");
  const [userMsg, setUserMsg]     = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [userSaving, setUserSaving] = useState(false);

  const [pwCurrent, setPwCurrent] = useState("");
  const [pwNew, setPwNew]         = useState("");
  const [pwMsg, setPwMsg]         = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [pwSaving, setPwSaving]   = useState(false);

  useEffect(() => { setName(auth.name); }, [auth.name]);
  useEffect(() => { setLoginEmail(auth.email || ""); }, [auth.email]);

  function flash(kind: "ok" | "err", text: string) {
    setMsg({ kind, text });
    setTimeout(() => setMsg(null), 4000);
  }

  async function saveName(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const r = await fetch(`${API}/api/profile`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not save.");
      await auth.refresh();          // top bar updates without a re-login
      flash("ok", "Display name updated.");
    } catch (err) {
      flash("err", err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function uploadAvatar(file: File) {
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch(`${API}/api/profile/avatar`, {
        method: "POST", credentials: "include", body: fd,
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Upload failed.");
      await auth.refresh();
      setNonce((n) => n + 1);
      flash("ok", "Profile picture updated.");
    } catch (err) {
      flash("err", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function removeAvatar() {
    setBusy(true);
    try {
      await fetch(`${API}/api/profile/avatar`, { method: "DELETE", credentials: "include" });
      await auth.refresh();
      setNonce((n) => n + 1);
      flash("ok", "Profile picture removed.");
    } catch {
      flash("err", "Could not remove the picture.");
    } finally {
      setBusy(false);
    }
  }

  async function changeEmail(e: FormEvent) {
    e.preventDefault();
    setUserSaving(true);
    setUserMsg(null);
    try {
      const r = await fetch(`${API}/api/profile/email`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: userPw,
          email: loginEmail,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not change email.");
      setUserPw("");
      await auth.refresh();
      setUserMsg({
        kind: "ok",
        text: "Email updated. Sign in with it from now on. Other admin sessions were signed out.",
      });
    } catch (err) {
      setUserMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setUserSaving(false);
    }
  }

  async function changePassword(e: FormEvent) {
    e.preventDefault();
    setPwSaving(true);
    setPwMsg(null);
    try {
      const r = await fetch(`${API}/api/profile/password`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current: pwCurrent, new: pwNew }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not change password.");
      setPwCurrent(""); setPwNew("");
      setPwMsg({ kind: "ok", text: "Password updated. Your other devices have been signed out." });
    } catch (err) {
      setPwMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setPwSaving(false);
    }
  }

  const grants = auth.isAdmin || auth.roleName === "Administrator"
    ? ["Everything, including users, roles, and manual door control"]
    : auth.permissions;
  const avatarSrc = auth.avatarUrl ? `${API}${auth.avatarUrl}?v=${avatarNonce}` : "";
  const initials = (auth.name || auth.email || "?")
    .trim().split(/\s+/).slice(0, 2).map((s) => s[0]).join("").toUpperCase();
  const canChangePassword = auth.role === "user" || auth.role === "admin";

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm font-semibold flex items-center gap-2">
          <User size={16} strokeWidth={1.5} className="text-primary" />
          Profile
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="flex flex-wrap items-center gap-4">
          {avatarSrc ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={avatarSrc}
              alt="Profile picture"
              className="w-16 h-16 rounded-full object-cover bg-accent shrink-0"
            />
          ) : (
            <div className="w-16 h-16 rounded-full bg-primary flex items-center justify-center text-primary-foreground text-lg font-semibold shrink-0">
              {initials}
            </div>
          )}

          {!auth.primary && (
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              accept="image/jpeg,image/png"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) uploadAvatar(f);
              }}
            />
            <Button
              variant="outline" size="sm" className="gap-1.5"
              disabled={busyAvatar}
              onClick={() => fileRef.current?.click()}
            >
              <Upload size={13} strokeWidth={1.5} />
              {auth.avatarUrl ? "Replace picture" : "Upload picture"}
            </Button>
            {auth.avatarUrl && (
              <Button
                variant="ghost" size="sm" className="gap-1.5 text-muted hover:text-destructive"
                disabled={busyAvatar}
                onClick={removeAvatar}
              >
                <Trash2 size={13} strokeWidth={1.5} />
                Remove
              </Button>
            )}
            <p className="w-full text-[11px] text-muted">
              JPEG or PNG, up to 2 MB. Cropped to a square and stored on this server.
            </p>
          </div>
          )}
        </div>

        {auth.primary ? (
          <div className="space-y-1 max-w-sm">
            <p className="text-sm font-medium text-foreground">{auth.name || "Administrator"}</p>
            <p className="text-sm text-muted break-all">{auth.email}</p>
          </div>
        ) : (
        <form onSubmit={saveName} className="space-y-2 max-w-sm">
          <label htmlFor="display-name" className="block text-xs font-semibold text-foreground">
            Display name
          </label>
          <div className="flex gap-2">
            <Input
              id="display-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={80}
              placeholder="How your name appears in the top bar"
            />
            <Button type="submit" disabled={saving || name.trim() === auth.name} className="shrink-0">
              {saving ? "Saving…" : "Save"}
            </Button>
          </div>
        </form>
        )}

        {msg && (
          <div className={`flex items-center gap-2 text-sm ${msg.kind === "ok" ? "text-success" : "text-destructive"}`}>
            {msg.kind === "ok" ? <CheckCircle size={14} /> : <AlertCircle size={14} />}
            {msg.text}
          </div>
        )}

        <div className="pt-4 border-t border-border">
          <p className="text-[10px] font-semibold text-muted uppercase tracking-wide mb-1.5">
            Access level
          </p>
          <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-primary-light text-primary text-xs font-medium">
            <ShieldCheck size={12} strokeWidth={1.5} />
            {auth.roleName || bundleLabel(auth.bundle)}
          </span>
          <ul className="mt-2.5 space-y-1">
            {grants.map((g) => (
              <li key={g} className="text-xs text-muted flex items-start gap-1.5">
                <span className="text-primary mt-0.5">·</span>
                {g}
              </li>
            ))}
          </ul>
        </div>

        {auth.role === "user" && !auth.primary && (
          <form onSubmit={changeEmail} className="pt-4 border-t border-border space-y-3 max-w-sm">
            <p className="text-xs font-semibold text-foreground flex items-center gap-1.5">
              <User size={13} strokeWidth={1.5} className="text-muted" />
              Email
            </p>
            <p className="text-[11px] text-muted leading-relaxed">
              This is the email you use to sign in. Changing it signs out your other sessions.
            </p>
            <Input
              type="email"
              autoComplete="email"
              placeholder="name@company.com"
              value={loginEmail}
              onChange={(e) => setLoginEmail(e.target.value)}
              required
            />
            <Input
              type="password"
              autoComplete="current-password"
              placeholder="Current password (to confirm)"
              value={userPw}
              onChange={(e) => setUserPw(e.target.value)}
              required
            />
            {userMsg && (
              <div className={`flex items-start gap-2 text-sm ${userMsg.kind === "ok" ? "text-success" : "text-destructive"}`}>
                {userMsg.kind === "ok" ? <CheckCircle size={14} className="mt-0.5 shrink-0" /> : <AlertCircle size={14} className="mt-0.5 shrink-0" />}
                {userMsg.text}
              </div>
            )}
            <Button
              type="submit"
              variant="outline"
              disabled={
                userSaving
                || !userPw
                || !loginEmail.trim()
                || loginEmail.trim().toLowerCase() === (auth.email || "").toLowerCase()
              }
            >
              {userSaving ? "Updating…" : "Update email"}
            </Button>
          </form>
        )}

        {canChangePassword && (
          <form onSubmit={changePassword} className="pt-4 border-t border-border space-y-3 max-w-sm">
            <p className="text-xs font-semibold text-foreground flex items-center gap-1.5">
              <KeyRound size={13} strokeWidth={1.5} className="text-muted" />
              Change password
            </p>
            <p className="text-[11px] text-muted leading-relaxed">
              Changing it signs out your other sessions.
            </p>
            <Input
              type="password" autoComplete="current-password" placeholder="Current password"
              value={pwCurrent} onChange={(e) => setPwCurrent(e.target.value)} required
            />
            <Input
              type="password" autoComplete="new-password" placeholder="New password (min 8 characters)"
              value={pwNew} onChange={(e) => setPwNew(e.target.value)} required minLength={8}
            />
            {pwMsg && (
              <div className={`flex items-start gap-2 text-sm ${pwMsg.kind === "ok" ? "text-success" : "text-destructive"}`}>
                {pwMsg.kind === "ok" ? <CheckCircle size={14} className="mt-0.5 shrink-0" /> : <AlertCircle size={14} className="mt-0.5 shrink-0" />}
                {pwMsg.text}
              </div>
            )}
            <Button type="submit" variant="outline" disabled={pwSaving || !pwCurrent || !pwNew}>
              {pwSaving ? "Updating…" : "Update password"}
            </Button>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
