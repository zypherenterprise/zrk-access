# syntax=docker/dockerfile:1
# ZRK Access — Next.js frontend
FROM node:20-slim AS build
WORKDIR /app
# .npmrc must be copied alongside the manifests — it sets legacy-peer-deps=true
# for the @zxing/browser <-> @zxing/library peer mismatch (see .npmrc), and
# `npm ci` reads it from the CURRENT directory. Forgetting it here silently
# drops the flag: `npm ci` then re-enforces peer deps strictly and fails with
# an ERESOLVE error, even though `.npmrc` is committed and correct in the repo.
COPY package.json package-lock.json .npmrc ./
# Cache mount keeps npm's download cache between builds, so `npm ci` only
# re-downloads packages that actually changed in package-lock.json.
RUN --mount=type=cache,target=/root/.npm \
    npm ci \
    && rm -f node_modules/vision-ai
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
# Next.js bakes rewrite destinations at BUILD time, so BACKEND_URL must be set
# here (not just at runtime) or /api proxying falls back to localhost:8000.
ENV BACKEND_URL=http://vision:8000
# prisma generate reads this and does not connect. Compose replaces it at runtime.
ENV DATABASE_URL=postgresql://zrk_vision:zrk_vision@127.0.0.1:5432/zrk-vision
# Optional: direct-to-backend video (bypasses the Next proxy for /video only).
# Baked at build time like all NEXT_PUBLIC_* vars. docker-compose.yml passes
# this through from NEXT_PUBLIC_STREAM_URL in .env; standalone use is
#   --build-arg NEXT_PUBLIC_STREAM_URL=http://192.168.1.50:8000
ARG NEXT_PUBLIC_STREAM_URL=
ENV NEXT_PUBLIC_STREAM_URL=${NEXT_PUBLIC_STREAM_URL}
# Cache mount persists Next.js's compilation cache (.next/cache) across builds,
# so a code change recompiles only what changed instead of the whole app.
RUN --mount=type=cache,target=/app/.next/cache \
    npm run build

FROM node:20-slim AS run
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    BACKEND_URL=http://vision:8000 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# Copy ONLY the standalone server (next.config.mjs sets output: "standalone"),
# not the whole build tree. The previous `COPY --from=build /app ./` shipped the
# full node_modules, the source, and every intermediate .next artefact in the
# runtime image; standalone traces just the packages actually imported.
#
# Three copies, and all three are required — @vercel/nft traces JS imports only,
# so it does NOT pick up static assets:
#   .next/standalone  the server + traced node_modules
#   .next/static      hashed JS/CSS chunks the browser requests
#   public            icons, manifest, and the ~23 MB bundled MediaPipe assets
#                     the guided enrolment wizard loads (plus the generated sw.js)
#
# --chown=node:node so the non-root user below can also WRITE where Next expects
# to (.next/cache). COPY defaults to root-owned, which is readable but not
# writable, and a cache write failure at runtime is an unhelpful way to find out.
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
COPY --from=build --chown=node:node /app/prisma ./prisma
COPY --from=build --chown=node:node /app/node_modules/prisma ./node_modules/prisma
COPY --from=build --chown=node:node /app/node_modules/@prisma ./node_modules/@prisma
COPY --from=build --chown=node:node /app/node_modules/.prisma ./node_modules/.prisma
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# A zip built on Windows can carry CR characters. sh refuses a script whose
# shebang ends with a carriage return.
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && chmod 755 /usr/local/bin/docker-entrypoint.sh

# Drop root. The frontend only serves files and proxies to the backend; it has
# no reason to run privileged. node:20-slim ships a uid 1000 `node` user.
USER node

EXPOSE 3000
# standalone emits its own server.js — `next start` is NOT available here,
# because the next CLI is deliberately not part of the traced output.
# The entrypoint applies Prisma migrations, then starts that server.
CMD ["docker-entrypoint.sh"]
