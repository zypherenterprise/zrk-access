// @ts-check
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import withPWAInit from "@ducanh2912/next-pwa";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8000";

// Local `npm run dev` is started from frontend/, while DATABASE_URL lives in the
// repo-root .env that the Python process already loads. Prisma reads the same URL.
try {
  const text = fs.readFileSync(path.join(__dirname, "..", ".env"), "utf8");
  for (const line of text.split(/\r?\n/)) {
    const m = line.match(/^\s*(DATABASE_URL|SESSION_SECRET)\s*=\s*(.*)\s*$/);
    if (!m || process.env[m[1]]) continue;
    let value = m[2].replace(/^['"]|['"]$/g, "");
    if (m[1] === "DATABASE_URL") value = value.replace("@postgres:", "@127.0.0.1:");
    process.env[m[1]] = value;
  }
} catch {
  // Compose injects these itself. A missing root .env is fine there.
}

/** Immutable media (unique filenames) — CacheFirst so list revisits are instant. */
const MEDIA_CACHE_FIRST = {
  urlPattern: ({ url }) => {
    const p = url.pathname;
    return (
      p.startsWith("/api/captured-faces/") ||
      p.startsWith("/api/clips/media/") ||
      /^\/api\/faces\/[^/]+\/photo$/.test(p)
    );
  },
  handler: "CacheFirst",
  method: "GET",
  options: {
    cacheName: "vision-media",
    expiration: {
      maxEntries: 800,
      maxAgeSeconds: 7 * 24 * 60 * 60,
    },
    cacheableResponse: { statuses: [0, 200] },
  },
};

/** Never cache live access-control or camera data in the service worker. */
const LIVE_NETWORK_ONLY = [
  {
    urlPattern: ({ url }) => url.pathname.startsWith("/api/"),
    handler: "NetworkOnly",
    method: "GET",
  },
  {
    urlPattern: ({ url }) => url.pathname.startsWith("/video/"),
    handler: "NetworkOnly",
    method: "GET",
  },
  {
    urlPattern: ({ url }) => url.pathname.startsWith("/ws/"),
    handler: "NetworkOnly",
    method: "GET",
  },
];

const withPWA = withPWAInit({
  dest: "public",
  disable: process.env.NODE_ENV === "development",
  register: true,
  reloadOnOnline: true,
  // Do not cache navigations — admin/live views must always hit the network for HTML.
  cacheOnFrontEndNav: false,
  aggressiveFrontEndNavCaching: false,
  cacheStartUrl: false,
  fallbacks: {
    document: "/~offline",
  },
  // Don't precache the large MediaPipe wasm/model assets — they're loaded on
  // demand only by the guided-enrolment wizard, never on the kiosk path.
  buildExcludes: [/app-build-manifest\.json$/, /mediapipe\//],
  workboxOptions: {
    disableDevLogs: true,
    // Media rules must come first — later NetworkOnly would otherwise win for /api/*
    runtimeCaching: [MEDIA_CACHE_FIRST, ...LIVE_NETWORK_ONLY],
  },
});

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Repo root also has a package-lock.json (pnpm concurrently wrapper). Without
  // an explicit root, Turbopack picks the parent and nested routes (/login,
  // /monitor, …) compile to a broken chunk graph that 404s while `/` still works.
  turbopack: {
    root: __dirname,
  },

  // Emit .next/standalone — a self-contained server with ONLY the packages the
  // app actually imports, traced by @vercel/nft. The Docker runtime stage then
  // copies that instead of the whole build tree (source + full node_modules +
  // every .next artefact), which is what it used to do via `COPY --from=build
  // /app ./`. Same app, a fraction of the image: less to `docker save`/ship to
  // the site, less disk on the gate box, and a faster container start.
  //
  // Consequence: the runtime entrypoint becomes `node server.js`, NOT
  // `next start` — see frontend/Dockerfile. `.next/static` and `public/` are
  // NOT traced and must be copied alongside it explicitly.
  output: "standalone",

  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` },
      { source: "/video/:path*", destination: `${BACKEND_URL}/video/:path*` },
      { source: "/ws/:path*", destination: `${BACKEND_URL}/ws/:path*` },
    ];
  },
};

export default withPWA(nextConfig);
