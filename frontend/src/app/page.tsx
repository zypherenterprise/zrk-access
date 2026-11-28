"use client";

import { useState, useEffect, FormEvent, Suspense } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Eye, EyeOff, AlertCircle } from "lucide-react";
import { ZrkLoader } from "@/components/ui/zrk-loader";
import { API_BASE } from "@/lib/api";
import { AuthShell } from "@/components/AuthShell";
import { isStandalonePwa } from "@/lib/pwa";

function destination(next: string | null): string {
  if (!next || next === "/" || next.startsWith("/login") || next.startsWith("/user/login")) {
    return "/dashboard";
  }
  return next;
}

function StandaloneRedirect() {
  const router = useRouter();
  useEffect(() => {
    if (isStandalonePwa()) router.replace("/monitor");
  }, [router]);
  return null;
}

function LoginForm() {
  const params  = useSearchParams();
  const nextUrl = destination(params.get("next"));

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPw,   setShowPw]   = useState(false);
  const [loading,  setLoading]  = useState(false);
  const [error,    setError]    = useState<string | null>(null);
  const [pending,  setPending]  = useState<string | null>(null);
  const [signupOn, setSignupOn] = useState(false);

  useEffect(() => {
    fetch(`${API_BASE}/api/auth/me`, { credentials: "include" })
      .then((r) => (r.ok ? r.json() : null))
      .then((me) => {
        if (!me?.role || me.role === "monitor") return;
        window.location.assign(nextUrl);
      })
      .catch(() => {});
    fetch(`${API_BASE}/api/auth/signup-enabled`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => setSignupOn(d?.enabled !== false))
      .catch(() => {});
  }, [nextUrl]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    setPending(null);
    try {
      const res = await fetch(`${API_BASE}/api/auth/login`, {
        method:  "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ email: email.trim(), password }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 403) {
        setPending(data.detail || "This account is not active yet.");
        setLoading(false);
        return;
      }
      if (!res.ok) throw new Error(data.detail || "Invalid credentials");
      window.location.assign(nextUrl);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setLoading(false);
    }
  }

  return (
    <>
      <form onSubmit={submit} className="space-y-4" noValidate>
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
            className="w-full h-9 rounded-md border border-border bg-card px-3 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors"
          />
        </div>

        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="password">
            Password
          </label>
          <div className="relative">
            <input
              id="password"
              type={showPw ? "text" : "password"}
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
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
        </div>

        {pending && (
          <div className="flex items-start gap-2 bg-warning/10 border border-warning/25 rounded-md px-3 py-2.5 text-sm text-foreground">
            <AlertCircle size={14} strokeWidth={1.5} className="shrink-0 mt-0.5 text-warning" />
            <span className="leading-relaxed">{pending}</span>
          </div>
        )}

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
              Signing in…
            </>
          ) : "Sign in"}
        </button>
      </form>

      {signupOn && (
        <p className="text-xs text-muted text-center mt-4 pt-4 border-t border-border">
          Don&apos;t have an account?{" "}
          <Link href="/user/signup" className="text-primary font-medium hover:underline">
            Request access
          </Link>
        </p>
      )}
    </>
  );
}

export default function HomePage() {
  return (
    <AuthShell eyebrow="Welcome" title="Sign in" showHomeLink={false}>
      <Suspense>
        <StandaloneRedirect />
        <LoginForm />
      </Suspense>
    </AuthShell>
  );
}
