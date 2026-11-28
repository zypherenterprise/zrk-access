"use client";

import { useState, FormEvent } from "react";
import Link from "next/link";
import { Eye, EyeOff, AlertCircle, CheckCircle, Info } from "lucide-react";
import { ZrkLoader } from "@/components/ui/zrk-loader";
import { API_BASE } from "@/lib/api";
import { AuthShell } from "@/components/AuthShell";

const MIN_PASSWORD = 8;

function SignupForm() {
  const [name,     setName]     = useState("");
  const [email,    setEmail]    = useState("");
  const [password, setPassword] = useState("");
  const [confirm,  setConfirm]  = useState("");
  const [showPw,   setShowPw]   = useState(false);
  const [loading,  setLoading]  = useState(false);
  const [error,    setError]    = useState<string | null>(null);
  const [done,     setDone]     = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);

    // Client-side checks are UX only, the backend re-validates all of this.
    if (!name.trim())                       return setError("Please enter your name.");
    if (!/^[^@\s]+@[^@\s.]+\.[^@\s]+$/.test(email.trim()))
                                            return setError("Please enter a valid email address.");
    if (password.length < MIN_PASSWORD)     return setError(`Password must be at least ${MIN_PASSWORD} characters.`);
    if (password !== confirm)               return setError("Passwords do not match.");

    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/auth/user/signup`, {
        method:  "POST",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ name: name.trim(), email: email.trim(), password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Could not submit your request.");
      setDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  // Deliberately NOT auto-redirecting to the login form: a user sent back to a
  // form they cannot yet use will simply keep retrying.
  if (done) {
    return (
      <div className="space-y-4">
        <div className="flex items-start gap-2.5 bg-success/10 border border-success/20 rounded-md px-3 py-3">
          <CheckCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5 text-success" />
          <div className="text-sm">
            <p className="font-semibold text-foreground">Request submitted</p>
            <p className="text-muted mt-1 leading-relaxed">
              An administrator will review your account. You&apos;ll be able to sign in
              once it&apos;s approved.
            </p>
          </div>
        </div>
        <Link
          href="/"
          className="w-full h-9 rounded-md border border-border text-foreground text-sm font-medium hover:bg-accent transition-colors flex items-center justify-center"
        >
          Back to sign in
        </Link>
      </div>
    );
  }

  return (
    <>
      <div className="flex items-start gap-2 bg-primary-light border border-primary/15 rounded-md px-3 py-2.5 text-xs text-foreground mb-4">
        <Info size={13} strokeWidth={1.5} className="shrink-0 mt-0.5 text-primary" />
        <p className="leading-relaxed">
          Signing up creates a request, not an account. An administrator decides what
          you can access before you can sign in.
        </p>
      </div>

      <form onSubmit={submit} className="space-y-4" noValidate>
        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="name">
            Full name
          </label>
          <input
            id="name"
            type="text"
            autoComplete="name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            className="w-full h-9 rounded-md border border-border bg-card px-3 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors"
          />
        </div>

        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="email">
            Email
          </label>
          <input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            placeholder="you@company.com"
            className="w-full h-9 rounded-md border border-border bg-card px-3 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors"
          />
          <p className="text-[11px] text-muted mt-1">This will be your sign-in name.</p>
        </div>

        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="password">
            Password
          </label>
          <div className="relative">
            <input
              id="password"
              type={showPw ? "text" : "password"}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={MIN_PASSWORD}
              className="w-full h-9 rounded-md border border-border bg-card px-3 pr-9 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors"
            />
            <button
              type="button"
              onClick={() => setShowPw((v) => !v)}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted hover:text-foreground transition-colors"
              tabIndex={-1}
              aria-label={showPw ? "Hide password" : "Show password"}
            >
              {showPw ? <EyeOff size={14} strokeWidth={1.5} /> : <Eye size={14} strokeWidth={1.5} />}
            </button>
          </div>
          <p className="text-[11px] text-muted mt-1">At least {MIN_PASSWORD} characters.</p>
        </div>

        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="confirm">
            Confirm password
          </label>
          <input
            id="confirm"
            type={showPw ? "text" : "password"}
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            required
            className="w-full h-9 rounded-md border border-border bg-card px-3 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors"
          />
        </div>

        {error && (
          <div className="flex items-center gap-2 bg-destructive/10 border border-destructive/20 rounded-md px-3 py-2.5 text-sm text-destructive">
            <AlertCircle size={14} strokeWidth={1.5} className="shrink-0" />
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={loading}
          className="w-full h-9 rounded-md bg-primary text-primary-foreground text-sm font-semibold hover:bg-primary/90 disabled:opacity-60 transition-colors flex items-center justify-center gap-2"
        >
          {loading ? (
            <>
              <ZrkLoader size={16} onPrimary />
              Submitting…
            </>
          ) : "Request access"}
        </button>
      </form>
    </>
  );
}

export default function UserSignupPage() {
  return (
    <AuthShell
      eyebrow="Request access"
      title="Create an account"
      hint={
        <>
          Already have an account?{" "}
          <Link href="/" className="text-primary font-medium hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <SignupForm />
    </AuthShell>
  );
}
