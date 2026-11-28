import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import { BrandingProvider } from "@/lib/branding";
import { BrandChrome } from "@/components/BrandChrome";
import { CsrfBoot } from "@/components/CsrfBoot";
import "./globals.css";

// Self-hosted Inter (latin 400/500/600/700). next/font/google fetches
// fonts.googleapis.com at `next build` time, that DNS lookup is what
// failed the Docker frontend image on a site with no/unstable outbound
// DNS (`getaddrinfo EAI_AGAIN fonts.googleapis.com`). Local files keep
// the same --font-inter CSS variable and need no network at build.
const inter = localFont({
  src: [
    { path: "./fonts/Inter-Regular.woff2",  weight: "400", style: "normal" },
    { path: "./fonts/Inter-Medium.woff2",   weight: "500", style: "normal" },
    { path: "./fonts/Inter-SemiBold.woff2", weight: "600", style: "normal" },
    { path: "./fonts/Inter-Bold.woff2",     weight: "700", style: "normal" },
  ],
  variable: "--font-inter",
  display: "swap",
});

export const metadata: Metadata = {
  title: "ZRK Access",
  description: "Enterprise facial recognition access control system",
  applicationName: "ZRK Access",
  manifest: "/api/branding/webmanifest",
  appleWebApp: {
    capable: true,
    title: "ZRK Access",
    statusBarStyle: "black-translucent",
  },
  icons: {
    icon: [
      { url: "/logos/favicon.jpg", sizes: "any", type: "image/jpeg" },
    ],
    apple: [{ url: "/logos/favicon.jpg", type: "image/jpeg" }],
  },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 5,
  viewportFit: "cover",
  themeColor: "#111111",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={inter.variable} suppressHydrationWarning>
      <head>
        {/* Apply the saved theme before paint to avoid a flash of the wrong theme. */}
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){try{var t=localStorage.getItem('vision-theme');var d=t==='dark'||((!t||t==='system')&&window.matchMedia('(prefers-color-scheme: dark)').matches);document.documentElement.classList.toggle('dark',d);}catch(e){}})();`,
          }}
        />
        <meta name="apple-mobile-web-app-capable" content="yes" />
        <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
        <meta name="apple-mobile-web-app-title" content="ZRK Access" />
        <link rel="apple-touch-icon" href="/logos/favicon.jpg" />
        {/* Swap the tab / install icons to the uploaded logo before paint.
            BrandChrome repeats this after a Settings save so it is not a reload. */}
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){try{fetch('/api/branding',{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(d){if(!d)return;var v=d.logo_version||'0';if(d.logo_url){document.querySelectorAll('link[rel="icon"]').forEach(function(el){el.href='/api/branding/icon?s=192&v='+v;});var a=document.querySelector('link[rel="apple-touch-icon"]');if(a)a.href='/api/branding/icon?s=180&v='+v;}var m=document.querySelector('link[rel="manifest"]');if(m)m.href='/api/branding/webmanifest?v='+v;}).catch(function(){});}catch(e){}})();`,
          }}
        />
      </head>
      <body suppressHydrationWarning className="bg-background text-foreground font-sans antialiased">
        <BrandingProvider>
          <CsrfBoot />
          <BrandChrome />
          {children}
        </BrandingProvider>
      </body>
    </html>
  );
}
