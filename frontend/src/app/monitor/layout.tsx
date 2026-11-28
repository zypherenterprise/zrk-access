import type { Metadata, Viewport } from "next";
import { AccessGate } from "@/components/AccessGate";

/** Kiosk route, optimized for a landscape gate tablet PWA install. */
export const metadata: Metadata = {
  title: "ZRK Access · Live Monitor",
  description: "Full-screen gate access monitor",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  userScalable: false,
  viewportFit: "cover",
  themeColor: "#000000",
};

export default function MonitorLayout({ children }: { children: React.ReactNode }) {
  return <AccessGate>{children}</AccessGate>;
}
