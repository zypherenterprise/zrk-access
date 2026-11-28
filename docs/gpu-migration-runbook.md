# GPU Migration Runbook — production deployment

**Status:** **Stage 0 COMPLETE on the production host (2026-09-09)** — nvidia-container-toolkit
1.20.0 installed, `docker run --gpus all` returns the GPU from inside a container, and the
pre-GPU stack came back healthy. **Stage 1 (build + swap) has NOT been run**: the backend is
still the CPU image. Prerequisites §1 all pass (RTX 3080 · compose v5.3.1 · 70 GB free after a
build-cache prune · clean tree · no watchdog installed).
**Applies to:** the production Linux host running `docker compose` (backend + frontend).
**Estimated wall time:** Stage 0 ≈ 15 min · Stage 1 ≈ 30–70 min (mostly an unattended build)
**Total door downtime:** two short windows, ~30 s each. The long build causes **no** outage.
**Prereq reading:** `CLAUDE.md` §"GPU inference & the VRAM budget", §"Run it"

---

## 0. Read this first

### What this migration does

Moves **part** of the vision pipeline from CPU to the GPU, so the box can carry more cameras
and a smoother live feed.

| Stage | Before | After |
|---|---|---|
| ArcFace (face embedding) | CPU, ~25–40 ms | **GPU**, ~2 ms |
| Fire / smoke YOLO | CPU, 400–800 ms | **GPU**, ~15–25 ms |
| Plate (ANPR) YOLO | CPU | **GPU** |
| **YuNet (face detection)** | CPU | **CPU — unchanged, and it cannot move** |
| PaddleOCR (plate text) | CPU | **CPU — deliberately left there** |
| Clip captioning (Ollama VLM) | GPU | GPU — unchanged, but now **shares** the card |

> ### ⚠️ Set expectations correctly: face **detection** does not move to the GPU.
> YuNet runs through `cv2.FaceDetectorYN`, which is OpenCV's DNN module, and the `opencv-python`
> wheels installed by pip are **built without CUDA**. No environment variable, compose flag or
> setting can move it. It remains the largest single per-frame CPU cost in the system.
> Moving it is Phase 2 (see §9) and is a separate, larger piece of work.
>
> What you *will* see immediately: fire/plate detection ~30× faster, ArcFace ~15× faster, and
> several CPU cores freed for the camera feed. What you will **not** see: YuNet getting faster.

Two other changes ship alongside the GPU work:

- **Split model locks.** One global inference lock became three (`FACE_MODEL_LOCK`,
  `YOLO_MODEL_LOCK`, `OCR_MODEL_LOCK`), so a plate read no longer blocks face recognition at
  the gate.
- **Viewer-gated stream encoding.** A camera nobody is watching drops from 12 fps JPEG encoding
  to 4 fps. On a many-camera site this is the single largest CPU saving on the feed path.

### What is NOT at risk

- **No re-enrolment is required by this change.** The recognition model is now loaded directly
  instead of through `FaceAnalysis`; embeddings were verified **bit-identical**
  (max elementwise difference `0.000e+00`). `INFER_WIDTH`/`INFER_HEIGHT` stay at 960×540 and
  the alignment path is untouched, so the geometry invariant holds.
- **Detection accuracy is unchanged.** Same YuNet weights, same input size, same score
  thresholds, same evidence floor.
- **No database or schema changes.** No `.env` changes are required — every new setting has a
  default in `docker-compose.yml`.
- **No frontend *source* changed** in this migration.
  ⚠️ But `./deploy.sh` runs a bare `docker compose build`, which builds **every** service with a
  `build:` section — **the frontend is rebuilt too.** Its layers are normally cache hits, so
  this is a no-op *provided the working tree is clean*. If tracked files under
  `frontend/public/` are locally deleted, the `COPY` layer misses cache and those deletions get
  **baked into the new frontend image**. See §8's first row — this bit this deployment.
- **Every partial or failed state degrades to CPU, not to a locked door.** `core/device.py`
  fails soft by design. The danger is that this failure is *silent* — which is why §4
  (verification) is not optional.

### Decide before you start

**Do you need a backup?** `scripts/backup.sh` is one command and archives `embeddings/`,
`faces/`, `backend/profiles/`, the SQLite database and `.env`.

- If the enrolled face gallery is disposable (being re-enrolled anyway), you may skip the
  biometric half — but the **database** (cameras, zones, users, vehicle registry, shutter ROI
  calibration) and **`.env`** (session secret, admin password, kiosk PIN, ESP config) are not
  disposable, and the same single command covers them.
- Honest risk assessment: **low.** `./backend` and `.env` are host files reached through bind
  mounts; a rebuild does not write to them and nothing here touches the schema. It is cheap
  insurance, not a blocker.

---

## 1. Prerequisites — check these before doing anything

Run all four. If any fails, resolve it before proceeding.

```bash
cd /opt/visionAI        # or wherever the repo lives ($VISIONAI_ROOT)

nvidia-smi                       # 1. driver present; note total AND used VRAM
docker compose version           # 2. must be v2.x — v1 SILENTLY IGNORES GPU reservations
df -h .                          # 3. see §1a — this is the tight one on this host
git status                       # 4. clean tree — local edits will collide with git pull
```

**On #1** — the driver is already present (Ollama uses this GPU for captions today).
Measured baseline on the deployment host:

```
NVIDIA GeForce RTX 3080   driver 595.84   CUDA 13.2   3019MiB / 10240MiB
  ollama llama-server  2334 MiB     the captioning VLM
  rustdesk              273 MiB     remote administration (see §5)
  Xorg / gnome-shell / VS Code  ~320 MiB   desktop, varies
```

Three things follow from this, and each corrects a common assumption:

- **The card is 10 GB, not 8** — but ~3.0 GB is spoken for before this stack starts, so the
  backend is working with ~7.2 GB, and the desktop portion of that moves.
- **`CUDA Version: 13.2` is the maximum the driver supports, not what is installed.** The
  image ships `cu124` torch wheels on purpose — that is the pairing `onnxruntime-gpu`
  1.19/1.20 needs (CUDA 12 + cuDNN 9). **Do not "upgrade" to cu128/cu130 wheels to match the
  driver line**; a newer driver runs older CUDA runtimes fine, whereas mismatching ORT gets
  you the silent all-CPU failure in §4a.
- **The RTX 3080 is `sm_86`**, comfortably inside every modern torch build's arch list, so
  `core/device.py`'s architecture guard will pass rather than degrading to CPU.

**On #2:** this matters more than it looks. Compose **v1** ignores
`deploy.resources.reservations.devices` without warning, so the container would start with no
GPU and everything would silently run on the CPU.

### 1a. Disk — the tightest constraint on this host

Measured on the deployment host:

```
/dev/sdb2   468G  415G   30G  94% /
```

**30 GB free at 94% is not enough headroom to start this build comfortably.** The GPU image is
not "a bit bigger" than the CPU one — the CUDA stack is the single largest thing in it:

| | Approx. |
|---|---|
| `torch` cu124 + `nvidia-*` runtime wheels (cudnn, cublas, cusparse, cufft, nccl, nvrtc, …) | **4–5 GB installed** |
| `onnxruntime-gpu` (replaces the ~50 MB CPU build) | ~250 MB |
| everything else (paddle, opencv, insightface, ultralytics, base, models) | unchanged |
| **new image total** | **~9–12 GB** (the CPU image is ~5–6 GB) |
| BuildKit pip cache mount (`/root/.cache/pip`, persists between builds) | **+4–6 GB** |

And the old image **stays on disk on purpose** — it is the rollback anchor (§6). So peak
usage during the swap is *both* images plus the cache: realistically **~15 GB of new space**,
which would leave this host at ~99% full. A disk that fills mid-build leaves dangling layers
and can destabilise the Docker daemon itself.

**Target ≥ 40 GB free before starting.**

> ### On this host, accumulated Docker **build cache** was the entire problem.
> Measured: `docker builder prune -f` reclaimed **43.5 GB**, taking the disk from 30 GB free
> (94%) to **70 GB free (85%)** in one command. `docker image prune -f` then reclaimed **0 B** —
> there were no dangling images at all. Months of rebuilds had left ~200 cache layers, several
> over 1 GB each.
>
> **Check the build cache first on any future deploy.** It is invisible to `df` attribution,
> nothing warns you about it, and it grows every single time you build.
>
> ⚠️ **Side effect: pruning the cache also drops the pip wheel cache**
> (`--mount=type=cache,target=/root/.cache/pip`), so the next build re-downloads everything
> from scratch — including ~2.5 GB of CUDA wheels. Budget extra build time, especially on a
> slow site link. This is unavoidable for the *first* GPU build anyway, since those wheels have
> never been fetched on this host.

If the build cache is not enough, look next at:

```bash
docker system df                     # images / build cache / volumes, with RECLAIMABLE column
du -sh datasets runs backend/captured_faces backend/backups 2>/dev/null
journalctl --disk-usage
```

`datasets/` (~7.3 GB) and `runs/` are fire-model **training** artefacts — gitignored, in
`.dockerignore`, imported by nothing at runtime. `backend/captured_faces/` is evidence media,
pruned on startup by `CAPTURE_RETENTION_DAYS` (30) and `LOG_CLIP_RETENTION_DAYS` (14);
lowering those temporarily reclaims space on the next restart.

Reclaim Docker space — **with these exact commands**:

```bash
docker builder prune -f              # build cache only; rebuilds as needed. Safe.
docker image prune -f                # DANGLING (untagged) images only. Safe.
```

> ### ⚠️ Never run `docker system prune -a` during this migration.
> Unlike the two commands above, `-a` removes **every image not attached to a running
> container** — including tagged ones. Before the swap it would delete the frontend image;
> after the swap it deletes `visionai-backend:pre-gpu`, which is your entire rollback path
> (§6). Use the targeted prunes, and re-tag before pruning, never after.

If you cannot get above ~40 GB, do not proceed blind — the build is the one step here with no
graceful degradation. Options, in order of preference: clear `datasets/`+`runs/`, drop the
media retention windows for a cycle, or add storage.

### 1b. Where the deployment lives, and whether a watchdog is running

**RESOLVED for this host — measured, not assumed:**

```bash
$ docker inspect visionai-backend \
    --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
/home/mailabs/Desktop/Vision/visionAI

$ systemctl is-enabled visionai-watchdog.timer
not-found                                    # watchdog NOT installed
```

Two consequences, both of which **simplify** the migration:

1. **The deployment root is `~/Desktop/Vision/visionAI`, not `/opt/visionAI`.** Every `cd` in
   this document says `/opt/visionAI` because that is the default in `scripts/systemd/*` and
   `scripts/visionai-watchdog.sh` (`ROOT="${VISIONAI_ROOT:-/opt/visionAI}"`). **Substitute the
   real path throughout.** There is no second copy competing with it — the container label is
   authoritative, since it records the directory the running stack was actually composed from.
2. **`scripts/install-host-autostart.sh` has never been run here**, so there is no watchdog and
   no systemd unit. That means:
   - The `git pull` hazard in §2 reason 2 **does not apply** — nothing will auto-apply the new
     compose file behind you.
   - **Skip step 3b and the matching re-arm** (`systemctl stop/start visionai-watchdog.timer`).
     They would fail with `Unit not found`.
   - Stage 0's `systemctl restart docker` still restarts the containers, because
     `restart: unless-stopped` is a Docker-level policy and does not need systemd units.

> ### ⚠️ Separate pre-existing risk, NOT caused by this migration
> With no autostart units installed, none of the 24/7 protections in
> `scripts/install-host-autostart.sh` are active — in particular **sleep/suspend/hibernate are
> not masked and `logind` is not set to ignore idle**. This is a GNOME desktop session running
> the door controller; if it ever suspends, the gate goes offline with no error anywhere and no
> automatic recovery. Docker's `restart: unless-stopped` brings containers back after a reboot,
> but it does **not** restart a container stuck in Docker's `unhealthy` state, and it cannot
> wake a suspended host.
>
> Fixing this is `sudo ./scripts/install-host-autostart.sh` with
> `VISIONAI_ROOT=/home/mailabs/Desktop/Vision/visionAI`. **Do it separately — before or after,
> not during** — so a systemd change and an image swap are never being debugged at once. If you
> install it *before* Stage 1, the watchdog steps in §2/§3b become live again and must be
> followed as written.

---

## 2. Stage 0 — NVIDIA container toolkit

**Why this is a separate stage, done before `git pull`:**

1. It requires `systemctl restart docker`, which bounces **every** container on the box. That
   outage must not overlap the image swap — if the daemon comes back misconfigured you would
   be debugging Docker and a new build at the same time.
2. **`git pull` arms the new compose file, and the watchdog will apply it.**
   `scripts/visionai-watchdog.sh` runs `docker compose up -d` whenever a container is missing.
   The moment you pull, that file contains a GPU reservation. If the toolkit is not yet
   installed and the watchdog fires, it will try to start the stack with a GPU requirement the
   host cannot satisfy — and the door goes down.

Nothing in this stage touches ZRK Access's code. The *current* compose file has no GPU
reservation, so the running system is indifferent to the toolkit being installed — it just
gets restarted.

### 2a. Is it already installed?

```bash
docker info --format '{{json .Runtimes}}' | grep -q nvidia && echo "TOOLKIT PRESENT"
```

If that prints `TOOLKIT PRESENT`, skip to **2e** to verify, then go to Stage 1.

### 2b. Add NVIDIA's apt repository

The toolkit is **not** in Ubuntu's default repositories — a plain
`apt install nvidia-container-toolkit` fails with `Unable to locate package`.

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg

curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt update && sudo apt install -y nvidia-container-toolkit
```

> ⚠️ **Do not run a general `apt upgrade` here.** This command prints how many other packages
> are upgradable (136 on this host). Accepting that mid-migration can pull a new kernel or a
> new NVIDIA driver, which is the one change that would invalidate every GPU check you are
> about to run. Upgrade the box on its own schedule, not inside this window.

### 2c. Point Docker at the NVIDIA runtime

`nvidia-ctk` **edits `/etc/docker/daemon.json` in place**. It merges rather than overwrites, but
a malformed `daemon.json` means the Docker daemon **refuses to start at all** — which is not a
soft failure like everything else in this runbook, it takes the whole stack down until the file
is fixed. So back it up and validate before restarting:

```bash
sudo cp /etc/docker/daemon.json /etc/docker/daemon.json.bak 2>/dev/null \
  || echo "no existing daemon.json - nothing to back up"

sudo nvidia-ctk runtime configure --runtime=docker

# Must be valid JSON AND still contain anything that was there before
# (e.g. a "dns" entry added to fix build-time name resolution).
sudo python3 -m json.tool /etc/docker/daemon.json
```

If that last command errors, **do not restart Docker** — restore the backup
(`sudo cp /etc/docker/daemon.json.bak /etc/docker/daemon.json`) and investigate first.

Verified result on this host:

```json
{
    "dns": ["8.8.8.8", "1.1.1.1"],
    "runtimes": {
        "nvidia": { "args": [], "path": "nvidia-container-runtime" }
    }
}
```

Two things to check against that shape:

- **The `dns` entry must still be there.** It predates this migration and fixes this host's
  `deb.debian.org` resolution failure. Lose it and the Stage 1 build dies minutes in with
  `Unable to locate package libgl1` — a symptom that points nowhere near `nvidia-ctk`.
- **`default-runtime` should NOT be set to `nvidia`.** Compose's
  `reservations.devices` only needs the runtime to be *registered*. Making it the default
  hands a GPU to every container on the box, including the frontend, for no benefit.

> **If `apt update` cannot resolve `nvidia.github.io`:** this host has a known DNS problem on
> its outbound line (the same one that makes Docker builds fail on `deb.debian.org`). Fix it
> first:
> ```bash
> echo '{"dns": ["8.8.8.8", "1.1.1.1"]}' | sudo tee /etc/docker/daemon.json
> sudo systemctl restart docker
> ```
> Also check `/etc/resolv.conf` on the host.

### 2d. ⚠️ OUTAGE WINDOW #1 (~30 seconds)

```bash
sudo systemctl restart docker
```

Restarts all containers. They come back automatically (`restart: unless-stopped`).
**Ollama is a host process, not a container — captions are unaffected.**

### 2e. Verify the toolkit, independently of ZRK Access

`--gpus` injects the driver binaries into *any* image, so this needs no new image pull:

```bash
docker run --rm --gpus all visionai-backend nvidia-smi
```

Expected: the same GPU table `nvidia-smi` prints on the host.
If the image lacks a usable PATH for it, fall back to:
`docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi` (≈200 MB pull).

**Failure here means the toolkit is not working. Do not proceed to Stage 1** — the deploy would
fail at the swap.

### 2f. Confirm the OLD stack recovered

```bash
docker compose ps                          # both services: Up (healthy)
curl -s localhost:8000/api/status
```

Then **test the door with a real person.** The box is now GPU-capable and is still running
exactly the software it ran this morning.

**Stop here.** Stage 1 can safely be done on another day.

---

## 3. Stage 1 — deploy

Only start this once **2e passed**.

```bash
cd ~/Desktop/Vision/visionAI        # the real deployment root — see §1b

# 3a. Rollback anchor. A tag is just a second pointer — zero extra disk, instant.
#     Without this there is NO NAMED WAY BACK after the rebuild (see §6).
#     Note `docker image prune` currently reclaims 0 B here: after the rebuild the
#     OLD image becomes the first dangling one, i.e. exactly what a prune would eat.
docker image tag visionai-backend visionai-backend:pre-gpu

# 3b. Stop the watchdog BEFORE the pull (see §2, reason 2).
#     SKIP on this host — no watchdog is installed (§1b). Runs only if you have
#     since installed scripts/install-host-autostart.sh.
sudo systemctl stop visionai-watchdog.timer

# 3c. Confirm the tree is clean. A `git pull` will not warn about locally deleted
#     tracked files, it will just leave them deleted — see §1b/§8.
git status --short          # expect NO output

# 3d. Optional backup (see §0, "Decide before you start").
./scripts/backup.sh

# 3e. Confirm the disk is still clear (build cache regrows every deploy — §1a).
df -h .                     # want >= 40 GB available

# 3f. Pull.
git pull

# 3g. Build + swap. Allow longer than usual: the pip wheel cache was pruned, so
#     ~2.5 GB of CUDA wheels download from scratch. The OLD containers serve throughout.
#     Plain ./deploy.sh — no need for --prune (see the note below).
./deploy.sh
```

`./deploy.sh` will, in order: check `.env`, check the models are present, **check the NVIDIA
toolkit** (a safety net for Stage 0 — it can only detect, not install), build the new image
while the old one serves, swap containers (**OUTAGE WINDOW #2**, a container restart), then
block until the backend healthcheck passes.

```bash
# 3h. Re-arm the watchdog — SKIP unless 3b actually ran.
sudo systemctl start visionai-watchdog.timer
```

---

## 4. Stage 2 — verification (do not skip)

The most likely bad outcome is **not** a crash. It is the system running perfectly on the CPU
while everyone believes it is on the GPU. These checks are how you rule that out.

### 4a. Boot log — the authoritative check

```bash
docker compose logs backend | grep -E '^\[Device\]|^\[Recognizer\]'
```

**Expected (GPU working):**

```
[Device] -- inference backends --
[Device] GPU (nvidia-smi): NVIDIA GeForce RTX ..., 5xx.xx, 8192 MiB
[Device] PyTorch 2.x.x+cu124  CUDA=True  CC=8.6
[Device] YOLO     -> GPU:0 (fire, plate)
[Device] ArcFace  -> CUDA (ctx_id=0)
[Device] YuNet    -> CPU (OpenCV FaceDetectorYN; pip wheels have no CUDA DNN)
[Device] PlateOCR -> CPU (PaddleOCR; kept off the GPU on purpose)
[Device] VRAM     -> NVIDIA ...: 5xxx MB free of 8192 MB (ORT arena cap 1536 MB)
[Recognizer] Device: GPU (CUDA), model=buffalo_sc
[Recognizer] Loaded w600k_mbf.onnx (recognition only)
```

**❌ FAILED — CUDA was silently rejected, everything is on the CPU:**

```
[Device] PyTorch 2.x.x  CUDA=False  CC=n/a
[Device] ArcFace  -> CPU (ctx_id=-1)
[Recognizer] Device: CPU, model=buffalo_sc
```

`YuNet -> CPU` and `PlateOCR -> CPU` are **correct and expected** — see §0.

### 4b. VRAM, including what Ollama holds

```bash
curl -s localhost:8000/api/status | python3 -m json.tool
```

Expect a `gpu` block with `name`, `total_mb`, `free_mb`, `used_mb`. This is deliberately
**whole-card**, so it includes the captioning model — that is the number that predicts whether
the next model load succeeds.

> **The `gpu` block is also a clean before/after marker.** The pre-GPU image has no such field
> (it predates `gpu_memory_info()`), so *before* the deploy `/api/status` returns only
> `status`/`registered_count`/`registered_people`. If the block is still missing afterwards,
> the swap did not actually take — check `docker compose ps` for the image the backend is
> running before assuming a CUDA problem.

### 4c. The captioning VLM must still be on the GPU

```bash
ollama ps        # PROCESSOR column must say GPU (or partial), not CPU
```

If it now says CPU, the backend has taken VRAM the caption needed. Not urgent — captions just
get ~20× slower — but see §7 for the fix.

### 4d. Functional check at the gate

1. Walk a real enrolled person past the camera → they are recognized, **the relay fires**.
2. Walk an unknown person past → an alert and an access-log row appear.
3. Open `/monitor` → live feed is smooth, identity card appears.
4. Wait a few minutes, then open Access Logs → a new clip exists and gains an AI caption.

### 4e. Measure what you actually bought

Leave this on for a day:

```bash
# add to .env, then: docker compose up -d --no-build
VISION_DEBUG_PERF=1
```

Then `docker compose logs -f backend | grep '\[Perf\]'`:

- `[Perf] CAM-01: 6.2 Hz (target 6.2), 12 ms/frame` — healthy.
- `[Perf] CAM-01: SATURATED - ...` — the work no longer fits its slot; the feed will lag.
  This is the number that tells you how much of the remaining ceiling is YuNet (Phase 2).

---

## 5. Risk register

| Risk | Likelihood | Symptom | Response |
|---|---|---|---|
| **Ollama loses VRAM to the backend** | Medium | Captions go from ~0.5 s to ~25 s; `ollama ps` says CPU. **Door unaffected.** | Lower `VISION_ORT_GPU_MEM_MB` / `VISION_TORCH_MEM_FRACTION` in `.env`, then `docker compose up -d --no-build`. No rebuild. |
| **You lose the RustDesk session mid-migration** | Low | Remote desktop drops or will not reconnect; the box is otherwise fine. | ⚠️ **RustDesk holds a CUDA context (~273 MiB) for hardware video encoding — it is competing for the same card.** Have a second way in (SSH, or physical access) *before* Stage 1. The caps are sized to leave ~3.6 GB spare precisely so this does not happen, but do not run the migration with RustDesk as your only route to the machine. |
| **CUDA silently rejected → all-CPU** | Medium | No error anywhere. `[Recognizer] Device: CPU`. Performance same as before. | §4a catches it. Usually an ORT/cuDNN version mismatch — see §8. |
| **Build fails** (torch cu124 + paddlepaddle + onnxruntime-gpu) | Medium | `./deploy.sh` exits during build. | **No outage** — the old stack keeps serving. Fix and retry. |
| **Disk fills during build** | Low **once §1a is done** (was High: 94% full / 30 GB free; now 85% / 70 GB after a build-cache prune) | Build dies partway; dangling layers left behind; a full `/` can destabilise the Docker daemon and other services. | **Confirm ≥40 GB free immediately before building — see §1a.** Build cache regrows on every deploy, so re-check this each time rather than assuming the last prune still holds. |
| **Thread caps oversubscribe the CPU** | Medium | Feed stutters despite the GPU. | Set `OMP_NUM_THREADS=3`, `VISION_CV2_THREADS=4` in `.env`; `up -d --no-build`. |
| **First GPU boot exceeds the healthcheck window** | Low-Med | Container marked unhealthy; watchdog restarts it mid-load, possibly looping. | Watchdog is stopped during deploy (3b). Optional hardening: raise `start_period` from `120s` to `240s` in `docker-compose.yml`'s backend healthcheck. |
| **Clips jerkier on unwatched cameras** | Low | Pre-roll on an unviewed camera samples a 4 fps encoder at 4 fps, so some frames repeat. | Real but minor. `STREAM_IDLE_FPS=6` or `STREAM_IDLE_AFTER_SECS=0` in `.env`. |
| **paddle/torch library conflict** | Low | Backend fails to import at boot. | Roll back (§6), report the traceback. |

---

## 6. Rollback

### Why the tag in step 3a matters

`docker-compose.yml` declares `image: visionai-backend` with **no tag** — i.e. `:latest`. When
you rebuild, the **new** image claims that name and the old one becomes *dangling*
(`<none>:<none>`). It still exists on disk, but has no name.

That is the "rollback gap": **after a rebuild there is no named way back.** You would have to
find the old image by raw ID under pressure — and `docker image prune` (or `./deploy.sh
--prune`, which runs exactly that) deletes dangling images outright, destroying your only copy
of the working build. Rollback would then mean `git revert` plus a 20–60 minute rebuild with
the door broken or down.

**Precisely what the tag does and does not protect against**, because a vague warning here is
worse than none:

| | Effect on `visionai-backend:pre-gpu` |
|---|---|
| `docker image prune` / `./deploy.sh --prune` | **Safe.** These remove *dangling* (untagged) images only, and the tag is what keeps the old image out of that set. |
| `docker system prune -a` | **Destroys it.** `-a` removes every image not attached to a *running* container, tagged or not. |

So `--prune` is not forbidden once step 3a has run — it is simply unnecessary on a host with
free space, and it is the wrong habit to build, because the muscle memory it trains
(`prune` after deploy) is one flag away from the command that does delete your rollback.

Step 3a closes it for free. A tag is a pointer, not a copy: no extra disk, instant, and it
survives a prune.

### Rolling back (≈30 seconds, no rebuild)

```bash
cd /opt/visionAI        # <- substitute the real path (see 1b)
sudo systemctl stop visionai-watchdog.timer

docker image tag visionai-backend:pre-gpu visionai-backend   # restore the old image
git checkout HEAD~1 -- docker-compose.yml                    # drop the GPU reservation + cuda env
docker compose up -d

sudo systemctl start visionai-watchdog.timer
docker compose logs backend | grep '^\[Device\]'             # should read CPU again
```

To go back fully (including source): `git revert <merge-or-commit>` then `./deploy.sh`.

**Do not remove the `pre-gpu` tag** until the GPU deployment has run cleanly for at least a
week.

---

## 7. Tuning after the fact — all `.env`, no rebuild

Apply any of these with `docker compose up -d --no-build` (seconds, one container restart).

| Setting | Default | Raise / lower when |
|---|---|---|
| `VISION_ORT_GPU_MEM_MB` | 768 | ArcFace-only arena; generous already. **Lower** if Ollama or RustDesk is starved. Phase 2 (YuNet on ORT) will want more. |
| `VISION_TORCH_MEM_FRACTION` | 0.20 | Fraction of the **whole card** (0.20 × 10240 ≈ 2048 MiB) for fire + plate YOLO. **Lower** if Ollama spills to CPU; raise only if a detector actually hits OOM. Re-derive it if the GPU is ever swapped. |
| `OMP_NUM_THREADS` | 4 | **Lower** to 3 on a 4-core box if the feed stutters. |
| `VISION_CV2_THREADS` | 6 | Raise toward `(cores - 1)` as cameras are added. |
| `STREAM_IDLE_AFTER_SECS` | 10 | `0` restores always-on encoding for every camera. |
| `STREAM_IDLE_FPS` | 0 (= `LOG_CLIP_FPS`) | Raise to 6 if unwatched-camera clips look jerky. |
| `STREAM_TARGET_FPS` | 10 | Raise toward 15 now that CPU is freed — **wired links only**; on Wi-Fi the link, not the CPU, is the bottleneck. |
| `INFERENCE_MIN_INTERVAL` / `INFERENCE_FRAME_SKIP` | 0.08 / 1 | Recognition rate. Lower `MIN_INTERVAL` for more Hz once `[Perf]` shows headroom. |
| `VISION_DEVICE` / `ONNX_PROVIDER` | cuda / CUDA | Set to `cpu` / `CPU` to force CPU inference without rebuilding. |

> ⚠️ **Never lower `VISION_SIMILARITY_THRESHOLD` or `VISION_SIMILARITY_MARGIN`** to "fix"
> recognition after this migration. On a door that trades a false-reject for a false-accept.
> If recognition degrades, the cause is a stale gallery — re-enrol instead.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| PWA/kiosk tab icon gone, blank square on the login screen, `apple-touch-icon` 404 — **after** a deploy | Tracked files under `frontend/public/icons/` were deleted in the working tree and `./deploy.sh`'s `docker compose build` baked the deletion into the frontend image. `AppLogo` falls back to the bundled `/icons/icon-192.png`, so losing it removes the *fallback* that keeps login from rendering blank. | `git restore frontend/public/icons/` **before** deploying, then rebuild. These are committed assets, not generated ones. To change site branding use Settings ▸ Admin (`POST /api/branding/logo`) — never by deleting the bundled fallbacks. |
| `could not select device driver "nvidia" with capabilities: [[gpu]]` | Toolkit missing or Docker not restarted after `nvidia-ctk` | Redo Stage 0, including 2c. |
| `Unable to locate package nvidia-container-toolkit` | NVIDIA apt repo not added | Do 2b. |
| `deploy.sh`: "no nvidia-smi on this host" | No driver, or a CPU-only box | Install the driver, or set `VISIONAI_GPU=0` in `.env` and comment out `reservations.devices` in `docker-compose.yml`. |
| `[Recognizer] Device: CPU` on a GPU box | onnxruntime-gpu rejected CUDA | Run the provider check below. Usually a CUDA/cuDNN mismatch: ORT 1.19/1.20 needs CUDA 12 + cuDNN 9, supplied by cu124 torch. |
| `[Perf] ... SATURATED` | Work exceeds its slot | Raise `INFERENCE_MIN_INTERVAL`, or accept fewer Hz. Likely YuNet-bound → Phase 2. |
| `[Recognizer] ! ... DIFFERENT detection geometry` | Gallery enrolled at another `INFER_WIDTH/HEIGHT` | **Expected if the gallery is stale.** Re-enrol the named people. Do not lower thresholds. |
| Captions stopped appearing | Ollama unreachable or out of VRAM | `ollama ps`, then `curl -s localhost:8000/api/caption/status`. See §7. |
| Container unhealthy, restarting in a loop | First GPU boot overran the healthcheck | `sudo systemctl stop visionai-watchdog.timer`, read the logs, raise `start_period` (§5). |

```bash
# Is the CUDA provider actually available inside the container?
docker compose exec backend python -c \
  "import onnxruntime as ort; print(ort.get_available_providers())"
# want: ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']
#       (CUDAExecutionProvider present is what matters)

docker compose exec backend python -c \
  "import torch; print(torch.__version__, torch.cuda.is_available())"
# want: 2.x.x+cu124 True
```

---

## 9. What comes next — read before re-enrolling anyone

**Phase 2** raises `INFER_WIDTH`/`INFER_HEIGHT` from 960×540 to 1280×720 and moves YuNet onto
the GPU via its own ONNX Runtime session. That resolution change **invalidates every stored
embedding**.

So if the gallery is being rebuilt anyway, the cheap order is:

1. Deploy this runbook (Phase 1). Run on the existing gallery — recognition is no better or
   worse than before.
2. Confirm the GPU is in use and collect `[Perf]` numbers for a day or two.
3. Do Phase 2, **then** re-enrol the roster **once**, at the final geometry.

Re-enrolling immediately after Phase 1 means doing it twice for no benefit.

Between steps 1 and 3 the startup `[Recognizer] !` geometry warning will be shouting about a
stale gallery. **That is expected, not a new fault.**

---

## 10. For an AI assistant guiding this migration

If you are an AI helping an operator through this document, these are hard constraints. Treat
them as non-negotiable unless the operator explicitly overrides them.

**Never do these:**
- Never run `./deploy.sh --prune` during this migration — it destroys the rollback image (§6).
- Never suggest lowering `VISION_SIMILARITY_THRESHOLD` / `VISION_SIMILARITY_MARGIN` to improve
  recognition. This system opens a physical door.
- Never change `INFER_WIDTH` / `INFER_HEIGHT` as a tuning step. It silently invalidates every
  enrolled face; detection keeps working and people just start reading as Unknown.
- Never tell the operator that face **detection** (YuNet) moved to the GPU. It did not (§0).
- Never skip §4a. A silently-all-CPU deployment is the most likely bad outcome and has no other
  symptom.
- Never run `systemctl restart docker` and `./deploy.sh` in the same window (§2).

**Always do these:**
- Confirm §1 (all four checks) before any change.
- Confirm Stage 0 step 2d passes before starting Stage 1.
- Confirm the `pre-gpu` image tag exists before `./deploy.sh` runs:
  `docker images | grep pre-gpu`
- After each command, compare against the expected output in this document rather than assuming
  success. `docker compose ps` showing `Up` is **not** the same as the pipeline being healthy.
- If anything is ambiguous, prefer rollback (§6) over improvisation. Rollback is 30 seconds;
  a wrong guess at a door controller is not.

**Useful state-gathering commands** (all read-only, safe to run at any time):

```bash
docker compose ps
docker compose logs --tail=200 backend
docker compose logs backend | grep -E '^\[Device\]|^\[Recognizer\]|^\[Perf\]|^\[ESP\]'
curl -s localhost:8000/api/status
nvidia-smi
ollama ps
docker images | grep visionai
git log --oneline -5
```

**Escalate to a human rather than improvising if:** the relay stops firing for a recognized
person, the backend crash-loops, camera rows or zones appear to be missing, or `nvidia-smi`
stops responding on the host.
