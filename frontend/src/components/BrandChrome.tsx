"use client";

import { useEffect } from "react";
import { useBranding } from "@/lib/branding";

/**
 * Points the browser tab favicon, the Apple touch icon, and the Web App
 * Manifest (what "Install app" / Add to Home Screen uses) at the
 * administrator's uploaded logo. Without this, those stay on the bundled
 * /icons files even after Settings ▸ Branding is saved.
 *
 * Already-installed PWAs keep the icon the OS cached at install time; a
 * reinstall (or clearing the site data) is what updates those.
 */
export function BrandChrome() {
  const { logoUrl, logoVersion, name } = useBranding();

  useEffect(() => {
    const v = logoVersion || "0";
    const hasLogo = Boolean(logoUrl);
    const icon192 = hasLogo ? `/api/branding/icon?s=192&v=${v}` : "/logos/favicon.jpg";
    const icon512 = hasLogo ? `/api/branding/icon?s=512&v=${v}` : "/logos/favicon.jpg";
    const apple = hasLogo ? `/api/branding/icon?s=180&v=${v}` : "/logos/favicon.jpg";

    document.querySelectorAll<HTMLLinkElement>('link[rel="icon"]').forEach((el) => {
      const sizes = el.sizes?.toString() ?? "";
      el.href = sizes.includes("512") ? icon512 : icon192;
    });

    let appleLink = document.querySelector<HTMLLinkElement>('link[rel="apple-touch-icon"]');
    if (!appleLink) {
      appleLink = document.createElement("link");
      appleLink.rel = "apple-touch-icon";
      document.head.appendChild(appleLink);
    }
    appleLink.href = apple;

    const manifests = document.querySelectorAll<HTMLLinkElement>('link[rel="manifest"]');
    if (manifests.length === 0) {
      const created = document.createElement("link");
      created.rel = "manifest";
      document.head.appendChild(created);
      created.href = `/api/branding/webmanifest?v=${v}`;
    } else {
      manifests.forEach((el) => {
        el.href = `/api/branding/webmanifest?v=${v}`;
      });
    }

    const appleTitle = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (appleTitle && name) appleTitle.setAttribute("content", name);
  }, [logoUrl, logoVersion, name]);

  return null;
}
