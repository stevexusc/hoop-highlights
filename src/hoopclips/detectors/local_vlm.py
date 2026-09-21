"""Local VLM verify pass for rim candidates — Ollama /api/generate over urllib.

Privacy is the point: candidate frames go to a LOCAL inference runtime
(http://localhost:11434 by default; HOOPCLIPS_OLLAMA_URL overrides) and nowhere
else — never a cloud API. The pass is optional: when nothing answers the probe,
detection proceeds unverified with a note saying so. The per-event shape mirrors
the gemini detector's verify pass: a confirmed event gains confidence and a
[verified] note; an unconfirmed one is kept for the human at low confidence —
recall over precision, the confirm step filters.

Why single cropped frames and not clips or the whole video: small local VLMs
have no video modality, cost ~hundreds of tokens per image (a whole game at
1 fps is context-infeasible), and their vision encoders downscale aggressively —
in a full frame the ball is a few pixels. So each candidate is checked with the
rim region cropped (expanded 2x around its center for net/backboard context),
upscaled for the encoder, at a few offsets around the event time.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.events import CandidateEvent

DEFAULT_URL = "http://localhost:11434"  # HOOPCLIPS_OLLAMA_URL overrides
DEFAULT_MODEL = "gemma4:e2b"            # HOOPCLIPS_OLLAMA_MODEL overrides
PROBE_TIMEOUT_S = 2.0
ASK_TIMEOUT_S = 120.0
FRAME_OFFSETS = (0.0, 0.3, -0.3)  # refined crossing first, original trigger as fallback
CONTEXT_SCALE = 2.0  # rim box expanded around its center: net + backboard context
TARGET_WIDTH = 512   # frames upscaled for the small vision encoder
VERIFIED_CONFIDENCE = 0.85    # same scale as the gemini verify pass
UNVERIFIED_CONFIDENCE = 0.4

_PROMPT = (
    "This image is a frame from a basketball game, cropped around the hoop. "
    "Is the basketball passing through the hoop or net (a made basket) in this "
    "frame? Answer with exactly one word: yes or no."
)


def base_url() -> str:
    return os.environ.get("HOOPCLIPS_OLLAMA_URL", DEFAULT_URL).rstrip("/")


def model_name() -> str:
    return os.environ.get("HOOPCLIPS_OLLAMA_MODEL", DEFAULT_MODEL)


def probe() -> bool:
    """Is a local runtime listening? Never raises — absent is a normal state."""
    try:
        with urllib.request.urlopen(f"{base_url()}/api/tags",
                                    timeout=PROBE_TIMEOUT_S) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _ask(images_b64: list[str]) -> str | None:
    """One /api/generate ask; None on any failure — a flaking local runtime must
    degrade an event to unverified, never crash a long detection run."""
    payload = json.dumps({
        "model": model_name(),
        "prompt": _PROMPT,
        "images": images_b64,
        "stream": False,
        # temperature 0 alone does not pin Ollama's sampling — the same frame
        # answered differently across runs (WORKLOG 2026-06-13); a fixed seed
        # makes verify passes reproducible
        "options": {"temperature": 0, "seed": 0},
    }).encode()
    request = urllib.request.Request(
        f"{base_url()}/api/generate", data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=ASK_TIMEOUT_S) as response:
            return json.loads(response.read()).get("response", "")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _is_yes(answer: str) -> bool:
    """First alphabetic word == 'yes' — conservative on wordy answers."""
    for word in answer.replace(",", " ").replace(".", " ").split():
        stripped = "".join(ch for ch in word if ch.isalpha())
        if stripped:
            return stripped.lower() == "yes"
    return False


def context_box(rim_box: tuple[int, int, int, int],
                dims: tuple[int, int]) -> tuple[int, int, int, int]:
    """The rim box expanded CONTEXT_SCALE x around its center, clamped to the frame."""
    x, y, w, h = rim_box
    width, height = dims
    new_w = min(width, round(w * CONTEXT_SCALE))
    new_h = min(height, round(h * CONTEXT_SCALE))
    new_x = min(max(0, round(x + w / 2 - new_w / 2)), width - new_w)
    new_y = min(max(0, round(y + h / 2 - new_h / 2)), height - new_h)
    return new_x, new_y, new_w, new_h


def extract_context_frame(video: Path, t: float, rim_box: tuple[int, int, int, int],
                          dims: tuple[int, int]) -> bytes:
    """The frame at `t`, cropped to the expanded rim region and upscaled, as PNG."""
    x, y, w, h = context_box(rim_box, dims)
    proc = subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1",
            "-vf", f"crop={w}:{h}:{x}:{y},scale={TARGET_WIDTH}:-2,format=rgb24",
            "-f", "image2pipe", "-c:v", "png",
            "-loglevel", "error", "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ffmpeg.FFmpegError(f"could not extract a rim frame at t={t:.2f}s from {video}")
    return proc.stdout


def verify_events(video: Path, events: list[CandidateEvent],
                  rim_box: tuple[int, int, int, int], duration: float,
                  dims: tuple[int, int]) -> list[CandidateEvent]:
    """Ask the local VLM about cropped rim frames around each candidate.

    Each ask carries ONE frame (small encoders blur multi-image context); up to
    len(FRAME_OFFSETS) asks per event, stopping at the first yes. Confirmed →
    confidence raised to at least VERIFIED_CONFIDENCE and a [verified] note;
    otherwise the event is kept at UNVERIFIED_CONFIDENCE for the human.
    """
    video = Path(video)
    out: list[CandidateEvent] = []
    for event in events:
        confirmed = False
        for offset in FRAME_OFFSETS:
            t = min(max(event.anchor_t + offset, 0.0), max(duration - 0.05, 0.0))
            try:
                png = extract_context_frame(video, t, rim_box, dims)
            except ffmpeg.FFmpegError:
                continue
            answer = _ask([base64.b64encode(png).decode()])
            if answer is not None and _is_yes(answer):
                confirmed = True
                break
        prefix = f"{event.note} " if event.note else ""
        if confirmed:
            out.append(dataclasses.replace(
                event,
                confidence=max(event.confidence, VERIFIED_CONFIDENCE),
                note=f"{prefix}[verified]",
            ))
        else:
            out.append(dataclasses.replace(
                event,
                confidence=min(event.confidence, UNVERIFIED_CONFIDENCE),
                note=f"{prefix}[unverified — kept for review]",
            ))
    return out
