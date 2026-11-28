"""
Hardware device selection for inference backends.

Override with env vars:
  VISION_DEVICE=cuda|cpu|dml   — force device (default: auto)
  VISION_MIN_CUDA_CC=5.0       — minimum CUDA compute capability for YOLO GPU
  ONNX_PROVIDER=CUDA|CPU|DML   — force ONNX Runtime provider (InsightFace)

VRAM budgeting (see CLAUDE.md "GPU inference & the VRAM budget")
────────────────────────────────────────────────────────────────
This GPU is shared with the captioning VLM (Ollama, a separate host process
holding ~2.0-2.4 GB), so the door pipeline does NOT get the whole card. Two
allocators live in THIS process — ONNX Runtime's CUDA arena and PyTorch's
caching allocator — and neither bounds itself by default:

  VISION_ORT_GPU_MEM_MB=1536      hard cap on the ORT CUDA arena
  VISION_ORT_CONV_ALGO=HEURISTIC  ORT >=1.19 defaults to EXHAUSTIVE, which
                                  benchmarks every cuDNN conv algorithm on the
                                  first call — large transient workspaces and a
                                  multi-second stall at the exact moment the
                                  first person walks up to the gate.
  VISION_TORCH_MEM_FRACTION=0.35  fraction of the CARD PyTorch (ultralytics:
                                  fire + plate) may take. 0 disables the cap.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Union

YoloDevice = Union[str, int]

MIN_CUDA_CC = float(os.getenv("VISION_MIN_CUDA_CC", "5.0"))

# ORT CUDA arena cap. Sized for YuNet + ArcFace, which are small models; the
# fire/plate YOLO weights go through PyTorch's allocator, capped separately by
# VISION_TORCH_MEM_FRACTION below.
ORT_GPU_MEM_MB = max(128, int(os.getenv("VISION_ORT_GPU_MEM_MB", "1536")))
TORCH_MEM_FRACTION = float(os.getenv("VISION_TORCH_MEM_FRACTION", "0.35") or 0.0)

# Must be set BEFORE torch is first imported (ultralytics imports it lazily, so
# importing this module early is enough). Expandable segments stop the caching
# allocator from fragmenting into unusable holes when batch shapes vary, which
# on a card shared with the VLM shows up as an OOM long before the card is
# actually full.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")


def _ensure_cuda_lib_path() -> None:
    """Add pip-installed NVIDIA libs to LD_LIBRARY_PATH for onnxruntime-gpu.

    Globbed rather than hardcoded. The previous ("cu13/lib", "cudnn/lib",
    "cublas/lib") list only matched one CUDA major's package layout, and a
    cuDNN directory that fails to make it onto the path is exactly what makes
    onnxruntime-gpu drop to CPU **silently** — no exception, no log line, just
    recognition running at CPU speed on a machine with a GPU in it.

    NOTE: this alone is NOT what makes onnxruntime-gpu find those libraries at
    runtime — glibc caches LD_LIBRARY_PATH at process start, so editing it from
    Python is too late for a later dlopen(). It helps only for child processes
    and for loaders that re-read it. `preload_cuda_runtime()` below is the
    mechanism that actually works; keep both.
    """
    if os.environ.get("VISION_CUDA_LIBS_CONFIGURED"):
        return
    try:
        import site
        import sysconfig

        roots: list[Path] = []
        try:
            for sp in site.getsitepackages():
                roots.append(Path(sp) / "nvidia")
        except Exception:
            pass
        purelib = sysconfig.get_paths().get("purelib")
        if purelib:
            roots.append(Path(purelib) / "nvidia")

        candidates: list[str] = []
        seen: set[str] = set()
        for base in roots:
            if not base.is_dir():
                continue
            # torch's CUDA wheels lay libraries out as nvidia/<pkg>/lib/*.so.
            for lib in sorted(base.glob("*/lib")):
                s = str(lib)
                if lib.is_dir() and s not in seen:
                    seen.add(s)
                    candidates.append(s)

        if candidates:
            extra = ":".join(candidates)
            os.environ["LD_LIBRARY_PATH"] = extra + (
                f":{os.environ['LD_LIBRARY_PATH']}" if os.environ.get("LD_LIBRARY_PATH") else ""
            )
        os.environ["VISION_CUDA_LIBS_CONFIGURED"] = "1"
    except Exception:
        pass


_ensure_cuda_lib_path()


def _forced_device() -> str:
    return os.getenv("VISION_DEVICE", "").strip().lower()


def _forced_onnx_provider() -> str:
    return os.getenv("ONNX_PROVIDER", "").strip().upper()


def cuda_compute_capability() -> float | None:
    """Return GPU compute capability (e.g. 8.6) or None if unavailable."""
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        major, minor = torch.cuda.get_device_capability(0)
        return major + minor / 10.0
    except Exception:
        return None


def cuda_arch_supported() -> bool:
    """
    True only when the installed PyTorch build actually ships kernels for this
    GPU's architecture.

    A GPU can report a valid compute capability yet still be unusable if the
    installed torch wheel was compiled without that `sm_XX` target (e.g. an
    MX130 is sm_50 but modern torch builds only include sm_75+). Running on it
    crashes deep inside conv2d, so we must detect and avoid this up-front.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return False
        major, minor = torch.cuda.get_device_capability(0)
        dev_arch  = f"sm_{major}{minor}"
        arch_list = [a for a in torch.cuda.get_arch_list() if a.startswith("sm_")]
        if not arch_list:
            return True  # unknown build target list — don't second-guess
        return dev_arch in arch_list
    except Exception:
        return False


def cuda_is_usable() -> bool:
    """True when PyTorch sees a CUDA GPU that meets the minimum CC threshold AND
    has matching kernels compiled into the installed torch build."""
    if _forced_device() == "cpu":
        return False
    cc = cuda_compute_capability()
    if cc is None:
        return False
    if cc < MIN_CUDA_CC:
        print(f"[Device] GPU CC {cc:.1f} < {MIN_CUDA_CC} — CUDA disabled for YOLO")
        return False
    # Forcing cuda skips the arch guard (user takes responsibility).
    if _forced_device() in ("cuda", "gpu"):
        return True
    if not cuda_arch_supported():
        try:
            import torch
            arch = ", ".join(torch.cuda.get_arch_list())
        except Exception:
            arch = "n/a"
        print(f"[Device] GPU arch not in this PyTorch build ({arch}) — CUDA disabled for YOLO")
        return False
    return True


def get_yolo_device() -> YoloDevice:
    """Ultralytics device: 0 for first CUDA GPU, 'cpu' otherwise."""
    forced = _forced_device()
    if forced == "cpu":
        return "cpu"
    if forced in ("cuda", "gpu"):
        if cuda_is_usable():
            return 0
        print("[Device] VISION_DEVICE=cuda but CUDA unavailable — YOLO on CPU")
        return "cpu"
    if cuda_is_usable():
        return 0
    return "cpu"


def get_onnx_providers() -> tuple[list[str], int]:
    """
    ONNX Runtime providers and InsightFace ctx_id for FaceAnalysis.prepare().

    Returns:
        (providers, ctx_id) — ctx_id is 0 for CUDA, -1 for CPU/DirectML
    """
    forced_dev = _forced_device()
    forced_ort = _forced_onnx_provider()

    if forced_dev == "cpu" or forced_ort == "CPU":
        return ["CPUExecutionProvider"], -1

    try:
        import onnxruntime as ort

        available = ort.get_available_providers()
    except ImportError:
        print("[Device] onnxruntime not installed — InsightFace on CPU")
        return ["CPUExecutionProvider"], -1

    if forced_ort == "DML" and "DmlExecutionProvider" in available:
        return ["DmlExecutionProvider", "CPUExecutionProvider"], -1

    if forced_ort == "CUDA" and "CUDAExecutionProvider" in available:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], 0

    if forced_dev in ("cuda", "gpu") and "CUDAExecutionProvider" in available:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], 0

    # Prefer NVIDIA CUDA over DirectML when both are available (typical gaming/workstation GPU).
    if "CUDAExecutionProvider" in available and forced_ort != "DML":
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], 0

    if "DmlExecutionProvider" in available and forced_dev != "cuda":
        return ["DmlExecutionProvider", "CPUExecutionProvider"], -1

    return ["CPUExecutionProvider"], -1


_CUDA_PRELOADED = False


def preload_cuda_runtime() -> None:
    """Import torch BEFORE any onnxruntime CUDA session is created.

    This is load-bearing and completely non-obvious. `_ensure_cuda_lib_path()`
    above edits `LD_LIBRARY_PATH`, but glibc's dynamic loader reads that
    variable **once, at process start** — mutating `os.environ` afterwards does
    not change where a later `dlopen()` looks. So on its own that function
    cannot help onnxruntime-gpu find the pip-installed CUDA libraries.

    What actually makes it work: `import torch` explicitly preloads
    `nvidia/*/lib/*.so` into the process (on Windows, registers their DLL
    directories). Once loaded, onnxruntime's own dlopen of libcublasLt /
    libcudnn resolves against the already-loaded SONAMEs. Which means the
    CUDA provider works if and only if torch was imported first.

    Until now that ordering held by accident, because `log_device_summary()`
    imports torch during startup. Relying on the accident is how someone later
    reorders lifespan(), gets `CUDAExecutionProvider` silently rejected, and
    spends a day wondering why the GPU box recognizes faces at CPU speed —
    ORT logs the fallback at a severity InsightFace suppresses.

    Cheap and idempotent; safe to call from anywhere.
    """
    global _CUDA_PRELOADED
    if _CUDA_PRELOADED:
        return
    _CUDA_PRELOADED = True
    try:
        import torch  # noqa: F401 — imported for its CUDA library preloading
    except Exception:
        pass


def ort_cuda_options() -> dict:
    """CUDA execution-provider options that keep ORT's VRAM appetite bounded.

    Three of these matter on a card shared with the VLM:

    * ``gpu_mem_limit`` caps the arena. Without it ORT grows the arena to fit
      the largest allocation it has ever seen and never gives it back, so a
      single wide batch permanently raises the floor.
    * ``arena_extend_strategy=kSameAsRequested`` stops the default
      next-power-of-two growth, which routinely doubles the arena to serve an
      allocation a few percent larger than the last one.
    * ``cudnn_conv_algo_search=HEURISTIC`` — see the module docstring.
    """
    return {
        "device_id": 0,
        "arena_extend_strategy": "kSameAsRequested",
        "gpu_mem_limit": ORT_GPU_MEM_MB * 1024 * 1024,
        "cudnn_conv_algo_search": os.getenv("VISION_ORT_CONV_ALGO", "HEURISTIC"),
        "do_copy_in_default_stream": True,
    }


def onnx_session_providers() -> tuple[list, int]:
    """`get_onnx_providers()` in the form onnxruntime wants for a session.

    Same provider order, but CUDA carries `ort_cuda_options()`. ORT accepts a
    mixed list of plain names and (name, options) tuples, so the CPU fallback
    entry is unchanged. Use this when CREATING a session; `get_onnx_providers()`
    remains the plain-name view for logging and ctx_id.
    """
    names, ctx_id = get_onnx_providers()
    providers: list = []
    for name in names:
        if name == "CUDAExecutionProvider":
            # Guarantees the torch-before-ORT import order at the one point it
            # actually matters — see preload_cuda_runtime().
            preload_cuda_runtime()
            providers.append((name, ort_cuda_options()))
        else:
            providers.append(name)
    return providers, ctx_id


def apply_torch_memory_cap() -> None:
    """Cap PyTorch's share of the card (ultralytics: fire + plate detectors).

    Without a cap, the caching allocator will happily take everything the
    driver offers and hold it. That is fine on a dedicated card and wrong here:
    Ollama loads the captioning model on demand, and if PyTorch has already
    cached the free VRAM, the *caption* fails (or spills to CPU and gets 20x
    slower) rather than anything visibly breaking in this process.

    Best-effort: a failure here must never stop the backend booting.
    """
    if TORCH_MEM_FRACTION <= 0 or TORCH_MEM_FRACTION > 1:
        return
    try:
        import torch

        if not torch.cuda.is_available():
            return
        torch.cuda.set_per_process_memory_fraction(TORCH_MEM_FRACTION, 0)
        print(f"[Device] PyTorch VRAM cap: {TORCH_MEM_FRACTION:.0%} of the card")
    except Exception as e:
        print(f"[Device] Could not cap PyTorch VRAM ({type(e).__name__}) - continuing")


def gpu_memory_info() -> dict | None:
    """Whole-card VRAM, or None when there is no usable CUDA device.

    Deliberately driver-level (`torch.cuda.mem_get_info`) rather than
    `torch.cuda.memory_allocated`: the number that matters is how much of the
    card is free including what OTHER processes hold, because the captioning
    VLM is one of those processes. A per-process figure would report acres of
    free memory on a card that Ollama has already filled.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        free_b, total_b = torch.cuda.mem_get_info()
        return {
            "name":     torch.cuda.get_device_name(0),
            "total_mb": round(total_b / 1048576),
            "free_mb":  round(free_b / 1048576),
            "used_mb":  round((total_b - free_b) / 1048576),
        }
    except Exception:
        return None


def _nvidia_smi_summary() -> str:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip().split("\n")[0]
    except Exception:
        pass
    return "unavailable (driver not loaded or nvidia-smi missing)"


# ---------------------------------------------------------------------------
# Reportable GPU status (Settings > GPU & Performance)
# ---------------------------------------------------------------------------
#
# gpu_memory_info() above stays the minimal, never-throwing shape the
# /api/status healthcheck depends on. Everything below is the *operator* view:
# who is holding the card, what this process is allowed to take, and which
# stage actually runs where. It is deliberately a superset rather than a
# replacement, because /api/status is polled by docker-compose's healthcheck
# and must stay as close to free as possible.
#
# nvidia-smi is a subprocess, so both queries are cached. The UI polls this.

_SMI_CACHE_TTL = 3.0
_smi_cache: dict[str, tuple[float, object]] = {}


def _smi_query(key: str, args: list[str]) -> list[list[str]]:
    """Run an nvidia-smi CSV query, cached for _SMI_CACHE_TTL seconds.

    Returns a list of split rows, or [] for any failure at all — no GPU, no
    driver, nvidia-smi not mounted into the container, a timeout. A reporting
    surface must never be the thing that raises.
    """
    import time

    now = time.time()
    hit = _smi_cache.get(key)
    if hit and (now - hit[0]) < _SMI_CACHE_TTL:
        return hit[1]  # type: ignore[return-value]

    rows: list[list[str]] = []
    try:
        out = subprocess.run(
            ["nvidia-smi", *args, "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0:
            for line in out.stdout.strip().splitlines():
                line = line.strip()
                if line:
                    rows.append([c.strip() for c in line.split(",")])
    except Exception:
        rows = []

    _smi_cache[key] = (now, rows)
    return rows


def _as_int(value: str) -> int | None:
    try:
        return int(float(value))
    except Exception:
        return None


def _torch_process_usage() -> dict:
    """What THIS process's PyTorch caching allocator currently holds.

    `reserved` is the number that matters against the cap: the allocator does
    not return freed blocks to the driver, so reserved is what other tenants
    (Ollama) actually see missing from the card, while `allocated` is only the
    live tensors inside it.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return {}
        return {
            "torch_allocated_mb": round(torch.cuda.memory_allocated(0) / 1048576),
            "torch_reserved_mb":  round(torch.cuda.memory_reserved(0) / 1048576),
        }
    except Exception:
        return {}


def gpu_status() -> dict:
    """Full operator-facing GPU report for the Settings page.

    Always returns a dict — `available: False` rather than None — so the UI has
    something to render (and a reason) on a CPU-only host instead of an empty
    panel that looks like a failed fetch.
    """
    caps = {
        # ORT's arena cap is absolute MB; torch's is a fraction OF THE CARD, so
        # it is only meaningful once total_mb is known (resolved below).
        "ort_arena_cap_mb":     ORT_GPU_MEM_MB,
        "torch_mem_fraction":   TORCH_MEM_FRACTION if 0 < TORCH_MEM_FRACTION <= 1 else None,
        "torch_cap_mb":         None,
    }

    mem = gpu_memory_info()
    if not mem:
        return {
            "available": False,
            "reason": (
                "No usable CUDA device in this process. On a GPU host this "
                "usually means a CUDA/cuDNN mismatch, which fails silently - "
                "check the [Device] lines in the backend log."
            ),
            "device": get_yolo_device_label(),
            "caps": caps,
            "placement": placement_table(),
        }

    total_mb = mem["total_mb"]
    if caps["torch_mem_fraction"]:
        caps["torch_cap_mb"] = round(total_mb * float(caps["torch_mem_fraction"]))

    # Whole-card utilization/temperature, plus a per-process memory breakdown so
    # "what is eating the VRAM" is answerable without shelling into the host.
    # The captioning VLM (Ollama) is a separate process on this same card, and
    # is usually the largest single consumer - see CLAUDE.md "VRAM budget".
    util = temp = None
    gpu_rows = _smi_query("gpu", [
        "--query-gpu=utilization.gpu,temperature.gpu,driver_version",
    ])
    driver = None
    if gpu_rows and len(gpu_rows[0]) >= 3:
        util   = _as_int(gpu_rows[0][0])
        temp   = _as_int(gpu_rows[0][1])
        driver = gpu_rows[0][2] or None

    processes: list[dict] = []
    for row in _smi_query("apps", [
        "--query-compute-apps=pid,process_name,used_gpu_memory",
    ]):
        if len(row) < 3:
            continue
        used = _as_int(row[2])
        if used is None:
            continue
        name = row[1]
        # Full paths are noise in a settings panel; the basename identifies the
        # tenant (ollama / python / Xorg) which is the whole point of the list.
        short = name.replace("\\", "/").rsplit("/", 1)[-1] or name
        processes.append({"pid": _as_int(row[0]), "name": short, "used_mb": used})
    processes.sort(key=lambda p: p["used_mb"], reverse=True)

    return {
        "available":  True,
        "name":       mem["name"],
        "driver":     driver,
        "total_mb":   total_mb,
        "used_mb":    mem["used_mb"],
        "free_mb":    mem["free_mb"],
        "utilization_pct": util,
        "temperature_c":   temp,
        "device":     get_yolo_device_label(),
        "caps":       caps,
        "process":    _torch_process_usage(),
        "processes":  processes,
        "placement":  placement_table(),
    }


def get_yolo_device_label() -> str:
    dev = get_yolo_device()
    return "GPU:0" if dev == 0 else str(dev)


def placement_table() -> list[dict]:
    """Which stage runs on which device, as data rather than a log line.

    Exists because "we moved to GPU" is routinely read as "everything moved".
    YuNet (OpenCV's DNN, pip wheels have no CUDA) and PaddleOCR (kept off the
    card on purpose) did not, and YuNet is still the largest per-frame CPU cost
    in the system. Stating that in the UI is cheaper than re-explaining it.
    """
    providers, _ = get_onnx_providers()
    ort_primary  = providers[0].replace("ExecutionProvider", "")
    yolo_gpu     = get_yolo_device() == 0
    return [
        {"stage": "Face embedding (ArcFace)", "device": ort_primary,
         "gpu": ort_primary.upper() == "CUDA",
         "note": "ONNX Runtime"},
        {"stage": "Fire / plate detection (YOLO)", "device": "GPU:0" if yolo_gpu else "CPU",
         "gpu": yolo_gpu,
         "note": "Ultralytics"},
        {"stage": "Face detection (YuNet)", "device": "CPU", "gpu": False,
         "note": "OpenCV DNN - pip wheels ship no CUDA build, cannot be moved"},
        {"stage": "Plate OCR (PaddleOCR)", "device": "CPU", "gpu": False,
         "note": "Kept off the card on purpose - a third memory pool"},
        {"stage": "Clip captions (VLM)", "device": "GPU, separate process", "gpu": True,
         "note": "Ollama on the host - shares this card"},
        {"stage": "Live feed + clip encoding", "device": "CPU", "gpu": False,
         "note": "RTSP decode, resize, JPEG/H.264 - sets the streaming FPS ceiling"},
    ]


def log_device_summary() -> None:
    """Print a one-line summary of detected hardware and chosen backends."""
    yolo_dev = get_yolo_device()
    providers, ctx_id = get_onnx_providers()
    ort_primary = providers[0].replace("ExecutionProvider", "")

    try:
        import torch

        torch_ver = torch.__version__
        cuda_ok   = torch.cuda.is_available()
    except ImportError:
        torch_ver = "not installed"
        cuda_ok   = False

    cc = cuda_compute_capability()
    cc_str = f"{cc:.1f}" if cc is not None else "n/a"

    print("[Device] -- inference backends --")
    print(f"[Device] GPU (nvidia-smi): {_nvidia_smi_summary()}")
    print(f"[Device] PyTorch {torch_ver}  CUDA={cuda_ok}  CC={cc_str}")
    print(f"[Device] YOLO     -> {'GPU:0' if yolo_dev == 0 else yolo_dev} (fire, plate)")
    print(f"[Device] ArcFace  -> {ort_primary} (ctx_id={ctx_id})")
    # YuNet is cv2.FaceDetectorYN, i.e. OpenCV's DNN module. The pip
    # opencv-python wheels are built WITHOUT CUDA, so there is no env var or
    # backend_id that moves this to the GPU - only a custom OpenCV build or a
    # separate ONNX Runtime session for the same weights would. Stated
    # explicitly because "we switched to GPU" otherwise implies this moved too.
    print("[Device] YuNet    -> CPU (OpenCV FaceDetectorYN; pip wheels have no CUDA DNN)")
    print("[Device] PlateOCR -> CPU (PaddleOCR; kept off the GPU on purpose)")

    mem = gpu_memory_info()
    if mem:
        print(
            f"[Device] VRAM     -> {mem['name']}: {mem['free_mb']} MB free "
            f"of {mem['total_mb']} MB (ORT arena cap {ORT_GPU_MEM_MB} MB)"
        )
        # The captioning VLM lives on this same card as a separate process.
        if mem["free_mb"] < 1024:
            print(
                "[Device] ! Less than 1 GB of VRAM free at startup - the "
                "captioning model may already hold the card. Detection will "
                "fall back to CPU rather than fail if allocation is refused."
            )
