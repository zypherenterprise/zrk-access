"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft, DoorOpen, ScanFace, ShieldCheck, type LucideIcon } from "lucide-react";
import { AppLogo } from "@/components/AppLogo";
import { useBranding } from "@/lib/branding";

type Feature = { icon: LucideIcon; title: string; desc: string };

const FEATURES: Feature[] = [
  { icon: ScanFace, title: "Face recognition", desc: "Enrolled people, checked at the gate" },
  { icon: ShieldCheck, title: "Zone clearance", desc: "Only the zones a person is assigned" },
  { icon: DoorOpen, title: "Door control", desc: "The relay opens when the check passes" },
];

type AuthShellProps = {
  title: string;
  subtitle?: string;
  eyebrow?: string;
  hint?: ReactNode;
  children: ReactNode;
  showHomeLink?: boolean;
};

/**
 * Split sign-in layout: a dark brand panel and a form that follows the theme.
 * Shared by admin login, staff login, signup, and the monitor PIN gate.
 */
export function AuthShell({
  title, subtitle, eyebrow = "Sign in", hint, children, showHomeLink = true,
}: AuthShellProps) {
  const brand = useBranding();
  const line = subtitle ?? brand.tagline ?? "Access control for the plant.";

  return (
    <div className="grid min-h-[100dvh] lg:grid-cols-2">
      <aside
        className="relative hidden flex-col justify-between overflow-hidden p-10 lg:flex"
        style={{
          background:
            "radial-gradient(ellipse at 18% 12%, rgba(255,255,255,0.08), transparent 46%), #0c0d10",
        }}
      >
        <AppLogo size={88} className="relative z-10 rounded-2xl shadow-card" />
        <div className="relative z-10 max-w-md space-y-6">
          <div>
            <h1 className="text-3xl font-semibold text-white">{brand.name || "ZRK"}</h1>
            <p className="mt-2 text-sm leading-relaxed text-gray-400">{line}</p>
          </div>
          <div className="grid gap-3">
            {FEATURES.map((feature) => (
              <div
                key={feature.title}
                className="flex items-start gap-3 rounded-xl border border-white/10 bg-white/[0.04] p-4"
              >
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/10 text-white">
                  <feature.icon className="h-5 w-5" />
                </div>
                <div>
                  <div className="text-sm font-semibold text-white">{feature.title}</div>
                  <div className="text-xs text-gray-400">{feature.desc}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
        <p className="relative z-10 text-xs text-gray-500">
          Industrial Estate, Hayatabad · Peshawar
        </p>
      </aside>

      <div className="flex flex-col items-center justify-center bg-background px-4 py-10">
        <div className="w-full max-w-sm">
          {showHomeLink && (
            <Link
              href="/"
              className="mb-6 inline-flex items-center gap-1.5 text-xs font-medium text-muted hover:text-foreground"
            >
              <ArrowLeft size={14} strokeWidth={1.5} />
              Back to home
            </Link>
          )}
          <div className="space-y-5 rounded-2xl border border-border bg-card p-6 shadow-card sm:p-8">
            <div className="lg:hidden">
              <AppLogo size={56} className="rounded-xl" />
            </div>
            <div>
              <div className="text-xs font-semibold uppercase tracking-wide text-muted">{eyebrow}</div>
              <h2 className="mt-1 text-xl font-semibold text-foreground">{title}</h2>
              <p className="mt-1 text-sm text-muted lg:hidden">{line}</p>
            </div>
            {children}
          </div>
          {hint ? <div className="mt-5 text-center text-xs text-muted">{hint}</div> : null}
        </div>
      </div>
    </div>
  );
}
