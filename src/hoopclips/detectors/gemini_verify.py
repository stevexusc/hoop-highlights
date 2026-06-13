"""Per-candidate Gemini verify pass (IDEA-021).

The whole-video `gemini` detector is flaky on long footage and can't reliably tell whether a
shot actually went IN. This second-stage verifier takes a SMALL set of frames around each
candidate moment and asks Gemini, per candidate, "was this a made basket?" — keeping only the
confirmed makes (with Gemini's verify confidence attached).

It composes with ANY detector: feed it the candidates from manual / a future visual detector /
a coarse Gemini pass. Frames are sent inline (no Files API upload — a few small PNGs stay well
under the inline-request limit). Gated on GEMINI_API_KEY.

PRIVACY: this still sends youth-footage frames to Gemini — use a PAID-tier key, and prefer a
local VLM (see IDEA-020) for an offline equivalent.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import replace
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors import DetectorUnavailableError
from hoopclips.events import CandidateEvent

_DEFAULT_MODEL = "gemini-3.5-flash"
_FRAME_WIDTH = 512
_VERIFY_PROMPT = (
    "These still frames are from around ONE moment in a basketball game, in time order. "
    "Did the ball go IN the hoop (a made basket) during this moment? "
    'Respond with ONLY JSON: {"make": true|false, "confidence": 0.0-1.0}.'
)


def _frame_offsets(frames: int, window: float) -> list[float]:
    """`frames` offsets evenly spread across [-window, +window] around the event time."""
    if frames <= 1:
        return [0.0]
    step = (2 * window) / (frames - 1)
    return [-window + i * step for i in range(frames)]


def verify_events(
    video: Path,
    events: list[CandidateEvent],
    *,
    frames: int = 3,
    window: float = 0.6,
    model: str = _DEFAULT_MODEL,
) -> list[CandidateEvent]:
    """Keep only the candidates Gemini confirms as made baskets, with verify confidence."""
    if not events:
        return []
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise DetectorUnavailableError(
            "gemini verify requires GEMINI_API_KEY (use a PAID-tier key for youth footage). "
            "Offline alternative: a local VLM (see IDEA-020)."
        )
    try:
        from google import genai  # type: ignore[import-not-found]
        from google.genai import types  # type: ignore[import-not-found]
    except ImportError:
        raise DetectorUnavailableError(
            "google-genai is not installed — run: pip install google-genai"
        ) from None

    client = genai.Client(api_key=api_key)
    video = Path(video)
    offsets = _frame_offsets(frames, window)
    kept: list[CandidateEvent] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for i, event in enumerate(events):
            parts = []
            for k, off in enumerate(offsets):
                out = tmp / f"v{i}_{k}.png"
                try:
                    ffmpeg.save_frame(video, max(0.0, event.t + off), _FRAME_WIDTH, out)
                except ffmpeg.FFmpegError:
                    continue
                parts.append(types.Part.from_bytes(data=out.read_bytes(), mime_type="image/png"))
            if not parts:
                continue  # best-effort: no frames extracted → can't verify, skip
            response = client.models.generate_content(model=model, contents=parts + [_VERIFY_PROMPT])
            verdict = _parse_verdict(response.text or "")
            if verdict.get("make"):
                confidence = float(verdict.get("confidence", event.confidence))
                note = f"{event.note} [verified]".strip() if event.note else "[verified]"
                kept.append(replace(event, confidence=confidence, note=note))
    return kept


def _parse_verdict(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except ValueError:
        return {}
