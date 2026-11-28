import {
  Bell, Building2, Cpu, Flame, Gauge, KeyRound, LayoutGrid, MapPin, Sparkles,
  type LucideIcon,
} from "lucide-react";

/** Settings subpages. The layout sidebar and the overview cards both read this. */
export const settingsNav: {
  href: string;
  label: string;
  description: string;
  icon: LucideIcon;
  exact?: boolean;
}[] = [
  {
    href: "/settings",
    label: "Overview",
    description: "Jump to a settings page",
    icon: LayoutGrid,
    exact: true,
  },
  {
    href: "/settings/branding",
    label: "Branding",
    description: "The site name, tagline, and logo",
    icon: Building2,
  },
  {
    href: "/settings/zones",
    label: "Zones",
    description: "Areas a camera can clear a person for",
    icon: MapPin,
  },
  {
    href: "/settings/detection",
    label: "Detection",
    description: "Face, fire, and welcome announcement",
    icon: Flame,
  },
  {
    href: "/settings/captions",
    label: "AI Descriptions",
    description: "Clip captions and hazard watch words",
    icon: Sparkles,
  },
  {
    href: "/settings/security",
    label: "Security",
    description: "Kiosk PIN for the live monitor",
    icon: KeyRound,
  },
  {
    href: "/settings/hardware",
    label: "Hardware",
    description: "Door relay hold and the legacy single door",
    icon: Cpu,
  },
  {
    href: "/settings/gpu",
    label: "GPU & Performance",
    description: "Where each model runs and how much VRAM is free",
    icon: Gauge,
  },
  {
    href: "/settings/notifications",
    label: "Notifications",
    description: "Which events land in the header inbox",
    icon: Bell,
  },
];
