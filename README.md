# ZRK Access — Face Recognition Access Control System

A real-time face recognition access control system built for industrial facilities. It uses a USB webcam to detect faces, matches them against enrolled employees, and logs access events with zone-based authorization.

---

## What It Does

- **Live face detection and recognition** — the camera continuously looks for faces and identifies them in real time.
- **Zone-based access control** — you define locations (e.g. "Main Entrance", "Production Floor") and decide which employees can enter each zone. If someone is recognized but not authorized for that zone, the door stays locked and an alert is triggered.
- **Three recognition states:**
  - **Authorized** — recognized employee, cleared for this zone → access granted.
  - **Zone Violation** — recognized employee, but NOT cleared for this zone → access denied, alert sent.
  - **Unknown Person** — face detected but not in the system → access denied, alert sent, face crop saved.
- **Admin dashboard** — overview of access events, alerts, live camera status, and employee management.
- **Live kiosk monitor** — PIN-protected full-screen display at `/monitor` for gate tablets. Shows the camera feed and an identity card when someone is detected.

---

## Hardware You Will Need

| Component | Purpose |
|-----------|---------|
| PC / laptop with USB port | Runs the backend and frontend |
| USB webcam or IP camera (RTSP) | Captures faces at the entrance |

---

## Software Requirements

- **Python 3.10 or newer** — [download here](https://www.python.org/downloads/)
- **Node.js 18 or newer** — [download here](https://nodejs.org/)

---

## Installation

### Step 1 — Clone the repository

```bash
git clone https://github.com/mrsmartkhalil/visionAI.git
cd visionAI
```

### Step 2 — Set up the Python backend

Create a virtual environment (recommended so the packages don't mix with your system Python):

```bash
python -m venv venv

# On Windows:
venv\Scripts\activate

# On macOS / Linux:
source venv/bin/activate
```

Install the required packages:

```bash
pip install -r requirements.txt
```

> **GPU acceleration (optional):** If you have an NVIDIA GPU, replace `onnxruntime` with `onnxruntime-gpu`. On Windows with a non-NVIDIA GPU, `onnxruntime-directml` works with AMD and Intel GPUs.

### Step 3 — Check the AI models are present

**The models are committed to the repository — there is nothing to download.** After
cloning you should already have all four (~76 MB total):

```bash
ls models/yunet/face_detection_yunet_2023mar.onnx        # face detector,   ~230 KB
ls models/insightface/models/buffalo_sc/w600k_mbf.onnx   # face embedding,  ~16 MB
ls models/fire/fire_smoke.onnx                           # fire/smoke,      ~55 MB
ls models/yolo/yolo11n.pt                                # object detection, ~5 MB (off by default)
```

If any are missing, your checkout is incomplete — re-clone rather than hunting for
replacements, since the face-embedding model in particular must match the one every
employee was enrolled against.

### Step 4 — Create your configuration file

```bash
cp .env.example .env
```

Then open `.env` and set the three required values. `SESSION_SECRET` signs every
session cookie, so generate a unique one per deployment:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Fill in `SESSION_SECRET`, `ADMIN_PASS`, and `APP_PIN`. The Docker stack refuses to
start until they are set — this system opens a physical door, and a shared or
default secret lets anyone forge an administrator session.

### Step 5 — Set up the frontend

```bash
cd frontend
npm install
cd ..
```

---

## Deploying with Docker (recommended for a real site)

This is how the system is actually deployed. It needs Docker Engine with the Compose
plugin, and only Steps 1, 3 and 4 above — no Python venv, no `npm install`.

> **GPU inference.** The backend now runs ArcFace and the fire/plate detectors on an
> NVIDIA GPU, so the host also needs **nvidia-container-toolkit** — `docker compose`
> reserves a GPU and will refuse to start without it. Face *detection* (YuNet) stays on
> the CPU and cannot move; see `CLAUDE.md` §"GPU inference & the VRAM budget".
>
> **Migrating an existing CPU deployment? Follow
> [`docs/gpu-migration-runbook.md`](docs/gpu-migration-runbook.md)** — staged install,
> verification, risk register and rollback. Do not just run `./deploy.sh`.
>
> For a site with no NVIDIA card: set `VISIONAI_GPU=0` in `.env` and comment out the
> `deploy.resources.reservations.devices` block in `docker-compose.yml`.

```bash
./deploy.sh
```

That builds both images, swaps the containers, and waits until the backend reports
healthy before returning. Then open `http://localhost:3000`.

Day-to-day operations:

```bash
./deploy.sh                 # after a git pull — build, swap, verify
./deploy.sh --no-build      # after editing .env only (no rebuild needed)
docker compose ps           # health status of both services
docker compose logs -f vision
docker compose restart vision   # picks up edited Python without a rebuild
docker compose down
scripts/backup.sh           # snapshot the identity store + database
```

**Where configuration lives.** Two layers, and the split matters:

| | File | Contains | Applying a change |
|---|---|---|---|
| Per-site | `.env` | secrets, HW-584 address, timezone, ports, caption settings | `./deploy.sh --no-build` |
| Tuned | `docker-compose.yml` | detection geometry, inference rate, thresholds | `docker compose up -d` |

The values in `docker-compose.yml` are measured, with the rationale in the comments
beside them — they are not per-site preferences. `.env` is where a new deployment
differs. Anything in `.env` takes effect on a restart **except** `NEXT_PUBLIC_STREAM_URL`,
which is baked into the frontend at build time and needs a rebuild.

> ⚠️ **Docker passes through no camera and no serial device.** A container deployment
> recognizes faces and logs events, but a **USB webcam** and a **directly-wired relay**
> only work on a **Linux host** after uncommenting `devices:` for `/dev/video0` and
> `/dev/ttyUSB0`. On Windows/macOS Docker Desktop, USB passthrough is impossible.
> An **RTSP/IP camera works as-is** (it is just a URL), and the HW-584 relay is reached
> over the network rather than a serial port, so the normal deployment is unaffected.

**Backups.** Employee identity is **not** in the database — it is the `embeddings/`
directory of NumPy vectors. Losing it means physically re-enrolling every employee.
`scripts/backup.sh` archives `embeddings/`, `faces/`, the database (via a consistent
SQLite snapshot, safe while running) and `.env`. Schedule it.

---

## Running the System (development, without Docker)

**One command** (from the repo root — starts backend `:8000` + frontend `:3000`):

```bash
npm install          # once — installs concurrently
npm run dev          # or: pnpm dev
```

Dashboard: `http://localhost:3000` · API: `http://localhost:8000`  
Login uses `ADMIN_USER` / `ADMIN_PASS` from `.env`.

Requires a Python venv at `.venv` (or `venv`) with `pip install -r requirements.txt`.  
HRM/ADMS-only (no cameras): `npm run dev:hrm`.

Or run the two processes yourself:

**Terminal 1 — backend:**

```bash
# Make sure your virtual environment is active
uvicorn backend.main:app --reload --port 8000
```

**Terminal 2 — frontend:**

```bash
cd frontend
npm run dev
```

## Using the Dashboard

Once you are logged in, here is what each page does:

- **Dashboard** — overview showing enrolled employees, access events today, active cameras, and open alerts. Has a chart of the last 30 days of access events.
- **Live Monitor** (`/monitor`) — PIN-protected kiosk view for gate tablets. Shows the camera feed and a floating identity card whenever a face is detected.
- **Employees** — add new employees by capturing their face with the camera or uploading a photo. Assign which zones they are allowed to access.
- **Access Logs** — complete history of every access event with photo, timestamp, zone, and result (authorized/zone violation/unknown). You can filter by status and export to CSV.
- **Alerts** — system-generated alerts for zone violations and unknown persons. Dismiss when reviewed.
- **Cameras** — manage camera configurations and assign which zone each camera monitors.
- **Zones** — define access zones for your facility. These are the locations you assign to cameras and employees.
- **Settings → Security** — change the monitor kiosk PIN (stored hashed in SQLite; live monitors auto-lock within a few seconds).

---

## Enrolling Employees

1. Go to **Employees** and click **Enroll Employee**.
2. Type the employee's full name.
3. Select which zones they are authorized for (leave empty to allow all zones).
4. Take a photo: either upload an existing photo or click **Camera** to capture directly from the live feed.
5. Click **Enroll**. The system registers the face and the employee will be recognized from the next camera frame.

**Tips for a good enrollment photo:**
- Face the camera directly (frontal view).
- Good lighting — avoid strong backlighting.
- Only one face in the frame.
- The clearer the photo, the more accurate the recognition.

---

## Setting Up Zones

1. Go to **Zones** in the sidebar.
2. Click **Add Zone** and enter a name like "Main Entrance" or "Production Floor A".
3. Go to **Cameras** and edit the default camera to assign it to a zone.
4. When you enroll an employee, select which zones they can access.

Now when a face is recognized, the system checks whether the employee is cleared for the zone the camera is monitoring. If not, it logs a zone violation.

---

## Troubleshooting

**Camera not working:**
- Make sure no other application (e.g. Zoom, Teams) is using the camera.
- The backend defaults to camera index `0`. If you have multiple cameras, you may need to change the index in `backend/main.py`.

**Face not recognized:**
- Re-enroll with a better photo: face the camera directly, ensure good lighting.
- Make sure only one face is visible during enrollment.

**Backend port already in use:**
- Another instance of the backend is already running. Stop it first, or run on a different port with `--port 8001`.

---

## Environment Variables

Copy `.env.example` to `.env` in the **repo root** (backend auth and PIN settings):

```bash
cp .env.example .env
# Edit ADMIN_USER, ADMIN_PASS, APP_PIN, SESSION_SECRET
```

Restart the backend after changes. See [Access control](#access-control) for details.

**Frontend only** (optional): if the browser must call the backend directly instead of same-origin proxy, copy `frontend/.env.local.example` to `frontend/.env.local` and set `NEXT_PUBLIC_API_URL`.

---

## Project Structure

```
visionAI/
├── backend/
│   ├── main.py          # FastAPI server — REST API, WebSocket, camera loop
│   ├── auth.py          # Admin login + monitor PIN sessions
│   ├── env_loader.py    # Loads repo-root .env
│   └── database.py      # SQLite — access logs, alerts, cameras, zones
├── core/
│   ├── pipeline.py      # Vision pipeline — detection + recognition
│   └── utils.py         # Shared paths and face alignment utilities
├── face_detection/
│   └── yunet.py         # YuNet face detector wrapper
├── face_recognition/
│   ├── recognize.py     # ArcFace recognition with identity cache
│   └── register.py      # Face enrollment (register / delete)
├── object_detection/
│   └── detect.py        # YOLO object detector wrapper
├── models/              # AI model files (downloaded separately)
├── frontend/
│   └── src/
│       ├── app/         # Next.js pages (dashboard, login, monitor, settings)
│       ├── components/  # UI components (AccessGate, layout, etc.)
│       └── lib/         # API client utilities
├── docker-compose.yml
├── .env.example
└── requirements.txt
```

---

## Access control

Admin and monitor use **separate session cookies** so changing the kiosk PIN never signs out the admin panel.

| Who | Cookie | How to unlock |
|-----|--------|----------------|
| **Admin** | `vision_admin_session` | `/login` with `ADMIN_USER` / `ADMIN_PASS` |
| **Gate kiosk** | `vision_monitor_session` | PIN at `/monitor` (set in **Settings → Security**) |

### Admin panel

1. Open `/login` or click **Admin Login** on the home page.
2. Sign in with credentials from `.env`.
3. Use **Lock session** in the header to sign out. The dashboard stays signed in while you change the monitor PIN.

### Live monitor (kiosk)

1. Open `/monitor` and enter the PIN.
2. Open monitors auto-lock within ~3 seconds when the PIN is changed in **Settings → Security**.
3. Tap **Lock** on the monitor to return to the PIN screen (does not affect admin login).

### Environment variables

| Variable | Purpose |
|----------|---------|
| `ADMIN_USER` / `ADMIN_PASS` | Admin panel login |
| `APP_PIN` | Initial monitor PIN (seeded to DB on first run; change later in Settings → Security) |
| `SESSION_SECRET` | Signs session cookies — use a long random string in production |
| `COOKIE_SECURE` | `1` on HTTPS, `0` on local HTTP |

### Security notes

- Failed PIN attempts are rate-limited (5 per IP per 15 minutes).
- PIN values are never logged.
- Cookies are `httpOnly`, `secure` (when `COOKIE_SECURE=1`), and `SameSite=Lax`.

---

## License

This project is for educational and demonstration purposes.
