# CLAUDE.md

Guidance for working in this repo. Keep it current when you change architecture or the facts below.

## What this is

**ZRK Access** is a face-recognition **door access-control** system for an industrial facility. A camera watches a door; the backend detects faces, recognizes enrolled employees, checks whether the person is cleared for that camera's *zone*, and if so tells an HW-584 Ethernet relay to unlock the door. Everything else (dashboard, kiosk monitor, logs, alerts) exists to operate and audit that one loop.

Three access outcomes drive all downstream behaviour:
- **authorized** — recognized AND cleared for the camera's zone → relay unlocks.
- **unauthorized** (zone violation) — recognized but wrong zone → stays locked, alert.
- **missing** (unknown person) — not enrolled → stays locked, alert, face crop saved for later enrollment.

Each camera now exposes a **capability grid** of four independent on/off flags — Face
Recognition, Fire & Smoke, Shutter Monitoring, Vehicle (ANPR) — rather than one exclusive
mode, so a camera pays inference cost only for what it actually needs. **The only exclusivity
rule left is Face ↔ Fire & Smoke** (one detector occupies the inference tick); Shutter and
Vehicle combine freely with either, and with each other. See §"Per-camera capability grid".

The system also has a **second detection pipeline**: fire & smoke, selected per camera via
`fire_enabled`. Everything downstream (logs, clips, alerts) is shared with face; only the
detector changes — see §"Fire & smoke mode". **Container shutter monitoring** is a third,
independent pipeline (`shutters_enabled`, backed by per-row `shutters.enabled`) that runs
alongside face/fire on every camera that has a shutter configured — see §"Shutter monitoring".

A **vehicle authorization (ANPR)** pipeline runs per camera via `vehicle_enabled`: a YOLO plate
detector + PaddleOCR read a plate, a few frames of temporal voting confirm the reading, and it's
checked against the same vehicle registry Phase 1 built. Confirmed events log to
`vehicle_access_logs`, show a live-monitor card, and speak "Vehicle Entered" — but **do not yet
drive the relay** (see §"Vehicle authorization (ANPR)" for the full phase breakdown and what's
still not built).

## Run it

Two processes (see `README.md` for full setup). Python 3.10+ and Node 18+.

```bash
# Vision process (repo root, venv active). Downloads missing models on first run.
# On a dev PC this still listens on port 8000 so Next.js can proxy video and recognition.
uvicorn backend.main:app --reload --port 8000        # http://localhost:8000

# Frontend — the product. Office screens and login live here.
cd frontend && npm run dev                            # http://localhost:3000
```

On a dev PC both processes stay on the host. In Docker the vision container is not
published. The frontend container publishes port 3000 for people and port 8000 for the
SpeedFace reader's Cloud Server. Port 8000 reaches Next.js, which forwards `/iclock` to
the vision container. Office JSON (people, zones, logs, vehicles, lifters, settings) is
answered by Next.js and Prisma. Face enrollment, live video, the relay pulse, and the
SpeedFace TCP worker stay in Python because Next.js cannot do that work. Those Python
routes are still in `backend/main.py` because the Next.js screens call them.

Default admin login: `admin` / `vision2024` at `/login` (seeded from `ADMIN_USER` /
`ADMIN_PASS` on first boot into `system_settings`, then changeable in Settings ▸
Your account). Non-admin staff sign in at `/user/login` and request access at
`/user/signup`; the administrator approves them and picks an access bundle in
Settings ▸ Admin — see §"Access control".

On the development PC, `create-deployment.ps1` builds `deployment.zip` (source, models, compose, and the shell scripts, without `.env` or face data). Upload that zip to the Linux server, unzip it, and run `./deploy.sh`. Choice 1 is the live site (screens on 3000, reader on 8000). Choice 2 is a staging copy (screens on 2000, reader on 2800) with its own database. The Next.js container runs `frontend/docker-entrypoint.sh`, which applies Prisma migrations before the office app starts. `./backup.sh` archives the database, embeddings, and face photos.

Docker is the real deployment. **`./deploy.sh`** is the entry point — it preflights
`.env` and the committed models, builds while the old containers keep serving, swaps
them, then blocks until the backend's healthcheck passes (`docker compose up -d --build`
stops the old containers *before* building, so a multi-minute torch/insightface rebuild
is a multi-minute outage at the door). `./deploy.sh --no-build` for a `.env`-only change.

Runs backend + frontend with **GPU inference** (see §"GPU inference & the VRAM budget").
The host needs an NVIDIA driver plus **nvidia-container-toolkit**:

```bash
sudo apt install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker
docker compose exec vision python -c "import torch;print(torch.cuda.is_available())"
```

The compose file *reserves* a GPU, so on a host without one the stack **refuses to start**.
That is the intended trade: a GPU deployment silently degrading to CPU is invisible until
the gate feels slow, which is precisely the failure this setup exists to prevent. For a
CPU-only site, build with `VISIONAI_GPU=0` in `.env` (smaller image — no CUDA wheels) and
comment out the `reservations.devices` block.

⚠️ The compose file passes through **no camera** — a container deployment recognizes faces and logs, but a USB webcam only works on a **Linux host** after uncommenting `devices:` for `/dev/video0`. An RTSP/IP camera and the HW-584 Ethernet relay work in Docker as-is (they're just network endpoints). On Windows/macOS Docker Desktop, USB passthrough is impossible — use RTSP.

There is no test suite. Verify changes by running the backend against a camera (or RTSP URL) and watching the `/monitor` page + backend logs.

### Configuration has two layers — do not collapse them

- **`.env`** (gitignored, per-site) — secrets, `HW584_HOST`, `TZ`, port binds, caption
  settings. `docker-compose.yml` injects the whole file via `env_file:`, and bare metal
  reads the same file through python-dotenv.
- **`docker-compose.yml` `environment:`** — the tuned vision constants (`INFER_*`,
  `INFERENCE_*`, thresholds). Measured values with their rationale in the adjacent
  comments, pinned so a site without a complete `.env` cannot silently run different
  detection geometry. `environment:` overrides `env_file:`, so a tuned constant always
  wins over a stray copy in `.env`.

Historically **every** key was a literal in `environment:`, which made `.env` silently
dead under Docker: an operator could edit it, restart, and see nothing change. When you
add a knob, decide which layer owns it — and if its **code default is wrong inside a
container** (as with `VISION_CAPTION_URL`, where `127.0.0.1` means the backend container
rather than the Ollama host), give it a container-correct default in compose via
`${VAR:-docker-default}` so `.env` can still override it.

`SESSION_SECRET`, `ADMIN_PASS` and `APP_PIN` use `${VAR:?message}` — **compose refuses to
start** when they are unset. This replaced a committed default `SESSION_SECRET`, which
meant anyone with a copy of the repo could forge an admin cookie against any deployment.

### Deployment facts worth not rediscovering

- **`datasets/` (~7.3 GB) and `fire_demo/` are in `.dockerignore`.** They are training
  data, imported by nothing at runtime. Before they were excluded, every build uploaded
  all of it to the daemon as build context *before the first instruction ran*.
- **Both images are multi-stage.** The backend builds into `/opt/venv` with
  `build-essential`+`cmake` (insightface compiles Cython) and the runtime copies only the
  venv — the compiler never shipped. The frontend uses Next's `output: "standalone"`, so
  its runtime stage copies the traced server instead of the whole build tree; that also
  means the entrypoint is **`node server.js`, not `next start`**, and `.next/static` plus
  `public/` must be copied explicitly (`@vercel/nft` traces JS imports, not static assets).
- **Log rotation is configured in compose** (`x-logging`, 10 MB × 5). Un-rotated, this
  backend's per-pass diagnostics fill the disk on a 24/7 gate months after install, with
  no other symptom.
- **`init: true`** reaps the `ffmpeg` child that `imageio-ffmpeg` spawns per event clip;
  as PID 1, uvicorn does not.
- **Source dirs are bind-mounted `:ro`**, so `docker compose restart vision` picks up a
  `git pull` without a rebuild. Detector packages are one mount, `./vision`. `./backend`
  cannot be read-only — `captured_faces/`, `clips/` and `profiles/` live inside it. The
  biometric store is `./data/embeddings` and `./data/faces` (read-write).
- **`scripts/backup.sh` archives `data/embeddings/` + `data/faces/` + a Postgres dump +
  `.env`**, and deliberately skips `captured_faces/` (bulk, retention-pruned, evidence
  rather than configuration). Separate from — and belt to the braces of — the in-app
  `backend/enrollment_backup.py` (see that section).
- **`requirements.txt` carries upper bounds (`<N`) on every line, on purpose.** They used to
  be open-ended `>=`, which already carried this project across numpy 1→2 and opencv 4→5
  without anyone choosing to. On a system that opens a door, a rebuild months later should
  produce the software that was tested. Raise a cap deliberately, after testing recognition
  against a real camera. For a byte-reproducible build, `pip freeze` from a known-good image
  into a lockfile instead.
- **`.env.example` is the annotated per-site template.** Copy it to `.env` on a new machine;
  `docker-compose.yml` injects the whole file, and bare metal reads the same file through
  `backend/env_loader.py` (which loads `.env` then `.env.local`, **before** any auth config
  is read — the import order matters, which is why it is its own module).

### Keeping it up 24/7 — `scripts/install-host-autostart.sh`

`sudo ./scripts/install-host-autostart.sh` on the Linux deployment host installs
`scripts/systemd/*` and wires the whole boot/recovery story. It exists because
`restart: unless-stopped` alone does **not** cover the ways this box actually goes dark:

- `visionai.service` (oneshot + `RemainAfterExit`) runs `docker compose up -d` at boot, and
  `systemctl enable docker` makes sure the daemon is there first.
- **Sleep/suspend/hibernate targets are masked and `logind` is set to ignore lid and idle.**
  A desktop power policy taking the door offline is a real failure mode and has no other symptom.
- `visionai-watchdog.timer` probes every minute and recovers from a container that exited, an
  accidental `docker stop`, or a **Docker `unhealthy` state — which compose does not restart on
  its own.** That last one is the reason the watchdog is not redundant with `restart:`.
- `ollama-watchdog.timer` does the same for the captioning host process (`curl /api/tags`,
  restart the unit if it does not answer). Ollama runs as a *host* process, so nothing in
  compose supervises it; without this a wedged Ollama silently stops all captions.
- `VISIONAI_ROOT` overrides the repo path (the units default to `/opt/visionAI`).

`scripts/install-gpu.ps1` and `scripts/start-gpu.ps1` are **deprecated stubs** — the client
deployment is CPU-only under Docker. Don't reach for them.

## Layout

Python packages for detection and recognition live under `vision/` (`core`, `face_detection`, `face_recognition`, `fire_detection`, `plate_detection`, `plate_recognition`, `object_detection`, `lifter_detection`, `shutter_detection`). That directory is on `PYTHONPATH`, so imports stay `import core` / `import plate_detection`. The biometric store is `data/embeddings` and `data/faces`.

```
backend/main.py      FastAPI: REST + MJPEG stream + WS, CameraWorker threads, relay driver, ClipRecorder
backend/database.py  PostgreSQL database `zrk-vision` (`DATABASE_URL`, user `zrk_vision`, psycopg pool). The schema is owned by `frontend/prisma` (Prisma migrations). `init_db()` does not create or alter tables. Live links use ids (`cameras.zone_id`, `employee_zones.zone_id`, `lifter_zones.zone_id`). `cameras.zone_name` is the zone's current name, filled in by a join, so a rename follows the id. Event rows also store `zone_id` and show that zone's current name. People stay keyed by the face-folder `safe_name` because the embeddings live on disk; a rename rewrites those rows.
backend/auth.py               signed session cookies (admin | user | monitor-PIN), bcrypt PIN, rate limiter
backend/permissions.py        access bundles + the (path, method) -> bundle API map (see "Access control")
backend/users.py              console user accounts: signup, approval, bundles, revocation
backend/vision_mode.py        legacy global face|fire setting; superseded by per-camera face_enabled/fire_enabled (see "Per-camera capability grid")
backend/shutter_monitor.py    always-on ~1Hz thread: classifies configured shutter ROIs, confirms transitions, logs/alerts (see "Shutter monitoring")
vision/shutter_detection/classify.py model-free ROI classifier: NCC + edge-ratio + periodicity vs. calibrated open/closed references
vision/shutter_detection/confirm.py  ShutterConfirmer: k-consecutive-agreeing-ticks gate before a state change is real
backend/clip_description.py   template clip summaries, derived on read (see "Clip descriptions")
backend/hazard_flags.py       watch/ignore lists -> hazard flags on clips + log rows (see "Hazard flags")
backend/door_relay.py         legacy single-door facade over hw584_relay (DOOR_ENABLED / DOOR_HOLD_SECS)
backend/hw584_relay.py        HW-584 ENC28J60 Ethernet relay (stock 192.168.1.4 /30000)
backend/relay_arbiter.py      single owner of the door so EVERY camera can unlock without fighting
backend/relay_manager.py      N independent RelayArbiters, one per `relays` row (HW-584 only)
backend/vlm_client.py         Ollama transport for the appearance caption (downscale, sanitize, hard timeouts)
backend/caption_worker.py     one thread + bounded queue + sweep; the ONLY GPU consumer, and it is out-of-process
backend/enrollment_backup.py  debounced auto-zip of embeddings+faces+zone metadata (see "Enrollment backup")
backend/media_thumbs.py       disk-cached list-view thumbnails; every image endpoint takes ?w=
backend/env_loader.py         loads repo-root .env/.env.local BEFORE any auth config is read
backend/branding/             uploaded site logo (gitignored); name/tagline live in system_settings
vision/plate_recognition/            Pakistani plate normalization + format validation (see "Vehicle authorization (ANPR)")
vision/plate_recognition/formats.py  PlateFormat registry (Punjab/Sindh/ICT/KP/Balochistan patterns), JSON-overridable
vision/plate_recognition/normalize.py normalize_plate() (match key) · normalize_ocr_reading() (+ year strip) · display_plate()
backend/vehicle_photos/       gitignored per-vehicle photo store, same pattern as backend/profiles/
vision/plate_detection/detect.py     PlateDetector: lazy-loaded YOLO plate detector, CPU-fallback (mirrors fire_detection/detect.py)
vision/plate_detection/preprocess.py crop_plate() + preprocess_plate(): deskew, CLAHE contrast, sharpen before OCR
vision/plate_detection/ocr.py        PlateOCR: PaddleOCR wrapper, NullPlateOCR fallback if paddleocr isn't installed
vision/plate_detection/aggregate.py  PlateAggregator: IoU track + majority-vote across frames before a reading is trusted
vision/plate_detection/authorize.py  VehicleAuthorizer: registry lookup -> AUTHORIZED/DENIED/UNAUTHORIZED/REVIEW_REQUIRED + cooldown
vision/plate_detection/config.py     VISION_PLATE_* env-driven thresholds (conf, imgsz, OCR floor, aggregation, cooldown)
scripts/test_plate_pipeline.py standalone CLI: point a webcam/image at the plate detect+OCR pipeline, print readings
vision/lifter_detection/qr.py        QrReader: cv2.QRCodeDetector wrapper, filters to VAI-LFT: payloads only
vision/lifter_detection/body.py      LifterBodyDetector: CAT forklift presence gate (COCO truck proxy, or dedicated weights)
vision/lifter_detection/aggregate.py LifterAggregator: near-copy of PlateAggregator, tags each vote qr|tag
vision/lifter_detection/authorize.py LifterAuthorizer: fail-closed zone check -> AUTHORIZED/ZONE_VIOLATION/DENIED/UNAUTHORIZED/REVIEW_REQUIRED
vision/lifter_detection/normalize.py normalize_lifter_tag()/qr_payload_for(): the one canonical identity key for both channels
vision/lifter_detection/config.py    VISION_LIFTER_* env-driven thresholds, same shape as plate_detection/config.py
scripts/test_lifter_pipeline.py standalone CLI: QR + tag-number channels against a webcam/image, --qr-only to skip the model
frontend/src/components/LifterCard.tsx            the kiosk's ZONE CLEARED/ZONE VIOLATION/DENIED/REVIEW/NOT REGISTERED card, mirrors VehicleCard.tsx
frontend/src/app/(dashboard)/lifters/page.tsx      lifter registry (zone picker + QR print) + event Activity tab, mirrors vehicles/page.tsx
frontend/src/components/VehicleCard.tsx           the kiosk's ENTRY ALLOWED/DENIED/REVIEW/NOT REGISTERED card, mirrors IdentityCard.tsx
vision/core/pipeline.py     VisionPipeline: detect → identity-cache → align → recognize (per frame)
vision/core/sv_bridge.py    the ONE place Supervision is used: sv.Detections adapters, ByteTrack, box/label/trace drawing, shutter ROI polygons
vision/core/pose.py         estimate_pose(): shared head-pose estimator → 9-bin (yaw×pitch) grid
vision/core/device.py       CUDA/DirectML/CPU selection + ORT provider options, VRAM caps/reporting
vision/core/utils.py         Model paths, align_face(), ArcFace landmark template, point_in_polygon()/bbox_center_in_roi() (per-camera detection ROI)
vision/core/async_io.py     disk_io: background thread for all cv2.imwrite (keeps I/O off inference)
vision/face_detection/yunet.py       YuNet detector wrapper (INFER_WIDTH×INFER_HEIGHT, default 960×540, CPU)
vision/face_recognition/recognize.py FaceRecognizer: pose-tagged multi-embedding store + cosine matching
vision/face_recognition/register.py  FaceRegistrar: enroll / delete / quality-gate
vision/object_detection/detect.py    YOLO11n wrapper (OFF by default — see VISION_ENABLE_YOLO)
vision/fire_detection/detect.py      YOLO fire/smoke detector (lazy-loaded on first switch into fire mode)
vision/fire_detection/confirm.py     FireConfirmer: temporal k-of-n gate before an event fires
scripts/test_hw584.py         mock + live HW-584 probe
frontend/src/                 Next.js 16 app (dashboard + public /monitor kiosk)
frontend/src/lib/permissions.ts                   mirror of backend/permissions.py (bundles, route map, grant lists)
frontend/src/lib/auth-context.tsx                 one GET /api/auth/me feeding shell + sidebar + top bar
frontend/src/lib/settings-nav.tsx                 settings subpage list (sidebar + overview cards)
frontend/src/lib/branding.tsx                     site name/tagline/logo context — public read, renders before login
frontend/src/lib/theme.tsx                        hand-rolled light/dark/system provider (no next-themes dependency)
frontend/src/lib/page-search.tsx                  per-route search box in the TopBar, synced to the URL query
frontend/src/lib/live-fetch.ts                    LIVE_FETCH: the no-store + credentials RequestInit every poll uses
frontend/src/lib/designations.ts                  shared designation vocabulary (wizard + log/clip filters)
frontend/src/app/(dashboard)/settings/            overview plus one route per section; sections/ holds the page bodies
frontend/src/app/(dashboard)/settings/sections/GpuSection.tsx  live VRAM + who holds it + device placement + feed rates (see "GPU & Performance")
                                                  (+ BrandingCard and ProfileCard, rendered inside AdminSection)
frontend/src/app/user/{login,signup}/             user sign-in and access request (admin login stays at /login)
frontend/src/components/EnrollWizard.tsx          guided webcam multi-pose enrolment (MediaPipe) — camera face only
frontend/src/app/(dashboard)/employees/enroll/page.tsx  standalone camera-face enroll page
frontend/src/components/EmployeeGalleryDialog.tsx per-employee embedding gallery + augment review
frontend/src/components/DetectionModeToggle.tsx   bulk face|fire|off apply across all cameras (also at /settings/detection); shutter/vehicle are per-camera only
backend/welcome_announce.py  Settings > Detection toggle; "Welcome <name>" on the host speaker (monitor fallback)
frontend/src/lib/accessLogDisplay.tsx             shared status/thumbnail/time-ago logic — dashboard cards + access-logs table render events identically
frontend/src/app/(dashboard)/access-logs/clipShared.tsx        Clip type + formatters shared by the grid and the expanded card (own file to avoid a cycle)
frontend/src/app/(dashboard)/access-logs/ClipDetailsDialog.tsx "See more" — the centred full-size card: full description, full AI caption, metadata
frontend/src/components/DeviceCodeScanner.tsx     reads a camera's QR/barcode label live (@zxing/browser), with a camera-source picker
frontend/src/lib/zkDeviceCode.ts                  SpeedFace-V5L constants + leftover sticker parser (add-device is LAN discovery, not QR)
frontend/src/app/(dashboard)/hrm/devices/page.tsx SpeedFace-V5L registry: LAN scan, health, Test/ADMS/Set time (punches+sync are automatic)
frontend/src/app/(dashboard)/hrm/doors/page.tsx   removed from the menu; old URL redirects to SpeedFace devices (ZKTeco opens its own doors; camera relays stay on Hardware)
frontend/src/app/(dashboard)/hrm/logs/page.tsx    SpeedFace punch event log (who / result / when / which reader)
backend/hrm/zkproto.py                           Pull SDK TCP 4370 client: connect, Comm Key, health, users, attendance, templates, ADMS options
backend/hrm/adms.py                              ZK iClock/ADMS HTTP — punches + Type=9 biodata Push command queue
backend/hrm/attlog.py                            ADMS ATTLOG + SpeedFace access-transaction parser (stdlib only)
backend/hrm/enroll.py                            lab-only STARTENROLL helper + disable_pin_everywhere (product path is on-device harvest)
backend/hrm/device_ops.py                        auto sync PIN/FP, harvest FP, disable INACTIVE; never deletes factory users
backend/hrm/worker.py                            punch + harvest + periodic sync on the factory LAN
backend/hrm/net.py                               /24 TCP 4370 discovery + identify (UDP search is best-effort)
scripts/test_zk_comm.py                          live Pull-SDK + ADMS-option + ATTLOG/transaction probe (never clears the log)
frontend/src/lib/cameraCode.ts                    parses that label into ip/serial/mac/rtsp — vendor formats vary wildly
frontend/scripts/make-scan-test-labels.mjs        generates fake camera-label QR codes to test the scanner without hardware
frontend/src/components/filters/                  DateRangeFilter · StatusFilterTabs · PageSizeSelect · PaginationBar, shared by Logs and Clips
frontend/src/components/AccessGate.tsx            the anonymous kiosk PIN gate wrapping /monitor
frontend/src/components/IdentityCard.tsx          the kiosk's big authorized/unauthorized/unknown card over live video
frontend/src/components/MonitorGrid.tsx           /monitor's all-cameras-at-once grid: one self-polling tile per enabled camera (see "Live monitor: single vs grid view")
frontend/src/components/MediaViewer.tsx           zoom/rotate/download lightbox for snapshots and clips
frontend/src/components/{AppLogo,BrandName}.tsx   site mark + name, with a bundled fallback so login never renders blank
frontend/src/app/(dashboard)/vehicles/page.tsx    Vehicle registry CRUD (Registry tab) + event history (Activity tab) — see "Vehicle authorization (ANPR)"
frontend/src/app/(dashboard)/hardware/page.tsx    relay board CRUD + connectivity test — see "Multi-relay hardware management"
frontend/src/components/DetectionRoiDialog.tsx    per-camera polygon detection-area editor, opened from Add/Edit Camera — see "Per-camera detection ROI"
frontend/src/lib/vehicleTypes.ts                  vehicle type/status option lists, mirrors designations.ts
scripts/caption_clip.py       dev CLI: caption one clip/poster, tune the prompt, UTF-8 stdout
scripts/prep_dataset.py       dedup + leak-free re-split of a YOLO fire dataset
scripts/train_fire.py         GPU training recipe (refuses to run without CUDA)
scripts/eval_fire.py          confidence-threshold calibration: FP/hour vs detection
scripts/eval_attire.py        measured the attire/uniform idea and showed it does NOT work — see docs/attire-and-uniform.md
scripts/install-host-autostart.sh + scripts/systemd/   boot-start + watchdog units (see "Keeping it up 24/7")
scripts/{visionai,ollama}-watchdog.sh              the probes those timers run every minute
```

`docs/` holds design notes, and **not all of them are implemented**: `hazard-flagging.md`,
`vlm-clip-captioning.md`, `user-accounts-and-settings.md`, `multi-pose-enrollment.md`,
`flag-filtering-and-uniform-alternatives.md` (part 1) and `frontend-styling-implementation.md`
describe shipped code; **`fingerprint-remote-enrollment.md`** (repo root) is
**superseded** — product path is on-device ZK enroll + auto harvest (TCP FP + ADMS
Type=9 faces); STARTENROLL remains lab-only. **`attire-and-uniform.md` and part 2 of the flag-filtering doc are
plans that were measured and shelved** — there is no `attire` column, endpoint or UI, and
`scripts/eval_attire.py` is the evidence for why (the classifier came out anti-correlated
with ground truth). Don't cite them as behaviour.

**`docs/gpu-migration-runbook.md` is an operator runbook, not a design note** — the
step-by-step for migrating the production host to GPU inference (NVIDIA container toolkit,
build/swap, verification, risk register, rollback, and a §10 written for an AI assistant
guiding the operator). It is the document to hand someone deploying this change; the
architectural *reasoning* lives in §"GPU inference & the VRAM budget" below.

## Models & the recognition pipeline

| Stage | Model | File | Runtime |
|---|---|---|---|
| Face **detection** | YuNet (trained on WIDER FACE, by OpenCV) | `models/yunet/face_detection_yunet_2023mar.onnx` | OpenCV `FaceDetectorYN`, CPU |
| Face **embedding** | ArcFace / MobileFaceNet (InsightFace, WebFace600K) | `models/insightface/models/buffalo_sc/w600k_mbf.onnx` | ONNX Runtime |
| Object detection | YOLO11n (Ultralytics, COCO) | `models/yolo/yolo11n.pt` | PyTorch — **disabled by default** |
| Loaded, **unused** | SCRFD detector | `buffalo_sc/det_500m.onnx` | Loaded by `FaceAnalysis`, never called (YuNet detects) |

All three used models are **pretrained and downloaded** — none is trained in this repo. There is no training code. Recognition is metric-learning: a face → 512-D L2-normalized vector; matching is a **cosine similarity** (`np.dot`) against stored vectors, thresholded. Enrolling a person is a single forward pass + `np.save` — **no retraining**.

**Supervision does the plumbing; it is not a model.** `core/sv_bridge.py` is the single place
detector output is converted to `sv.Detections`, filtered, tracked and drawn. YuNet, ArcFace
and YOLO all stay exactly where they were — `sv_bridge` only normalizes their output — and
**business logic (recognition, zone clearance, relay, logging) never enters this module.**
`supervision` is pinned `>=0.25,<0.27` in `requirements.txt` so `sv.ByteTrack` stays in-tree;
0.28+ moves it to a separate `trackers` package, and the door stack must not grow a second
tracker dependency.

- **ByteTrack ids are for the overlay and association only — never identity.** `FaceResult.tracker_id`
  exists so a box keeps one number while a person walks through frame; recognition still owns who
  they are. One `sv.ByteTrack` per `CameraWorker`/`VisionPipeline` — sharing an instance mixes
  cameras' tracks. `make_byte_track()` deliberately loosens stock ByteTrack (activation 0.25,
  matching IoU 0.35, `lost_track_buffer=90`): stock is tuned for 30 fps pedestrians at 0.8 IoU,
  while this pipeline updates on the ~6–12 Hz inference tick with jittering/growing YuNet boxes
  (the small-face refine changes box size mid-track), so 0.8 minted a fresh id every few frames —
  the "#1 … #5" climb on a stationary face.
- **Motion traces are drawn on the ground, not through the face.** `TraceAnnotator` samples
  `BOTTOM_CENTER`, and a YuNet box is a *head*, so tracing it draws a line at chin height across
  the frame. `_trace_ground_xywh()` projects a synthetic ground box ~6 face-heights below the chin
  (adult stature ≈ 7 heads), clamped inside the frame; fire/smoke boxes already sit on their region
  and are traced as-is.
- **Traces key off `OverlayIdMap`, not ByteTrack.** Even loosened, ByteTrack ids churn enough that
  a trail keyed on them is one point and never draws. `OverlayIdMap` allocates a stable id per
  *recognized name*, and associates unknowns by centre distance (same idea as the access-log
  unknown tracker), expiring after 4 s.
- Box/label colours come from one `sv.ColorPalette` keyed by access state (`STATE_CLASS`:
  authorized/unauthorized/missing/fire/smoke). Note `BOX_COLORS` in `backend/main.py` are **BGR**
  and Supervision's `sv.Color` is **RGB** — `_STATE_RGB` in `sv_bridge` is the converted copy.

Per-frame flow (`core/pipeline.py::process_frame`, driven by `CameraWorker._inference_loop`):
1. Camera frame (typically 1280×720, 16:9) is resized to **`INFER_WIDTH×INFER_HEIGHT`** (default 960×540, aspect-correct) for inference.
2. **YuNet** detects faces → bbox + 5 landmarks (right-eye, left-eye, nose, right-mouth, left-mouth), in that detection space. Alignment then warps from the **undistorted original** via scaled landmarks (see §"Recognition alignment geometry").
3. **Identity cache** (IoU ≥ 0.50, TTL 1.5 s): on a hit, reuse the previous identity and **skip ArcFace**. This is the biggest CPU optimization.
4. On a miss, `align_face()` warps the face to a canonical 112×112 using the landmarks, then **ArcFace** embeds it. All cache-miss faces in a frame are embedded in **one batched call** (`recognize_batch` / `get_embeddings`) — recognition is a single model round-trip per frame regardless of face count (compute still scales with N faces, but call overhead does not). This is the main crowd-efficiency path.
5. `recognize()` takes the max cosine over the person's embeddings; match requires `score ≥ SIMILARITY_THRESHOLD` **and** `best − second_best ≥ SIMILARITY_MARGIN`. Because matching is max-over-embeddings, a **pose-diverse gallery just works** — the enrollment side (guided webcam wizard + passive gate augmentation) is what fills the pose bins; see §"Enrollment paths & the pose gallery". `AuthorizationResult`/`FaceResult` also carry `margin` (best−second), consumed by the Phase-2 augmentation gate.
6. Zone check turns "recognized" into "authorized/unauthorized" (`_inference_loop`, against a zone map refreshed every 30 s).
7. Debounce (3 consecutive authorized frames) fires the relay open; see §"Door arbiter" for why the arbiter refreshes while the person lingers.

## Where identity is stored — important

**Not in the database.** The set of known people is a directory of NumPy vectors. Every embedding is now a **shared-stem triple** so each vector is individually *visible* and deletable:

```
data/embeddings/<safe_name>/<stem>.npy        the 512-D vector (up to VISION_MAX_EMBEDDINGS_PER_PERSON=12)
data/embeddings/<safe_name>/<stem>.meta.json  pose sidecar: {yaw_bin, pitch_bin, score, source, camera, infer_w, infer_h, ts}  (optional)
data/faces/<safe_name>/<stem>.jpg             the 256×256 aligned crop that produced it (what the admin sees)
data/embeddings/<safe_name>.npy               legacy single-vector layout (still loaded → frontal bin)
```

The `<stem>` (e.g. `20260716_082606_123456`) links the three; `add_embedding()` writes all three and `_prune_person_gallery()` evicts them together. `source` ∈ `webcam | gate_augment | photo | queue | legacy`. An embedding with **no sidecar** is treated as bin `(center, center)` / `legacy` — old galleries keep matching unchanged, **no re-enroll required**.

**Geometry stamp — `infer_w`/`infer_h` record the detection size the vector was produced at.** A gallery built at a different size is silently *wrong*: the pipeline still runs, faces are still detected, scores just land ~0.12 cosine lower and enrolled people quietly start reading as Unknown. `FaceRecognizer.reload_embeddings()` compares each stamp against the running `INFER_WIDTH`×`INFER_HEIGHT` and prints a `[Recognizer] !` warning naming the people who have **no** vector at the current geometry (they cannot match at all). An unstamped/missing sidecar counts as mismatched — it predates the stamp, so it also predates the align-from-original fix. `geometry_report()` returns the same data programmatically. **Never lower `VISION_SIMILARITY_THRESHOLD`/`MARGIN` to compensate for a stale gallery** — that trades a false-reject for a false-accept on a door; re-enrol instead.

Retention is **best-per-bin** (not newest-N): keep the best-scoring `VISION_MAX_EMBEDDINGS_PER_BIN=2` per pose bin, then enforce the person cap by evicting the lowest-score sample from the most-populated bin. Legacy (untagged) vectors are **exempt** from the per-bin cap and preserved.

The **filename stem is the primary key** for the whole system — `employee_zones.employee_name` and `access_logs.employee_key` both join on the **person's `safe_name`** (the dir name), not the per-embedding stem. `_sanitize_name()` maps "John Doe" → `john_doe`. Deleting a person is `rmtree(embeddings/<name>)`; deleting one vector is `delete_embedding(name, stem)`. Both dirs are gitignored (biometric data). SQLite stores only *events*, never biometric identity — the `users` table added for dashboard logins holds console credentials, which are a different population entirely (see §"Access control").
Renaming a person (`PUT /api/employees/{name}/rename`, editable from the Employees ▸ Edit dialog's Full Name field) means moving this primary key, not editing a cosmetic label — `FaceRegistrar.rename()` (`face_recognition/register.py`) renames the `embeddings/`/`faces/` dirs (+ legacy `.npy`), then `database.rename_employee()` cascades the same key into `employee_zones`, `employee_designations`, and — deliberately, unlike a `users.email` display-name edit — **`access_logs.name`/`employee_key` for every historical row**, so a typo fix doesn't fork one person's history into two identities under `get_person_summaries` (which groups by `employee_key`). The endpoint sanitizes both names first and no-ops if they resolve to the same `safe_name`, and rejects the rename with 409 if the target `safe_name` already belongs to a different enrolled person.

Enrolled people are not only "students" — the roster covers any designation (student, teacher, supervisor, guard, staff, visitor, ...). `employee_designations(employee_name, designation)` holds that one descriptive label per person, keyed the same way as `employee_zones` (on `safe_name`, not identity data). Set at enrollment (`EnrollWizard`'s details step) or later via `PUT /api/employees/{name}/designation`; `GET /api/faces` returns it per person and `GET /api/designations` lists distinct values in use for the Access Logs / Clips filter dropdowns (`get_access_logs`/`list_clips` both accept `designation=`). Deleting a person also deletes their designation row.

## Enrollment paths & the pose gallery

Three ways a vector enters the store — **all** route through `evaluate_enrollment`/`align_face` so they share the align-from-original geometry (see §"Recognition alignment geometry"), and **all** now write the shared-stem triple:

1. **Photo / gate-snapshot** — `POST /api/faces/register` → `FaceRegistrar.register` (source `photo`). The Employees "Enroll" dialog; its "camera" tab pulls a still from the **gate** camera.
2. **Guided webcam wizard (Phase 1)** — `POST /api/faces/enroll/{start,frame,commit,cancel}` + `EnrollWizard.tsx`. Face-ID-style sequential flow (one human instruction at a time, auto-capture) asking **all nine pose bins** (centre, left, right, up, down, then the four corners). Corner bins accept a small turn + chin move on the first directionally-correct shot (`VISION_ENROLL_DIAG_CLOSE_AFTER`=0, looser yaw/pitch slack) so they stay in the gallery without exhausting people. Up/down/corners auto-skip only after four misses or ~18 s. Phone cameras are often portrait: the client **centre-crops** the live frame into **960×540** (never stretches) so MediaPipe guidance and the JPEG upload share the same 16:9 geometry the backend aligns in. `/enroll/start` returns per-bin `pose_specs` windows; `/frame` accepts a targeted bin via those windows (not a single global threshold), with looser det/score floors for `up*` poses. **Pitch bins are relative to the session's accepted centre shot** (`_effective_enroll_spec`, `VISION_ENROLL_PITCH_REL_MIN`=0.028 / `_DIAG_MIN`=0.012): "up" means "≥ that far above *your* resting `pitch_ratio`", not the absolute `pitch_max` in `pose_specs` — the absolute bound assumed an eye-level camera, so a resting face (~+0.05..+0.15) needed a steep chin-up to reach −0.01 while a phone held below the face passed without moving and stored a duplicate of centre. Before the centre exists (and in sweep mode) the absolute window still applies. Yaw stays absolute. The client mirrors the rule (`effectivePoseSpec`) from the centre's echoed ratios and the two floors served by `/start`. **YuNet under-reports chin-up**, which is why up / up-left / up-right used to sit on Skip: `/frame` adds `VISION_ENROLL_PITCH_UP_SLACK` (0.04) on those bins, grows more slack after each miss, and after `VISION_ENROLL_UP_CLOSE_AFTER`=1 miss accepts a directionally-correct chin-up (yaw in window, pitch above the centre shot) even if the 5-point pitch never crossed the relative floor — the JPEG is still a raised-chin crop. The client does not learn a pitch residual from an up* rejection (that made the coach demand an impossible extra raise) and eases its own pitch slack instead of shrinking the window. Up* also uses looser det/score/sharpness floors (`VISION_ENROLL_WIZARD_UP_MIN_DET_CONF`=0.55 / `_SCORE`=0.66 / `_SHARPNESS`=88). **The client arms auto-capture off the same served windows** (`inWindow()` ± a small MediaPipe↔YuNet slack). The MediaPipe→YuNet calibration is **a centre-anchored base plus a per-target residual** (`biasFor`/`learnBias`, both clamped): the accepted centre shot sets `base` outright, and each other bin learns only from its own shots. It used to be one global bias nudged by every shot, so a few rejected chin-up frames — where YuNet's 5 points disagree with MediaPipe in a pose-specific way — skewed the *yaw* bias and the arrow told the user to turn on "up" and swore they were already turned on "up-left". The overlay arrow (`DirectionHint`) is locked to the current target pose (left stays left, up-right stays up-right) and does not follow live face motion; `poseCoach` only updates the status text. **Both sides de-roll before measuring** (`livePoseFrom` on the client, `estimate_pose(deroll=True)` on the backend — wizard only, the gate keeps the raw ratios its thresholds were calibrated on): the raw ratios are not roll-invariant, and a 20° ear-to-shoulder tilt with no turn measures yaw −0.17, nearly the 0.18 "right" floor, so "tilt toward the upper left" read as *turned right* and the arrow fought the user. The diagonal instructions/avatar therefore describe a **turn + chin move**, never a tilt. A `wrong_pose` rejection is learned at 0.7 gain and grows a per-target arming margin (`armMarginRef`, +0.015 per rejection, cap 0.06, cleared on accept) that shrinks the window the client fires on — except on up* bins, where shrinking pitch made capture impossible; those widen `pitchEaseRef` instead. Before the margin existed, the client kept believing a pose was in-window and re-fired every ~0.8 s, the "Raise your chin… / Capturing…" loop. Hold-still uses hysteresis so handheld shake doesn't flicker the UI, but **the shot itself is taken only inside the tight window** — looser than the backend is how the status line used to thrash. During the hold it keeps the sharpest frame (burst) and uploads that. Live coaching (turn left / raise chin) plus a **Take photo** fallback; backend sharpness/score still apply. **`"capturing"` is a bounded phase**: `shoot()` puts one deadline (`SHOT_TIMEOUT_MS`=10 s, `AbortController`) on encode+upload+evaluate, every non-accept branch sets a retry cooldown (`rate_limit` waits out the backend's `ENROLL_FRAME_MIN_INTERVAL` instead of re-firing into it; a 404 drops the session id so auto-capture stops), and a `finally` backstop forces the phase out of `"capturing"`. Before that, a `/frame` request with no client timeout — the backend evaluates under `FACE_MODEL_LOCK`, which every camera contends for — left the wizard parked at "Capturing…" with a full meter and disabled buttons. The server logs `[Enroll] ! /frame slow: waited N ms for FACE_MODEL_LOCK` (`VISION_ENROLL_FRAME_SLOW_SECS`=1.5) so a genuinely starved wizard is visible in the backend log rather than only as a retry on screen. `/commit` conflict-checks the centre anchor then writes one `source=webcam` vector per captured bin. MediaPipe degrades to interval + Take photo if the model fails to load.
3. **Passive gate augmentation (Phase 2 — off in code, but ON in `docker-compose.yml`)** — inside `CameraWorker._augment_authorized` (mirror of the unknown-capture branch, for **authorized** faces) on the throttled evaluator tick. ⚠️ The code default is still `VISION_AUGMENT_ENABLED=0`, but compose pins **`1` with `VISION_AUGMENT_MODE=review`**, so the shipped Docker deployment *is* accumulating proposals — expect a pending list in the per-employee gallery and make sure someone reviews it. Grows a person's gallery from the **real gate viewpoint** — the only path that fills the downward **pitch** bins a webcam can't. Gated hard against poisoning: strict score+margin, pose-bin novelty + per-bin cap, cooldown/daily cap, and a fresh whole-store identity re-check. Enabled with `VISION_AUGMENT_ENABLED=1`.
   - `VISION_AUGMENT_MODE=review` (default): captures land in a **holding area** (`backend/captured_faces/augment/<name>/<stem>.{npy,jpg,meta.json}`) that **does not affect matching** — a mis-attribution can never open the door. An admin approves/rejects in the per-employee gallery.
   - `VISION_AUGMENT_MODE=auto`: commits straight to the store on a background thread. The per-employee gallery (`EmployeeGalleryDialog.tsx`, endpoints `/api/faces/{name}/embeddings*` + `/api/faces/{name}/augmentations/*`) is the **required** audit/undo backstop — bulk-remove by `source=gate_augment` recovers from drift.

Pose bins are the 3×3 `yaw_bin × pitch_bin` grid from `core/pose.py::estimate_pose` (single source of truth; `_face_is_frontal` delegates to it). Binning is driven by landmark ratios (stable); solvePnP only refines the logged degrees. **Pitch from 5 landmarks is noisy — calibrate `VISION_POSE_*` thresholds against the real gate with `VISION_DEBUG_POSE=1` before trusting Phase-2 pitch bins.** Phase 2 also depends on YuNet actually *detecting* the face at steep angles — verify recall first.

The wizard's `/commit` also writes **`faces/<safe_name>/profile.jpg`** from the *centre* pose —
the display card used by `GET /api/faces/{name}/photo`, the Employees list, the kiosk
`IdentityCard`, and the roster export. It is deliberately always the centre bin, so a person's
avatar does not change to a profile shot depending on which pose happened to be captured last.
`/api/faces/{name}/photo` falls back to the newest gallery crop when no `profile.jpg` exists
(pre-wizard enrolments).

## Enrollment backup & restore — `backend/enrollment_backup.py`

The embedding store is the one piece of state with **no** other copy: SQLite holds events, but
`embeddings/`+`faces/` are files, gitignored, and an accidental "delete employee" is
unrecoverable. So every mutation (`register`, wizard commit, delete, rename, zone/designation
edit, augment approve) calls `schedule_backup()` — a **1.5 s debounced** background timer, so a
bulk operation writes one zip, not one per person — and `ensure_backup_on_startup()` refreshes
it on boot.

- `backend/backups/enrollments_backup.zip` = `employees.json` (names, zones, designation,
  embedding count) + the whole `embeddings/` and `faces/` trees. The previous zip is rotated to
  `enrollments_backup.prev.zip`, plus `backups/history/enrollments_backup_<stamp>.zip`
  (newest `BACKUP_HISTORY_KEEP`=5). **The `.prev` copy is the point** — the backup refreshes
  *on delete*, so without rotation the auto-backup would helpfully overwrite itself with the
  post-delete state and the undo would be gone.
- Endpoints (all **admin**, `/api/faces/backup*` and `/api/faces/export` sit above the general
  `/api/faces` rule in `permissions.py` because bulk biometric export is a different class of act
  from reading one person): `GET /api/faces/backup?version=latest|previous`,
  `GET /api/faces/backup/status`, `POST /api/faces/backup/restore` (upload a zip),
  `POST /api/faces/backup/restore-previous`, and `GET /api/faces/export` — a *roster* zip
  (`employees.json` + `employees.csv` + one centre photo each, **no embeddings**) for
  spreadsheet use.
- Restore is destructive-by-design (it replaces the store) and does two non-obvious things:
  `_safe_extract_member()` rejects `..`/absolute members — an uploaded zip is untrusted input —
  and `_clear_dir_contents()` empties `embeddings/`/`faces/` **without removing the directories
  themselves**, because under Docker those are volume mount points and `shutil.rmtree(root)`
  fails with `EBUSY`. It calls `reload_embeddings()` afterwards, so a restore takes effect
  without a restart.

## Site branding

`GET /api/branding` (name, tagline, `logo_url`, `logo_version`) is the **only prefix in
`permissions._PUBLIC_READ_PREFIXES`** — readable with no session at all, because the login
screen, landing page and anonymous kiosk all render the logo before anyone has authenticated.
Writes (`PUT /api/branding`, `POST|DELETE /api/branding/logo`) are admin, both in the map and
via `require_admin` at the endpoint. Two more public GETs ride the same prefix:
`/api/branding/icon?s=` (square PNG letterboxed from the upload — tab favicon and PWA
icons) and `/api/branding/webmanifest` (same shape as `frontend/public/manifest.json`,
but `name`/`icons` follow the saved branding). `BrandChrome` in the root layout points
`<link rel="icon">` / `apple-touch-icon` / `manifest` at those after a save. An
already-installed PWA keeps the OS-cached icon until the shortcut is removed and
added again.

Name/tagline live in `system_settings` (`brand_name`, `brand_tagline`); the logo is a file at
`backend/branding/logo.{png,jpg}` (gitignored), re-encoded on upload to ≤512 px rather than
written through — same rule as profile avatars. `AppLogo` falls back to the bundled
`/icons/icon-192.png`, so a failed branding fetch never leaves a blank square on the login
screen. `lib/branding.tsx` appends a `?v=` nonce after each save because the logo URL is stable
and the browser would otherwise keep showing the old file.

**This is "whose building is this", not "who is signed in"** — do not merge it with
`/api/profile`.

## Per-camera capability grid

Each camera exposes **five independent boolean flags** — `face_enabled`, `fire_enabled`,
`vehicle_enabled`, `lifter_enabled`, and (per-row) `shutters.enabled` — instead of the old
three-way exclusive `cameras.detection_mode`. This is a CPU-budget feature as much as a
functional one: a camera that only needs to watch a shutter, or has no useful job right now,
pays nothing for face/fire inference, and `_effective_infer_interval()` only counts
`face_enabled` cameras when dividing up the shared per-tick CPU budget — a fire-only,
vehicle-only, lifter-only, or fully-off camera no longer throttles the face cameras sharing the
box. `lifter_enabled` (see §"Lifter zone authorization") was added as the fifth flag and given
the same `_effective_lifter_interval()` scaling-by-enabled-camera-count treatment vehicle and
fire already needed retrofitted after the fact — CLAUDE.md's own advice ("if you add a fourth
detector to the capability grid, give it this same treatment") applied from day one instead of
being rediscovered as a bug.

**The only exclusivity rule is Face ↔ Fire & Smoke** — both compete for the same
`INFERENCE_LOCK`-guarded detector slot on the inference tick, so a camera cannot run both.
Vehicle (ANPR), Lifter, and Shutter combine freely with either, and with each other: a camera
can watch faces *and* plates *and* lifters *and* its own shutter simultaneously, each on its own
throttle.

- **`cameras` columns** (`backend/database.py`, `_safe_alter`): `face_enabled INTEGER NOT NULL
  DEFAULT 1`, `fire_enabled INTEGER NOT NULL DEFAULT 0`, `vehicle_enabled INTEGER NOT NULL
  DEFAULT 0`. `database._check_capability_flags()` rejects (`ValueError` → 400 at the API) any
  write that would leave both `face_enabled` and `fire_enabled` on for the same row.
  `database._derive_detection_mode()` still computes the legacy `detection_mode` string
  (`face`/`fire`/`off`, `off` when neither is set) purely for backward compatibility — nothing
  in `CameraWorker` reads that column anymore, only the two booleans.
- **Migration**: `init_db()` adds the three columns once, then backfills from the pre-existing
  `detection_mode` for every row that predates them: `face` → `face_enabled=1`, `fire` →
  `fire_enabled=1`, `off` → both `0`. One-time, install-preserving carry-forward — no behavior
  change on upgrade. `_renumber_camera_device_ids()`-style idempotent check (`"face_enabled" not
  in cam_cols`) guards it from re-running.
- **Shutter has no new camera column** — `shutters.enabled` (per calibrated ROI row) stays
  authoritative, matching how a shutter is configured independently of any camera-level mode.
  `PATCH /api/cameras/{id}/shutters-enabled` (`database.set_camera_shutters_enabled()`) is a
  convenience toggle on the camera card: turning it **off** bulk-sets `enabled=0` on every
  shutter row for that camera (pauses monitoring without losing ROI calibration or the
  confirmed-state history); turning it **on** with a shutter already configured re-enables those
  rows, and with none configured the frontend opens the existing `ShuttersDialog` instead (there
  is nothing to "turn on" yet).
- **`create_camera()`/`update_camera()`** accept `face_enabled`/`fire_enabled`/`vehicle_enabled`
  directly (the new source of truth) and still accept legacy `detection_mode` as a fallback for
  any caller that hasn't been migrated — when only `detection_mode` is given, it's translated to
  the two booleans before the same exclusivity check runs. `update_camera()`'s partial-update
  path re-reads the *current* `face_enabled`/`fire_enabled` first so a request that only touches
  `vehicle_enabled` can't accidentally re-derive a stale mode.
- **`CameraWorker.__init__`** reads `self._face_enabled`, `self._fire_enabled`,
  `self._vehicle_enabled` once from the `camera` dict at construction, plus a per-worker
  `PlateAggregator()` instance. A flag change goes through `PATCH /api/cameras/{id}` →
  `restart_all_workers()`, which rebuilds every worker from a fresh DB row — same "no live
  transition inside a running worker" contract the old mode switch had.
- **`_inference_loop`'s gate** (`backend/main.py`) checks all three flags each pass: with none
  set it sleeps 0.2 s and skips everything (matching the old `off` behaviour); otherwise it runs
  `_vehicle_loop_tick()` first if `vehicle_enabled` (own throttle, `VEHICLE_INFER_INTERVAL`,
  never blocks face/fire), then branches to `_fire_loop_tick()` if `fire_enabled` (returns before
  the face/relay path), and finally falls through to the face/recognition/relay path only if
  `face_enabled`. `CameraWorker.stop()` still calls `relay.release(self.device_id)` on every
  restart — the multi-camera-safe way for a camera leaving face mode to stop voting for the door
  (see §"Every camera opens the door"); a blanket `force_lock()` here would drop the door out
  from under any *other* camera still legitimately holding it open.
- **Both `_fire_loop_tick()` and the face path write into `stream_result()`'s
  `latest_results[device_id]` by merging, not overwriting** — this is what lets a camera running
  face + vehicle together show both an `IdentityCard` and a `VehicleCard` on the same monitor
  poll instead of one clobbering the other's dict key each tick.
- **Shutter monitoring is independent of all three flags** — it runs on
  `CameraWorker._latest_orig` (the raw captured frame), which exists regardless of
  `face_enabled`/`fire_enabled`/`vehicle_enabled`, so a camera with everything else off can still
  have a configured shutter watched (see §"Shutter monitoring").
- **`PUT /api/mode`** is still a bulk-apply action for face/fire only ("just make everything fire
  mode for this drill"): it validates `face`/`fire`/`off` and calls
  `database.bulk_set_camera_detection_mode()`, which stamps `face_enabled`/`fire_enabled`
  (and the legacy `detection_mode`/`system_settings.vision_mode` for anything still reading them)
  on every camera at once, then restarts all workers. Vehicle and Shutter are **not** part of
  this bulk action — they stay per-camera only, set from each camera's own dialog. **`GET
  /api/mode`** still reports `by_mode` (a `{mode: count}` breakdown, derived) plus the same
  fire-readiness fields as before.
- **Frontend** (`frontend/src/app/(dashboard)/cameras/page.tsx`): the Add/Edit Camera dialog's
  old three-way segmented control is now **four independent toggle chips** — Face, Fire & Smoke,
  Shutter, Vehicle. Turning Face on auto-disables Fire (and vice versa) with an inline note
  explaining why; Shutter and Vehicle toggle freely regardless of the other three. `GET
  /api/cameras` returns all three booleans per row, and `CameraCard` renders a badge row (one
  chip per active capability) under the thumbnail instead of the old single mode strip.
  `DetectionModeToggle.tsx` (Settings ▸ Detection, bulk apply) keeps the face/fire/off control
  with updated copy noting Shutter and Vehicle are per-camera only and not affected by it.
- `backend/vision_mode.py` (`system_settings.vision_mode`, 2 s cache) is still **legacy** —
  informational only, updated by the bulk-apply endpoint for backward compatibility, but nothing
  in `_inference_loop` reads it. Don't add new logic that depends on it or on `detection_mode`;
  read `camera["face_enabled"]`/`["fire_enabled"]`/`["vehicle_enabled"]` instead.

## Per-camera detection ROI — one polygon mask, shared by face/fire/vehicle

`cameras.detection_roi` (`TEXT`, JSON array of `[x, y]` pairs normalized **0–1**, same
convention as a shutter quad — see §"Shutter monitoring") restricts *where in the frame*
face, fire/smoke and vehicle detections are allowed to count. It is optional and per-camera;
an empty/unset value (every pre-existing row) is a no-op — the whole frame is still eligible,
so this ships with zero behaviour change until an admin draws one.

- **One shared mask, not three.** A factory gate camera commonly needs to ignore a public
  footpath in the corner of frame regardless of *which* detector is looking — reusing one
  polygon for all three keeps the admin from having to draw the same region three times and
  keeps it consistent if a camera later gains a second capability.
- **Gate point is the box centre, not corner/overlap.** `core/utils.py::bbox_center_in_roi()`
  (ray-casting `point_in_polygon()`) tests the centre of each detection's bbox against the
  polygon — a box that straddles the boundary either counts or doesn't as a whole, rather than
  partially, which would be a harder rule to reason about at the gate.
- **Applied AFTER detection, BEFORE everything downstream** (recognition, zone check, logging,
  relay vote, confirmation counters) — so an excluded region costs nothing extra in CPU (the
  detector still scans the full frame; only what happens with a hit changes) but a face/plate
  outside it never becomes a log row, alert, clip, or relay vote. Three call sites in
  `backend/main.py::CameraWorker`, matched to whichever pixel space that stage's boxes are
  already in: `_inference_loop` filters `result.faces` in **`INFER_WIDTH`×`INFER_HEIGHT`**
  detection space (before recognition/zone-check), `_fire_loop_tick` filters `detections` in
  **`orig`'s full-res pixel space**, `_vehicle_loop_tick` filters `plate_boxes` the same way —
  get the space wrong for a given call site and the mask silently clips the wrong region.
- **Shutter monitoring is deliberately untouched** — it already has its own per-shutter quad
  (§"Shutter monitoring") and reads `_latest_orig` independently of this flag; a second mask
  here would be redundant and could disagree with the shutter's own calibration.
- **Frontend**: `frontend/src/components/DetectionRoiDialog.tsx` — opened from a "Detection
  Area" button in the Add/Edit Camera dialog, it overlays a live `/video/frame/{device_id}`
  poll (2 s) with a draggable polygon (add/remove point, reset to full-frame) and `PATCH`es
  `detection_roi` straight to `/api/cameras/{id}` on save — same normalized-points shape the
  backend expects, no separate calibration step like the shutter reference-image flow needs.
  Works even before the camera has ever produced a frame (shows a "not producing frames yet"
  placeholder so the region can still be drawn against nothing, e.g. while diagnosing item 1
  below).

## Fire & smoke mode

A pipeline that a camera runs **instead of** face recognition, selected per camera via
`fire_enabled` (see §"Per-camera capability grid" above) rather than the old single
site-wide `vision_mode` switch. Face and Fire are the one exclusive pair in the grid.

**One model, two classes.** Fire and smoke co-occur and that co-occurrence is signal, so
they share one YOLO detector rather than two — separate models would double inference
cost and throw the correlation away.

⚠️ **Class order is a contract.** `FIRE_CLASSES` in `fire_detection/detect.py` is
`{0: smoke, 1: fire}` — matching **D-Fire's native ordering**, which is the reverse of
what you'd guess. We adopted the dataset's order rather than rewriting 21.5k label files;
the contract only has to be *consistent*. Getting it wrong does not crash — it silently
mislabels every detection forever, so `FireDetector` warns at load time if the weights
disagree. If you retrain on a differently-ordered dataset, change it **here and nowhere else**.

Per-tick flow (`CameraWorker._fire_loop_tick`, ~1 Hz — fire develops over seconds, and a
slow tick keeps `INFERENCE_LOCK` free):
1. Full-resolution frame → `FireDetector.detect()` under `INFERENCE_LOCK`.
2. **`FireConfirmer.update()`** — the false-alarm gate. An event fires only when a
   spatially-linked track (IoU-associated, per label) accumulates `VISION_FIRE_CONFIRM_K`
   hits inside `VISION_FIRE_CONFIRM_WINDOW`. A lone high-confidence hit — glare, steam,
   welding flash, a hi-vis vest — never alarms, because it doesn't persist in one place.
   This suppresses false positives harder than a bigger model would.
3. Confirmed events write to **`access_logs` via the same `log_access_event`**, the same
   `ClipRecorder.on_event()`, and the same `create_alert` as face events — one unified
   operator timeline. Only `access_status` differs (`fire` / `smoke`, `severity=critical`).

**The relay is never driven by a camera in fire mode.** A camera switched *out* of face
mode releases its vote for the door (`relay.release()` on worker restart — see §"Per-camera
detection mode"); the door only actually locks once every camera has stopped voting, so
another camera still in face mode with an authorized person present keeps it open.

The fire model is **lazily loaded** on first switch into fire mode, then kept. Unloading
around the global `INFERENCE_LOCK` to reclaim ~50 MB is a poor trade for the race surface.

### Fire rows in access_logs — the aggregation trap

Fire events share `access_logs` so the operator sees one timeline, **but access analytics
must exclude them.** `database.ACCESS_STATUSES` / `_ACCESS_ONLY_SQL` scope three queries:
`get_chart_range`, `get_range_summary`, `get_person_summaries`. Without that scoping,
`COUNT(*)` totals include fire rows while the authorized/unauthorized/missing breakdowns
don't (so every rate silently drifts), and — worst — `get_person_summaries` groups by
`employee_key`, making **"Fire" appear as an employee**. The log *list*
(`get_access_logs`) still shows everything; it gained `status` filters `fire`, `smoke`,
and `access` (door events only). Any new aggregate over `access_logs` must apply the
same scope.

### Training the fire model

There is no pretrained fire/smoke model — COCO has no such class, so the existing
`yolo11n.pt` is useless here. The workflow:

1. `scripts/prep_dataset.py` — public fire datasets leak badly (~26% of D-Fire's val
   images are near-duplicates of train, which inflates val mAP and makes threshold
   calibration meaningless). Two-stage dedup: 64-bit average hash for candidates, then a
   96×96 pixel mean-abs-diff to confirm. **The second stage is not optional** — on its own
   the hash has a ~44% false-positive rate on low-detail images, and this dataset is ~46%
   plain backgrounds. Duplicate clusters are assigned whole to one split.
2. `scripts/train_fire.py` on a GPU (Kaggle/Colab — it refuses to run on CPU rather than
   starting a run that would take weeks). Note `hsv_h=0.0`: fire and smoke are defined
   largely *by* colour, so hue jitter teaches an invariance you must not learn.
   `flipud=0.0` because smoke rises.
3. Drop `best.onnx` at `models/fire/fire_smoke.onnx`. That's the whole install —
   detection is enabled by default and the model loads on the first switch into
   fire mode.
4. `scripts/eval_fire.py` — **calibrate the threshold before trusting it.** Run against
   negative footage (false alarms/hour) *and* `--expect-fire` footage (does it still
   catch it). Ultralytics' 0.25 default maximises COCO mAP, not operator trust.

Current baseline (YOLO11s @ 960, D-Fire deduped, 13,131 images): mAP50 **0.780**
(smoke 0.846, fire 0.713). Judge by **mAP50, not mAP50-95** — smoke has no crisp boundary,
so tight-IoU localization is ill-defined and mAP50-95 penalizes imprecision that doesn't
matter operationally. D-Fire is largely outdoor/wildfire imagery with small distant
targets; the domain gap to an indoor doorway is real and closing it needs site footage.

## Shutter monitoring

A pipeline independent of the capability grid's three booleans, and not mutually exclusive
with any of them. It watches a configured region of a camera's frame for a roll-down
shutter/door opening or closing, and runs on **every** camera that has an enabled shutter row
regardless of that camera's `face_enabled`/`fire_enabled`/`vehicle_enabled` (including all
three off — see §"Per-camera capability grid"), because it reads `CameraWorker._latest_orig`
(the raw captured frame, always present while the capture loop runs), never the face/fire/
vehicle pipelines' output.

**Always-on, single background thread, never the global lock.** `backend/shutter_monitor.py`'s
`ShutterMonitor` is a daemon thread started once from FastAPI's `lifespan()`, ticking at
`VISION_SHUTTER_TICK` (default 1 Hz) across every enabled shutter row. With zero shutters
configured the tick is a no-op, which is what makes it safe to run unconditionally rather
than gating it behind a feature flag. It **must never take `INFERENCE_LOCK`** — the whole
point is a monitor that cannot be starved by, or stall, face/fire inference — so it only
does plain NumPy/OpenCV work on a small warped crop, never touches ONNX/YuNet session state.

**Model-free classification, calibrated per shutter.** `shutter_detection/classify.py` warps
the configured quad (four `[x, y]` points, **normalized 0–1**, not pixels — so it survives a
resolution or stream change) to a fixed-size crop, extracts three brightness/contrast-invariant
features — NCC against a reference, horizontal-edge ratio (closed slats read as strong
horizontal lines), and row-mean FFT periodicity (the repeating slat pattern) — and classifies
by **nearest calibrated reference, never an absolute threshold**: an admin captures at least
one "open" and one "closed" reference image per shutter via `ShuttersDialog.tsx` (opened from
each camera card, because drawing the ROI needs that camera's live view), and the classifier
picks whichever reference is closer, gated by a minimum contrast (rejects a flat/occluded ROI
as `unclear` rather than guessing) and a minimum margin between the two distances (a genuinely
ambiguous view also reads `unclear`, mirroring the same nearest-with-margin idea as face
matching's `SIMILARITY_THRESHOLD`/`MARGIN`). No reference for a state → that state can never be
reported, so an unconfigured shutter stays `unclear` forever rather than silently guessing.

**Confirmation before belief.** `shutter_detection/confirm.py`'s `ShutterConfirmer` requires
`VISION_SHUTTER_CONFIRM_K` (default 5) **consecutive agreeing** ticks before accepting a state
change — deliberately consecutive rather than FireConfirmer's k-of-n-in-a-window, since a
shutter has exactly one true state at a time and a single stray misread should not spend part
of a voting window. An `unclear` tick resets the pending run without touching the last
*confirmed* state, so a brief glare or truck passing through frame can't flip the record.
The very first confirmed reading after a boot is a **state establishment, not an event** — it
is persisted (`shutters.state`/`state_since`) but does **not** write an `access_logs` row,
so restarting the backend never fabricates a phantom open/close.

**Shares the access-log/alert/clip machinery, but is excluded from access analytics** — the
same pattern as fire (§"Fire rows in access_logs"). Confirmed transitions call the same
`log_access_event()` (statuses `shutter_open`/`shutter_closed`, `employee_key=f"shutter:{id}"`),
join the camera's current `ClipRecorder` session, and save a full-frame snapshot, so shutter
events appear in one operator timeline with everything else and have a "Shutter" filter tab on
Access Logs/Clips. `database.SHUTTER_STATUSES` is scoped out of `_ACCESS_ONLY_SQL` the same way
`ACCESS_STATUSES` excludes fire rows — miss that on a new aggregate and a shutter starts
appearing as a phantom "employee" in `get_person_summaries`. Two independent alert types instead
of (or in addition to) a log row: `shutter_open` (severity `high`) fires once the shutter has
been *confirmed* open longer than `open_threshold_secs` (a per-shutter override, `0` falling
back to the site-wide `system_settings.shutter_open_alert_secs`), re-escalating every interval
while it stays open; `shutter_unreadable` (severity `medium`) fires when the ROI has read
`unclear` too long, or the camera itself has gone stale — a camera outage must not silently
read as "shutter is fine." **Shutter monitoring never touches the door relay** — it has no
opinion on access, only on container state.

Key env vars (all in `backend/shutter_monitor.py` / `shutter_detection/*`, none pinned in
`docker-compose.yml` since defaults are conservative): `VISION_SHUTTER_TICK` = 1.0 ·
`VISION_SHUTTER_CONFIRM_K` = 5 · `VISION_SHUTTER_OPEN_ALERT_SECS` = 300 (site default; per-shutter
`open_threshold_secs` overrides) · `VISION_SHUTTER_UNCLEAR_ALERT_SECS` = 600 ·
`VISION_SHUTTER_CAMERA_STALE` = 30 · `VISION_SHUTTER_CROP_W`/`_H` = 128/128 ·
`VISION_SHUTTER_W_NCC`/`_W_EDGE`/`_W_PERIOD` = 0.60/0.20/0.20 (feature weights, must sum
sensibly) · `VISION_SHUTTER_MARGIN` = 0.06 · `VISION_SHUTTER_MAX_DISTANCE` = 0.32 ·
`VISION_SHUTTER_MIN_CONTRAST` = 0.02. `GET/PUT /api/shutters/settings` exposes the two
site-wide alert seconds for programmatic tuning; there is **no Settings-page UI for them yet**
(`ShuttersDialog` points at "Settings ▸ Detection" for the default, which is aspirational).

**The live feed labels every configured shutter**, the same way it boxes faces:
`_StreamEncoder` calls `shutter_monitor.overlays_for_camera(camera_id)` per encoded frame
and `core/sv_bridge.py::annotate_shutters` draws each ROI as a **polygon** (not a box — the
ROI is a trapezoid by design, see `warp_quad`) with a colour-coded chip reading
`<name>: OPEN | CLOSED | UNCLEAR | CHECKING`. Amber is *open* and green is *closed*, because
open is the state that raises the alert — the colour says what the state is, not whether it
is good. Quads are normalized, so nothing here needs inference-space scaling and the overlay
survives a stream-resolution change. Three constraints on this path: it reads a **2 s cache**
(`overlays_by_camera`), never SQLite, because it runs at `STREAM_TARGET_FPS` × cameras;
`_record_change` and every `/api/shutters` write call `invalidate_overlays()` so a
transition or an ROI edit shows on the feed immediately; and the whole call is wrapped in
`try/except` in the encoder — a cosmetic overlay must never stop the video. The confirmed
**DB state** is the authority (not `ShutterMonitor`'s internals), so shutters are still
labelled before the monitor's first tick and with the monitor thread dead. It is drawn
before the face boxes, so a face box over a shutter stays readable; being drawn on the
encoded stream, it also appears in event clips, exactly like the face boxes already do.

API lives at `/api/shutters` (`backend/permissions.py`: reads are **operator**, writes/deletes
are **manager** — deliberately excluded from the viewer-rank kiosk PIN map, so a gate tablet
cannot see or touch shutter configuration): `GET /api/shutters[?camera_id=]`, `POST/PATCH/DELETE
/api/shutters/{id}`, `POST/DELETE /api/shutters/{id}/reference[/{stem}]` (calibration capture),
`GET /api/shutters/{id}/preview` (live warped crop + `d_open`/`d_closed`/`margin`/verdict, for
tuning the gates above against a real view). Editing a shutter's ROI resets its state to
`unknown` and clears the in-memory confirmer — a new region is a new calibration problem, not a
continuation of the old one. Deleting a camera cascades `DELETE FROM shutters` for it; deleting
a shutter also removes its `backend/shutter_refs/<id>/` calibration images. Reference images are
**not** part of the `enrollment_backup.py` zip (that backup is biometric embeddings/faces only).

## Access control — who may call what

Two unrelated populations, and conflating them is the classic mistake here:

- **Enrolled employees** — faces in `embeddings/`. They have no login. Keyed by `safe_name`.
- **Console users** — people who sign into the dashboard. Rows in the `users` table, keyed by `email`. **Never join `users.email` to `employee_zones.employee_name`.**

### Roles and permissions

There is no viewer/operator/manager ladder. A **role** is a set of permission ids
(`dashboard.view`, `activity.view`, `employee.edit`, `camera.edit`, `settings.edit`,
`user.manage`, …) stored in `roles` + `role_permissions`. Console users point at
`users.role_id`. The catalog lives in `backend/permissions.py` and is mirrored by
`frontend/src/lib/permissions.ts` for what to render.

**The bootstrap administrator is not a role.** `ADMIN_USER` / `ADMIN_PASS` still seed
the env admin in `system_settings`, outside `users`, and that session holds every
permission. User Management is a sidebar group with Users and Roles (`/users`, `/roles`), not a Settings section.

**Activity** is one sidebar item with two tabs: Access Logs and Alerts. The header bell
is an in-app inbox (`app_notifications`), not the alerts counter. Which events land in
that inbox is Settings ▸ Notifications (`notification_settings`): unknown person, zone
violation, fire, smoke, shutter left open, camera offline, account request.

**A PIN kiosk is not a role either.** `role="monitor"` holds only `MONITOR_PERMS`
(dashboard, camera, and employee reads the live view needs). Narrow those and every
gate tablet goes dark.

### Enforcement lives in the middleware

`session_gate_middleware` (`backend/main.py`) authenticates **and authorizes** every `/api/*`, `/video/*`, `/ws/*` request against the `(prefix, method-class)` map in `permissions.py`. Longest prefix wins; method classes are split `read`/`write`/`delete` because deleting an employee wipes a biometric gallery while reading one does not.

- **It fails closed**: an unmapped `/api/` path resolves to `user.manage` and prints `[Perms] unmapped path ...` once. A route added later stays administrator-only until someone deliberately places it in the map.
- **`permissions.is_public_read()` is the one hole, and it is read-only and one prefix wide**: `GET /api/branding*` with no session, because the login screen renders the site logo before anyone authenticates. Writes to the same prefix fall through to the admin rule below it. Do not widen this list to "fix" a page that renders before login — make the page render a fallback instead, the way `AppLogo` does.
- **A PIN kiosk (`role="monitor"`) is limited to `MONITOR_PERMS`**, which covers the reads `monitor/page.tsx` + `LiveFeed.tsx` call (`/api/cameras`, `/api/faces`, `/api/captured-faces/*`, `/api/stream/*`, plus `/video/*`). Narrow those and **every deployed gate tablet goes dark**.
- Endpoint-level `Depends(require_admin)` / `require_bundle("manager")` stay as defence in depth and as documentation at the call site.

### Sessions and revocation — `session_version`

Sessions are **stateless signed cookies** (`itsdangerous`, 30-day max age). There is no server-side store to delete from, so revocation is by version: the token carries the `session_version` it was minted with, and `auth.py::_read_user_session` rejects it once `users.session_version` moves on. Mirrors the existing `pin_version` design.

**Every access change must bump it** — bundle change, approve, reject, suspend, password change. `users.py::_update(..., bump_session=)` makes that explicit. Miss it and demoting a Manager does nothing for up to 30 days. A *display-name* change deliberately does **not** bump it: you should not be signed out of your phone for fixing a typo.

Three cookies: `vision_admin_session`, `vision_user_session`, `vision_monitor_session` (+ legacy `vision_session`, read-only migration).

### `vision_ui` is a hint, never a boundary

The Next.js proxy cannot verify a session — the cookies are httpOnly and signed with `SESSION_SECRET`, which the Next process does not hold. So the backend also writes `vision_ui`, a **deliberately non-httpOnly** cookie carrying the bundle name, purely so `proxy.ts` can redirect an out-of-bundle URL before the shell loads.

> It is user-editable by design. **Nothing in the backend may read it.** Forging it gets you a page whose every API call then 403s. Called out explicitly because this repo was previously bitten by a frontend cookie that looked like a boundary (the literal `"1"`).

The authoritative client-side guard is `DashboardShell`, which holds a verified identity from `GET /api/auth/me` — the single identity endpoint that replaced the duplicate `/api/auth/check` calls the shell and top bar each used to fire.

### Signup and the disclosure rules

Self-signup (`/user/signup`, `VISION_SIGNUP_ENABLED=1`) creates a `pending` row; an admin approves it with a bundle in Settings ▸ Admin. Two rules are load-bearing, not politeness:

- **Signup responds identically** whether or not the email exists, or it becomes an oracle for "does this person have an account".
- **Login returns 401 for bad credentials but 403 for correct credentials on an inactive account**, and `pending`/`rejected`/`suspended` share **one** message (`users.INACTIVE_MESSAGE`). A pending user who mistyped their password must not be told to go and bother the administrator; a rejected one learns nothing beyond "not active yet".

A signed-in session with Live Monitor access **skips the monitor PIN**; the PIN gate remains for anonymous kiosk tablets. The standalone-PWA kiosk lockdown is unchanged and independent — a user account is not a way to resurrect the dashboard on a wall tablet.

### Profiles

`GET|PUT /api/profile`, `POST|DELETE /api/profile/avatar`, `PUT /api/profile/password`,
`PUT /api/profile/username` (admin login name). Avatars are files at
`backend/profiles/{admin|u<id>}.jpg` (gitignored). The filename derives from the
row id, never from user input, so traversal is structurally impossible.
**Uploaded bytes are never written through** — decode, square-crop, resize to
256×256, re-encode; that is what guarantees the stored file is an image. The
admin has no `users` row, so its display name/avatar and login credentials live
in `system_settings` (`admin_display_name`, `admin_avatar_ext`, `admin_username`,
`admin_password_hash`, `admin_session_version`). Credential changes bump
`admin_session_version` and re-issue the caller's cookie, mirroring user
`session_version` / monitor `pin_version`.

## Recognition alignment geometry — read before touching alignment

YuNet detects at `INFER_WIDTH×INFER_HEIGHT` (default **960×540**, aspect-correct 16:9 — one env-driven source in `core/utils.py`; `yunet`, `pipeline`, `register` all import it). Landmarks come out in that detection space.

**Design invariant: every path that produces an embedding aligns from the UNDISTORTED ORIGINAL frame — landmarks scaled from detection space back into the original's coordinates — so ArcFace sees the face at the true camera aspect (no squash), and all embeddings are mutually comparable.** A similarity transform (what `align_face` fits, 4-DOF) absorbs the uniform scale, so aligning from the full-res original is both aspect-correct and maximally sharp. Verified: enrolment and live embeddings are byte-identical (cosine 1.0000) for the same face.
- Live recognition — `core/pipeline.py::process_frame(frame, orig=orig)` → scales landmarks by `orig/FRAME` and `align_face(orig, lm_scaled)`.
- Auto-capture + Phase-2 augment — `_inference_loop` / `_augment_authorized` → `align_face(orig, lm * [sx, sy])`; the unknown-face path's aligned crop feeds the live monitor's "Unknown person" card (`_save_aligned_face`), never the embedding store directly.
- Photo/camera/wizard enrollment — `register.py::evaluate_enrollment` → `align_face(image, lm * [w/INPUT_W, h/INPUT_H])` on the original image (do **NOT** resize to the detection size first — that reintroduces the 4:3 squash this design removed).

**All paths that write an embedding must stay on this geometry.** Two things change stored-embedding geometry and force a **full re-enrol**: (1) the detection size `INFER_WIDTH/HEIGHT` (YuNet emits slightly different landmarks per input size — measured ~0.12 cosine shift 640↔1280), and (2) reverting to align-from-resized-frame. Change one path in isolation and enrolments silently stop matching live. History: this replaced an older invariant that deliberately aligned the *squashed* 640×480 frame everywhere; the switch to align-from-original was a one-time re-enrol migration.

`align_face()` returns **`None`** when no transform can be estimated; callers must skip the face (recognition fails *closed* → Unknown → door stays locked). Never embed a non-aligned crop.

## GPU inference & the VRAM budget

The deployment is **GPU-accelerated, on a single card the door pipeline does not own.**
That sharing is the constraint everything here is shaped around.

Measured on the deployment host (RTX 3080, `sm_86`, driver 595.84), **at idle, before this
stack starts**:

```
3019MiB / 10240MiB used
  ollama llama-server (moondream)  2334 MiB   the captioning VLM
  rustdesk                          273 MiB   remote administration
  Xorg + gnome-shell + VS Code     ~320 MiB   desktop session, VARIES
```

So the card is 10 GB, the backend has ~7.2 GB to work with, and **two of the three existing
tenants are things you would rather not break**: the caption model, and the remote-desktop
session someone administers this box through. Neither fails loudly if starved — Ollama
silently spills to CPU and gets ~20x slower; RustDesk loses hardware encoding.

⚠️ **`nvidia-smi`'s `CUDA Version: 13.2` is the maximum the driver supports, not what is
installed.** The image pins `cu124` torch wheels because that is the pairing
`onnxruntime-gpu` 1.19/1.20 needs (CUDA 12 + cuDNN 9). A newer driver runs an older CUDA
runtime fine; "upgrading" the wheels to match the driver line is how you get the silent
all-CPU failure described below.

**What runs where, and why it is not "everything on the GPU":**

| Stage | Device | Why |
|---|---|---|
| ArcFace embedding | **GPU** (ONNX Runtime, CUDA EP) | trivial win, ~25-40 ms -> ~2 ms |
| Fire / plate YOLO | **GPU** (ultralytics) | 400-800 ms -> ~15-25 ms; the biggest single win |
| **YuNet face detection** | **CPU — and it cannot move** | `cv2.FaceDetectorYN` is OpenCV's DNN module, and the pip `opencv-python*` wheels are **built without CUDA**. There is no env var, no `backend_id`, no compose flag. Only a custom OpenCV build or a hand-written ORT session for the same weights would move it. |
| PaddleOCR (plates) | **CPU on purpose** | `paddlepaddle-gpu` adds a THIRD independent memory pool beside ORT's arena and PyTorch's caching allocator, for a model that reads a postage-stamp crop on a 0.5 s throttle. Also see the paddle/torch DLL-order footgun. |
| Clip captioning (VLM) | **GPU, out of process** | unchanged — Ollama, see §"Clip captions" |

⚠️ **"We moved to GPU" does NOT mean face detection moved.** YuNet remains the largest
per-frame CPU cost in the system, and it is what still sets the per-box camera ceiling.
`log_device_summary()` prints this explicitly at boot; believe the log, not the assumption.

### The rule that keeps 8 GB sufficient as cameras are added

**VRAM must scale with (model count x fixed batch), never with camera count.** The code
already satisfies this — `state.face_detector` / `state.face_recognizer` / the lazily-loaded
fire, plate and OCR models are **process-wide singletons** shared by every `CameraWorker`
(`VisionPipeline` wraps references, it does not own models), and every per-camera object
(`PlateAggregator`, `sv.ByteTrack`, `FireConfirmer`, `ClipRecorder`) is pure NumPy on the CPU.
**Adding a camera adds zero VRAM.** Do not regress this by constructing a model inside
`CameraWorker.__init__`; that single change is what would turn a bounded budget into one
that OOMs at camera N.

Budget on the 10 GB card:

| Item | VRAM |
|---|---|
| Existing tenants (Ollama + rustdesk + desktop) — **measured, other processes** | ~3.0 GB |
| ORT CUDA arena (YuNet is CPU, so this is ArcFace only) | capped at `VISION_ORT_GPU_MEM_MB` = 768 MB |
| PyTorch caching allocator (fire + plate) | capped at `VISION_TORCH_MEM_FRACTION` = 0.20 **of the card** (≈2048 MB) |
| CUDA contexts (ORT + torch, one process) | 0.6-1.0 GB |

Backend worst case ≈ 3.6 GB, so ≈ 6.6 GB of 10 GB in use and ~3.4 GB spare for the desktop
to fluctuate into. The caps are sized for what the models **need**, not for what fits:
ArcFace is a 13 MB model on 112×112 inputs, and fire/plate run one at a time under
`YOLO_MODEL_LOCK`. `VISION_TORCH_MEM_FRACTION` is a fraction of the **whole card**, so it
must be re-derived if this ever moves to a different GPU.

Both in-process allocators are **capped, because neither bounds itself**, and the loser of an
unbounded race is whichever model loads *second* — on this box usually the caption, i.e. a
failure nobody notices for days. Three settings do the work (`core/device.py`):

- `gpu_mem_limit` — a hard ceiling on ORT's arena. Without it ORT grows the arena to the
  largest allocation it has ever served and never returns it, so one wide batch permanently
  raises the floor.
- `arena_extend_strategy=kSameAsRequested` — the default next-power-of-two growth routinely
  doubles the arena to serve an allocation a few percent bigger than the last one.
- `cudnn_conv_algo_search=HEURISTIC` — ORT >=1.19 defaults to `EXHAUSTIVE`, which benchmarks
  every cuDNN convolution algorithm on the first call: large transient workspaces and a
  multi-second stall at the exact moment the first person walks up to the gate.

⚠️ **If you ever batch inference across cameras, pin the batch dimension.** ORT allocates a
fresh arena block per distinct input shape, so a dynamic batch axis fed 1, 2, 3, 5, 8… grows
VRAM in a way that looks exactly like a leak. Pad to a fixed max batch instead.

`GET /api/status` reports `gpu: {name, total_mb, free_mb, used_mb}`. It is deliberately
**whole-card** (`torch.cuda.mem_get_info`), not per-process: the number that predicts whether
the next model load succeeds has to include what Ollama is holding. It is also wrapped in
try/except because `docker-compose.yml`'s healthcheck polls this endpoint — a driver hiccup
must never mark the backend unhealthy.

### Two silent failure modes, both worth knowing before you debug anything

1. **`import torch` must happen before any ORT CUDA session is created.**
   `core/device.py::_ensure_cuda_lib_path()` edits `LD_LIBRARY_PATH`, but glibc reads that
   variable **once, at process start** — mutating `os.environ` afterwards does not change where
   a later `dlopen()` looks, so on its own it cannot help onnxruntime-gpu at all. What actually
   works is that `import torch` explicitly preloads `nvidia/*/lib/*.so` into the process, after
   which ORT's own dlopen resolves against the already-loaded SONAMEs. `preload_cuda_runtime()`
   makes that ordering explicit and `onnx_session_providers()` calls it; until then the ordering
   held **by accident**, because `log_device_summary()` happens to import torch.
2. **A CUDA/cuDNN mismatch does not raise.** `onnxruntime-gpu` 1.19/1.20 wants CUDA 12 +
   cuDNN 9, which the `cu124` torch wheels supply. Get the pairing wrong and
   `CUDAExecutionProvider` is silently rejected and everything runs on the CPU — a GPU
   deployment quietly running at CPU speed, with no error anywhere. Confirm with
   `docker compose exec vision python -c "import onnxruntime as ort; print(ort.get_available_providers())"`
   and by checking the `[Device]`/`[Recognizer]` lines at boot say CUDA.

### Only the recognition model is loaded from the InsightFace bundle

`FaceRecognizer._load_model()` deliberately does **not** use `insightface.app.FaceAnalysis`.
FaceAnalysis loads every `.onnx` in the bundle directory, which for `buffalo_*` includes the
SCRFD detector `det_500m.onnx` — a session nothing here has ever called, because YuNet does all
detection. On CPU that was wasted RAM; on a shared GPU it is wasted VRAM plus a second CUDA
arena. `allowed_modules=["recognition"]` is the obvious fix and **does not work**:
`FaceAnalysis.__init__` ends with `assert 'detection' in self.models`, so it raises a bare
`AssertionError`. So the ArcFace model is loaded directly via `model_zoo.get_model()`, choosing
the file by its reported `taskname` (filename hints only order the attempts). Verified
**bit-identical** to the old path — max abs elementwise difference `0.000e+00` on the same
input — so this changed no embedding and required no re-enrol.

### Reporting it — `GET /api/gpu` and Settings ▸ GPU & Performance

`core/device.py::gpu_status()` + `GET /api/gpu` (`permissions.py`: `("/api/gpu", "manager",
"manager", "manager")` — a **new prefix**, so without that line it falls closed to admin) back
`frontend/src/app/(dashboard)/settings/sections/GpuSection.tsx`, which polls every 5 s.

- **Deliberately NOT folded into `/api/status`.** That endpoint is what
  `docker-compose.yml`'s healthcheck polls, so it stays minimal and keeps only the cheap
  `gpu_memory_info()` block. `/api/gpu` additionally shells out to `nvidia-smi` (cached 3 s in
  `core.device._smi_query`, since the UI polls it) for utilization/temperature and the
  **per-process** memory breakdown — the only way an operator can see that Ollama is holding
  ~2.3 GB without shelling into the host.
- **The figures are whole-card, matching `gpu_memory_info()`'s rationale** — free VRAM
  including other tenants is what predicts whether the next model load succeeds. This process's
  own `torch_reserved_mb` is shown separately, *beside the two caps* (`ort_arena_cap_mb`,
  `torch_cap_mb` derived from the fraction × total), so "are we near our budget" and "is the
  card full" stay visibly different questions.
- **`placement_table()` is the point of the section as much as the VRAM bar.** "We moved to
  GPU" is routinely read as "everything moved"; the table states per stage that YuNet
  (OpenCV DNN, no CUDA in the pip wheels) and PaddleOCR did not, and that the feed/clip encoder
  is CPU. It is the same content as the `[Device]` boot lines, in the one place a non-operator
  will actually look.
- `available: False` is returned with a `reason` rather than `None`/404, so a CPU-only host or
  a silent CUDA/cuDNN mismatch renders as a *stated* condition instead of an empty panel that
  looks like a failed fetch. Every path is try/except-wrapped — a reporting surface must never
  be the thing that raises.

### Live-feed and clip frame rate — CPU, not GPU

⚠️ **The GPU migration did not make the video faster; it made the CPU available to.** Capture
(RTSP decode) → resize → JPEG encode → HTTP is entirely CPU and network work, unchanged by any
of the above. What changed is that ArcFace and the YOLOs no longer compete for those cores, so
compose raised the feed back to `STREAM_MAX_WIDTH`=960 / `STREAM_JPEG_QUALITY`=72 /
`STREAM_TARGET_FPS`=20 and `LOG_CLIP_FPS`=12 — as `${VAR:-default}` this time, because link
quality is per-site and the previous 640/60/10 values were cut for a **Wi-Fi-bound** camera
whose CPU was measured idle at ~61% of one core. That site regresses on these defaults and
must dial them back in `.env` (no rebuild).

Four couplings that make this a set of knobs rather than one:

1. **`LiveFeed`'s `maxFps` is the real pacer, not `STREAM_TARGET_FPS`.** The client chains
   single-frame fetches, so encoding above what any viewer requests is wasted work. The default
   (20) tracks the compose value; `MonitorGrid`'s `TILE_MAX_FPS` (10) stays well below it
   because N tiles multiply both request rate and bytes on the link.
2. **Clip fps is capped by the encode rate.** `ClipRecorder.feed()` samples `latest_jpeg`, so
   asking for more frames/second than `_StreamEncoder` produces just re-reads the same bytes.
   `feed()` now drops those duplicates with an **identity** check (`jpeg is self._last_jpeg`) —
   `==` would memcmp a ~40 KB buffer per camera on the capture hot path.
3. **Clip playback speed is measured, not assumed.** `_clip_playback_fps()` derives the mux
   framerate from the samples' own timestamps (clamped to `[1, CLIP_FPS]`) instead of hardcoding
   `CLIP_FPS`. This is what makes raising `LOG_CLIP_FPS` safe: a clip recorded on a camera
   running at the idle floor now plays at real-time speed and reports a true duration, where
   before it would have played several times too fast.
4. **`STREAM_IDLE_FPS` had to be pinned (compose: 6).** Its `0` default means "follow
   `CLIP_FPS`", which was harmless while both were 4 — at `LOG_CLIP_FPS`=12 it would have
   silently pushed every *unwatched* camera to 12 fps encoding and undone viewer-gating, the
   largest feed-side CPU saving on a many-camera site.

Memory, not CPU, is the other cost: a recording camera holds `LOG_CLIP_FPS × LOG_CLIP_MAX`
JPEGs in RAM (12 × 15 = 180 frames, ~15 MB at 960px/q72) — think before raising rate and
duration together. And a camera cannot stream faster than it films: check its own configured
frame rate before raising `STREAM_TARGET_FPS` again.

## Threading & concurrency

- One `CameraWorker` (thread) per camera. It runs a **capture loop** (reads frames, drains RTSP buffers, hands the newest frame to a `_StreamEncoder` thread for MJPEG) and a separate **inference loop** (detect/recognize/relay/capture). Capture never blocks on inference or JPEG encoding or disk I/O.
- **Buffer drain stops at the live edge** (`_read_latest_frame`): each `grab()` is timed — fast grabs (< `CAPTURE_DRAIN_FRESH_SECS`=0.015) discard already-buffered stale frames, a slow grab means it *waited* for a live frame, so draining stops there. Do NOT revert to a fixed N-grab drain: `grab()` blocks when the buffer is empty, so N fixed grabs consume N future frames and turn a 15 fps stream into ~15/N fps "chunks" (this was the historic 1–2 s monitor lag).
- **CPU thread caps** are set at the top of `backend/main.py` *before* cv2/onnxruntime import: `OMP_NUM_THREADS` defaults to half the logical cores (2–4) and `cv2.setNumThreads` is capped the same (`VISION_CV2_THREADS`). Uncapped, OpenCV + ONNX each grab every core and the live feed stutters whenever recognition fires. **On the GPU deployment this trade-off inverts and compose raises both** — once detection is on the GPU, RTSP decode + resize + JPEG encode are essentially the only CPU work left, so these caps stop protecting the feed and start limiting how many cameras it can carry. The code defaults stay conservative because they are also the CPU-fallback path.
- **Model locks are per model family, not one global** (`backend/main.py`): `FACE_MODEL_LOCK` (YuNet + ArcFace — they run back-to-back inside one `process_frame`, so one lock, and `cv2.FaceDetectorYN` genuinely is not thread-safe), `YOLO_MODEL_LOCK` (fire + plate), `OCR_MODEL_LOCK` (PaddleOCR). Anything heavy under one of these stalls every camera contending for *that* model — keep the critical sections short.
  - This replaced a single process-wide `INFERENCE_LOCK` whose stated rationale was "on CPU-only hardware concurrent inference gives no speed-up." That stopped being true on GPU: with one lock a camera's face pass queued behind another camera's fire pass, so **the lock, not the hardware, set the camera ceiling**.
  - ⚠️ **`YOLO_MODEL_LOCK` is shared by fire and plate on purpose, and the reason is VRAM, not thread-safety.** They are separate model objects and would be safe to run concurrently. Two simultaneous YOLO forwards at `imgsz 960` double peak activation memory on a card already shared with the captioning VLM, and the resulting OOM lands on whichever model asked second. Do not "optimize" this into two locks without re-doing the VRAM budget below.
- All `cv2.imwrite` go through `core/async_io.py::disk_io` (a queue+thread), so saving snapshots/crops never blocks inference.
- SQLite: every function opens its own WAL connection (`check_same_thread=False`); background threads write freely.

### Why the backend used to "get stuck" or "stop working" as camera count grew

Two independent bugs, both worse the more cameras (and per-camera capabilities) a site runs —
this is not a coincidence, it's exactly the axis both bugs scale on. Neither needed a malformed
input; both were reachable by a healthy site simply adding more cameras/features over time.

1. **Fire and vehicle detection never throttled down as more cameras used them — only face did.**
   `_effective_infer_interval()` (face) has always scaled its interval by the count of
   `face_enabled` cameras, so N face cameras share the `INFERENCE_LOCK` budget instead of each
   demanding a full slot. Fire (`_fire_loop_tick`) and vehicle (`_vehicle_loop_tick`) had no
   equivalent — every fire-enabled camera ticked at a flat `VISION_FIRE_INTERVAL` (1s) and every
   vehicle-enabled camera at a flat `VISION_PLATE_INTERVAL` (1s) **regardless of how many other
   cameras also had that capability on**. Fire's YOLO11s pass alone costs 400-800ms on CPU (see
   "Training the fire model" footguns) — one fire camera is already up to an 80% duty cycle on
   the shared lock; a second pushes total demand over 100%, and every additional fire/vehicle
   camera compounds it further, since none of them ever slow down for each other the way face
   cameras do. Once total lock demand exceeds what the CPU can serve, every camera's tick — face,
   fire, vehicle, all of them — queues behind the lock, which is what turns "we added more
   cameras with more features" into "the whole backend feels stuck," not just the new cameras.
   Fixed by giving fire and vehicle the same scaling face already had:
   `_effective_fire_interval()`/`_effective_vehicle_interval()` divide the same way, counting
   `_fire_enabled`/`_vehicle_enabled` workers respectively. **If you add a fourth detector to the
   capability grid, give it this same treatment or it will reproduce this exact bug** — anything
   that ticks under `INFERENCE_LOCK` on a per-camera fixed interval does not scale.
2. **`_inference_loop`'s `while self.running:` body had no top-level try/except.** It is the
   ~500-line function covering face/fire/vehicle dispatch, ROI filtering, zone checks, relay
   voting, and logging — and a single uncaught exception ANYWHERE in it (a library edge case, a
   malformed record, anything not already wrapped in one of the narrower `try/except`s already
   inside it) fell straight through and silently ended the `threading.Thread` for that camera
   **permanently**. The capture loop (`run()`) is a separate thread and keeps decoding/streaming
   regardless, so the camera looked perfectly "live" on the monitor while never again recognising
   a face, checking a zone, voting for the relay, or writing a log — indistinguishable from "stuck"
   to an operator, and the only fix was restarting the whole backend process, since nothing
   supervises an individual dead worker thread. `CameraWorker._inference_loop_supervisor()` now
   wraps every call to `_inference_loop()` in a try/except with capped exponential backoff
   (1s → 2s → … → 30s): a crash logs `[<device>] ! Inference loop crashed: ...` and the loop
   restarts itself from a clean slate (all of `_inference_loop`'s state — zone cache, dedup
   trackers, pose bins — is local to the call, so re-entering it is a fresh start, not a resume).
   A similar unwrapped gap in `run()`'s capture loop (publishing a decoded frame into
   `latest_frames`/`_stream_encoder`) is now caught inline for the same reason, one frame skipped
   rather than the whole capture thread ending.
3. **These are defense-in-depth, not a substitute for headroom.** Fix 1 keeps total fire/vehicle
   CPU demand roughly constant as more cameras adopt those capabilities, at the cost of each
   individual camera's detection rate dropping — the same trade face already makes. Fix 2 means a
   crash self-heals in seconds instead of needing a restart, but a camera that crashes in a tight
   loop is still not doing its job during the backoff. Neither fix raises the box's actual CPU
   budget: `VISION_PERF_REPORT_SECS`/`VISION_DEBUG_PERF`'s `[Perf] <device>: SATURATED` line is
   still the authoritative signal that a site has more cameras/capabilities than the hardware can
   serve at the configured rates, and the real fix at that point is fewer active cameras (see
   "Camera active/inactive" above), fewer fire/vehicle cameras, or slower configured intervals —
   not a bigger lock-contention band-aid.

## Welcome announcement

Settings ▸ Detection ▸ **Welcome announcement** (`system_settings.welcome_announce_enabled`,
cached 2 s — `backend/welcome_announce.py`). Off by default. When on, an **authorized**
log enqueues "Welcome <name>" on a background thread (Windows SAPI / Linux espeak).
That is what a localhost dashboard test hears. `/monitor` speaks in the browser
**only when the backend has no audio** (Docker) so the kiosk and the PC do not
double-greet. `enqueue()` is a non-blocking put — never call `Speak()` on the
inference path. Unauthorized / unknown / fire stay silent. Per-name debounce is 15 s.

**Always one clear, loud, female voice — never a mixed roster.** A door greeter that
sounds like a different person every call is confusing; the voice is deliberately
pinned rather than left to whatever the OS defaults to per call.
- Backend `_speak()`: Windows selects `Microsoft Zira Desktop` by name (falling back to
  `SelectVoiceByHints('Female')` if that voice isn't installed) and sets max `Volume`.
  Linux espeak/espeak-ng uses `-v en+f3 -a 200` (espeak's clearest female variant, max
  amplitude); `spd-say` uses `-t female3 -V 100`. All three degrade to whatever voice
  exists rather than raising if the exact name/variant is unavailable — silence would be
  worse than a slightly different voice.
- Browser fallback (`frontend/src/lib/sound.ts::speakWelcome`): the Web Speech API has no
  structured gender field, so `pickFemaleVoice()` matches `SpeechSynthesisVoice.name`
  against a list of known female voices (Zira, Samantha, Jenny, Hazel, …) and cases where
  the name literally says "female", preferring an `en*` voice. Resolved once (voices load
  asynchronously — `unlockAudio()` also hooks `onvoiceschanged`) and reused for every
  greeting so it can't flip mid-session. Falls back to the system default voice, never to
  silence, if nothing matches.

## Frontend shell — theming, search, and the shared list chrome

Implemented per `docs/frontend-styling-implementation.md` (whose header still says "not yet
implemented" — it is; the doc is the spec, the code is the truth).

- **Colours are CSS variables (HSL channels), not hex literals**, and `tailwind.config.ts` sets
  `darkMode: "class"`. One `.dark` class on `<html>` remaps the whole palette. This is the
  keystone: a component that hardcodes `bg-white`/`bg-gray-*` is invisible in dark mode, so use
  the `card` / `accent` / `muted` / `border` tokens.
- **The theme provider is hand-rolled** (`lib/theme.tsx`, ~40 lines: `light | dark | system`,
  persisted at `localStorage["vision-theme"]`, following the OS while in `system`) plus a no-flash
  inline script in `app/layout.tsx`. `next-themes` was rejected only because it adds a dependency
  and therefore a frontend image rebuild — don't swap it in casually.
- **The sidebar collapses to an icon rail** by animating `width` (`w-60` ↔ `w-16`), with the
  collapsed flag lifted into `DashboardShell` so the content margin tracks it.
- **Page/dialog motion is CSS + Tailwind keyframes, not `framer-motion`** — Radix defers unmount
  until CSS animations finish, so exit animations work without the library.
- `lib/page-search.tsx` puts a per-route search box in the TopBar, synced to the URL query so a
  filtered view is linkable. `/settings` renders its search inline instead, because its
  sub-navigation is hash-based.
- **Every polling fetch uses `LIVE_FETCH` from `lib/live-fetch.ts`** (`cache: "no-store"` +
  `credentials: "include"` + explicit no-cache headers). A live view served from the HTTP cache
  is the classic "the monitor is stuck" bug; use the constant rather than hand-rolling the init.
- `components/filters/` is the shared list chrome for Access Logs **and** Clips:
  `DateRangeFilter`, `StatusFilterTabs`, `PageSizeSelect`, `PaginationBar`. `PaginationBar` is
  rendered **twice** per page (above and below the rows) off one `page`/`totalPages` state, so
  paging forward never means scrolling back up.
- `MediaViewer` is the zoom/rotate/download lightbox for snapshots and clips; it fetches with
  credentials and downloads through a blob URL rather than a bare `<a download>`.

**Image endpoints take `?w=` and you should pass it.** `backend/media_thumbs.py` generates a
JPEG thumbnail once into a `.thumbs/` dir beside the source, serves it with a one-week immutable
`Cache-Control` (filenames are unique, so that is safe), and **falls back to the original** if
generation fails. Rendering a grid of full-size access-log snapshots without `w` is the easy way
to make the Logs/Clips pages feel slow. `CAPTURE_RETENTION_DAYS` pruning cleans orphaned
`.thumbs` too.

## Live monitor: single vs grid view

`/monitor` has two views, toggled in its top bar and remembered per screen in
`localStorage` (`vision.monitor.view`, `vision.monitor.gridCameras` — every read/write
guarded, since a kiosk browser may block site data):

- **single** (unchanged, still the default): one camera fills the screen, the page polls
  `/api/stream/result/{device_id}` every 250 ms, and that poll drives `IdentityCard` /
  `VehicleCard`, the alert sounds and the browser TTS fallback.
- **grid** (`MonitorGrid.tsx`): one tile per camera the operator enabled, each owning its
  own `LiveFeed` and its **own** result poll, so a dead camera degrades only its own tile.

**The grid is deliberately quiet.** Tiles render a compact status strip (top face state,
top vehicle decision, relay) and never the big card; they play **no sounds and never
speak** — several cameras announcing over each other on one wall screen is noise, not
information. The page-level poll is skipped entirely while in grid view (`view !== "single"`
returns early), and switching to grid calls `clearLiveState()` so a stale card can't freeze
on screen.

Tile cost is the thing to watch when adding to this: N tiles multiply both the frame
fetches and the result polls, so tiles run at `TILE_MAX_FPS`=6 (vs the single view's 15)
and `TILE_POLL_MS`=700 (vs 250). Column count is derived from the camera count
(`columnsFor`), tiles are 16:9, and clicking one switches back to single view on that
camera.

**Which cameras appear in the grid is a per-screen operator preference, not site
configuration** — chosen from the "Grid cameras" picker in the top bar, and stored in the
browser, never in `cameras`/`system_settings`. A wall screen at one gate and an office
browser want different subsets of the same camera list. No stored selection means *all*
cameras (the `gridIds === null` case), so a newly added camera shows up until someone
narrows the list.

## Dashboard: activity cards + analytics chart deep-link into Access Logs

`frontend/src/app/(dashboard)/dashboard/page.tsx`'s "Recent Activity" renders each event as a
clickable thumbnail card (`ActivityCard`) instead of a table row — image, name, coloured status
label, "Xm/h/d ago", and a red `ALERT` badge for unauthorized/missing/fire/smoke rows. Clicking a
card navigates to `/access-logs?highlight=<id>`, which fetches that **one** event via
`GET /api/access-logs/{log_id}` (`database.get_access_log`) and renders it in a dismissible banner
at the top of the Access Logs page — independent of whatever filters/page the table itself is
currently showing, so the deep-link always resolves even if the event is buried deep in history.
Both pages share status colours/icons/thumbnail-URL logic from `@/lib/accessLogDisplay` — don't
reintroduce a second copy of `resolveStatus`/`STATUS_CONFIG`/`logImageSrc` in either page.

The analytics chart replaced its `period`/`time-of-day` dropdowns with quick-range pills
(1H/6H/24H/7D/30D + Custom). Each range picks its own bucket width via
`bucketMinutesForHours()` (5 min for ≤2h, up to daily for 30d) and sends it as `bucket_minutes` to
`GET /api/access-logs/chart` → `database.get_chart_range`, which floors each row's UTC timestamp
to that width (`strftime('%s', timestamp) / bucket_secs`) instead of the old fixed hour/day
`substr()` grouping — this is what makes short ranges show many points ("every endpoint") instead
of 1-2 coarse dots. The legacy `granularity="hour"|"day"` path still works when `bucket_minutes`
is omitted (back-compat for any other caller). A small download icon exports the active buckets
as CSV.

## Clip descriptions

`backend/clip_description.py::describe_clip()` turns the aggregates `list_clips()` already
computes (names, per-status counts, gate) into one operator-readable sentence, surfaced as
`description` on each `/api/clips` row and rendered on the card in `ClipsView.tsx`.

- **Derived on read, never stored.** No column, no migration, no backfill — and it cannot go
  stale when `access_logs` rows land in or are pruned from a clip's window. Do not "optimize"
  this into a stored column without a plan for recomputing it.
- **Clip-level, not row-level.** One sentence per camera *activity window*, matching how
  `ClipRecorder` already collapses a 10-person wave into one video. Access-log rows
  deliberately carry **no** description — adding one would mean a join plus a per-clip
  aggregate on the hot log query, for text that repeats across every row of the same window.
- **`missing_count` counts unknown *detections*, not distinct strangers** (the position tracker
  can log one fast walker more than once), so the wording only says "a person" for a single
  row and switches to "N unrecognized detections" above that. Don't tighten it into a headcount.
- It states only what the pipeline established — never clothing, intent, or direction of travel.
  A description that guesses is worse than none on a record an operator audits.

## Clip captions — the VLM layer (OFF by default)

A **second** sentence per clip, from a small local vision-language model, sitting *below* the
factual one. Design doc: `docs/vlm-clip-captioning.md`.

> John Doe was granted access at Main Entrance.        ← pipeline facts (`description`)
> A man in a dark jacket carrying a backpack walks toward the door.   ← model (`caption`)

**The pipeline asserts facts; the model describes appearance. Never the reverse.** The VLM must
never state *who* someone is, *whether* they were authorized, or *what the door did* — all three
are already known authoritatively, and a model hallucinating "two people entered" onto a record
that gates a physical door costs more credibility than a vague caption ever saves. Enforced three
ways: the prompt forbids identity/intent/access outcomes; `description` and `caption` stay
**separate fields all the way to the browser** (merging them server-side would destroy the
distinction permanently); and the facts render first, with the caption visually subordinate and
marked machine-generated (`Sparkles` icon, muted italic) in `ClipsView.tsx`.

**The card clamps, the dialog does not.** Grid tiles clamp both sentences to two lines so one
tile cannot stretch its row; **"See more"** opens `ClipDetailsDialog` — the same card centred and
full size, with the complete caption, the metadata, and the AI line spelled out as
machine-generated rather than just icon-marked. The tile is a `div` holding two buttons (play,
See more), not one big `<button>`, because a button inside a button is invalid HTML.

**Pending captions resolve live, without a refresh.** A clip is normally `pending` when first
listed (one worker thread, ~0.5 s per clip on GPU and up to ~25 s on CPU), so tiles show
"Generating AI description…" and `ClipsView` polls `/api/clips` every `CAPTION_POLL_MS` (8 s)
**only while something on screen is pending**, stopping as soon as none are and skipping hidden
tabs. The poll **merges only `caption`/`caption_status` into the existing rows** — it must never
replace the list, or a clip recorded while someone is reading shifts every tile down mid-sentence.
`load()` remains the only thing that picks up new clips. Both dialogs key off the clip **id**, not
a copied object, so an open dialog updates when its caption lands.

**Out-of-process, always.** The model runs under **Ollama**, never inside FastAPI. A CUDA OOM or
driver fault in this process would take the door controller with it; behind an HTTP boundary the
same fault is one failed call and a clip without a caption. It also avoids the torch-version
fight that VLM stacks reliably pick with onnxruntime/ultralytics — **which is exactly why the
out-of-process boundary matters MORE now, not less**: the backend has since become a GPU tenant
itself, and having both stacks in one process would put a VLM's torch requirements in direct
conflict with onnxruntime-gpu/ultralytics on the same door controller.

⚠️ **The backend and the VLM now share one 8 GB card**, so this is a co-tenancy relationship,
not an isolated one. Ollama probes free VRAM and spills layers to CPU on its own, so it never
hard-fails — it just silently gets ~20x slower, which reads as "captions stopped working".
The door pipeline's two in-process allocators are capped precisely so they cannot starve it:
see §"GPU inference & the VRAM budget". `ollama ps` (PROCESSOR column) confirms GPU vs CPU
placement for the caption; `GET /api/status`'s `gpu.free_mb` shows what is left for it. Keep
`OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` — a second resident model is ~2 GB
this budget does not have.

**Stored, not derived** — the opposite of `description` above, for two reasons that don't apply to
the factual line: a GPU inference per page-load is unacceptable, and a caption describes **pixels
that never change**, so the staleness risk that motivated deriving the facts (log rows landing in
or being pruned from a window) does not exist. Four columns via `_safe_alter`: `caption`,
`caption_status`, `caption_model` (**lets you bulk-invalidate on a model swap** — without it,
changing tags leaves an unidentifiable mix of old and new text), `caption_ms` (**latency drift is
the first sign the GPU stopped being used**). `prune_clips` deletes whole rows, so captions go
with their clips; no retention change.

`caption_status`: `pending` (queued or not yet attempted) · `ready` · `failed` (retries exhausted,
terminal until a manual re-caption) · `skipped` (no poster, or the clip finalized `empty`/`error`
— terminal) · `disabled` (not captionable in principle: recorded while the feature was off, **or
recorded before the feature existed**).

⚠️ **The migration stamps every pre-existing clip `disabled`, not `pending`** — an explicit
`UPDATE` in `init_db()`, guarded by a `PRAGMA table_info` check so it runs exactly once, on the
boot that adds the columns. The column *default* must stay `pending` (correct for rows created
from then on), which is why the back-fill of old rows cannot just be a default. Get this wrong and
installing the feature silently queues the **entire retention window**: the worker grinds through
every historical clip at up to ~30 s each, competing with the face pipeline for CPU on a machine
whose real job is opening a door, and every tile in the UI lights up as "generating" at once.
(That is exactly how the bug was found.) `VISION_CAPTION_BACKFILL=1` →
`database.promote_disabled_captions()` moves `disabled` → `pending` and is the **only** way old
clips ever get captioned — without it the flag would be inert, since the sweep only claims
`pending`.

**The input is the clean access-log snapshot, NOT the clip poster.** The poster is a frame of the
MJPEG stream, and the stream has the **detection overlay drawn on it** — a VLM reads those
rectangles as objects in the scene. Measured: moondream described a green face box as *"a square
face on his shirt, which appears to be a computer-generated or photoshopped image"*, and on
another poster invented a person outright; the same model on the unboxed frame was accurate.
`access_logs.face_image` is that unboxed frame (written by `_save_access_snapshot()` from `orig`,
once per access-state per pass) and joins to the clip by `clip_id`, so a clean image already
exists for every clip — no second poster, no extra encode in the capture loop. It also outlives
the clip (`CAPTURE_RETENTION_DAYS` 30 vs `LOG_CLIP_RETENTION_DAYS` 14). The poster remains the
fallback (`caption_worker._resolve_image`) so a window with no snapshot still gets captioned; the
log line names which source was used, because that alone explains a drop in quality.

**Two sources of work, and the second is what lets the first be best-effort.** `_finalize()` calls
`caption_worker.enqueue()` (non-blocking, wrapped, may silently drop on a full queue); a sweep
every `VISION_CAPTION_SWEEP_SECS` claims any `ready`+`pending` clip. Because the sweep exists,
enqueue may drop — a blocking put would propagate back into the **capture loop**, which must never
happen. One worker thread: concurrent requests to one small model on one GPU add contention, not
throughput. **It never touches `INFERENCE_LOCK`** — the work is on the GPU in another process and
the face pipeline is on the CPU in this one; they are genuinely disjoint. Don't "helpfully"
serialize them.

⚠️ **An outage must never burn the backlog to `failed`.** `vlm_client` separates `unreachable`
(connection refused / connect timeout / model not pulled — a *system* state) from a per-clip
failure (a **read** timeout or an unusable reply). Unreachable leaves every row `pending` and
aborts the sweep; only per-clip failures retire after `VISION_CAPTION_RETRIES`. Collapse the two
and one restart of Ollama permanently kills captions for a whole retention window.

⚠️ **Never `print()` a caption from the backend.** Model output is not guaranteed ASCII (curly
quotes are routine) and §Footguns documents `UnicodeEncodeError` on Windows when stdout is a
redirected pipe. Log the **length and elapsed ms**. `scripts/caption_clip.py` is the one exception
and calls `sys.stdout.reconfigure(encoding="utf-8")` to earn it.

### The prompt is calibrated — do not "improve" it

Measured against real frames from this system (2026-08-03, moondream). Both failure modes are
**silent**, which is why the wording in `vlm_client.DEFAULT_PROMPT` is load-bearing:

- **An output-format directive breaks the model outright.** moondream is a 1.8B VQA model: it
  answers questions *about* an image, and an instruction that isn't one derails it rather than
  degrading. The original design's careful five-sentence prompt returned **2 tokens — `"urn"`**.
  Adding *"Reply in one or two short sentences"* to a working prompt collapsed it the same way.
  The trigger is the directive, not length (93 chars without one works; 96 with one fails). So
  **brevity cannot be requested** — `clean_caption` trims to `_MAX_SENTENCES` instead.
- **A prompt that presupposes a person makes one up.** Asked to describe *"the people … their
  clothing and what they are carrying"*, moondream reported *"two individuals entering or leaving
  through an open doorway, the person on the left wearing a brown shirt with a backpack"* — about
  a photograph of a closed door with nobody in it. Fabricating a person into a security record is
  the worst failure available here. The shipped wording asks about *"the people and objects
  visible in this scene"* and described the door, pillar and a hanging cord instead.
- **Reliability is per-(prompt, image) and not visible from a couple of samples.** A candidate
  that looked perfect on two images refused outright on **4 of 8**. The shipped prompt refused on
  0 of 8, and `FALLBACK_PROMPT` ("Describe this image.", the only prompt that never refused)
  covers the rest — refusals are deterministic at temperature 0, so retrying the *same* prompt
  cannot help and only a different question can.

**If you change the prompt or the model, re-measure over ≥8 real frames including person-free
ones.** `VISION_CAPTION_PROMPT` overrides without a code change and
`python scripts/caption_clip.py <clip_id> --prompt "..."` iterates on one real image.

⚠️ **moondream still confabulates detail, and no prompt fixes that** — observed "holding a
cigarette" (it was a hand), a "fireplace and potted plant" that weren't there, a shirt slogan it
invented. Broad strokes (curly hair, glasses, black shirt, wooden door) are reliable; specifics
are not. This is exactly why the caption renders as subordinate, italic and `Sparkles`-marked,
and why it must never be read as a finding. `qwen2.5vl:3b` is the documented step-up if this
proves too loose in practice.

### The switch is in the UI, gated on a live probe

`system_settings.caption_enabled` (cached 2 s, same pattern as `vision_mode`) is the master
switch, driven by **Settings ▸ AI Descriptions** (`sections/CaptionSection.tsx`). An env var
cannot be the switch: whether captioning can safely run depends on Ollama answering and the model
being pulled, **neither of which is knowable at import time**. Deciding it then gives you either a
system that refuses to caption on healthy hardware, or one that reports "enabled" while every clip
fails for a reason only visible in the backend log.

- **`PUT /api/caption/enabled` refuses to turn it ON when the model does not answer** (409 with
  the reason). Silent, total failure is the thing being prevented.
- **GPU vs CPU is reported, never gated.** CPU works, just slowly; refusing to run there would be
  the tool overruling the operator about their own hardware.
- **`POST /api/caption/probe`** loads the model (`/api/generate` with an empty prompt — a load, no
  inference) so placement becomes reportable. Necessary because `/api/ps` only describes
  **resident** models and Ollama picks layer placement at load time from free VRAM, so "will this
  use the GPU" has no answer until something is loaded. `VlmClient.runtime()` reads `size_vram` vs
  `size`: equal → `gpu`, zero → `cpu`, between → `partial`. This is `ollama ps` over HTTP and the
  only honest source — nothing about the driver or card predicts it.
- **The worker thread now starts even when switched off** and idles on a 1 s poll, re-reading the
  setting each pass. That is what makes the toggle take effect in seconds without a restart; a
  toggle needing a container restart and a file edit is not a toggle.

API: `GET /api/clips` gains `caption` + `caption_status` · `POST /api/clips/{id}/caption`
re-captions one clip (operator, rides the existing `/api/clips` prefix; synchronous but on a
worker thread, sharing the worker's inference lock) · `GET /api/caption/status` is health
(manager). That last one is a **new prefix**, hence the `("/api/caption", ...)` line in
`permissions.py` — without it the map fails closed to admin.

## Hazard flags — dangerous items surfaced on the dashboard

`backend/hazard_flags.py` adds `flags` to every clip (`list_clips`) and access-log row
(`get_access_logs` / `get_access_log`): `[{label, source, term}]`, rendered as a chip by
`frontend/src/lib/accessLogDisplay.tsx::HazardChip`. Design doc: `docs/hazard-flagging.md`.

**`source` is the whole point, and the two values must never render alike.**
`detector` is the fire/smoke pipeline, which already passed `FireConfirmer`'s temporal k-of-n
gate — solid red chip, "Smoke detected". `description` is a watch-list word matched in the VLM
caption — outlined, italic, `Sparkles`-marked, "Mentions: knife". The second source is a model
documented in §"Clip captions" to confabulate (it reported a cigarette in an empty hand on this
deployment); rendering its guess with the weight of a confirmed detection is how an audit log
stops being trusted. A `detector` flag suppresses a duplicate `description` flag for the same
label — keep the stronger claim, not both.

⚠ **The watch list drives a MATCHER, never the prompt.** Splicing operator terms into
`vlm_client.DEFAULT_PROMPT` is the obvious implementation and is forbidden: that prompt is
calibrated, and failure mode 2 above ("a prompt that presupposes a person makes one up") means a
watch list in the prompt would let someone manufacture *"a man holding a knife"* onto a security
record by typing a word into a settings box. Improving recall means a **separate second question**
in its own call and column (phase 3 in the doc), never an edit to the appearance prompt.

**Chips are derived on read; the FILTER reads a stored column. Both, deliberately — do not
collapse them.** (This is `docs/flag-filtering-and-uniform-alternatives.md` part 1, now shipped.)

- **Rendering** stays derived, like `describe_clip`, which is what keeps "edit the watch list,
  the whole retention window re-flags instantly" true.
- **Filtering** cannot be derived: a value SQL cannot see cannot appear in a `WHERE`, so
  `LIMIT 24` would return 24 clips *of which* 2 are flagged, not 24 flagged clips. So
  `clips.hazard_flags` is a materialized column (+ a partial index on `!= ''`), written through
  by `set_clip_caption()`, filtered by `list_clips(flag=...)` and exposed as the `flag` query
  param on `GET /api/clips` (`HAZARD_FILTER_OPTIONS` in `accessLogDisplay.tsx` drives the select).
- **Storage is a comma-sentinel string, not JSON** — `""` / `",knife,"` / `",fire,knife,"`,
  sorted so the value is stable. The only query is "does this clip carry label X", and
  `hazard_flags LIKE '%,knife,%'` answers it with a plain indexable LIKE. JSON would need
  `json_each()` (unindexed) or a LIKE that matches `knife` inside `knifeblock`.
- **The column stores `description`-sourced labels only.** Detector fire/smoke is already a real
  `access_logs` row, so the filter reaches it with an `EXISTS` sub-select instead — storing it
  twice would let the two disagree.
- ⚠️ **`hazard_flags.set_settings()` MUST call `database.recompute_hazard_flags()` after
  `invalidate()`, in that order.** Skip it and the column keeps answering with the *previous*
  watch list, so the filter and the chips rendered on the same page disagree and removing a term
  stops un-flagging old clips. `invalidate()` first, because the recompute reads the matcher back
  through `current_matcher()`. The recompute is pure text over existing captions — no model call,
  no GPU, bounded by `LOG_CLIP_RETENTION_DAYS` — which is cheap enough to run synchronously on
  the settings PUT. A failed recompute is logged loudly rather than failing the request (settings
  are already saved; the filter goes stale while the chips stay correct).
- `init_db()` back-fills the column once, in the same migration slot as the caption `disabled`
  stamp.

Phase 3 (a separate hazard-specific VLM question in its own column) remains unbuilt.

Matching is whole-word and **clause-scoped**: an ignore term cancels matches in its own clause, so
"a phone and a knife" still flags but "smoke from a cigarette" does not. ⚠ Clauses split on
coordination (`and`/`but`/punctuation) only — **never on prepositions**. Splitting on `with`/`near`
put the ignore term in a different clause from the word it explains, and "a lit fireplace with
flames" flagged fire anyway.

⚠ **Fire/smoke flags from descriptions are opportunistic, not monitoring.** `vision_mode` is
mutually exclusive, so in normal door operation the fire detector is **not running** and the only
fire signal is the word appearing in a caption — on a clip that was recorded for some other
reason. No detection means no clip, no caption, and no flag, so a fire in an empty corridor raises
nothing. The settings screen says this; do not describe it to a site owner as fire monitoring.

`description`-sourced flags deliberately create **no alert**. A critical alert arriving up to 30 s
late from a confabulating model is exactly the alert fatigue the `VISION_LOG_MIN_DET_CONF`
evidence floor exists to prevent. Detector fire/smoke alerts are unchanged.

API: `GET|PUT /api/caption/hazards` (manager) — rides the existing `/api/caption` prefix, so
`permissions.py` needed no new line. Settings live in `system_settings`
(`hazard_flagging_enabled`, `hazard_watch`, `hazard_ignore`), cached 2 s, same pattern as
`vision_mode`. `hazard_flags` imports `database` **lazily inside its functions** because
`database` imports it at module scope — do not hoist that import.

Deployment is one env var wide: `VISION_CAPTION_URL` is `http://127.0.0.1:11434` on bare metal and
`http://host.docker.internal:11434` under compose (which also sets the `extra_hosts:
host-gateway` entry Linux needs). Ollama runs as a **host process**, so the model stays warm in
VRAM across backend rebuilds and nvidia-container-toolkit is never needed.

⚠️ **`OLLAMA_HOST` must NOT be loopback when the backend is containerised.** On Linux
`host.docker.internal` resolves to the **docker bridge gateway** (172.17.0.1 and friends), not the
host's `127.0.0.1` — so an Ollama bound to loopback refuses every connection from the backend
container and captioning silently never runs. The Ubuntu deployment therefore needs
`OLLAMA_HOST=0.0.0.0:11434` in the systemd unit. Ollama has **no authentication of its own**, so
firewall the port to the docker subnet (`ufw allow from 172.16.0.0/12 to any port 11434 proto tcp`
then `ufw deny 11434/tcp`). Bare-metal installs (the Windows dev box) keep loopback and need none
of this.

## HW-584 Ethernet relay (the only door backend)

Stock **HW-584 / ENC28J60** 16-channel 5 V board. Default IP **`192.168.1.4`**;
`30000` is a URL **path** (HTTP stays on port 80): `GET /30000/01` relay 1 ON,
`GET /30000/00` OFF, `GET /30000/99` 16-bit ASCII status. Firmware does **not**
self-expire — `unlock()` latches ON, `lock()` is a real OFF; `relay_arbiter`
owns the hold window. IP changes via command 41 often vanish after power-loss,
so add `192.168.1.3/24` on the NIC cabled to the board
(`scripts/add-hw584-subnet.sh`) and set `HW584_HOST=192.168.1.4` in `.env`.
`DOOR_ENABLED=0` disables the legacy single door; `DOOR_HOLD_SECS` is the
arbiter hold window. Probe with `python scripts/test_hw584.py` (mock) or
`--live` against the real board.

ESP32 / MQTT support has been **removed** — there is no `esp_relay`, no
`/api/esp/heartbeat`, and no `paho-mqtt` dependency. Settings ▸ Hardware and
`/api/door` talk only to HW-584 via `door_relay.py`.

⚠️ **`hw584_relay.send()` retries once on a plain timeout/connection error before
raising.** The ENC28J60 + STM8 combo occasionally drops the first packet; without
the retry, Hardware-page "Test" buttons report a hard timeout even when the board
is fine. An `HTTPError` is never retried. Surviving timeouts are almost always a
routing problem: **the subnet route must be on the machine running the backend.**

## Door arbiter — every camera can unlock without fighting

`backend/relay_arbiter.py` owns the legacy single door. Cameras **vote**:
- `relay.request_unlock(device_id)` on every pass with `ZONE_DEBOUNCE_ON` consecutive
  zone-cleared faces. First vote after locked pulses immediately.
- Refresh while *any* camera keeps voting; lock only once **every** camera has
  stopped for `hold_secs` (`DOOR_HOLD_SECS`).
- No `release()` on "no face this pass" — votes age out over `hold_secs`.
  `release()` is only for hard stops (worker shutdown, mode switch).

Cameras with no `relay_id` use this singleton (`door_relay` → `hw584_relay`).
`GET/POST /api/door[/{unlock,lock}]` is Settings ▸ Hardware (manager read, admin write).

## Multi-relay hardware management — one arbiter per gate

A factory site has one HW-584 board/channel **per gate**. `backend/relay_manager.py`
runs one `RelayArbiter` per `relays` row.

- **`relays` table**: `id, name, backend ('hw584'), host, port, path_port, channel
  (1-16), hold_secs, timeout_secs, enabled, notes, last_test_*`. A single physical
  16-channel board is normally **several rows**, one per gate channel.
  `delete_relay` clears `relay_id` on cameras that pointed at it.
- **`cameras.relay_id`**: `NULL` = legacy single door; set = that board only.
- **API** (`permissions.py`: `("/api/relays", "manager", "admin", "admin")`):
  `GET/POST/PATCH/DELETE /api/relays[/{id}]`, `POST /api/relays/probe`,
  `POST /api/relays/{id}/test`. Probe reads the HW-584 status page (no relay motion).
- **Frontend** `/hardware` (`RelaysManager.tsx`): HW-584 only. Settings ▸ Hardware
  describes the legacy single door and links here for multi-gate.
- Writes are **admin-only**; managers can view but Add/Edit/Test/Delete are absent.

## Camera provisioning — a simplified Add flow, a full Edit flow

`frontend/src/app/(dashboard)/cameras/page.tsx`'s `CameraFormDialog` deliberately has **two
different field sets** depending on whether `initial` (the camera being edited) is set:

- **Add Camera** — simplified for a non-technical installer: Location (optional) + Zone, then
  either "Find camera on network" (see below), "Scan device code" (the existing QR/barcode
  label reader, `DeviceCodeScanner`), or manual **IP address / Username / Password / Camera
  brand**. `name` and `device_id` are **not asked for at all** — omitted from the POST body so
  `database.create_camera()`'s defaults apply — and Gate Label silently keeps its DB default
  (`Main Entrance`). One `combineRtsp()` function assembles the final `rtsp://` URL from
  IP+credentials+the vendor's path (`VENDOR_PATH`: Hikvision `/Streaming/Channels/101`, Dahua
  `/cam/realmonitor?channel=1&subtype=0`, or a custom path) — manual typing, a network-scan
  pick, and a decomposed QR scan all funnel through this one function, so there is exactly one
  place that builds a stream URL for the simplified flow. A "use this computer's webcam" checkbox
  sends `rtsp_url: null` (the existing local-USB-camera fallback, unchanged).
  `sanitizeHost()` runs before `combineRtsp()` and strips whatever a non-technical user might
  paste into the IP field — a leading `rtsp://`/`http://`, a trailing path/query, an embedded
  `user:pass@`, or an embedded `:port` (folded into the port field) — so a pasted full URL and a
  bare IP produce the same combined result instead of a doubled scheme or duplicate port. The
  dialog renders the exact combined URL live (password masked) so the operator can see what will
  **be sent before saving, not just trust that it worked.** Username/password are inserted RAW,
  never percent-encoded: FFmpeg's RTSP protocol handler (what `cv2.VideoCapture` calls into)
  splits userinfo from host on the LAST `@` and username from password on the FIRST `:` in that
  segment, then sends whatever bytes it finds — it does not percent-decode first, so encoding a
  password's `@` to `%40` makes FFmpeg send the literal characters `%40` to the camera, which then
  rejects the login. Python's `urlparse` (used by `_normalize_rtsp_url` below) resolves userinfo
  the same last-`@`/first-`:` way, so a raw `@`/`:` inside a password validates and parses
  correctly on both ends — only `/`, `?`, `#` and whitespace are genuinely unrepresentable here
  (they're what the parser uses to find the path/query), and `credentialIssue()` blocks those with
  an explicit message instead of silently mis-encoding them.
  be sent before saving, not just trust that it worked.
- **Backend re-validates every `rtsp_url` it is given** — `_normalize_rtsp_url()` in
  `backend/main.py`, called from both `POST /api/cameras` and `PATCH /api/cameras/{id}`. A bare
  digit (explicit USB device index) and empty/`None` (local webcam) pass through unchanged;
  anything else must parse as `rtsp(s)://`/`http(s)://` with a hostname and a valid port and no
  whitespace, or the request 400s with a specific reason instead of silently reaching
  `_resolve_source` → `cv2.VideoCapture`, which fails open() with **no actionable error** — the
  camera would just sit "offline" with nothing pointing at why. This is the server-side backstop
  for `combineRtsp()`/manual typing/a hand-edited Edit-Camera URL alike.
- **A well-formed URL is not a working camera.** Add Camera has a **Test connection**
  button (`POST /api/cameras/probe`) that opens the combined RTSP URL and waits for one
  decoded frame *before* a row is created — so a wrong password is caught without a
  worker restart. After a successful `POST /api/cameras` the simplified Add flow still
  calls `GET /api/cameras/{id}/test` and **keeps the dialog open** to show the verdict —
  "added and the stream connected" or "saved, but it did not connect: <reason>".
  Validation catches a typo'd scheme; only an actual open catches a wrong password, a
  wrong vendor path, or a camera that is off. Server side, `test_camera()` short-circuits
  to success when a worker is already streaming that `device_id` (`_camera_is_live`, 8 s)
  — re-opening a busy local USB device would otherwise fail falsely — and otherwise runs
  `_check_stream` on a thread with a 12 s deadline. Consistent with the HEVC footgun
  below, `_check_stream` waits for **one decoded frame**, not just `isOpened()`.
  The same endpoint backs the "Test Connection" button on each camera card.
- **A camera that never connects (bad IP, wrong credentials, powered off) must show "no
  feed", never a stale frame from a previous camera at the same `device_id`.** Every
  in-memory per-device cache (`latest_jpeg`, `latest_frames`, `latest_results`,
  `latest_frame_ts`) used to be write-only for a *successful* decode — nothing ever popped a
  stale entry, so `/video/frame/{device_id}` on a worker that had failed to open kept
  returning whatever a *previous* camera (same reused id after an edit/delete+recreate, or a
  worker restart) last decoded, indefinitely. `CameraWorker.__init__` now pops all three
  caches immediately (synchronously, before the worker even opens its capture), `.stop()`
  pops them again (covers `restart_all_workers()`'s stop-then-relaunch and camera deletion),
  and the reconnect-failure path inside `run()` pops `latest_jpeg`/`latest_frames` too — so a
  camera that never produces one decoded frame reads as no-feed from the first poll, not "the
  old camera's view," and a worker that dies mid-stream doesn't leave its last-good frame
  frozen on screen forever either.
- **Edit Camera** — unchanged from before: the full technical field set (Name, Location, Gate
  Label, Device ID, Zone, one raw RTSP URL string) so an admin can still hand-correct anything the
  simplified flow or an auto-assigned default got wrong. There is deliberately no reverse
  decomposition of an existing `rtsp_url` back into IP/user/pass fields — that would be lossy for
  any URL an admin has hand-edited.

**`name`/`device_id` are optional server-side, not just hidden client-side.** `CameraCreate` in
`backend/main.py` defaults both to `""`; `database.create_camera()` inserts the row, then — only
for whichever field(s) were left blank — assigns `name = f"Camera {id}"` and hands `device_id`
to `_renumber_camera_device_ids()` (see below) rather than a bare `f"CAM-{id}"`. This matters
beyond the UI: `CameraWorker.__init__` and `_camera_is_live()` already had a
`camera.get("device_id") or f"CAM-{camera['id']}"` runtime fallback for a blank DB value, but
that fallback was **never written back**, so `GET /api/cameras` returned the raw (blank) column
and the camera card's `<LiveFeed deviceId={cam.device_id}>` got an empty id — a latent bug for
any camera saved without one, now impossible for new rows since the column itself is never
blank. `init_db()` runs the same renumber function once at boot (idempotent, cheap) instead of a
one-shot `UPDATE ... 'CAM-' || id`, the same migration slot the caption `disabled` back-stamp
uses, so pre-existing blank/gapped rows self-heal on upgrade too.

### `CAM-NN` device ids are kept gap-free, not just unique

`database._renumber_camera_device_ids()` runs inside the same transaction as every `create_camera`
(when `device_id` was left blank) and every `delete_camera` call. It walks all cameras in `id`
order and reassigns `CAM-01`, `CAM-02`, … to whichever rows currently look auto-assigned (`device_id`
blank or matching `CAM-<digits>`), skipping — and not consuming a slot number for — any row an
admin pointed at a real identifier instead (a MAC address, a vendor serial typed into Edit
Camera's Device ID field). Net effect: with `CAM-01`/`CAM-05` registered (three cameras deleted
in between), deleting `CAM-01` renumbers the survivor down to `CAM-01` rather than leaving a hole,
and the next Add gets `CAM-02` — the lowest free slot — rather than `CAM-06`. This is why
`create_camera`'s renumber call must run in the **same transaction** as the insert and why
`delete_camera`'s runs in the same transaction as the delete: a renumber observed half-applied
(e.g. after a crash mid-write) would let two rows race to the same `device_id`, which nothing else
in the schema guards against (see below).

**Any camera — including the "primary" one — can now be deleted**, as long as at least one
camera remains. "Primary" was never a flag on the row; it's just whichever surviving camera has
the lowest `id`, tracked at runtime in `_DEFAULT_CAM_ID`/`PRIMARY_DEVICE_ID` and re-elected by
`delete_camera_route`/`create_camera` on every mutation (previously set once in `lifespan()` and
never updated, which is also why deleting it used to be blocked outright — there was no code path
that kept those globals correct afterward). It matters only to a few legacy no-path endpoints
(`/video/stream`, `/ws/meta`, `/api/camera/snapshot`) that were never migrated to take a
`device_id`; every current dashboard/monitor caller already addresses cameras by `device_id`
(`/video/stream/{device_id}`, etc.) and does not care which one is "primary". `relay_arbiter`
and `controls_esp` do not depend on this at all — every camera can already open the door (see
"Every camera opens the door" earlier in this doc).

### Camera active/inactive — a camera with zero workers, not a paused one

`cameras.active` (`INTEGER NOT NULL DEFAULT 1`) lets an admin pause a camera that isn't needed
right now (wrong site, seasonal gate, spare unit) without deleting its row/config/zone/relay
assignment. This is deliberately a **different axis from `status` (`online`/`offline`)**:
`status` describes whether a *running* worker can reach its stream; `active` decides whether a
worker is started **at all**. An inactive camera has no `CameraWorker` instance — no capture
thread, no inference thread, no RTSP/USB handle held, no entries in `latest_jpeg`/`latest_frames`/
`latest_results`, and (critically for the CPU/lock-contention problem below) zero `INFERENCE_LOCK`
demand. This is the actual point: deactivating a camera you don't currently need is a real
resource reclaim, not a cosmetic toggle.

- **`start_all_cameras()` filters `active` cameras BEFORE resolving sources** — an inactive
  URL-less camera never claims the shared local-webcam slot either, so the next active URL-less
  camera gets it instead of silently losing the webcam to a camera nobody's watching.
- **Toggling goes through the existing `PATCH /api/cameras/{id}` path** (`active: bool` in
  `CameraUpdate`, `Optional[bool] = None` so an update that never mentions it can't accidentally
  deactivate a camera) — same as any other field, which means it already gets the existing
  `restart_all_workers()` call for free: flipping a camera off stops its worker within the same
  ~0.4s window every other camera edit takes, and flipping it back on starts a fresh worker from
  the current DB row.
- **The frontend never polls a stream for an inactive camera.** `CameraCard` shows a dedicated
  "Inactive" state (no `LiveFeed`, no online/offline pill) instead of trying `/video/frame` against
  a device with no worker, and `/monitor` filters an inactive camera out of the camera list it
  fetches — it cannot appear in the single view's camera picker or the grid.
- **Create defaults to active** (`CameraCreate.active: bool = True`) — the field exists on the
  create body mainly for a scripted/API caller wanting a camera pre-paused; the simplified Add
  Camera dialog doesn't expose it, since a brand-new camera is always meant to run immediately.
- ⚠️ **`GET /api/cameras` returns `active` as a raw SQLite `0`/`1`, not a JS boolean — a strict
  `=== false`/`!== false` comparison on it is always wrong** (`0 !== false` is `true`, no
  coercion), which is exactly the bug that shipped: `/monitor`'s filter read `c.active !== false`,
  so every inactive camera (`active: 0`) passed straight through and rendered as a permanent black
  tile — no worker, so no frame, forever "connecting". Fixed to a falsy check (`Boolean(c.active)`,
  treating a genuinely missing field as active for an older API shape) — any new consumer of this
  field must do the same, never a strict boolean comparison.
- **`/monitor` re-polls `GET /api/cameras` every 15 s**, not just once on load — a kiosk tablet
  stays open indefinitely, so a camera deactivated (or reactivated) from the dashboard while that
  tablet is already open must disappear/reappear without someone walking over to reload it. If the
  currently-selected single-view camera drops out of the refreshed list, selection falls back to
  the first remaining camera rather than continuing to poll a `device_id` with no worker behind it.

### LAN discovery (`GET /api/cameras/discover`) — a port scan, not real SADP/ONVIF

The "Find camera on network" picker is **not** the vendor SADP/ONVIF discovery protocol. Those
work by UDP **broadcast** — the camera replies to a packet sent to the LAN's broadcast address —
which only reaches devices on the same L2 segment as the sender. A backend on Docker's default
bridge network is **not** on that segment (the same underlying reason USB-camera/relay
passthrough needs a Linux host + `network_mode: host`, per "Run it" above): a broadcast sent from
inside a bridge container never reaches the physical LAN, so real SADP/ONVIF discovery would
silently find nothing there with no visible error.

Instead `discover_cameras()` TCP-probes every host in a `/24` on ports `554` (RTSP), `80` and
`8000` (web admin / ONVIF) — up to 762 individual `connect_ex()` calls farmed out to a
`ThreadPoolExecutor(max_workers=64)` via `run_in_executor`, each capped at a 0.3 s timeout (worst
case ≈ a few seconds, since only *unreachable* hosts pay the full timeout). This still works
inside a bridge container because it's plain **unicast** to a specific IP:port — the exact same
path the RTSP connection to a chosen camera already uses — it just can't discover *which* IPs to
try via broadcast, so it tries all of them. Trade-off: no vendor/model name, only "something
answered here." The scanning host's own outbound IP is excluded from results (it is never the
camera being added — this backend's own API/frontend ports would otherwise self-match on
`80`/`8000`); results with `rtsp_open` sort first since those are almost certainly cameras; and
each device is flagged `already_added` by cross-referencing existing cameras' `rtsp_url` hosts, so
picking one that's already registered warns instead of silently creating a duplicate row.

- `subnet` query param overrides the guess; when omitted, `_guess_local_subnet()` opens a UDP
  socket toward `8.8.8.8:80` (no packet actually sent — `connect()` on `SOCK_DGRAM` just asks the
  OS to pick the outbound route) and reads `getsockname()` for the local IP, assuming a `/24`
  around it. **Inside a container this is the container's own bridge subnet (e.g. `172.x`), not
  the physical LAN** — the UI shows the guessed range in an editable box specifically so the
  operator can override it with the real LAN range when that happens.
- Bounded to a `/24` (≤256 addresses) and to RFC1918-private/loopback ranges only — a network
  scanner reachable over the API must not become a way to port-scan the public internet through
  this server. Gated at `manager` (`permissions.py`: `("/api/cameras/discover", "manager", ...)`,
  listed above the general `/api/cameras` read=`viewer` rule since a LAN topology scan is more
  sensitive than reading the camera list).

## Vehicle authorization (ANPR)

A second, **independent** authorization surface alongside face recognition: instead of "is this
face enrolled and zone-cleared", the question is "is this license plate registered and active".
Phases 1–7 are built: the vehicle registry (CRUD + normalization), a per-camera `vehicle_enabled`
toggle, plate detection + OCR + temporal voting, registry-backed authorization with a cooldown,
`vehicle_access_logs` evidence, a live-monitor card + "Vehicle Entered" announcement, and an
Activity tab on the Vehicles page. **What's still not built: no relay/gate trigger for vehicles,
and no Pakistani-plate fine-tuning** (the detector is a generic pretrained model) — see
§"What's still not built" at the end of this section before assuming more is wired up than is.

### Per-tick flow (`CameraWorker._vehicle_loop_tick`, `backend/main.py`)

Gated by `camera["vehicle_enabled"]` in `_inference_loop` (see §"Per-camera capability grid") —
runs on its own throttle (`VEHICLE_INFER_INTERVAL` = `VISION_PLATE_INTERVAL` = 0.5 s) so it never
competes with the face/fire tick rate, and can run **alongside** face recognition on the same
camera (only Face ↔ Fire is exclusive):

1. Full-resolution frame → `PlateDetector.detect()` (lazy-loaded, `_get_plate_detector()`) under
   `INFERENCE_LOCK` — same lazy-load/CPU-fallback contract as `fire_detection/detect.py`.
2. Each detected box → `crop_plate()` (padded crop) → `preprocess_plate()` (deskew via
   `cv2.HoughLinesP`, resize to a fixed height, CLAHE contrast, unsharp-mask sharpen) →
   `PlateOCR.read()` (lazy-loaded PaddleOCR, `_get_plate_ocr()`) → filtered to the plate alphabet
   (`[A-Z0-9]`) and gated on `VISION_PLATE_OCR_MIN_CONF`.
3. Every box (readable or not) feeds the worker's own `PlateAggregator` instance
   (`self._plate_aggregator`, one per `CameraWorker` — never shared across cameras, mirroring the
   one-`ByteTrack`-per-worker rule) — IoU-tracked (`VISION_PLATE_TRACK_IOU`/`_TTL`), and a track
   only emits a `PlateReading` once `VISION_PLATE_MIN_CONSISTENT_FRAMES` recent votes agree above
   `VISION_PLATE_AGGREGATE_MIN_AGREEMENT`. An unreadable frame still updates the track's position
   (keeping association alive through a stretch of glare/motion blur) but casts no vote.
4. A confirmed `PlateReading` goes to the process-wide `_vehicle_authorizer`
   (`plate_detection.authorize.VehicleAuthorizer`, constructed once in `main.py` with
   `database.get_vehicle_by_plate`/`database.find_vehicle_near_miss` as its lookups) →
   `AuthDecision.AUTHORIZED` / `DENIED` / `UNAUTHORIZED` / `REVIEW_REQUIRED`, gated by a
   per-plate-text cooldown (`VISION_PLATE_EVENT_COOLDOWN` = 15 s) so a lingering vehicle produces
   one event, not one per aggregation cycle.
5. A confirmed decision writes to `database.log_vehicle_event()` (evidence: plate crop, full
   scene frame, decision, confidence/agreement, matched vehicle if any), merges into
   `stream_result()`'s `latest_results[device_id]["vehicles"]` (see the merge note in §"Per-camera
   capability grid" — this is what lets the same tick's face results survive), and — only for
   `AUTHORIZED` — calls `welcome_announce.enqueue_vehicle(display)` ("Vehicle Entered", the same
   debounced female-voice queue `enqueue()` uses for faces). The card entry decays out of
   `latest_results` after `VISION_PLATE_CARD_DECAY` (`VEHICLE_CARD_DECAY_SECS` = 4 s) of no fresh
   detection for that plate, independent of the cooldown above.
6. **`VehicleAuthorizer`/`PlateAggregator` are not thread-safe by contract** — one
   `PlateAggregator` per `CameraWorker` (constructed in `__init__`), and the shared
   `_vehicle_authorizer` singleton is only ever called from inside each worker's own inference
   tick under the same `INFERENCE_LOCK` discipline as everything else on that path; do not call
   either from a second thread without adding real locking.

### `plate_detection/` — mirrors `fire_detection/`'s lazy-load shape, one stage per module

- `config.py` — every threshold above as `VISION_PLATE_*` env vars (see §"Key env vars").
- `detect.py` — `PlateDetector` (Ultralytics YOLO, `core.device.get_yolo_device()` for
  GPU/CPU selection, falls back to CPU on a runtime GPU failure the same way `fire_detection`
  does) / `NullPlateDetector` (returned by `create_plate_detector()` when no weights file exists
  at `models/plate/plate_detector.{onnx,pt}` — vehicle detection is then inert, not crashing,
  same Null-object pattern as `NullFireDetector`). **The shipped model is a generic pretrained
  plate detector, not fine-tuned on Pakistani plates** — see "What's still not built" below.
- `preprocess.py` — pure OpenCV, no model: `crop_plate()` (padded bbox crop from the full-res
  frame) and `preprocess_plate()` (deskew, resize, CLAHE, sharpen) — the OCR-quality lever if
  reads are unreliable on a real camera; tune here before touching the OCR wrapper.
- `ocr.py` — `PlateOCR` (PaddleOCR, `use_angle_cls=False` since `preprocess_plate` already
  deskews) / `NullPlateOCR` — **`paddleocr`/`paddlepaddle` are optional at runtime**: if either
  fails to import, `create_plate_ocr()` logs once and returns `NullPlateOCR` (plates are detected
  but never read) instead of crashing the whole backend. Both are pinned in `requirements.txt`
  as heavy, explicitly-called-out dependencies — do not assume they're always installed.
- `aggregate.py` — `PlateAggregator`: per-camera IoU track (mirrors `fire_detection/confirm.py`'s
  `_Track`/`_iou` shape) + majority vote across the track's recent votes; see step 3 above.
- `authorize.py` — `VehicleAuthorizer`: registry lookup (exact + Levenshtein near-miss) →
  `AuthDecision` + cooldown; see step 4 above. `AuthDecision.REVIEW_REQUIRED` exists specifically
  for a plate one edit away from a registered one — a likely OCR misread that shouldn't
  auto-deny, but also shouldn't silently auto-authorize.
- `scripts/test_plate_pipeline.py` — standalone CLI (`--webcam N` or `--image path`) that runs
  detect → crop → preprocess → OCR → normalize and prints/annotates the result, independent of
  the backend — the tool for validating real-world OCR quality against an actual camera before
  trusting the full pipeline.

### Why a separate `plate_normalized` column, mirroring `safe_name`

### Why a separate `plate_normalized` column, mirroring `safe_name`

Employees are keyed by `safe_name` (a derived, canonical identity key) while `access_logs.name`
stays human-readable — see §"Where identity is stored". Vehicles repeat that split for the same
reason: an operator types "LEB-1234", "LEB 1234" or "leb1234" and all three must be **one**
registration, not three near-duplicates that silently fragment authorization. `vehicles.plate_number`
is stored exactly as entered (what the admin sees on the card); `vehicles.plate_normalized`
(`plate_recognition.normalize_plate()` — uppercase, separators stripped, letters+digits only) is
the **match key**, carries the unique index, and is what every future OCR comparison will look up
against. `plate_format` is set at save time (`validate_plate()` against the format registry) and
is informational only in Phase 1 — an unrecognized shape still saves (the registry can't assume
it has seen every plate style in the country), it just renders an "Unverified format" badge on the
card instead of blocking the save.

### `plate_recognition/` — normalization is separated from OCR concerns on purpose

- `normalize_plate(raw)` — the canonical key used by the registry today: strip separators, upper-case,
  keep `[A-Z0-9]` only. **Does not** strip a trailing year, because a human typing a plate into the
  registry form is not going to include one — stripping digits from manually-entered data would
  silently corrupt real plate numbers that happen to end in something year-shaped.
- `normalize_ocr_reading(raw)` — `normalize_plate()` **plus** `strip_probable_year()`, a heuristic
  trim of a short trailing numeric group that looks like the small year stamp Pakistani plates
  carry. This is the function Phase 3/4 (OCR + temporal aggregation) must call on model output —
  never `normalize_plate()` there, and never `normalize_ocr_reading()` on registry input. Two
  functions instead of one flag because the two call sites have opposite correctness risks (losing
  real characters from a human vs. keeping a year stamp that isn't part of the plate).
- `formats.py::PlateFormat` — one entry per plate style (`punjab_new`, `sindh`, `ict`, `kp`,
  `balochistan`, `commercial`, …), each a `label` + `provinces` tuple + regex `pattern` matched
  against the **normalized** (separator-free) string, so a format author never has to account for
  dashes/spaces in the pattern itself. `load_formats()` reads `VISION_PLATE_FORMATS_FILE` (a JSON
  array merged over `DEFAULT_FORMATS` by `id`, so a site can add a provincial format the defaults
  don't cover without touching code) and falls back to the built-in defaults when unset — same
  shape as `hazard_flags`'s watch/ignore lists being data, not code.
- **Deliberately no OCR/detection code here yet.** This package is pure string logic so Phase 2/3
  can depend on it without pulling in YOLO/PaddleOCR, and so the normalization rules can be unit-
  tested (and argued about) independently of any model.

### Data model — `backend/database.py`

```sql
vehicles(
  id, plate_number, plate_normalized UNIQUE, owner_name, vehicle_type,
  color, plate_format, status ('active'|'inactive'), notes, photo_ext,
  created_at, updated_at
)
```

`create_vehicle()`/`update_vehicle()` re-run `_vehicle_plate_fields()` (normalize + validate) on
every plate write and 409 on a `plate_normalized` collision with a *different* vehicle — the same
duplicate-prevention shape as employee enrollment's conflict check, just keyed on a plate instead
of a face embedding. `delete_vehicle()` also removes the photo file, mirroring
`FaceRegistrar.delete()` removing `embeddings/`+`faces/` together rather than leaving an orphan.
There is no `employee_zones`-style join table yet — Phase 1 has no zones/cameras concept for
vehicles, only a global active/inactive flag.

### API — `backend/main.py`, gated `operator` (mirrors `/api/employees`)

`GET /api/vehicles` (search/status/type filters) · `GET /api/vehicles/types` (distinct types for a
filter dropdown, same pattern as `GET /api/designations`) · `GET /api/vehicles/lookup?plate=`
(normalized-plate lookup — this is the endpoint Phase 5's authorization engine will call) ·
`GET/POST/PATCH/DELETE /api/vehicles/{id}` · `GET/POST/DELETE /api/vehicles/{id}/photo`. Photos
follow the profile-avatar pattern exactly: `backend/vehicle_photos/{id}.{ext}` (gitignored, id-derived
filename so path traversal is structural, not validated), decode→square-crop→resize→re-encode on
upload so a stored file is guaranteed to be a real image, `?w=` resize on read via the same
`media_thumbs` cache every other image endpoint uses.

### `vehicle_access_logs` — a separate table from `access_logs`, on purpose

```sql
vehicle_access_logs(
    id, plate_number, plate_normalized, decision, confidence, agreement,
    vehicle_id, owner_name, vehicle_type, reason, plate_image, scene_image,
    camera_id, gate, zone_name, timestamp
)
```

A vehicle event is a genuinely different evidence shape from a face event (plate crop + full
scene frame + OCR confidence/agreement, vs. `employee_key` + zone status), and reusing
`access_logs` would repeat the exact mistake `get_person_summaries`/`get_chart_range` already had
to special-case around once for fire rows (see §"Fire rows in access_logs") — a second unrelated
row-shape sharing one table. `database.log_vehicle_event()`/`get_vehicle_event()`/
`list_vehicle_events()`/`get_vehicle_event_summary()` mirror the equivalent `access_logs`
functions (pagination, decision/date-range filters, search by plate/owner) but stay entirely
separate — nothing here touches `access_logs` aggregation or its fire-row scoping.
`find_vehicle_near_miss()` (Levenshtein distance against `plate_normalized`) backs
`VehicleAuthorizer`'s `REVIEW_REQUIRED` path (step 4 above) and is the one place vehicle lookup
logic lives outside the `vehicles` CRUD functions.

### API — `backend/main.py`, gated `operator` (mirrors `/api/vehicles`)

`GET /api/vehicles/events` (paginated, filtered by `decision`/date range/search) ·
`GET /api/vehicles/events/summary` · `GET /api/vehicles/events/{id}` ·
`GET /api/vehicles/events/{id}/plate-image` · `GET /api/vehicles/events/{id}/scene-image`. All
five are registered **before** the existing `/api/vehicles/{vehicle_id}` routes so `events` never
matches as a `{vehicle_id}` path parameter — the same ordering trap `/api/faces/backup*` avoids
relative to `/api/faces/{name}` (see §"Enrollment backup"). No new `permissions.py` line was
needed: both prefixes fall under the existing `/api/vehicles` → `operator` rule by longest-prefix
match. `PATCH /api/cameras/{id}/shutters-enabled` (bulk shutter-row toggle, see §"Per-camera
capability grid") is `manager`, matching every other camera-config write.

### Frontend — `frontend/src/app/(dashboard)/vehicles/page.tsx`

Two tabs, one page: **Registry** (unchanged from Phase 1 — `VehicleFormDialog` + card grid +
inline `PageSearchBar`, mirroring `cameras/page.tsx`'s shape rather than introducing a new list
pattern) and **Activity** (`VehicleActivityTab`, new) — event history reusing the shared
`StatusFilterTabs`/`PaginationBar` chrome from Access Logs/Clips, filtered by `AuthDecision` and
searched by plate/owner. Sidebar entry and permissions are unchanged (`operator` rank, same as
the API); `frontend/src/lib/permissions.ts` and `proxy.ts` needed no new lines since nothing
changed rank.

- **Live monitor** (`frontend/src/app/monitor/page.tsx`): `data.vehicles` (from
  `latest_results[device_id]["vehicles"]`) is parsed the same tick as `data.faces`, sorted by
  decision priority, and rendered as `VehicleCard` (`frontend/src/components/VehicleCard.tsx`,
  mirrors `IdentityCard.tsx`'s shape/animation/decision-colour convention: green
  `AUTHORIZED`/"ENTRY ALLOWED", amber `DENIED`, yellow `REVIEW_REQUIRED`, red `UNAUTHORIZED`) —
  stacked alongside (not replacing) any `IdentityCard` also showing, since a camera can run face
  and vehicle together. A **browser-side** announcement fallback
  (`frontend/src/lib/sound.ts::speakVehicleEntered`) fires only when the backend has no audio
  (Docker), mirroring `speakWelcome`'s split.
- Both the backend queue (`welcome_announce.enqueue_vehicle`) and the browser fallback
  (`speakVehicleEntered`) reuse the same debounced, pinned-female-voice machinery §"Welcome
  announcement" already documents — there is no second voice-selection or debounce
  implementation for vehicles.

### What's still not built — read before assuming more is wired up

- **No relay/gate trigger for vehicles.** An `AUTHORIZED` decision logs, shows a card, and
  announces — it does **not** call `relay.request_unlock()`. `relay_arbiter` remains
  face-authorization-only; wiring a vehicle decision into it is a deliberate, not-yet-made
  decision (a plate is weaker evidence than a face + zone check, and the arbiter's per-camera
  voting model would need to account for a second, independent reason to open the same door).
- **No Pakistani-plate fine-tuning.** `PlateDetector` loads a generic pretrained YOLO plate model
  (`models/plate/plate_detector.{onnx,pt}`) — same caveat `CLAUDE.md` already gives the fire
  model before its own dataset/training pass (see §"Training the fire model" for the shape that
  calibration work would take): real-world accuracy on Pakistani plate fonts/formats has not been
  measured against site footage, only sanity-checked via `scripts/test_plate_pipeline.py`.
- **No `AUTHORIZATION_THRESHOLD` beyond what's in `plate_detection/config.py`.** The thresholds
  that exist (`VISION_PLATE_CONF`, `_OCR_MIN_CONF`, `_MIN_CONSISTENT_FRAMES`,
  `_AGGREGATE_MIN_AGREEMENT`) are all in one place as intended, but none have been calibrated
  against real gate footage the way `VISION_FIRE_CONF` was — see §"Training the fire model" for
  what that calibration pass looks like when it happens here.
- **`GET /api/vehicles/lookup` is still unauthenticated-by-bundle only in the sense that any
  `operator`+ session can call it** — it is not the trusted internal call `VehicleAuthorizer`
  actually uses (that calls `database.get_vehicle_by_plate`/`find_vehicle_near_miss` directly,
  in-process). Re-examine this boundary if a future phase exposes authorization over HTTP to
  something other than the in-process worker.

## Lifter zone authorization

A third, **independent** authorization surface, alongside face recognition and vehicle ANPR:
"is this forklift/lifter registered, active, and cleared for THIS camera's zone." Structurally
it mirrors Vehicle ANPR (own `lifter_enabled` capability flag, own detection package, own
access-log table, own live-monitor card) — but its authorization *rule* is the deliberate
opposite of both the employee zone model and the vehicle registry.

### The one rule that's inverted on purpose: fail-closed, not fail-open

Every other authorization surface in this codebase is **fail-open on zones**: an employee with
no `employee_zones` rows still gets a face-recognition "authorized" outcome if the camera itself
has no zone configured, and a vehicle has no zone concept at all — only a global active/inactive
flag. A **lifter is fail-closed**: `lifter_detection/authorize.py::LifterAuthorizer._decide()`
treats an *empty* zone list identically to "assigned, but not to this one" — both deny. A brand
new lifter, registered but never assigned to a zone, is **denied at every camera** until an
admin explicitly checks at least one zone box, not authorized everywhere. This was the literal
requirement the feature was built for ("no lifter allowed in another zone"), and it is why
`create_lifter()` writes the lifter row and its `lifter_zones` assignments in the **same
transaction** — a lifter must never be briefly visible with zero zones (which would silently
read as fail-closed-everywhere for a moment, then flip once the second write lands; the
transaction just makes that moment not exist). A camera with **no zone configured at all** is a
separate case from "lifter has no zones" — with nothing to enforce, that camera authorizes any
active, registered lifter regardless of zone assignment (`camera_zone` falsy short-circuits
before the zone-membership check).

### Two detection channels, one identity

Unlike a vehicle (OCR only) or a face (one biometric channel), a lifter is identified two ways
that both resolve to the same key:

1. **QR code** (`lifter_detection/qr.py::QrReader`, zero new pip dependency — `cv2.QRCodeDetector`
   is already in every `opencv-python*` wheel). A payload either decodes to exactly
   `VAI-LFT:<tag_number>` or it's ignored — a pallet barcode, a poster, a phone screen in frame
   never reaches the authorizer as garbage identity. **No confidence score, no temporal voting**:
   an exact decode is immediate high-confidence identity, authorized on the same tick, mirroring
   the fast-path a registry-hit plate already gets in `_vehicle_loop_tick`.
2. **Painted number tag** (YOLO detect + the existing shared `PlateOCR`, digits-only post-filter,
   `lifter_detection/aggregate.py::LifterAggregator` temporal voting) — noisy, so it needs
   `LIFTER_MIN_CONSISTENT_FRAMES` agreeing reads before a reading is trusted, exactly like the
   vehicle plate channel.

Both channels normalize through **one function**, `lifter_detection/normalize.py::normalize_lifter_tag()`:
digits-only, zero-padded to 3 digits — `"007"`, `"07"`, `"7"`, and the decoded QR payload
`"VAI-LFT:007"` all resolve to the same `"007"`. **Cooldown is keyed by this resolved identity,
not by channel or track id** — a QR hit and a tag-OCR hit of the same physical lifter within
`VISION_LIFTER_EVENT_COOLDOWN` (15s default) collapse into one event, not two.

### Identity is system-generated, never admin-typed — and never renumbered

`database._next_free_lifter_number()` gap-fills the **lowest free** 3-digit number
(mirrors `_renumber_camera_device_ids()`'s gap-filling, but crucially **does not renumber
survivors**): a lifter's tag is physically printed on a card bolted to that machine, so deleting
lifter `#005` only frees slot `005` for the *next new* lifter — `#001-004`/`#006+` never move.
Renumbering an existing lifter the way camera device IDs self-heal would silently invalidate a
printed card still on the forklift. `tag_number`/`tag_normalized`/`qr_payload` are therefore
**immutable once created** — `update_lifter()`'s editable set (`_LIFTER_EDITABLE`) is
`name`/`lifter_type`/`status`/`notes` only. `GET /api/lifters/{id}/qrcode.png` (admin/operator,
rides the `/api/lifters` permission line) generates the QR **on the fly** from `qr_payload`
(`qrcode.make()` → `io.BytesIO()` → `StreamingResponse`) and is never cached to disk — it's a
pure function of an immutable string, so there is nothing to invalidate and nothing to back up.
The Lifters page's Edit dialog has a "Print QR tag" button that opens a small popup window and
calls `window.print()` on load, for exactly this: producing the physical card to bolt on.

### Backend wiring — mirrors Vehicle's shape exactly, added as the 5th capability flag

`cameras.lifter_enabled` (via `_safe_alter`, default 0) joins `face_enabled`/`fire_enabled`/
`vehicle_enabled` and (per-row) `shutters.enabled` in the capability grid (see §"Per-camera
capability grid" above) — **non-exclusive with everything**, including itself running alongside
face + vehicle + shutter on the same camera. Only Face ↔ Fire remains the one exclusive pair.

- `CameraWorker.__init__` adds `self._lifter_enabled`, one `LifterAggregator()` instance per
  worker (never shared, same rule as `PlateAggregator`), and `self._lifter_last_seen` (the
  live-monitor card decay tracker, same shape as the vehicle equivalent).
- `_effective_lifter_interval()` scales `VISION_LIFTER_INTERVAL` by the count of
  `lifter_enabled` workers, **from day one** — the exact fix CLAUDE.md's "why the backend used
  to get stuck" section already had to retrofit onto fire and vehicle after the fact. Lifter is
  the fourth detector added to this grid; it ships with that scaling already in place rather
  than reproducing the bug a third time.
- **The QR pass inside `_lifter_loop_tick` is deliberately UNTHROTTLED** — it runs every tick
  regardless of `_effective_lifter_interval()`, because it's plain OpenCV with no model lock and
  no meaningful CPU cost, unlike the tag-number pass which shares `YOLO_MODEL_LOCK` (with fire +
  plate) and `OCR_MODEL_LOCK` (with plate OCR) — no new locks were introduced for this feature.
- `_authorize_and_log_lifter()` calls `LifterAuthorizer.evaluate()` under a lifter-specific lock
  (mirroring the vehicle authorizer's per-worker-tick discipline, not real thread-safety inside
  the authorizer itself), and on a non-`None` result: saves a tag crop + full scene snapshot,
  extends the camera's `ClipRecorder` session, logs to `lifter_access_logs` on a background
  thread, calls `welcome_announce.enqueue_lifter()` ("Lifter Entered" TTS) **only on
  `AUTHORIZED`**, and creates an alert for every non-authorized outcome (`severity=high` for
  `ZONE_VIOLATION`/`UNAUTHORIZED`, `medium` for `DENIED`/`REVIEW_REQUIRED`).
- `_publish_lifter_cards()` merges into `latest_results[device_id]["lifters"]` — **merge, not
  overwrite**, the same rule vehicle and face already follow (see §"Per-camera capability grid"),
  so a camera running face + vehicle + lifter together can show all three cards on one monitor
  poll without one clobbering another's dict key.

### Data model — separate tables, same reasoning as `vehicle_access_logs`

```sql
lifters(
  id, tag_number, tag_normalized UNIQUE, qr_payload, name, lifter_type,
  status ('active'|'inactive'), notes, photo_ext, created_at, updated_at
)
lifter_zones(lifter_id, zone_id, assigned_at, PRIMARY KEY(lifter_id, zone_id))  -- many-to-many,
                                                                                 -- mirrors employee_zones
lifter_access_logs(
  id, lifter_id, tag_number, name, lifter_type, decision, channel ('qr'|'tag'),
  confidence, agreement, tag_image, scene_image, camera_id, gate, zone_name, timestamp
)
```

`lifter_access_logs` is a table of its own rather than a row shape jammed into `access_logs`,
for the exact reason `vehicle_access_logs` already is (see §"`vehicle_access_logs` — a separate
table from `access_logs`, on purpose" above) — reusing `access_logs` here would repeat the same
mistake a third time. `database.get_all_lifter_zone_names()` returns
`{tag_normalized: [zone_name, ...]}` for every lifter *with at least one zone row* — **a lifter
with none is deliberately absent from this dict, not present with an empty list**, because
`LifterAuthorizer`'s injected zone lookup treats "absent" and "empty" identically (both deny) and
pre-populating every lifter with `[]` here would be pure waste for the common "not yet assigned"
case.

### API — `backend/main.py`, gated `operator` (mirrors `/api/vehicles`)

One `permissions.py` line, `("/api/lifters", "operator", "operator", "operator")`, covers
`GET/POST/PATCH/DELETE /api/lifters[/{id}]`, `GET /api/lifters/types`, `GET/POST/DELETE
/api/lifters/{id}/photo`, `GET /api/lifters/{id}/qrcode.png`, and the five event-history routes
(`GET /api/lifters/events[/summary|/{id}|/{id}/tag-image|/{id}/scene-image]` — registered
**before** `/api/lifters/{lifter_id}`, same ordering rule `/api/vehicles/events` and
`/api/faces/backup*` already follow, so `events` never matches as a path parameter).

### The vehicle-body presence gate — closing the "print the QR" hole

Bare QR/tag decoding answers only "was this text visible somewhere in frame" — a photo or
printout of a registered lifter's QR held up to any camera reads identically to the real card
bolted to the real machine. `lifter_detection/body.py` adds a second, independent signal that
must ALSO be true before either channel authorizes: a **forklift-shaped body** must be detected
at roughly the same place, on a reasonably fresh tick. `CameraWorker._lifter_body_confirmed()`
(`backend/main.py`) is the gate both channels (QR every tick, tag-number on its own throttle)
check before calling `_authorize_and_log_lifter()`.

**Target machines at this site:** Caterpillar counterbalance forklifts (yellow CAT diesel/LPG
sit-down trucks with a mast and overhead guard). COCO has no "forklift" class, but those
machines match YOLO11n's **truck** class well enough to use as a presence gate (`car`/`bus` are
kept as a secondary match for odd angles). Pallet jacks and walkie stackers are **out of
scope** for this proxy — they will often fail the body check.

- Prefer dedicated weights at `models/lifter/lifter_body_detector.{onnx,pt}` if present; otherwise
  the shared `models/yolo/yolo11n.pt` filtered to truck/car/bus. Drop-in upgrade, same pattern
  as the tag detector.
- A **separate loaded model** from `object_detection/detect.py`'s `ObjectDetector` (that one is
  off by default and filtered to office objects). Gated purely by `VISION_LIFTER_REQUIRE_BODY`
  and whether any camera has `lifter_enabled`.
- Runs on the **same throttle** as the tag-number pass (`_effective_lifter_interval()`), under
  `YOLO_MODEL_LOCK`. The QR channel (unthrottled) reads `self._lifter_body_boxes`.
- **Fails closed** on an empty or stale cache (`VISION_LIFTER_BODY_CACHE_TTL` = 2.0s).
- Point-in-expanded-box test with `VISION_LIFTER_BODY_MARGIN_PX` = 80 (the QR on a CAT forklift
  sits on the overhead guard/mast, which YOLO often clips off the truck box).
- `VISION_LIFTER_REQUIRE_BODY=0` reverts to decode-only identity. A failed model load also
  degrades to "gate disabled" rather than crashing (`create_lifter_body_detector()` never
  raises), logged once via `[LifterBody] !`.
- Validate against a real CAT photo with `python scripts/test_lifter_pipeline.py --image path.jpg`
  — orange box = body, green QR/tag = on that body, red = code with no forklift (would be denied).

### The tag-number channel is UNCALIBRATED — read before trusting it for anything

There is no pretrained "number card on a forklift windshield" model to ship, and no reason to
train one before knowing whether the idea works on real hardware. `lifter_detection/detect.py::
create_lifter_tag_detector(fallback=None)` handles this the same zero-VRAM way the plate/fire
detectors handle a missing weights file: with no dedicated weights at
`models/lifter/lifter_tag_detector.{onnx,pt}`, it returns **the caller's already-loaded shared
`PlateDetector` instance**, passed in as `fallback` — a generic single-class YOLO box detector
trained on car license plates, reused as a placeholder rather than loading a second model that
would cost VRAM for a feature that might not even need it (see §"GPU inference & the VRAM
budget": "adding a camera/feature adds zero VRAM"). OCR reuses the existing shared `PlateOCR`
singleton the same way — no second PaddleOCR instance.

⚠️ **This means real-world tag-number accuracy is unknown until you test it against your own
camera and your own printed cards.** A car plate and a windshield-mounted paper/plastic number
card are different objects at different angles under different lighting. QR decoding is reliable
from day one — it's a deterministic decode, not a model — but the tag-number channel should be
treated as a **redundant backup to QR**, not the primary signal, until proven.
`scripts/test_lifter_pipeline.py` (mirrors `scripts/test_plate_pipeline.py`) runs both channels
standalone against a webcam or a single image, prints every reading with its resolved
`tag_normalized` identity, and takes a `--qr-only` flag to skip loading any model at all when you
just want to check the QR channel. Print a test tag and run it against the real gate camera
before rolling the tag channel out across zones.

### What's still not built

- **No relay/door integration**, matching Vehicle's current unwired state and for the same
  reason — a scanned tag is weaker evidence than a face + zone check, and wiring a second,
  independent "why the door should open" reason into `relay_arbiter`'s per-camera voting model
  is a deliberate, not-yet-made decision, not an oversight.
- **No dedicated tag-detector training pass** — see the uncalibrated-accuracy warning above.
  If the plate-detector fallback proves too weak on real footage, the training workflow
  described in §"Training the fire model" is the shape that work would take here too (collect
  real footage of printed tags, dedupe, label, train, drop weights at
  `models/lifter/lifter_tag_detector.onnx`, calibrate the confidence threshold).

## Key env vars (defaults in code)

Performance / feed:
- `INFER_WIDTH`/`INFER_HEIGHT` = **960/540** (aspect-correct 16:9; single source in `core/utils.py` — changing it forces a full re-enrol, see alignment geometry) · `CAPTURE_WIDTH`/`CAPTURE_HEIGHT` = 1280/720
- `VISION_INFER_ZOOM` = 1.0 (**compose keeps it at 1.0 — off**) — centre-crop the full-res original before the `INFER_WIDTH`×`INFER_HEIGHT` resize so distant heads aren't ~12 px. Crop keeps the source aspect ratio, so it composes cleanly with align-from-original. **Only raise it when the capture is well above the infer size.** It made sense at 640×480 infer; against a 1280×720 capture at 960×540 infer, zoom 2.0 crops 640×360 and then *upscales* 1.5× — pure interpolation that adds no detail, amplifies H.264 noise into face-like texture (false boxes on foliage), softens real faces (lower match scores), and blinds the camera to anyone off-centre. Boxes/landmarks are mapped back to full-frame infer space for the overlay and the alignment/crop-save paths.
- `VISION_SMALL_FACE_SIDE` = 48, compose sets **72** to match 960×540 (the 48 default was tuned at 640×480 — scale it with the infer size or the refine path silently stops firing) · `VISION_SMALL_FACE_FILL` = 0.30 — if a YuNet box is smaller than this, `VisionPipeline` crops around it from the full-res original, resizes that (aspect-correct-by-construction) crop to `INFER_WIDTH`×`INFER_HEIGHT`, **re-detects**, and aligns from the refined landmarks. This is what recovers enrolled employees on high/wide outdoor cameras.
- `VISION_SMALL_FACE_MAX_REFINES` = 2 — **hard cap on refines per frame.** Each refine is a FULL extra YuNet detect under the global `INFERENCE_LOCK`, so an uncapped crowd of distant faces turns one tick into N detects and stalls every camera at once. The budget goes to the largest small faces (nearest, most likely to refine usefully); the rest fall back to normal alignment rather than being dropped.
- `YUNET_SCORE_THRESHOLD` = **0.65** (code default and compose both). It was briefly lowered to 0.50 to reach distant heads while inference ran at 640×480; at 960×540 the same head is ~1.5× bigger and clears 0.65 on its own, so 0.50 only bought false boxes on foliage/bark that became "Unknown person" rows and empty clips. The evidence floor below is still what protects the write path — do not lower this *and* the floor together.
- `STREAM_MAX_WIDTH` = 960 · `STREAM_JPEG_QUALITY` = 72 · `STREAM_TARGET_FPS` = 12 — compose pins **960 / 72 / 20** as `${VAR:-default}`, the GPU-deployment values (see §"Live-feed and clip frame rate"). They had been cut to 640/60/10 for a **Wi-Fi-bound** site whose CPU was idle (~61% of one core) while its link was saturated; that site must set the lower numbers back in `.env`, which needs no rebuild. **None of this is GPU work** — capture, resize and JPEG encode are CPU + bandwidth; the GPU only freed the cores. Decoupled from `INFER_WIDTH`/`INFER_HEIGHT` — changing these never touches recognition geometry or needs a re-enrol. A camera also cannot stream faster than it films. · `CAPTURE_BUFFER_FLUSH` = 6 (compose raises to **12**: max stale-frame drain per read — the timed drain usually stops sooner, but a Wi-Fi stall can buffer well past 6 frames before recovering, and each one here is a cheap already-received grab, not a fresh decode wait) · `CAPTURE_DRAIN_FRESH_SECS` = 0.015 · `VISION_STREAM_FAIL_RECONNECT` = 40
- `VISION_RTSP_TRANSPORT` = tcp (`udp` is the fix to try on a camera that's on Wi-Fi and shows "freeze, then jump" on the live tile — TCP's ordered delivery means one retransmitted packet blocks every frame buffered behind it until it lands, so the decoder stalls and then dumps a burst; UDP just drops the affected frame instead of blocking the ones after it) · `VISION_RTSP_BUFFER_FRAMES` = 3 (decoded-frame slack to absorb jitter; raise it on a box with CPU/RAM to spare — see the OptiPlex 7060 case: i7-8700, 6 cores, backend measured ~61% of one core under active detection, so CPU was never the bottleneck there — the "laggy" symptom was the camera's Wi-Fi link, not inference cost). Both are per-site `.env` knobs (not pinned in `docker-compose.yml`) precisely because link quality varies per install; A/B them with `docker compose up -d --no-build` (no rebuild needed).
- **RTSP is TCP, not `nobuffer`.** `_open_capture` used to set `fflags;nobuffer|flags;low_delay`. That is hostile to HEVC: the decoder needs a GOP of reference frames, those flags throw them away, every later P-frame fails with `Could not find ref with POC` / `Error constructing the frame RPS`, `grab()` returns False, and reconnecting mid-GOP never recovers — CAM-01 stays OFFLINE while Test still said "Stream reachable" (`isOpened()` is TCP, not a decoded frame). Open is now `rtsp_transport;tcp|stimeout;5000000`; the worker stays on the same session through ~one GOP (`VISION_STREAM_FAIL_RECONNECT`) and does not drain until the first frame actually decodes. The live-edge drain still runs after that, so H.264 latency is unchanged. Prefer switching the camera itself to **H.264** — HEVC on a CPU door box is the wrong default.
- **`VISION_RTSP_LOW_LATENCY`** = 0 — the flip side of the point above: removing `nobuffer`/`low_delay` fixed the HEVC reconnect loop but re-enabled FFmpeg's default RTSP jitter buffering, which shows up as a **steady** multi-second glass-to-glass delay (distinct from the "freeze, then jump" stutter `VISION_RTSP_TRANSPORT=udp` targets — both can be present on the same Wi-Fi link, and they need different fixes). Set `=1` to opt back into `fflags;nobuffer|flags;low_delay|max_delay;500000` and a 1-frame `CAP_PROP_BUFFERSIZE` — only safe to try now because `VISION_STREAM_FAIL_RECONNECT` rides out the resulting decode failures on the same session instead of tearing it down on the first one. **Diagnose before flipping this**: open the camera's raw RTSP URL directly in VLC (same LAN, bypass the backend entirely) and time the delay against a clock/stopwatch in frame. If VLC itself lags several seconds, the delay is inherent to the camera/Wi-Fi link (encoder-side buffering, weak signal) and no flag here will remove it — the fix is a wired link or a better camera. If VLC is near-instant and only this pipeline lags, this flag is the right lever. `.env`-only, no rebuild (`docker compose up -d --no-build`).
- **`VISION_RTSP_DRAIN_STALL_LIMIT`** = 40 — safety net for the monitor being stuck *minutes* in the past with no error logged at all (the camera's own on-screen clock is the tell — it's baked into the JPEG by the camera, so a stale frame shows a stale timestamp). The live-edge drain in `_read_latest_frame` stops as soon as one `grab()` blocks, but if the backlog is being fed faster than `CAPTURE_BUFFER_FLUSH` grabs/read can clear it, every read exhausts its cap without ever seeing that blocking grab — every individual `grab()`/`retrieve()` still *succeeds* (stale frames decode fine), so the `STREAM_FAIL_RECONNECT` failure path never fires, and the gap only grows. `_read_latest_frame` now returns a third `exhausted` flag; `run()` counts consecutive exhausted reads and forces a hard reconnect once `VISION_RTSP_DRAIN_STALL_LIMIT` is hit — a fresh RTSP session starts at the *current* live position, which is a reliable way back to real time when nothing else reveals how deep the backlog actually is. One exhausted read is normal (an ordinary blip can be deeper than one flush cap and clears within a handful of reads); only a long unbroken run means the backlog is structurally not shrinking. `.env`-only, no rebuild.
- **`VISION_RTSP_CAPTURE_BACKEND`** = opencv (`ffmpeg` is the escape hatch when drift survives even a full reconnect). If a brand-new RTSP session — which the reconnect above forces, and which always starts at the camera's *current* live position — still shows footage that's minutes old, the backlog cannot be anything `RTSP_DRAIN_STALL_LIMIT` can see or reset: it's FFmpeg-internal state that `cv2.VideoCapture`'s wrapper never exposes to Python (`OPENCV_FFMPEG_CAPTURE_OPTIONS` / `CAP_PROP_BUFFERSIZE` have no *guaranteed* effect across OpenCV/FFmpeg build combinations — they may simply be silently ignored on a given build). `ffmpeg` bypasses that wrapper entirely: `_FFmpegRawCapture` runs a persistent `ffmpeg` CLI subprocess (the binary `imageio-ffmpeg` already bundles — no Dockerfile change) decoding to a raw `bgr24` pipe, and a background thread drains that pipe as fast as the OS allows, keeping only the newest fully-read frame. There is no Python-side queue for a backlog to hide in, and the OS pipe itself (default 64 KB on Linux) can't hold more than a fraction of one raw frame, so a slow reader back-pressures the ffmpeg process almost immediately instead of a buffer growing unseen for minutes. Frames are scaled+padded to `CAPTURE_WIDTH`×`CAPTURE_HEIGHT` (1280×720) inside ffmpeg so the reader has a fixed, known frame size — this is the "original" frame downstream code aligns/detects from for that camera, same as the local-webcam path already assumes. `.env`-only, no rebuild; duck-types only `read()`/`isOpened()`/`release()`, so `_read_latest_frame` special-cases it (no grab/retrieve split — the reader thread already IS the "keep only latest" logic, so nothing can ever register as "exhausted"). If this *still* doesn't fix a multi-minute drift, the delay is upstream of anything in this backend entirely — the camera/NVR itself, or the network path to it (confirm with the direct-RTSP-in-VLC test described under `VISION_RTSP_LOW_LATENCY` above).
- **Live view is client-paced, not MJPEG.** The monitor and camera pages render `frontend/src/components/LiveFeed.tsx`, which chains single-frame fetches to `GET /video/frame/{device_id}` — the next frame is requested only after the previous one rendered. This makes display lag *impossible to accumulate*: a slow link or buffering proxy degrades to lower fps, never to a growing delay. The continuous `/video/stream/{device_id}` MJPEG endpoint still exists (direct viewing, curl) but had the opposite failure mode — any intermediary that buffers the multipart stream (Next.js rewrite proxy, socket buffers) queues frames indefinitely and the monitor drifts minutes behind real time while access logs (which read live frames directly) stay current.
- `NEXT_PUBLIC_STREAM_URL` (frontend, build-time): point `/video/*` requests directly at the backend's published port (e.g. `http://<lan-ip>:8000`) to skip the Next.js rewrite proxy — one less hop per frame. Default: same-origin through the proxy (safe now that the view is client-paced).
- `CAPTURE_RETENTION_DAYS` = 30 — startup prune of `backend/captured_faces/` media (snapshots, previews, unknown queue + orphaned `.thumbs`).
- `ACCESS_LOG_MAX_WIDTH` = 1280 · `ACCESS_LOG_JPEG_QUALITY` = 88 — the **unboxed** full-frame snapshot written per access-state per pass (`_save_access_snapshot`). This is also the image the VLM captions, so lowering it degrades captions as well as evidence; use `?w=` (`media_thumbs`) for list views instead of shrinking the stored file.
- `PREVIEW_CAPTURE_INTERVAL` = 0.6 — throttle on the live monitor's preview crop writes.
- `VISION_CV2_THREADS` — `cv2.setNumThreads` cap; defaults to the same half-the-cores value as `OMP_NUM_THREADS`. Both are applied at the top of `backend/main.py` *before* cv2/onnxruntime import (see §"Threading & concurrency"). Compose raises them (`OMP_NUM_THREADS`=4, `VISION_CV2_THREADS`=6) because on GPU the feed, not inference, is what needs the cores.
- **`STREAM_IDLE_AFTER_SECS`** = 10 · **`STREAM_IDLE_FPS`** = 0 in code (0 ⇒ follow `LOG_CLIP_FPS`), **compose pins 6** — **viewer-gated encoding.** Every camera used to JPEG-encode at `STREAM_TARGET_FPS` forever, watched or not: invisible on two cameras, the dominant CPU cost on fifteen. A camera nobody has fetched `/video/frame/{device_id}` (or held `/video/stream/`) for this long drops to the idle rate. It does **not** drop to zero — `ClipRecorder.feed()` samples the already-encoded JPEGs, so encoding must not stop or event clips come out empty. ⚠️ **The `0` default is only safe while `LOG_CLIP_FPS` is low**: at 12 it would silently raise every unwatched camera to 12 fps encoding and undo the whole saving, which is why compose pins the floor explicitly. `STREAM_IDLE_AFTER_SECS` must stay comfortably above the slowest client poll (`MonitorGrid`'s `TILE_POLL_MS`) or a live tile flaps between the two rates. Set `0` to restore always-on encoding.
- `INFERENCE_MIN_INTERVAL` = 0.10 · `INFERENCE_FRAME_SKIP` = 2 **in code**, but compose pins **0.08 / 1** — the tuned deployment values, and the numbers the rest of this bullet is about. **aggregate inference rate = 1/(MIN_INTERVAL × FRAME_SKIP)** ≈ 12.5 Hz, held constant across cameras by `_effective_infer_interval` (per-camera interval scales with camera count), so two cameras get ~6.25 Hz each. Lock **duty ≈ aggregate_rate × per-frame-cost**; at 960×540 (~39 ms measured) that's ~49% both-cameras-active. Higher Hz → smoother unknown-position tracking → fewer duplicate logs. Raise these back toward 0.10/2 (→ ~5 Hz) if CPU saturates; the hard ceiling is `CAMERA_INFER_STAGGER` (0.05 = 20 Hz aggregate). `OMP_NUM_THREADS` (compose = 3) caps ONNX threads so recognition can't starve streaming/clip encoding on the 4-core, GPU-disabled host.
- ⚠️ **Detection cost and rate multiply, and both were raised at once.** YuNet at 960×540 costs **~1.7× more per frame than at 640×480** (measured, consistent across scene types), and the rate went 0.10/2 (~5 Hz) → 0.08/1 (~12.5 Hz, 2.5×) in the same change — together **~4× the detection CPU** of the pre-960 baseline. That is affordable on the i7-7700 *as measured*, but it is the first thing to reconsider when the feed lags: halving the rate costs far less recognition quality than halving the resolution costs accuracy.
- `VISION_PERF_REPORT_SECS` = 60 · `VISION_DEBUG_PERF` = 0 — every reporting window each `CameraWorker` compares its **achieved** Hz and mean frame cost against its slot. If the work no longer fits the slot it prints `[Perf] <device>: SATURATED - ...` unconditionally, because that state *is* the feed lag: the loop holds `INFERENCE_LOCK` continuously and streaming never gets a turn. Set `VISION_DEBUG_PERF=1` to also print healthy rates while tuning. Use these numbers rather than the configured target — the target is what you asked for, not what the box delivers.
- `INFERENCE_BURST_WINDOW` = 2.0 — **burst mode**: while a face was seen in the last N seconds, the frame-skip gate is bypassed, doubling the recognition rate exactly when someone is at the gate (idle CPU cost unchanged). A fast walker in a crowd gets ~2× the passes. 0 disables.
- `VISION_CACHE_UNKNOWN_TTL` = 0.35 · `VISION_CACHE_NEAR_MISS_GAP` = 0.12 (`core/pipeline.py`) — only *clear strangers* (score below threshold−gap) are cached, and that TTL is measured from first cache time (**not** refreshed on IoU hits). Refreshing `last_seen` used to pin an approaching employee as Unknown forever after a far/blurry miss. Near-miss scores are never cached and re-embed every pass. Authorized faces still use sticky `VISION_CACHE_TTL` = 0.8.
- `VISION_SIMILARITY_THRESHOLD` = 0.40 · `VISION_SIMILARITY_MARGIN` = 0.05 — stock values, and compose now matches them. They were briefly dropped to 0.36/0.03 to cover the enrol↔gate squash mismatch; align-from-original removed that gap, and a 0.03 margin on a door means two people separated by 0.03 cosine can both open it. Near-misses log as `[Recognizer] near-miss ...` — use those to diagnose, not the threshold to paper over.
- **Crowd write path** (`_inference_loop`): all faces logged in one pass share ONE full-frame snapshot per access-state (`snap_cache`), ONE clip session, and ONE background DB thread/transaction (`database.log_access_events`). Previously a 10-person wave meant 10 full-frame resize+encodes and 10 threads each opening its own SQLite connection — at the exact moment the CPU was busiest.
- **Event clips** (`LOG_CLIP_ENABLED`=1): `ClipRecorder` (per `CameraWorker`) records a short **animated WebP** per camera *activity window* — one clip per `(camera, time-window)`, NOT per log row. `on_event()` opens/extends a session on each logged detection (cooldown `LOG_CLIP_COOLDOWN`=2.5s, cap `LOG_CLIP_MAX`=15s); every `access_logs` row in the window links to the same `clip_id`. This collapses the fragmented duplicate Unknown rows (from the low-Hz position tracker) into ONE video. Frames are sampled (`LOG_CLIP_FPS`=4 in code, **compose pins 12**) from the already-encoded MJPEG stream (≈free CPU) and buffered for `LOG_CLIP_PREROLL`=2s of pre-roll. Duplicate samples are dropped by identity (the encoder may be slower than the sampler) and `_clip_playback_fps()` muxes at the rate actually achieved, so a clip from an idle-rate camera plays at real time rather than fast-forward — see §"Live-feed and clip frame rate". Media in `backend/captured_faces/clips/`, pruned after `LOG_CLIP_RETENTION_DAYS`=14 on startup. Recorder is fully try/except-wrapped so it can never disturb the capture/inference loops.
- `VISION_ENABLE_YOLO` = 0 (off; when off, YOLO never runs). Output isn't consumed by the frontend anyway.
- `CAMERA_INFER_STAGGER` = 0.05 · `ENROLL_EVAL_INTERVAL` = 3.5 (throttles the expensive unknown-face enrollment evaluation)

Recognition (`face_recognition/recognize.py`):
- `VISION_SIMILARITY_THRESHOLD` = 0.40 · `VISION_SIMILARITY_MARGIN` = 0.05
- `VISION_MAX_EMBEDDINGS_PER_PERSON` = 12 (was 5; pose coverage) · `VISION_MAX_EMBEDDINGS_PER_BIN` = 2
- `VISION_RECOG_MODEL` = `buffalo_sc` (set `buffalo_l` for higher accuracy at more CPU — **invalidates existing embeddings, requires re-enroll**)
- `VISION_ENROLL_MIN_SCORE` = 0.82 · `VISION_ENROLL_CONFLICT_THRESHOLD` = 0.40 (rejects enrolling a face too similar to an existing employee)

Pose bins (`core/pose.py`): `VISION_POSE_YAW_CENTER_MAX` = 0.13 · `VISION_POSE_YAW_TURN_MIN` = 0.20 · `VISION_POSE_PITCH_CENTER_MAX` = 0.12 · `VISION_POSE_PITCH_TILT_MIN` = 0.18 · `VISION_DEBUG_POSE` = 0 (log yaw/pitch/bin per capture for gate calibration).

Guided enrolment (Phase 1, `backend/main.py`): `VISION_ENROLL_SESSION_TTL` = 300 · `VISION_ENROLL_MIN_BINS` = 1 · `VISION_ENROLL_WIZARD_MIN_SCORE` = 0.82 · `VISION_ENROLL_WIZARD_MIN_DET_CONF` = 0.80 · `VISION_ENROLL_WIZARD_UP_MIN_DET_CONF` = 0.55 · `VISION_ENROLL_WIZARD_UP_MIN_SCORE` = 0.66 · `VISION_ENROLL_WIZARD_MIN_SHARPNESS` = 105 · `VISION_ENROLL_WIZARD_UP_MIN_SHARPNESS` = 88 · `VISION_ENROLL_FRAME_MAX_EDGE` = 960 (server-side cap on an uploaded wizard frame — matches the 960×540 the client already downscales to) · per-bin windows via `ENROLL_POSE_SPECS` (`VISION_ENROLL_PITCH_UP_MIN`, `VISION_ENROLL_YAW_DIAG_MIN`, …) · `VISION_ENROLL_PITCH_REL_MIN` = 0.028 · `VISION_ENROLL_PITCH_REL_DIAG_MIN` = 0.012 · `VISION_ENROLL_DIAG_CLOSE_AFTER` = 0 (centre-relative pitch floors that replace the absolute up/down bounds once the centre shot exists) · `VISION_ENROLL_PITCH_UP_SLACK` = 0.04 · `VISION_ENROLL_YAW_DIAG_SLACK` = 0.06 · `VISION_ENROLL_UP_CLOSE_AFTER` = 1 (after one miss, accept a chin-up that is directionally above centre even if YuNet's pitch never crossed the floor). `VISION_ENROLL_YAW_TURN_EASY` = 0.18 is the left/right floor and **must clear `VISION_ENROLL_YAW_CENTER_MAX`** (0.12) with a dead-band — `yaw_ratio ≈ 0.5·sin(head_yaw)`, so a floor near 0.07 is only ~8° and fires while the subject looks straight ahead, filling the left/right bins with frontal crops.

Passive augmentation (Phase 2 — inert unless enabled, but **compose enables it**): `VISION_AUGMENT_ENABLED` = 0 in code, **`1` in `docker-compose.yml`** · `VISION_AUGMENT_MODE` = review|auto (**compose pins `review`**) · `VISION_AUGMENT_MIN_SCORE` = 0.62 · `VISION_AUGMENT_MIN_MARGIN` = 0.12 · `VISION_AUGMENT_CONFLICT_GAP` = 0.06 · `VISION_AUGMENT_MAX_PER_BIN` = 2 · `VISION_AUGMENT_COOLDOWN` = 20 · `VISION_AUGMENT_DAILY_MAX` = 8.

Fire & smoke (**inert until the UI toggle selects fire mode**): `VISION_ENABLE_FIRE` = 1
(on by default — the mode toggle is the real switch, and the model is lazy-loaded on the
first switch into fire mode, so face-only deployments pay nothing; set `0` to hard-disable) ·
`VISION_FIRE_CONF` = 0.45
(deliberately above Ultralytics' 0.25 — calibrate with `scripts/eval_fire.py`) ·
`VISION_FIRE_IMGSZ` = 960 (must match the training resolution) · `VISION_FIRE_INTERVAL` = 1.0 ·
`VISION_FIRE_LOG_DEBOUNCE` = 60 · `VISION_FIRE_ALERT_DEBOUNCE` = 120.
Confirmation (`fire_detection/confirm.py`): `VISION_FIRE_CONFIRM_K` = 3 ·
`VISION_FIRE_CONFIRM_WINDOW` = 10 · `VISION_FIRE_TRACK_IOU` = 0.15 · `VISION_FIRE_TRACK_TTL` = 12 ·
`VISION_FIRE_REEMIT` = 60 · `VISION_FIRE_REQUIRE_GROWTH` = 0 (requires the region to expand —
a strong smoke discriminator, but it suppresses a steady contained flame, so it's off by default).

Vehicle / plate detection (`plate_detection/*`, gated per camera by `vehicle_enabled` — see
§"Per-camera capability grid"; **none of these have been calibrated against real gate footage
yet**, see §"Vehicle authorization (ANPR)" > "What's still not built"): `VISION_PLATE_CONF` =
0.45 · `VISION_PLATE_IMGSZ` = 640 · `VISION_PLATE_MIN_BOX_PX` = 40 · `VISION_PLATE_OCR_MIN_CONF`
= 0.55 · `VISION_PLATE_MIN_CONSISTENT_FRAMES` = 3 · `VISION_PLATE_AGGREGATE_MIN_AGREEMENT` = 0.6 ·
`VISION_PLATE_TRACK_IOU` = 0.3 · `VISION_PLATE_TRACK_TTL` = 3.0 (all five defined in
`plate_detection/config.py`) · `VISION_PLATE_EVENT_COOLDOWN` = 15.0 (per-plate-text authorization
cooldown, `plate_detection/authorize.py`) · `VISION_PLATE_INTERVAL` = 0.5 (the vehicle tick's own
throttle, independent of the face/fire rate — `backend/main.py`'s `VEHICLE_INFER_INTERVAL`) ·
`VISION_PLATE_CARD_DECAY` = 4.0 (how long a vehicle stays on the live-monitor card with no fresh
detection — `VEHICLE_CARD_DECAY_SECS`).

Lifter (forklift) detection (`lifter_detection/*`, gated per camera by `lifter_enabled` — see
§"Lifter zone authorization"; the tag-number channel is **uncalibrated**, reusing the vehicle
plate detector's weights as a placeholder — QR is exact from day one and needs none of this):
`VISION_LIFTER_CONF` = 0.45 · `VISION_LIFTER_TAG_IMGSZ` = 640 · `VISION_LIFTER_MIN_BOX_PX` = 40 ·
`VISION_LIFTER_OCR_MIN_CONF` = 0.55 · `VISION_LIFTER_MIN_CONSISTENT_FRAMES` = 2 ·
`VISION_LIFTER_AGGREGATE_MIN_AGREEMENT` = 0.6 · `VISION_LIFTER_TRACK_IOU` = 0.3 ·
`VISION_LIFTER_TRACK_TTL` = 3.0 (all in `lifter_detection/config.py`) ·
`VISION_LIFTER_EVENT_COOLDOWN` = 15.0 (per-resolved-identity authorization cooldown, shared
across both channels — `lifter_detection/authorize.py`) · `VISION_LIFTER_INTERVAL` = 0.5 (throttles
only the tag-number YOLO+OCR pass; the QR pass is unthrottled — `backend/main.py`'s
`_effective_lifter_interval()`) · `VISION_LIFTER_CARD_DECAY` = 4.0 (how long a lifter stays on
the live-monitor card with no fresh detection from either channel — `LIFTER_CARD_DECAY_SECS`) ·
`VISION_LIFTER_REQUIRE_BODY` = 1 (QR/tag authorize only when a forklift body is also in frame —
COCO truck proxy for CAT counterbalance trucks; set `0` to disable) ·
`VISION_LIFTER_BODY_CONF` = 0.22 · `VISION_LIFTER_BODY_IMGSZ` = 640 ·
`VISION_LIFTER_BODY_MARGIN_PX` = 80 · `VISION_LIFTER_BODY_CACHE_TTL` = 2.0.

Clip captions (**all inert unless enabled**; `backend/vlm_client.py`, `backend/caption_worker.py`):
`VISION_CAPTION_ENABLED` = 0 — **first-run seed only, NOT the switch.** The master switch lives in
`system_settings.caption_enabled` and is owned by Settings ▸ AI Descriptions (see below); once an
operator has touched the toggle the stored value wins and this env var is ignored · `VISION_CAPTION_URL` = `http://127.0.0.1:11434` (compose uses
`http://host.docker.internal:11434`) · `VISION_CAPTION_MODEL` = `moondream` (**pin an explicit
tag, never a floating alias**, or dev and prod silently diverge onto different weights;
`qwen2.5vl:3b` is the documented step-up) · `VISION_CAPTION_TIMEOUT` = 30 (hard connect+read cap —
mandatory, a wedged model load would otherwise hold the single worker thread forever) ·
`VISION_CAPTION_MAX_PX` = 512 (**the single biggest latency lever**; posting a raw 960×540 poster
is the usual cause of "the local VLM is slow") · `VISION_CAPTION_MAX_CHARS` = 240 ·
`VISION_CAPTION_RETRIES` = 2 · `VISION_CAPTION_QUEUE_MAX` = 64 · `VISION_CAPTION_SWEEP_SECS` = 300 ·
`VISION_CAPTION_KEEPALIVE` = `5m` · `VISION_CAPTION_BACKFILL` = 0 (one-shot sweep of pre-existing
clips on startup) · `VISION_CAPTION_PROMPT` (overrides the built-in appearance-only prompt — this
is how you calibrate against real gate footage without a code change).

Access logging / dedup (`backend/main.py::_inference_loop`):
- **Evidence floor — `YUNET_SCORE_THRESHOLD` decides what is a *candidate*; these decide what is worth a permanent record.** `VISION_LOG_MIN_DET_CONF` = 0.82 · `VISION_LOG_MIN_FACE_PX` = 20 · `VISION_LOG_CONFIRM_FRAMES` = 2. `_detection_is_credible()` filters `result.faces` immediately after detection, so a rejected box reaches *nothing* — no overlay box, no relay debounce, no enrolment queue, no log/clip/alert. The confirmation frames apply to **unknowns only** (a recognized identity is its own evidence) via a `hits` counter on the position track. Rationale: the detector threshold has to stay permissive for distant heads, which lets high-texture background (foliage, bark, railings) through at ~0.5–0.7; without this split those became "Unknown person" rows, empty event clips, and high-severity alerts. This gate is deliberately weaker than `_face_quality_ok` (the enrolment gate) — a blurry profile is still a person and must still log.
- `LOG_DEBOUNCE_SECS` = 15 · `ALERT_DEBOUNCE_SECS` = 60 — min seconds between log/alert entries for the *same* person.
- `UNKNOWN_TRACK_REACH` = 1.2 (× face-box size) — association radius for unknown-person position tracks.
- Recognized employees dedup by identity (name). Unknown faces all share the name "Unknown", so they instead dedup by **position track** (`_match_unknown_track`) — otherwise every distinct stranger collapses into one log entry per window. This is a lightweight center-distance tracker, not real multi-object tracking; at low inference rates (~1.8 Hz) a fast walker may still produce a few rows or, if undetected in profile, none. For a busy doorway, raising the inference rate (`INFERENCE_FRAME_SKIP`/`INFERENCE_MIN_INTERVAL`) matters as much as the dedup logic. A proper tracker (e.g. ByteTrack) is the real long-term fix.

Device / GPU (`core/device.py` — see §"GPU inference & the VRAM budget"): `VISION_DEVICE`
(cuda|cpu|dml, compose default **cuda**) · `ONNX_PROVIDER` (CUDA|CPU|DML, compose default
**CUDA**) · `VISION_ORT_GPU_MEM_MB` = 1536 (hard cap on the ORT CUDA arena) ·
`VISION_TORCH_MEM_FRACTION` = 0.35 (PyTorch's share of the **card**, 0 disables) ·
`VISION_ORT_CONV_ALGO` = HEURISTIC · `VISION_MIN_CUDA_CC` = 5.0. Build-time:
`VISIONAI_GPU` = 1 (compose `--build-arg GPU`, 0 for a CPU-only image).

Door / HW-584 (`backend/door_relay.py`, `backend/hw584_relay.py` — see §"HW-584 Ethernet relay"):
- `DOOR_ENABLED` = 1 · `DOOR_HOLD_SECS` = 5.0 (legacy arbiter hold; also accepts old `ESP_AUTO_LOCK_SECS` as alias)
- `HW584_HOST` = 192.168.1.4 · `HW584_PATH_PORT` = 30000 · `HW584_HTTP_PORT` = 80 · `HW584_RELAY` = 1 · `HW584_TIMEOUT` = 1.5

SpeedFace / ADMS (`backend/hrm/*`): `VISION_HRM_PUNCH_POLL` = 15 · `VISION_HRM_SYNC_EVERY_N` = 4 · `VISION_HRM_DEVICE_TIMEOUT` = 20 · punch/attendance wall clock is **PKT (UTC+5)** — `VISION_HRM_TZ` optional override; compose `TZ=` is never read · attendance uses **shift windows** (before `in_window_end` → check-in; at/after `out_window_start` → check-out; only one side → `INCOMPLETE`) · employee with **no HRM zone gets no readers** (fail-closed) · INACTIVE PINs are **disabled** on readers, never deleted · punches + FP harvest + user/FP sync run automatically in `worker.py` · Type=9 faces via ADMS Push biodata (`getrequest` command queue) · `VISION_HRM_ADMS_HOST` (factory-LAN IP — never a Docker `172.x`) · `VISION_HRM_ADMS_PORT` = 8000. SpeedFace access punches live in Push **`transaction`** (and TCP `C:transaction`), not classic ATTLOG. Cloud Server POSTs to `/iclock/cdata` (unauthenticated; registered SN only). `scripts/test_zk_comm.py --host <ip>` is the live probe. The LAN agent (`agents/zk-lan`) is **deleted**.

Accounts & sessions (`backend/auth.py`, `backend/users.py`, `backend/main.py`):
- `ADMIN_USER` / `ADMIN_PASS` — seed the one administrator on first boot (same
  pattern as `APP_PIN`). Afterwards username/password live bcrypt-hashed in
  `system_settings` and are changed from Settings ▸ Your account. Not a `users`
  row (see §"Access control"). Clearing those settings rows and restarting
  re-seeds from `.env`.
- `SESSION_SECRET` — **must be set wherever user accounts exist**; the dev fallback is a published string that lets anyone mint an admin cookie. `COOKIE_SECURE` = 0 (set 1 behind HTTPS).
- `APP_PIN` — seeds the monitor kiosk PIN on first run; afterwards it lives bcrypt-hashed in `system_settings` and is changed from Settings ▸ Security.
- `VISION_SIGNUP_ENABLED` = 1 — set `0` to close self-signup once the roster is stable (the landing/login links hide themselves via `GET /api/auth/signup-enabled`).
- `VISION_AVATAR_MAX_BYTES` = 2097152 — profile-picture upload cap.

Deployment: `NEXT_PUBLIC_API_URL` (browser→backend; default same-origin via Next rewrites), `BACKEND_URL` (Next→backend; must be set at **build** time for the frontend image), `ALLOWED_ORIGINS`.
Compose-only knobs (all `.env`, no rebuild): `BACKEND_BIND`/`FRONTEND_BIND` = `0.0.0.0` — set `127.0.0.1` to stop publishing the **admin-capable** API on every interface (only needed externally for `NEXT_PUBLIC_STREAM_URL` or outside tooling) · `BACKEND_MEM_LIMIT` = 4g — this is what turns a slow leak into a bounded container restart instead of the host OOM killer taking down the frontend too; check `docker compose events` for `oom` before raising it · `TZ` = UTC — timestamps are stored UTC regardless, this only lines `docker compose logs` up with the operator's wall clock. There is deliberately **no `cpus:` limit**: Docker rejects a value above the host core count outright, so a number tuned for the 4-core box would make the stack refuse to start on a smaller one; CPU is bounded by `OMP_NUM_THREADS` instead. `stop_grace_period: 30s` (up from the 10s default) lets camera threads and an in-flight clip encode finish on redeploy.

## Footguns / known issues

- **`/iclock/*` is unauthenticated by necessity** (SpeedFace ADMS/iClock). It is not under `/api/`, so the session gate never sees it. Only a serial already in `hrm_devices` is ingested; unknown SNs are logged and discarded. Point the reader's Cloud Server at the Next.js host, port 8000. Next.js forwards `/iclock` to the vision process.
- **CORS is still wide open.** `allow_origin_regex=r"https?://.*"` **with** `allow_credentials=True` (`backend/main.py`) means any origin can make credentialed requests. Now that real accounts exist there are more sessions to ride, so this matters more than it did. The explicit `_cors_origins` list plus `ALLOWED_ORIGINS` is sufficient; the wildcard regex should go.
- **`SESSION_SECRET` has a published dev fallback.** `auth.py::_session_secret()` falls back to the literal `"dev-session-secret-change-in-production"` with only a printed warning. Anyone holding that string can mint a cookie with `role: "admin"` and open the door. **It must be set in any deployment that has user accounts.**
- **`vision_ui` is not a security boundary** — see §"Access control". Non-httpOnly by design; the backend never reads it.
- There is **no CSRF token**. `samesite=lax` blocks the realistic cross-site POST, but a token is the correct long-term fix.
- There is **no password reset** — no mail transport exists. An admin sets a temporary password from Settings ▸ Admin (which bumps `session_version` and forces re-login).
- **The installed PWA is a locked-down kiosk surface — only `/monitor` may render there.** A tablet with the icon on its home screen is physically reachable by anyone, so a stale/valid admin session cookie must not resurrect the dashboard inside the standalone window. `frontend/src/lib/pwa.ts::isStandalonePwa()` detects the standalone window (`display-mode: standalone` / iOS `navigator.standalone` / Android TWA referrer); `DashboardShell` and `/login` both redirect to `/monitor` immediately when it's true, *before* the normal `/api/auth/check` call — this is a client-side guard, not a network boundary, so it does not replace the login/PIN gates, it just removes the dashboard as a reachable surface from that window. The monitor page also hides its own "Dashboard" shortcut button in standalone mode for the same reason.
- **Docker has no camera or relay** (see Run it). A container-only deploy silently never unlocks anything.
- **HEVC RTSP looks "reachable" while the tile is dark.** `[hevc] Could not find ref with POC` / `Error constructing the frame RPS` then `[CAM-01] Stream lost` means FFmpeg joined mid-GOP and we used to reconnect before the next IDR. "Stream reachable" was `cap.isOpened()` only. Test now waits for one decoded frame; the worker waits out a GOP. The durable site fix is still **camera encode = H.264**.
- `LMEDS` in `align_face` (`core/utils.py`) is a robust estimator used on only 5 points — a plain least-squares/Umeyama similarity fit (as InsightFace uses) is more principled. **Deferred** because switching changes embedding geometry and would force re-enrolling everyone for a marginal gain. If you change it, re-enroll all.
- `frontend/src/app/api/.../ws/meta` WebSocket endpoint exists but has **no client** — the monitor page polls `/api/stream/result/{device_id}` instead. Dead code.
- **The Faces management page/queue was removed** (sidebar, `frontend/src/app/(dashboard)/faces/page.tsx`, `GET/DELETE /api/captured-faces`, `POST /api/captured-faces/purge-invalid`, `POST /api/faces/register-from-capture`, `FaceRegistrar.register_from_queue`/`can_enroll`). `GET /api/captured-faces/{filename}` (image bytes) is the only survivor — it still feeds the live monitor's "Unknown person" card and Access Logs/Clips thumbnails. Unknown-face crops (`_save_aligned_face`) are still captured for that card and are still enrollable manually via Employees ▸ Enroll if an admin recognizes the person, just no longer through a dedicated browse/register UI. `captured_faces/` is still pruned on startup after `CAPTURE_RETENTION_DAYS` (30).
- **A GPU deployment can run entirely on the CPU without saying so.** `core/device.py` fails soft by design (it checks compute capability *and* that the installed torch actually ships kernels for this arch), so a driver/CUDA/cuDNN mismatch degrades to CPU rather than to a locked door — correct behaviour, invisible symptom. The only signals are the `[Device]`/`[Recognizer]` lines at boot and `[Perf] ... SATURATED`. Check those before concluding the GPU "isn't helping".
- The guided wizard bundles MediaPipe assets in `frontend/public/mediapipe/` (~19 MB wasm + ~3.7 MB `face_landmarker.task`), loaded **only** on the Employees route and excluded from PWA precache. If they're missing the wizard silently falls back to scripted (manual "Capture") mode — still fully functional. Regenerate with `cp node_modules/@mediapipe/tasks-vision/wasm/* public/mediapipe/wasm/` and re-download the `.task` model.
- **Camera-label scanning decodes in JS, not via the native `BarcodeDetector`.** That API was tried first and dropped: Chromium only ships the underlying platform detector on macOS, ChromeOS and Android — **not Windows or Linux** — so on the Windows boxes this is actually deployed on, `window.BarcodeDetector` exists but silently never detects anything. `DeviceCodeScanner` uses `@zxing/browser` + `@zxing/library` instead, which decode camera frames themselves via canvas and work identically on every desktop OS. It is camera-only by design (no photo upload, no typed code) — scanning is meant to be a single glance, open the panel and hold the label up. Live scanning still needs a **secure context** (HTTPS or `localhost`) for `getUserMedia`; on a plain-HTTP LAN address the browser blocks camera access and the panel shows why. `@zxing/library` is pinned to `0.21.3` rather than the `@zxing/browser` peer's preferred `0.23.x`, which requires Node ≥24 to install — this repo targets Node 18+; the version mismatch is a harmless peer-dependency warning, not a runtime issue. `frontend/.npmrc` sets `legacy-peer-deps=true` so this is tolerated **consistently** — `npm install` only warns about it by default, but Docker's `npm ci` enforces peer deps strictly and fails the build without the flag. `npm ci` reads `.npmrc` from its **current directory**, so `frontend/Dockerfile`'s first `COPY` must include it alongside `package.json`/`package-lock.json` — copying only the manifests (an easy thing to do without thinking, since that's the traditional Docker-cache-friendly pattern) silently drops the flag and reproduces the exact ERESOLVE error even though `.npmrc` is committed and correct in the repo. If you ever remove this `.npmrc` line, regenerate `package-lock.json` and rerun `npm ci` from a clean `node_modules` to confirm the Docker build path still resolves. Note also that a scanned IP alone cannot produce a working RTSP URL — the path is vendor-specific, so the form fills the host and tells the operator to complete it; and the scan never fills camera name or zone, since the label has no idea which gate it's being mounted at.
- **`recharts@3.x` imports `react-is` without declaring it as a dependency.** It normally works only because some other package in the tree hoists a compatible copy into `node_modules/react-is`. Regenerating `package-lock.json` (e.g. after an unrelated `npm install --legacy-peer-deps`) can silently stop hoisting it, which passes `npm run dev`/local `npm run build` if a stale `node_modules` still has the old copy, but fails a clean `npm ci` (Docker) with `Module not found: Can't resolve 'react-is'` in `dashboard/page.tsx` (recharts charts). Fixed by adding `react-is` as an explicit direct dependency, matched to the installed React major (`^18.3.1` here). After any lockfile regeneration, verify with a clean install: `rm -rf node_modules && npm ci && npm run build`.
- **A blank scanner preview is almost always the wrong camera, not a broken scanner.** Virtual webcams (DroidCam, OBS, ManyCam, Iriun) install a driver that is usually enumerated *first*, and with no phone/app attached they emit a placeholder frame — DroidCam's "Start DroidCam" splash reads exactly like a dead feed. `DeviceCodeScanner` therefore skips labels matching `VIRTUAL_CAM_RE` when picking its default, always names the camera it is using, warns when that camera is virtual, and offers a source dropdown (remembered in `localStorage` under `vision.scan.cameraId`). Start-up is also guarded by a run counter: without it React's dev double-mount leaves two decoders on one `<video>`, which shows up as `play() was interrupted by a new load request` and an intermittently frozen preview.
- **Testing the scanner needs no camera hardware.** `node frontend/scripts/make-scan-test-labels.mjs` encodes the label formats `cameraCode.ts` supports into QR PNGs at `frontend/public/dev/scan-test/` (served at `/dev/scan-test/index.html`) and round-trip decodes each one, so a failure there is a decoder problem, not a webcam problem. Display that page on a phone or second screen and scan it. The images are dev fixtures and ship in `public/`; they contain no real device data.
- **Phase 2 augmentation is a physical-security surface.** In `review` mode a mis-ID only reaches the pending list; in `auto` mode it enters the live gallery directly. Never enable `auto` without the per-employee gallery reachable, and prefer running `review` (with `VISION_DEBUG_POSE`/`VISION_DEBUG_RECOG`) against the real gate until proposals are consistently correct.
- **Lowering `YUNET_SCORE_THRESHOLD` costs operator trust, not just CPU.** Outdoor scenes are full of face-like texture (foliage, bark, railings, shadows on brick) that scores 0.5–0.7. Every such box used to become an `access_logs` row, a saved snapshot, an event clip of an empty gate, and a **high-severity** "Unknown person" alert — the timeline fills with nothing and operators stop reading it. The `VISION_LOG_MIN_DET_CONF` / `VISION_LOG_CONFIRM_FRAMES` evidence floor exists so detector recall and record-writing can be tuned independently; if you lower the detector threshold again, do **not** lower the evidence floor with it.
- **Changing `INFER_WIDTH`/`INFER_HEIGHT` (or the alignment source) invalidates every stored embedding, and it fails *silently*.** Detection keeps working, so the symptom is only "recognition got worse lately" — enrolled people intermittently reading as Unknown. The startup `[Recognizer] !` geometry warning names who needs re-enrolling; heed it rather than compensating with thresholds.
- **A detector threshold tuned for recall will fabricate people if nothing gates the write path.** Outdoor scenes are full of face-like texture (foliage, bark, railings, shadow on brick) that scores 0.5–0.7. Lowering `YUNET_SCORE_THRESHOLD` to reach distant heads is legitimate, but every relaxation must be paid for at the *record* boundary (`VISION_LOG_MIN_DET_CONF` / `VISION_LOG_CONFIRM_FRAMES`), or the operator gets "Unknown person" alerts and event clips of an empty gate. Any new consumer of `result.faces` inherits the same obligation.
- **Changing `INFER_WIDTH`/`INFER_HEIGHT` invalidates every enrolled face, and it fails silently.** Detection still works, scores just sag ~0.12 and people start reading as Unknown. Re-enrol after any geometry change; the startup `[Recognizer] !` warning names who is affected. See "Geometry stamp" above.
- **Clip captions look "broken" in exactly one non-obvious way: Ollama isn't running.** The
  feature fails soft everywhere, so a missing model server produces *no error an operator sees* —
  just clips that never gain a caption. `GET /api/caption/status` is the diagnostic: it reports
  `reachable` plus a detail string that distinguishes "cannot reach the URL" (start the service)
  from "model not pulled" (`ollama pull moondream`). Rising `caption_ms` instead means the model
  fell back to CPU — check `ollama ps`.
- **Ollama exposes an unauthenticated inference endpoint, and the containerised deployment cannot
  use loopback.** `OLLAMA_HOST=127.0.0.1:11434` is correct on bare metal, but under compose on
  Linux the backend reaches the host via the docker bridge gateway, so loopback-only Ollama
  refuses every request and captions never appear (with no error an operator sees — Settings ▸ AI
  Descriptions is the diagnostic). Use `0.0.0.0:11434` there and firewall the port to the docker
  subnet. Same caution applies to pointing a Windows dev backend at the Ubuntu GPU box over the
  LAN: trusted networks only, and revert before the box goes into production use.
- **Fire mode is not a life-safety device.** It is supplementary early warning and does **not** replace UL 268 / EN 54 certified detectors. Do not describe it to a site owner as a fire-alarm replacement.
- **Fire mode can look healthy while detecting nothing.** With no weights file (or the `VISION_ENABLE_FIRE=0` kill switch), `create_fire_detector()` returns `NullFireDetector` and the logs simply stay empty. `GET /api/mode` exposes `fire_ready` and the UI warns — but nothing in the backend *stops* you selecting an inert mode. The env flag now defaults to **1** precisely so the toggle can't be the cause; missing weights is the only remaining way to land here.
- **YOLO11s at 960 on CPU is ~400–800 ms/frame.** At `VISION_FIRE_INTERVAL=1.0` that's a 40–80% duty cycle on the inference thread. Fine because face mode is off and nothing competes, but raise the interval if it feels heavy — fire doesn't care about a 2 s tick.
- **Non-ASCII in `print()` crashes on Windows** with `UnicodeEncodeError` when stdout is a pipe (cp1252, not UTF-8). `fire_detection/`, `scripts/`, `auth.py`, `users.py` and `permissions.py` are ASCII-clean in printed strings for this reason. Three **pre-existing** offenders remain in `backend/main.py` (`Worker started`, `No cameras registered`, and the `PIN must be 4-6 digits` `HTTPException` detail) — `Stream lost` and `Auth ready` have since been cleaned. Find them with:
  ```bash
  python -c "import pathlib;[print(f'{i}: {l.strip()[:90]}') for i,l in enumerate(pathlib.Path('backend/main.py').read_text(encoding='utf-8').splitlines(),1) if (l.strip().startswith('print(') or 'detail=' in l) and any(ord(c)>127 for c in l)]"
  ```
  ⚠️ **That one-liner only checks lines that *begin* with `print(`, so it misses multi-line prints.** `backend/enrollment_backup.py`'s `[Backup] Wrote ... —` is exactly that shape and is invisible to the audit. When you add a print, check the string, not the linter.
- **`supervision` is capped `<0.27` on purpose.** `sv.ByteTrack` is deprecated in 0.28+ in favour of a separate `trackers` package; bumping the cap makes the import warn now and break later, and would add a second tracker dependency to a stack that opens a door. If you do bump it, `core/sv_bridge.py` is the only file that needs to change — that is the point of the module.
- **PaddleOCR 3.x is a different API from 2.x, and `paddlepaddle` 3.3.x has a real CPU inference bug — both bit this repo.** `PaddleOCR(show_log=...)`/`use_angle_cls=...` (2.x) raise `ValueError: Unknown argument` on 3.x; the constructor is now
  `PaddleOCR(lang=..., use_doc_orientation_classify=False, use_doc_unwarping=False,
  use_textline_orientation=False)` and reading is `ocr.predict(img)` → a list of dict-like
  results keyed `rec_texts`/`rec_scores`/`rec_boxes` (not the old `.ocr(img, cls=False)` →
  nested `[[box, (text, conf)], ...]` shape) — `plate_detection/ocr.py` already targets the new
  shape. Separately, **`paddlepaddle` 3.3.0/3.3.1's PIR executor cannot convert an
  `ArrayAttribute` through its oneDNN instruction path**, so CPU inference throws
  `NotImplementedError: ConvertPirAttribute2RuntimeAttribute not support
  [pir::ArrayAttribute<...>]` on *every* call, not just plates — a confirmed framework bug
  (PaddlePaddle/Paddle#77340, PaddleOCR#18119/#18162), not something wrong with this crop or
  model. `PlateOCR.__init__` passes `enable_mkldnn=False` to route around the broken oneDNN path
  entirely (PaddleOCR stays on the CPU deliberately even after the GPU migration — see
  §"GPU inference & the VRAM budget" — so there is still no GPU regression to weigh against it).
  Because `create_plate_ocr()` catches broadly, both failure modes silently degraded to
  `NullPlateOCR` (plates detected, never read) rather than crashing — which is correct
  Null-object behaviour, but it also means a broken OCR wrapper can hide behind "not installed"
  in the logs; check `[PlateOCR] ! Failed to load: <ExceptionType>: <msg>` for the real reason
  before assuming the dependency is simply absent. If a future `paddlepaddle` release ships the
  upstream fix (Paddle PR #77430), `enable_mkldnn=False` can likely be dropped — verify against a
  clean venv first.
- **Loading `paddle` before `torch` in the same process crashes torch entirely on Windows**
  (`OSError: [WinError 127] ... Error loading "...\torch\lib\shm.dll"`) — a DLL search-order
  conflict between paddle's and torch's bundled runtime libraries, reproducible with
  `python -c "import paddle; import paddleocr"` (which itself imports `torch` transitively via
  `modelscope`). This does **not** affect the real backend: `backend/main.py` always imports
  `ultralytics` (torch) at module scope for face/fire/plate detection long before
  `_get_plate_ocr()` lazily constructs a `PlateOCR` on the first vehicle-enabled camera tick, and
  torch-then-paddle import order does not hit this bug. Do not "fix" this by importing
  `plate_detection.ocr`/`paddleocr` eagerly at backend startup — that is exactly the ordering
  that stays safe today, and reordering it is the one thing that could reintroduce the crash.

## Conventions

- Python targets 3.10+ (`X | None`, `list[int]`; every module has `from __future__ import annotations`). Match the existing heavily-commented, dataclass-oriented style.
- Frontend: Next.js App Router, Tailwind, shadcn-style Radix components. `/monitor` is intentionally public (kiosk); everything else is behind the proxy matcher.
- **Adding an API route means adding a line to `backend/permissions.py`.** The map fails closed, so an unmapped route is admin-only and will look "broken" for everyone else. Watch the `[Perms] unmapped path` line at startup.
- **`backend/permissions.py` and `frontend/src/lib/permissions.ts` are mirrors.** Change one, change the other. The backend is the authority; the frontend copy only decides what to render and where to redirect.
- Settings is an overview at `/settings` plus one route per section (`/settings/account`, `/settings/zones`, `/settings/detection`, `/settings/captions`, `/settings/security`, `/settings/hardware`, `/settings/gpu`, `/settings/notifications`). Navigation is the left sidebar in `settings/layout.tsx`, driven by `settingsNav` in `lib/settings-nav.tsx`. Add a section by adding that entry and a `page.tsx` that renders the section component. `/zones` redirects to `/settings/zones`.
- **`vision/core/sv_bridge.py` is the only place `import supervision` may appear.** Detector output in, `sv.Detections` out; tracking and drawing live there. Recognition, zone clearance, relay and logging never do.
- **Anything that mutates the enrolment store calls `enrollment_backup.schedule_backup()`** — register, wizard commit, delete, rename, zone/designation edit, augment approve. It is debounced, so calling it once per change is correct and cheap. Miss it and the auto-backup silently drifts from disk.
- **Serve list-view images through `media_thumbs.file_response(path, width=w)` and pass `?w=` from the client.** New image endpoints should take a `w: int = 0` param the same way `/api/faces/{name}/photo` does.
- Commit only when asked. Model files are committed but biometric data (`data/embeddings/`, `data/faces/`, `backend/captured_faces/`, `*.db`), profile pictures (`backend/profiles/`), the uploaded site logo (`backend/branding/`) and the enrolment backup zips (`backend/backups/`) are gitignored — never commit them. Training data (`datasets/`) and Ultralytics output (`runs/`) are also gitignored; trained fire weights (`models/fire/*.onnx`) **are** committed, matching the existing model convention.
- Anything printed at runtime must be ASCII (see Footguns). Decorative box-drawing in *docstrings* and comments is fine — those are never written to stdout.
