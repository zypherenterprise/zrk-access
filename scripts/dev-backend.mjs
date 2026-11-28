/**
 * Cross-platform backend launcher for `npm run dev` / `pnpm dev`.
 * Uses .venv (or venv) and sets PYTHONPATH so uvicorn finds backend + hrm.
 *
 * Port comes from VISION_HRM_ADMS_PORT / BACKEND_PORT in repo-root `.env`
 * (SpeedFace Cloud Server must match — often 8000 or 9665).
 *
 * If DATABASE_URL points at localhost and Postgres is down, this script
 * tries to start it (docker compose `postgres`, then Scoop/local `pg_ctl`)
 * before launching uvicorn. Set VISION_SKIP_PG_START=1 to disable.
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const isWin = process.platform === "win32";
const hrmOnly = process.argv.includes("--hrm");

function loadDotEnv(filePath) {
  if (!existsSync(filePath)) return {};
  const out = {};
  for (const raw of readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const i = line.indexOf("=");
    if (i <= 0) continue;
    const key = line.slice(0, i).trim();
    let val = line.slice(i + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

function pythonBin() {
  const candidates = isWin
    ? [
        path.join(root, ".venv", "Scripts", "python.exe"),
        path.join(root, "venv", "Scripts", "python.exe"),
      ]
    : [
        path.join(root, ".venv", "bin", "python"),
        path.join(root, "venv", "bin", "python"),
      ];
  for (const p of candidates) {
    if (existsSync(p)) return p;
  }
  return isWin ? "python" : "python3";
}

function parseDatabaseUrl(url) {
  if (!url || typeof url !== "string") return null;
  try {
    const u = new URL(url.replace(/^postgres:\/\//i, "postgresql://"));
    if (!/^postgres/i.test(u.protocol.replace(":", ""))) return null;
    return {
      host: u.hostname || "127.0.0.1",
      port: Number(u.port || 5432) || 5432,
    };
  } catch {
    return null;
  }
}

function isLocalHost(host) {
  const h = (host || "").toLowerCase();
  return (
    h === "127.0.0.1" ||
    h === "localhost" ||
    h === "::1" ||
    h === "0.0.0.0"
  );
}

function tcpOpen(host, port, timeoutMs = 800) {
  return new Promise((resolve) => {
    const socket = net.connect({ host, port }, () => {
      socket.destroy();
      resolve(true);
    });
    socket.setTimeout(timeoutMs);
    socket.on("timeout", () => {
      socket.destroy();
      resolve(false);
    });
    socket.on("error", () => {
      socket.destroy();
      resolve(false);
    });
  });
}

async function waitForTcp(host, port, attempts = 40, delayMs = 250) {
  for (let i = 0; i < attempts; i++) {
    if (await tcpOpen(host, port)) return true;
    await new Promise((r) => setTimeout(r, delayMs));
  }
  return false;
}

function which(cmd) {
  const r = spawnSync(isWin ? "where" : "which", [cmd], {
    encoding: "utf8",
    shell: false,
  });
  if (r.status !== 0) return null;
  const line = (r.stdout || "")
    .split(/\r?\n/)
    .map((s) => s.trim())
    .find(Boolean);
  return line || null;
}

function tryDockerComposePostgres() {
  const compose = path.join(root, "docker-compose.yml");
  if (!existsSync(compose)) return false;
  if (!which("docker")) return false;
  console.log("[dev-backend] Postgres down — starting docker compose postgres …");
  const r = spawnSync("docker", ["compose", "up", "-d", "postgres"], {
    cwd: root,
    encoding: "utf8",
    shell: false,
  });
  if (r.status !== 0) {
    const err = (r.stderr || r.stdout || "").trim();
    console.warn(
      `[dev-backend] docker compose postgres failed: ${err.slice(0, 200)}`,
    );
    return false;
  }
  return true;
}

function candidatePgDataDirs(envMap) {
  const home = os.homedir();
  const dirs = [];
  for (const key of ["PGDATA", "POSTGRES_DATA", "VISION_PGDATA"]) {
    const v = (envMap[key] || process.env[key] || "").trim();
    if (v) dirs.push(v);
  }
  dirs.push(
    path.join(home, "scoop", "apps", "postgresql", "current", "data"),
    path.join(home, "scoop", "persist", "postgresql", "data"),
    path.join("C:", "Program Files", "PostgreSQL", "16", "data"),
    path.join("C:", "Program Files", "PostgreSQL", "17", "data"),
    path.join("C:", "Program Files", "PostgreSQL", "18", "data"),
    "/var/lib/postgresql/data",
    "/usr/local/var/postgres",
  );
  return [...new Set(dirs.filter((d) => d && existsSync(d)))];
}

function tryPgCtlStart(envMap) {
  const pgCtl = which("pg_ctl") || which("pg_ctl.exe");
  if (!pgCtl) return false;
  const dataDirs = candidatePgDataDirs(envMap);
  if (!dataDirs.length) {
    console.warn(
      "[dev-backend] pg_ctl found but no data directory — set PGDATA in .env",
    );
    return false;
  }
  for (const dataDir of dataDirs) {
    const status = spawnSync(pgCtl, ["status", "-D", dataDir], {
      encoding: "utf8",
      shell: false,
    });
    const out = `${status.stdout || ""}${status.stderr || ""}`;
    if (/server is running/i.test(out)) {
      console.log(`[dev-backend] pg_ctl reports already running (${dataDir})`);
      return true;
    }
    console.log(`[dev-backend] Postgres down — pg_ctl start -D ${dataDir} …`);
    const start = spawnSync(
      pgCtl,
      ["start", "-D", dataDir, "-w", "-t", "30"],
      { encoding: "utf8", shell: false },
    );
    const startOut = `${start.stdout || ""}${start.stderr || ""}`;
    if (
      start.status === 0 ||
      /server (is already|starting|started)/i.test(startOut)
    ) {
      return true;
    }
    console.warn(
      `[dev-backend] pg_ctl start failed for ${dataDir}: ${startOut.trim().slice(0, 200)}`,
    );
  }
  return false;
}

async function ensurePostgres(envMap) {
  const skip =
    (process.env.VISION_SKIP_PG_START || envMap.VISION_SKIP_PG_START || "0") ===
    "1";
  const url = process.env.DATABASE_URL || envMap.DATABASE_URL || "";
  const parsed = parseDatabaseUrl(url);
  if (!parsed) {
    if (!url) {
      console.warn(
        "[dev-backend] DATABASE_URL unset — backend will fail until Postgres is configured",
      );
    }
    return;
  }
  if (!isLocalHost(parsed.host)) {
    if (!(await tcpOpen(parsed.host, parsed.port))) {
      console.warn(
        `[dev-backend] Postgres at ${parsed.host}:${parsed.port} is unreachable (not local — not auto-started)`,
      );
    }
    return;
  }
  if (await tcpOpen(parsed.host, parsed.port)) {
    return;
  }
  if (skip) {
    console.warn(
      `[dev-backend] Postgres ${parsed.host}:${parsed.port} is down (VISION_SKIP_PG_START=1)`,
    );
    return;
  }

  let started = tryDockerComposePostgres();
  if (!started) started = tryPgCtlStart(envMap);

  if (!started) {
    console.error(
      `[dev-backend] Postgres is down on ${parsed.host}:${parsed.port} and could not be started.\n` +
        `  Fix: start Scoop/local Postgres (pg_ctl), or \`docker compose up -d postgres\`,\n` +
        `  or set PGDATA / DATABASE_URL. Then re-run pnpm dev.`,
    );
    process.exit(1);
  }

  const ok = await waitForTcp(parsed.host, parsed.port);
  if (!ok) {
    console.error(
      `[dev-backend] Started Postgres but ${parsed.host}:${parsed.port} never became ready`,
    );
    process.exit(1);
  }
  console.log(`[dev-backend] Postgres ready on ${parsed.host}:${parsed.port}`);
}

async function main() {
  const fileEnv = {
    ...loadDotEnv(path.join(root, ".env")),
    ...loadDotEnv(path.join(root, ".env.local")),
  };

  await ensurePostgres(fileEnv);

  const port =
    String(
      process.env.VISION_HRM_ADMS_PORT ||
        process.env.BACKEND_PORT ||
        fileEnv.VISION_HRM_ADMS_PORT ||
        fileEnv.BACKEND_PORT ||
        "8000",
    ).replace(/\D/g, "") || "8000";

  const py = pythonBin();
  const env = {
    ...process.env,
    ...fileEnv,
    PYTHONPATH: [path.join(root, "backend"), path.join(root, "vision"), root, process.env.PYTHONPATH || ""]
      .filter(Boolean)
      .join(path.delimiter),
    PYTHONUNBUFFERED: "1",
    VISION_HRM_ADMS_PORT: port,
    VIRTUAL_ENV: path.join(
      root,
      existsSync(path.join(root, ".venv")) ? ".venv" : "venv",
    ),
    PYTHONEXECUTABLE: py,
  };

  const wantReload =
    (process.env.VISION_DEV_RELOAD || fileEnv.VISION_DEV_RELOAD || "1") !== "0";
  const args = hrmOnly
    ? [
        path.join(root, "scripts", "run_hrm_stack.py"),
        "--host",
        "0.0.0.0",
        "--port",
        port,
      ]
    : wantReload
      ? [
          "-m",
          "uvicorn",
          "backend.main:app",
          "--reload",
          "--host",
          "0.0.0.0",
          "--port",
          port,
        ]
      : [
          "-m",
          "uvicorn",
          "backend.main:app",
          "--host",
          "0.0.0.0",
          "--port",
          port,
        ];

  console.log(
    `[dev-backend] listening on 0.0.0.0:${port}` +
      (hrmOnly ? "" : wantReload ? " (reload)" : " (no-reload)"),
  );

  const child = spawn(py, args, {
    cwd: root,
    env,
    stdio: "inherit",
    shell: false,
  });

  child.on("exit", (code, signal) => {
    if (signal) process.kill(process.pid, signal);
    process.exit(code ?? 1);
  });

  for (const sig of ["SIGINT", "SIGTERM"]) {
    process.on(sig, () => {
      if (!child.killed) child.kill(sig);
    });
  }
}

main().catch((err) => {
  console.error("[dev-backend]", err);
  process.exit(1);
});
