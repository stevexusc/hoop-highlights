"""Gemini video-understanding detector — the research's "Gemini-only pipeline" shape.

Gated on GEMINI_API_KEY; never runs (and never uploads anything) without it.

PRIVACY (research finding, 2026-06): the Gemini API *free* tier may use uploads for
training. Use a PAID-tier key for any footage of minors / youth games.

Known limitation (documented in the research): Gemini timestamps drift on long videos;
the production mitigation is 20–30-minute chunking plus a per-event verify pass. This demo
implementation sends a single request and relies on generous clip padding downstream.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from hoopclips.detectors import DetectorUnavailableError
from hoopclips.events import CandidateEvent, parse_timecode

_PROMPT = """\
You are analyzing a basketball game video. List EVERY made basket (field goals and free
throws, both teams). Respond with ONLY a JSON array; each element:
{"t": "<mm:ss from video start>", "team": "<jersey color or team>", "note": "<short description>"}
If unsure about an event, include it anyway (high recall preferred)."""


class GeminiDetector:
    name = "gemini"

    def detect(self, video: Path, **options) -> list[CandidateEvent]:
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise DetectorUnavailableError(
                "gemini detector requires GEMINI_API_KEY (use a PAID-tier key for youth "
                "footage — the free tier may train on uploads). Offline alternative: "
                "--detector manual with a timestamps file."
            )
        try:
            from google import genai  # type: ignore[import-not-found]
        except ImportError:
            raise DetectorUnavailableError(
                "google-genai is not installed — run: pip install google-genai"
            ) from None

        client = genai.Client(api_key=api_key)
        uploaded = client.files.upload(file=str(video))
        model = options.get("model", "gemini-2.5-flash")
        response = client.models.generate_content(model=model, contents=[uploaded, _PROMPT])
        return self._parse(response.text or "")

    def _parse(self, text: str) -> list[CandidateEvent]:
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if not match:
            return []
        events: list[CandidateEvent] = []
        for item in json.loads(match.group(0)):
            try:
                t = parse_timecode(str(item["t"]))
            except (KeyError, ValueError):
                continue
            note = " ".join(str(item.get(k, "")) for k in ("team", "note")).strip()
            events.append(CandidateEvent(t=t, confidence=0.6, source=self.name, note=note))
        return events
