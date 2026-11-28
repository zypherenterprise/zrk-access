import { NextResponse } from "next/server";
import { findLogo, getSetting, logoVersion } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  const name = (await getSetting("brand_name")) || "ZRK Access";
  const logo = findLogo();
  const ver = logoVersion(logo);
  const icons = logo
    ? [
        { src: `/api/branding/icon?s=192&v=${ver}`, sizes: "192x192", type: "image/png", purpose: "any" },
        { src: `/api/branding/icon?s=512&v=${ver}`, sizes: "512x512", type: "image/png", purpose: "any" },
        { src: `/api/branding/icon?s=512&v=${ver}`, sizes: "512x512", type: "image/png", purpose: "maskable" },
      ]
    : [
        { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
        { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
        { src: "/icons/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
      ];
  return new NextResponse(
    JSON.stringify({
      name: `${name} Gate Monitor`,
      short_name: name.slice(0, 20),
      description: "Live facial recognition access control — gate kiosk monitor",
      start_url: "/monitor",
      scope: "/",
      display: "standalone",
      orientation: "landscape",
      background_color: "#000000",
      theme_color: "#1E3A8A",
      categories: ["security", "business"],
      icons,
    }),
    { headers: { "content-type": "application/manifest+json", "cache-control": "public, max-age=60" } },
  );
}
