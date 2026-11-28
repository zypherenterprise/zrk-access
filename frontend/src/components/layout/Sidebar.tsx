"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  LayoutDashboard, MonitorPlay, Camera, Users, Car,
  ClipboardList, X, Cpu, Settings, ChevronDown,
  Fingerprint, Clock3, ScanFace, UserCog,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { AppLogo } from "@/components/AppLogo";
import { useAuth } from "@/lib/auth-context";
import { useBranding } from "@/lib/branding";

/** `permission` is what may SEE the item. The API map is the real check. */
const navItems: { href: string; label: string; icon: React.ElementType; permission: string; match?: string[] }[] = [
  { href: "/dashboard",   label: "Dashboard",    icon: LayoutDashboard, permission: "dashboard.view" },
  { href: "/monitor",     label: "Live Monitor", icon: MonitorPlay,     permission: "dashboard.view" },
  { href: "/vehicles",    label: "Fleet",        icon: Car,             permission: "fleet.view", match: ["/vehicles", "/lifters"] },
  { href: "/activity",    label: "Activity",     icon: ClipboardList,   permission: "activity.view", match: ["/activity", "/access-logs", "/alerts"] },
  { href: "/cameras",     label: "Cameras",      icon: Camera,          permission: "camera.view" },
  { href: "/hardware",    label: "Hardware",     icon: Cpu,             permission: "hardware.view" },
  { href: "/settings",    label: "Settings",     icon: Settings,        permission: "settings.view" },
];

const hrmItems: {
  href: string;
  label: string;
  icon: React.ElementType;
  permission: string;
  match?: string[];
}[] = [
  { href: "/employees",       label: "Employees",  icon: Users,         permission: "employee.view" },
  {
    href: "/hrm/attendance",
    label: "Attendance",
    icon: ClipboardList,
    permission: "employee.view",
    match: ["/hrm/attendance", "/hrm/logs"],
  },
  { href: "/hrm/devices",     label: "SpeedFace",  icon: ScanFace,      permission: "hrm.manage" },
  {
    href: "/hrm/shifts",
    label: "Hours",
    icon: Clock3,
    permission: "hrm.manage",
    match: ["/hrm/shifts", "/hrm/access"],
  },
];

interface NavLinkProps {
  href: string;
  label: string;
  icon: React.ElementType;
  active: boolean;
  onNavigate?: () => void;
}

function NavLink({ href, label, icon: Icon, active, onNavigate }: NavLinkProps) {
  return (
    <Link
      href={href}
      onClick={onNavigate}
      className={cn(
        "relative flex items-center gap-3 py-2.5 sm:py-2 px-3 text-sm rounded-md transition-colors mb-0.5 min-h-[44px] sm:min-h-0",
        active
          ? "bg-[var(--shell-active)] font-semibold text-[var(--shell-text)]"
          : "text-[var(--shell-text-muted)] hover:bg-[var(--shell-hover)] hover:text-[var(--shell-text)]",
      )}
    >
      {active && (
        <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded-r-sm bg-[var(--shell-indicator)]" />
      )}
      <Icon
        size={17}
        strokeWidth={1.5}
        className={cn("shrink-0", active ? "text-[var(--shell-text)]" : "text-[var(--shell-text-muted)]")}
      />
      <span>{label}</span>
    </Link>
  );
}

interface SidebarProps {
  open?: boolean;
  onClose?: () => void;
}

export function Sidebar({
  open = false, onClose,
}: SidebarProps) {
  const pathname = usePathname();
  const auth     = useAuth();
  const brand    = useBranding();

  const onHrm = pathname.startsWith("/hrm") || pathname.startsWith("/employees");
  const onUsers = pathname.startsWith("/users") || pathname.startsWith("/roles");
  const [openGroup, setOpenGroup] = useState<"hrm" | "users" | null>(null);
  const hrmOpen = openGroup === "hrm";
  const usersOpen = openGroup === "users";

  useEffect(() => {
    if (onUsers) {
      setOpenGroup("users");
      localStorage.setItem("vision-hrm-open", "0");
      return;
    }
    if (onHrm) {
      setOpenGroup("hrm");
      localStorage.setItem("vision-hrm-open", "1");
      return;
    }
    if (localStorage.getItem("vision-hrm-open") === "1") setOpenGroup("hrm");
  }, [onHrm, onUsers]);

  function toggleGroup(group: "hrm" | "users") {
    setOpenGroup((current) => {
      const next = current === group ? null : group;
      localStorage.setItem("vision-hrm-open", next === "hrm" ? "1" : "0");
      return next;
    });
  }

  function isActive(href: string, match?: string[]) {
    if (match?.length) {
      return match.some((p) => pathname === p || pathname.startsWith(`${p}/`));
    }
    if (href === "/dashboard") return pathname === "/dashboard";
    return pathname.startsWith(href);
  }

  const visibleNav = navItems.filter((i) => auth.can(i.permission) && i.href !== "/settings");
  const settingsItem = navItems.find((i) => i.href === "/settings");
  const showSettings = settingsItem != null && auth.can(settingsItem.permission);
  const showUsers = auth.can("user.manage");
  const visibleHrm = hrmItems.filter((i) => auth.can(i.permission));

  return (
    <aside
      className={cn(
        "fixed inset-y-0 left-0 z-40 w-[260px] flex flex-col border-r transition-transform duration-200 ease-out",
        "lg:translate-x-0",
        open ? "translate-x-0" : "-translate-x-full",
      )}
      style={{ backgroundColor: "var(--shell-bg)", borderColor: "var(--shell-border)", color: "var(--shell-text)" }}
    >
      {/* Brand */}
      <div className="h-14 flex items-center justify-between border-b shrink-0 px-5" style={{ borderColor: "var(--shell-border)" }}>
        {/* Site branding, set by an administrator in Settings > Admin. */}
        <div className="flex items-center gap-2.5 min-w-0">
          {brand.logoUrl ? (
            <>
              <AppLogo size={32} className="rounded-md" />
              <div className="min-w-0">
                <p className="text-sm font-semibold leading-tight truncate text-[var(--shell-text)]" title={brand.name}>
                  {brand.name}
                </p>
                {brand.tagline && (
                  <p className="text-[10px] leading-tight truncate text-[var(--shell-text-muted)]">{brand.tagline}</p>
                )}
              </div>
            </>
          ) : (
            <AppLogo variant="wordmark" />
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          className="lg:hidden p-1.5 rounded-md text-[var(--shell-text-muted)] hover:text-[var(--shell-text)] hover:bg-[var(--shell-active)]"
          aria-label="Close menu"
        >
          <X size={18} strokeWidth={1.5} />
        </button>
      </div>

      {/* Navigation */}
      <nav className="flex-1 overflow-y-auto py-4 px-3 space-y-0">
        {visibleNav.map((item) => (
          <NavLink
            key={item.href}
            href={item.href}
            label={item.label}
            icon={item.icon}
            active={isActive(item.href, item.match)}
            onNavigate={onClose}
          />
        ))}

        {showUsers && (
          <>
            <button
              type="button"
              onClick={() => toggleGroup("users")}
              aria-expanded={usersOpen}
              className={cn(
                "relative w-full flex items-center gap-3 py-2.5 sm:py-2 px-3 text-sm rounded-md transition-colors mb-0.5 min-h-[44px] sm:min-h-0",
                onUsers
                  ? "bg-[var(--shell-active)] font-semibold text-[var(--shell-text)]"
                  : "text-[var(--shell-text-muted)] hover:bg-[var(--shell-hover)] hover:text-[var(--shell-text)]",
              )}
            >
              {onUsers && (
                <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded-r-sm bg-[var(--shell-indicator)]" />
              )}
              <UserCog size={17} strokeWidth={1.5} className="shrink-0" />
              <span className="flex-1 text-left">User Management</span>
              <ChevronDown
                size={13}
                strokeWidth={1.5}
                className={cn("shrink-0 transition-transform duration-150", usersOpen && "rotate-180")}
              />
            </button>
            <div className={cn("overflow-hidden transition-[max-height,opacity] duration-200", usersOpen ? "max-h-40 opacity-100" : "max-h-0 opacity-0")}>
              <div className="ml-4 pl-3 mt-0.5 mb-1 border-l border-[var(--shell-border)]">
                <NavLink href="/users" label="Users" icon={Users} active={pathname.startsWith("/users")} onNavigate={onClose} />
                <NavLink href="/roles" label="Roles" icon={UserCog} active={pathname.startsWith("/roles")} onNavigate={onClose} />
              </div>
            </div>
          </>
        )}

        {showSettings && settingsItem && (
          <NavLink
            href={settingsItem.href}
            label={settingsItem.label}
            icon={settingsItem.icon}
            active={isActive(settingsItem.href)}
            onNavigate={onClose}
          />
        )}

        {visibleHrm.length > 0 && (
          <>
            <button
              type="button"
              onClick={() => toggleGroup("hrm")}
              aria-expanded={hrmOpen}
              className={cn(
                "relative w-full flex items-center gap-3 py-2.5 sm:py-2 px-3 text-sm rounded-md transition-colors mb-0.5 min-h-[44px] sm:min-h-0",
                onHrm
                  ? "bg-[var(--shell-active)] font-semibold text-[var(--shell-text)]"
                  : "text-[var(--shell-text-muted)] hover:bg-[var(--shell-hover)] hover:text-[var(--shell-text)]",
              )}
            >
              {onHrm && (
                <span className="absolute left-0 top-1 bottom-1 w-0.5 rounded-r-sm bg-[var(--shell-indicator)]" />
              )}
              <Fingerprint
                size={17}
                strokeWidth={1.5}
                className={cn("shrink-0", onHrm ? "text-[var(--shell-text)]" : "text-[var(--shell-text-muted)]")}
              />
              <span className="flex-1 text-left">HRM</span>
              <ChevronDown
                size={13}
                strokeWidth={1.5}
                className={cn(
                  "shrink-0 text-[var(--shell-text-muted)] transition-transform duration-150",
                  hrmOpen && "rotate-180",
                )}
              />
            </button>
            <div
              className={cn(
                "overflow-hidden transition-[max-height,opacity] duration-200 ease-out",
                hrmOpen ? "max-h-80 opacity-100" : "max-h-0 opacity-0",
              )}
            >
              <div className="ml-4 pl-3 mt-0.5 mb-1 border-l border-[var(--shell-border)]">
                {visibleHrm.map((item) => (
                  <NavLink
                    key={item.href}
                    href={item.href}
                    label={item.label}
                    icon={item.icon}
                    active={isActive(item.href, item.match)}
                    onNavigate={onClose}
                  />
                ))}
              </div>
            </div>
          </>
        )}
      </nav>
    </aside>
  );
}
