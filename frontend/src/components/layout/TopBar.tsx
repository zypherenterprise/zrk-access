"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import {
  Search, ChevronDown, User, Clock, Menu, LogOut,
} from "lucide-react";
import { Input } from "@/components/ui/input";
import { ThemeToggle } from "@/components/ui/ThemeToggle";
import { API_BASE } from "@/lib/api";
import { usePageSearch, hideTopBarSearch } from "@/lib/page-search";
import { usePathname } from "next/navigation";
import { useAuth } from "@/lib/auth-context";
import { NotificationBell } from "@/components/layout/NotificationBell";

/** Two letters from the display name, so the fallback circle is actually the
 *  person rather than a hardcoded "A". */
function initialsOf(name: string, fallback: string): string {
  const src = (name || fallback || "").trim();
  if (!src) return "?";
  const parts = src.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return src.slice(0, 2).toUpperCase();
}

function Avatar({ url, initials, size }: { url: string; initials: string; size: number }) {
  if (url) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={url}
        alt=""
        width={size}
        height={size}
        className="rounded-full object-cover shrink-0 bg-accent"
        style={{ width: size, height: size }}
      />
    );
  }
  return (
    <div
      className="rounded-full bg-primary flex items-center justify-center text-primary-foreground font-semibold shrink-0"
      style={{ width: size, height: size, fontSize: size <= 28 ? 11 : 13 }}
    >
      {initials}
    </div>
  );
}

export function TopBar({ onMenuClick }: { onMenuClick?: () => void }) {
  const router     = useRouter();
  const pathname   = usePathname();
  const showSearch = !hideTopBarSearch(pathname);
  const { query, setQuery, placeholder } = usePageSearch();
  const auth = useAuth();
  const [open, setOpen] = useState(false);
  const [localQ, setLocalQ] = useState(query);
  const dropRef = useRef<HTMLDivElement>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const displayName = auth.name || auth.username || auth.email || "Operator";
  const initials    = initialsOf(auth.name, auth.username || auth.email);

  useEffect(() => { setLocalQ(query); }, [query]);

  useEffect(() => {
    function handle(e: MouseEvent) {
      if (dropRef.current && !dropRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handle);
    return () => document.removeEventListener("mousedown", handle);
  }, []);

  function onSearchChange(v: string) {
    setLocalQ(v);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => setQuery(v), 250);
  }

  async function logOut() {
    const isUser = auth.role === "user";
    try {
      await fetch(`${API_BASE}/api/auth/${isUser ? "user/logout" : "logout"}`, {
        method: "POST", credentials: "include",
      });
    } catch {}
    window.location.assign("/");
  }

  return (
    <header
      className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-2 border-b px-3 sm:h-16 sm:gap-4 sm:px-6"
      style={{ backgroundColor: "var(--shell-bg)", borderColor: "var(--shell-border)", color: "var(--shell-text)" }}
    >
      <button
        type="button"
        onClick={onMenuClick}
        className="lg:hidden p-2 -ml-0.5 rounded-md text-[var(--shell-text-muted)] hover:text-[var(--shell-text)] hover:bg-[var(--shell-hover)] touch-target flex items-center justify-center"
        aria-label="Open menu"
      >
        <Menu size={18} strokeWidth={1.5} />
      </button>

      {showSearch ? (
        <div className="relative flex-1 min-w-0 max-w-md">
          <Search
            size={14}
            strokeWidth={1.5}
            className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--shell-text-muted)] pointer-events-none"
          />
          <Input
            value={localQ}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder={placeholder}
            className="pl-8 h-8 text-sm w-full border-[var(--shell-input-border)] bg-[var(--shell-input-bg)] text-[var(--shell-text)] placeholder:text-[var(--shell-text-muted)] focus-visible:ring-primary/30 focus-visible:border-primary"
          />
        </div>
      ) : (
        <div className="flex-1 min-w-0" />
      )}

      <div className="flex items-center gap-1 sm:gap-2 ml-auto shrink-0">
        <ThemeToggle />

        <NotificationBell />

        <div className="relative pl-3 border-l border-[var(--shell-border)]" ref={dropRef}>
          <button
            type="button"
            className="flex items-center gap-2 hover:opacity-80 transition-opacity"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
          >
            <Avatar url={auth.avatarUrl} initials={initials} size={28} />
            <span className="text-sm font-medium text-[var(--shell-text)] hidden sm:block max-w-[10rem] truncate">
              {displayName}
            </span>
            <ChevronDown
              size={13}
              strokeWidth={1.5}
              className={`text-[var(--shell-text-muted)] transition-transform duration-150 ${open ? "rotate-180" : ""}`}
            />
          </button>

          {open && (
            <div className="absolute right-0 top-full mt-2 w-64 bg-card border border-border rounded-lg shadow-card-hover z-50 overflow-hidden animate-fade-in">
              <div className="px-4 py-3.5 border-b border-border">
                <div className="flex items-center gap-3">
                  <Avatar url={auth.avatarUrl} initials={initials} size={36} />
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-foreground truncate">
                      {displayName}
                    </p>
                    <p className="text-xs text-muted truncate">
                      {auth.email || auth.roleName || "Signed in"}
                    </p>
                  </div>
                </div>
                <div className="mt-2.5 inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-primary-light text-primary text-[11px] font-medium">
                  {auth.roleName || (auth.isAdmin ? "Administrator" : "Signed in")}
                </div>
                <div className="mt-2.5 flex items-center gap-1.5 text-xs text-muted">
                  <Clock size={11} strokeWidth={1.5} />
                  <span>Session started {new Date().toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" })}</span>
                </div>
              </div>

              <div className="py-1">
                <button
                  onClick={() => { setOpen(false); router.push("/profile"); }}
                  className="w-full flex items-center gap-2.5 px-4 py-2.5 text-sm text-foreground hover:bg-accent transition-colors"
                >
                  <User size={14} strokeWidth={1.5} className="text-muted" />
                  Profile
                </button>
                <button
                  onClick={logOut}
                  className="w-full flex items-center gap-2.5 px-4 py-2.5 text-sm text-destructive hover:bg-destructive/8 transition-colors"
                >
                  <LogOut size={14} strokeWidth={1.5} />
                  Log out
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
