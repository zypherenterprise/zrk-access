"""
ZRK Access - VLM transport (Ollama HTTP), nothing else
===============================================================================

Pure I/O: no database, no threading, no policy. Mirrors how door_relay.py is a
standalone transport module - the caller (backend/caption_worker.py) owns the
queue, the retries and the DB writes.

WHY OUT OF PROCESS. This backend gates a door. A CUDA OOM, a driver fault or a
torch segfault inside the FastAPI process takes the door controller down with
it; behind an HTTP boundary the same failure is one failed call and a clip
without a caption. It also sidesteps a dependency fight that would otherwise be
guaranteed - VLM stacks and onnxruntime/ultralytics disagree about torch
versions regularly, and this repo already pins a working combination.

WHY OLLAMA SPECIFICALLY. It probes free VRAM at load time and decides how many
transformer layers to place on the GPU, spilling the rest to CPU. The same
model tag therefore runs on a 10 GB card fully resident, on a 4 GB card fully
resident, and on something smaller with partial offload - slower, never broken,
and with NO code change. That is what lets one build serve the Windows dev box
and the Ubuntu deployment box, so nothing in backend/ ever inspects VRAM,
compute capability or device count. Confirm placement with `ollama ps`; the
PROCESSOR column ("100% GPU" vs "100% CPU") is the only thing worth checking.

The backend process itself stays entirely CPU-only. core/device.py is
untouched: its CUDA/DirectML selection governs YuNet/ArcFace/YOLO inside this
process, which do not move. The GPU enters the system through exactly one new
process.

! NEVER print() a caption from the backend. Model output is not guaranteed
  ASCII (curly quotes and dashes are common) and CLAUDE.md documents
  UnicodeEncodeError on Windows when stdout is a redirected pipe. Log the
  LENGTH and the elapsed ms, never the text. scripts/caption_clip.py is the one
  exception and reconfigures stdout to UTF-8 to earn it.
"""
from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass

import cv2
import numpy as np
import requests

# ── Configuration ────────────────────────────────────────────────────────────

CAPTION_URL = os.getenv("VISION_CAPTION_URL", "http://127.0.0.1:11434").strip().rstrip("/")
# Pin an explicit tag, never a floating alias, or dev and prod can silently
# diverge onto different weights. `qwen2.5vl:3b` is the documented step-up if
# moondream's captions prove too thin - a one-line change, which is exactly why
# this is configuration and not a constant.
CAPTION_MODEL = os.getenv("VISION_CAPTION_MODEL", "moondream").strip()
# Hard connect+read cap. A hung remote must not hold the single worker thread
# `timeout=` does not bite here (the default host is a literal 127.0.0.1, no
# DNS), but the cap is still mandatory: a wedged model load would otherwise
# hold the single worker thread indefinitely.
CAPTION_TIMEOUT = float(os.getenv("VISION_CAPTION_TIMEOUT", "30"))
# Longest side before upload. THE single biggest latency lever - posting a raw
# 960x540 poster is the most common cause of "the local VLM is slow", and a
# security still loses nothing describable at 512 px.
CAPTION_MAX_PX = max(128, int(os.getenv("VISION_CAPTION_MAX_PX", "512")))
CAPTION_MAX_CHARS = max(40, int(os.getenv("VISION_CAPTION_MAX_CHARS", "240")))
# Keeps the model resident between events so a quiet gate does not pay the
# load cost on every clip, then releases the VRAM when the gate stays quiet.
CAPTION_KEEPALIVE = os.getenv("VISION_CAPTION_KEEPALIVE", "5m").strip()

# ONE short question about image content. Nothing else. This exact wording was
# picked by measurement, not taste - see the two failure modes below, both of
# which are silent.
#
# ! DO NOT "improve" this into a longer, more careful instruction. It WAS one,
#   and it did not work. moondream is a 1.8B VQA model: it answers questions
#   ABOUT an image, and an instruction that is not such a question derails it
#   completely rather than degrading. Measured on real frames from this system:
#
#     "Describe what is visible ... Reply with one or two short factual
#      sentences. Do not guess names, ages, emotions, or intent. Do not say
#      whether anyone is authorized ..."         -> 2 tokens: "urn"
#     "Describe the people, their clothing and anything they carry. Reply in
#      one or two short sentences."              -> 5 tokens: "Urn on a table."
#
#   The trigger is the OUTPUT-FORMAT directive, not raw length: a 93-char
#   prompt without one works; a 96-char prompt with one collapses. So brevity
#   CANNOT be requested - `clean_caption` is the only length control we have.
#
# ! FAILURE 2, worse: prompts that PRESUPPOSE A PERSON make the model invent
#   one. Asked to describe "the people ... their clothing and what they are
#   carrying", moondream reported "two individuals entering or leaving through
#   an open doorway, the person on the left wearing a brown shirt with a
#   backpack" - about a photograph of a closed door with nobody in it.
#   Fabricating a person into a security record is the single worst failure
#   available here, and a caption that confident would be believed. This
#   phrasing asks about "the people and objects visible in this scene", and on
#   the same image described the door, the pillar and a hanging cord instead.
#
# ! Reliability is per-(prompt, image) and NOT predictable from a couple of
#   samples: an earlier candidate ("Briefly describe what is visible: people,
#   clothing, and objects being carried.") looked perfect on two images and
#   then refused outright on 4 of 8. This wording refused on 0 of 8, and
#   FALLBACK_PROMPT covers the rest. If you change it, re-measure over at
#   least ~8 real frames INCLUDING person-free ones - not one good-looking
#   example.
#
# Identity and authorization cannot be forbidden in words either (that is
# failure 1 again), so the separation of `description` (facts) from `caption`
# (appearance) in the UI is doing that job alone. Do not merge those fields.
#
# RE-CALIBRATE if you change the model or the camera. VISION_CAPTION_PROMPT
# overrides this without a code change, and
# `scripts/caption_clip.py <id> --prompt "..."` iterates on one real image.
DEFAULT_PROMPT = "Describe the people and objects visible in this scene."

# Second chance, used ONLY when the primary prompt produces nothing usable.
#
# moondream's refusals are deterministic per (prompt, image) - the same pair
# returns the same empty reply at temperature 0, twice - so retrying the SAME
# prompt is guaranteed to fail again and the generic retry loop in
# caption_worker cannot save it. A different question can, and this is the
# plainest one there is: it was the only prompt that never once refused across
# every image tested. Cheap insurance, paid only on the failures.
FALLBACK_PROMPT = "Describe this image."

CAPTION_PROMPT = os.getenv("VISION_CAPTION_PROMPT", "").strip() or DEFAULT_PROMPT


@dataclass(frozen=True)
class CaptionResult:
    """Outcome of one caption attempt. Always returned - `caption()` never raises.

    `ok` and `unreachable` are separate on purpose, and the distinction is
    load-bearing for the worker: a model that answered with garbage is a
    per-clip failure worth retiring after a few retries, whereas Ollama being
    down is a system state that must leave every clip `pending` so the sweep
    can pick them up when it returns. Collapsing the two would burn a whole
    retention window to `failed` during a single restart of the model server.
    """
    ok:          bool
    text:        str = ""
    model:       str = ""
    elapsed_ms:  int = 0
    error:       str = ""
    unreachable: bool = False


# ── Reply sanitizing ─────────────────────────────────────────────────────────

# Openers small VLMs emit almost every time. They cost a third of the card's
# visible line and say nothing - the reader can see it is an image.
_BOILERPLATE = re.compile(
    r"^\s*(?:"
    # "The image features/shows/depicts ...". Kept as one generated pattern
    # rather than a hand-listed set: the first version listed only "shows"
    # and "depicts", and moondream's actual favourite on this deployment
    # turned out to be "features" - which then survived into 5 of the first 8
    # live captions. Cover the whole verb family instead of chasing them.
    r"(?:the|this)\s+(?:image|picture|photo|photograph|frame|scene|screenshot)\s+"
    r"(?:shows|show|depicts|features|captures|displays|presents|contains|is\s+of)"
    r"|in\s+(?:this|the)\s+(?:image|picture|photo|scene),?"
    r"|it\s+shows"
    r")\s*:?\s*",
    re.IGNORECASE,
)

# Below this a "caption" is a fragment ("A man.", "Yes.") that costs a UI row
# and tells an operator nothing.
_MIN_USEFUL_CHARS = 15

# Sentence boundary: '.', '!' or '?' followed by whitespace.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

# The model cannot be ASKED for two sentences (a format directive silently
# breaks it - see DEFAULT_PROMPT), so brevity is imposed here instead. Small
# VLMs pad past the useful content into invented mood and interior decoration
# ("creating an atmosphere of solitude or contemplation", "adding an elegant
# touch to the scene"); the first two sentences carry the observation, the rest
# is where confabulation lives.
_MAX_SENTENCES = 2


def clean_caption(text: str, max_chars: int = CAPTION_MAX_CHARS) -> str:
    """Normalize a raw model reply into one card-sized line. '' if unusable."""
    if not text:
        return ""
    # One line: the caption lives in a line-clamped grid tile, and models
    # habitually reply with bullet lists or paragraph breaks.
    out = " ".join(str(text).split())
    out = _BOILERPLATE.sub("", out)
    if not out:
        return ""
    out = out[:1].upper() + out[1:]

    parts = _SENTENCE_END.split(out)
    if len(parts) > _MAX_SENTENCES:
        # Keep the trailing fragment only if it is all we have - an unfinished
        # final sentence is what the max_chars branch below is for.
        out = " ".join(parts[:_MAX_SENTENCES])

    if len(out) > max_chars:
        cut = out[:max_chars]
        # Truncate on a word boundary when there is one reasonably near the
        # end; mid-word ellipsis reads like corruption.
        space = cut.rfind(" ")
        if space > max_chars * 0.6:
            cut = cut[:space]
        out = cut.rstrip(" ,;:-") + "..."
    elif out[-1] not in ".!?":
        out += "."

    return "" if len(out) < _MIN_USEFUL_CHARS else out


# ── Image preparation ────────────────────────────────────────────────────────

def prepare_image(jpeg: bytes, max_px: int = CAPTION_MAX_PX) -> bytes | None:
    """Downscale a poster's long side to `max_px` and re-encode at q80.

    Returns the ORIGINAL bytes when it is already small enough - re-encoding a
    JPEG that needs no resize only loses quality. None when the bytes do not
    decode as an image at all.
    """
    if not jpeg:
        return None
    try:
        arr = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if arr is None:
            return None
        h, w = arr.shape[:2]
        longest = max(h, w)
        if longest <= max_px:
            return jpeg
        scale = max_px / float(longest)
        small = cv2.resize(
            arr, (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
        ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return buf.tobytes() if ok else None
    except Exception:
        return None


# ── Client ───────────────────────────────────────────────────────────────────

class VlmClient:
    """One Ollama endpoint. Stateless and thread-safe (requests are independent)."""

    def __init__(
        self,
        base_url: str = CAPTION_URL,
        model: str = CAPTION_MODEL,
        timeout: float = CAPTION_TIMEOUT,
        max_px: int = CAPTION_MAX_PX,
        max_chars: int = CAPTION_MAX_CHARS,
        keep_alive: str = CAPTION_KEEPALIVE,
        prompt: str = CAPTION_PROMPT,
    ) -> None:
        self.base_url   = (base_url or "").rstrip("/")
        self.model      = model
        self.timeout    = float(timeout)
        self.max_px     = int(max_px)
        self.max_chars  = int(max_chars)
        self.keep_alive = keep_alive
        self.prompt     = prompt

    # Connect gets a much shorter budget than read: a refused/unroutable host
    # should be discovered in a second, while a real inference legitimately
    # takes tens of seconds on a cold model.
    @property
    def _timeouts(self) -> tuple[float, float]:
        return (min(5.0, self.timeout), self.timeout)

    def health(self) -> tuple[bool, str]:
        """(reachable, human detail) for GET /api/caption/status. Never raises.

        Deliberately does NOT inherit the inference read timeout: listing tags
        is a trivial query, and an admin opening the settings page should learn
        that Ollama is wedged in a couple of seconds, not after 30.
        """
        probe = min(5.0, self.timeout)
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=(probe, probe))
            if r.status_code != 200:
                return False, f"Ollama returned HTTP {r.status_code}"
            names = [m.get("name", "") for m in (r.json().get("models") or [])]
        except requests.exceptions.RequestException as exc:
            return False, f"cannot reach {self.base_url}: {type(exc).__name__}"
        except Exception as exc:
            return False, f"unexpected reply from {self.base_url}: {type(exc).__name__}"

        if self._model_present(names):
            return True, f"model {self.model!r} available"
        # Reachable but unpulled is a different fix (`ollama pull`) from
        # unreachable (start the service), so say which one it is.
        return False, (f"model {self.model!r} not pulled - run: ollama pull {self.model}"
                       f" (available: {', '.join(names) if names else 'none'})")

    def runtime(self) -> dict:
        """Where the model is actually running: GPU, CPU, or split. Never raises.

        This is `ollama ps` over HTTP. It is the ONLY honest answer to "will
        this use the GPU" - nothing about the driver, the card or the model
        size predicts it reliably, because Ollama decides layer placement
        itself at load time from whatever VRAM is free right then.

        /api/ps lists only models CURRENTLY RESIDENT, so an idle server
        reports nothing and `loaded` is False. That is not an error and must
        not be shown as one: placement is simply unknown until the model has
        been loaded once (see `warm()`).

        `size_vram` vs `size` is the split. Equal means fully on the GPU; zero
        means Ollama fell back to CPU entirely (on this project's dev box, an
        NVIDIA driver too old for Ollama's CUDA build); in between means some
        layers spilled to CPU, which still works, just slower.
        """
        out = {"loaded": False, "processor": "unknown", "gpu_percent": 0,
               "size": 0, "size_vram": 0, "detail": ""}
        probe = min(5.0, self.timeout)
        try:
            r = requests.get(f"{self.base_url}/api/ps", timeout=(probe, probe))
            if r.status_code != 200:
                out["detail"] = f"HTTP {r.status_code} from /api/ps"
                return out
            models = (r.json() or {}).get("models") or []
        except requests.exceptions.RequestException as exc:
            out["detail"] = f"cannot reach {self.base_url}: {type(exc).__name__}"
            return out
        except Exception as exc:
            out["detail"] = f"unexpected /api/ps reply: {type(exc).__name__}"
            return out

        want = self.model.strip()
        entry = None
        for m in models:
            name = m.get("name") or m.get("model") or ""
            if name == want or name.split(":", 1)[0] == want.split(":", 1)[0]:
                entry = m
                break
        if entry is None:
            out["detail"] = ("model is not loaded yet - placement is decided when "
                             "it first loads")
            return out

        size = int(entry.get("size") or 0)
        vram = int(entry.get("size_vram") or 0)
        out.update(loaded=True, size=size, size_vram=vram)
        if size <= 0:
            out["processor"] = "unknown"
        elif vram <= 0:
            out["processor"] = "cpu"
        elif vram >= size:
            out["processor"] = "gpu"
            out["gpu_percent"] = 100
        else:
            out["processor"] = "partial"
            out["gpu_percent"] = max(1, min(99, round(vram * 100 / size)))
        if out["processor"] == "gpu":
            out["gpu_percent"] = 100
        out["detail"] = {
            "gpu":     "running fully on the GPU",
            "cpu":     "running on the CPU - captions will be slow",
            "partial": f"{out['gpu_percent']}% on the GPU, the rest on the CPU",
        }.get(out["processor"], "placement unknown")
        return out

    def warm(self) -> tuple[bool, str]:
        """Load the model so `runtime()` can report placement. Never raises.

        Ollama treats /api/generate with an empty prompt as a pure load, so
        this costs a model load and no inference. Needed because placement is
        undefined until something is resident, and an operator deciding whether
        to switch captioning on should not have to record a clip first to find
        out whether the GPU is being used.
        """
        try:
            r = requests.post(
                f"{self.base_url}/api/generate",
                json={"model": self.model, "prompt": "", "stream": False,
                      "keep_alive": self.keep_alive},
                # A cold load of a multi-GB model is legitimately slow; this is
                # an explicit operator action, so give it the full budget.
                timeout=(min(5.0, self.timeout), max(60.0, self.timeout)),
            )
        except requests.exceptions.RequestException as exc:
            return False, f"cannot reach {self.base_url}: {type(exc).__name__}"
        if r.status_code == 404:
            return False, f"model {self.model!r} not pulled - run: ollama pull {self.model}"
        if r.status_code != 200:
            return False, f"HTTP {r.status_code}"
        return True, "model loaded"

    def _model_present(self, names: list[str]) -> bool:
        """`ollama pull moondream` lands as `moondream:latest`, so a bare tag in
        config must still match the pulled name."""
        want = self.model.strip()
        if not want:
            return False
        if ":" not in want:
            return any(n == want or n.split(":", 1)[0] == want for n in names)
        return want in names

    def caption(self, jpeg: bytes) -> CaptionResult:
        """Caption one JPEG. Never raises; every failure is a CaptionResult.

        Tries the configured prompt, then FALLBACK_PROMPT once if the model
        answered with nothing usable. A refusal is deterministic per
        (prompt, image), so the alternative question is the only thing that can
        rescue it - see FALLBACK_PROMPT. Network and model-missing failures are
        NOT retried here; those are the worker's business.
        """
        image = prepare_image(jpeg, self.max_px)
        if image is None:
            # Not the model's fault and retrying cannot help - a corrupt poster
            # is corrupt on every attempt.
            return CaptionResult(ok=False, model=self.model, error="poster did not decode")

        first = self._generate(image, self.prompt)
        if first.ok or first.unreachable or self.prompt == FALLBACK_PROMPT:
            return first
        # Only an unusable/garbled reply reaches here. HTTP and timeout errors
        # would waste a second inference, so let those through untouched.
        if not first.error.startswith("reply unusable"):
            return first
        second = self._generate(image, FALLBACK_PROMPT)
        return second if second.ok else first

    def _generate(self, image: bytes, prompt: str) -> CaptionResult:
        """One /api/generate round-trip with an already-downscaled JPEG."""
        payload = {
            "model":  self.model,
            "prompt": prompt,
            "images": [base64.b64encode(image).decode("ascii")],
            "stream": False,
            "keep_alive": self.keep_alive,
            # temperature 0: captions then vary only with the image, which makes
            # a prompt change measurable and stops the same clip from being
            # described differently on the dev box and in production.
            "options": {"temperature": 0},
        }

        started = time.time()
        try:
            r = requests.post(
                f"{self.base_url}/api/generate", json=payload, timeout=self._timeouts,
            )
        except requests.exceptions.ConnectTimeout:
            # Never got a socket: the server is not there.
            return CaptionResult(
                ok=False, model=self.model, unreachable=True,
                error=f"connect to {self.base_url} timed out",
            )
        except requests.exceptions.Timeout:
            # A READ timeout is deliberately NOT `unreachable`: the connect
            # succeeded, so Ollama is up - this one inference was too slow.
            # Retrying it (and eventually retiring it) is right; stalling the
            # whole sweep on it is not.
            return CaptionResult(
                ok=False, model=self.model, error=f"timed out after {self.timeout:.0f}s",
                elapsed_ms=int((time.time() - started) * 1000),
            )
        except requests.exceptions.RequestException as exc:
            return CaptionResult(
                ok=False, model=self.model, unreachable=True,
                error=f"{type(exc).__name__}: cannot reach {self.base_url}",
            )

        elapsed_ms = int((time.time() - started) * 1000)

        if r.status_code == 404:
            # Ollama 404s /api/generate when the model tag is unknown. Nothing
            # to retry until someone pulls it, but the server IS up - flagged
            # unreachable so the sweep backs off instead of failing the backlog.
            return CaptionResult(
                ok=False, model=self.model, elapsed_ms=elapsed_ms, unreachable=True,
                error=f"model {self.model!r} not found - run: ollama pull {self.model}",
            )
        if r.status_code != 200:
            return CaptionResult(
                ok=False, model=self.model, elapsed_ms=elapsed_ms,
                error=f"HTTP {r.status_code}",
            )

        try:
            raw = (r.json() or {}).get("response", "")
        except Exception:
            return CaptionResult(
                ok=False, model=self.model, elapsed_ms=elapsed_ms,
                error="reply was not JSON",
            )

        text = clean_caption(raw, self.max_chars)
        if not text:
            return CaptionResult(
                ok=False, model=self.model, elapsed_ms=elapsed_ms,
                error=f"reply unusable after cleaning (raw len {len(raw or '')})",
            )
        return CaptionResult(ok=True, text=text, model=self.model, elapsed_ms=elapsed_ms)

    def config(self) -> dict:
        """Non-secret settings, for the status endpoint and the dev CLI."""
        return {
            "url":        self.base_url,
            "model":      self.model,
            "timeout":    self.timeout,
            "max_px":     self.max_px,
            "max_chars":  self.max_chars,
            "keep_alive": self.keep_alive,
        }
