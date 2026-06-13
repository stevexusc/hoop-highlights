"""Gemini video-understanding detector — the research's "Gemini-only pipeline" shape.

Gated on GEMINI_API_KEY; never runs (and never uploads anything) without it.

PRIVACY (research finding, 2026-06): the Gemini API *free* tier may use uploads for
training. Use a PAID-tier key for any footage of minors / youth games.

Role (2026-06-13 re-scope): Gemini is a **bootstrap** label source — run it on a few games
to draft candidates a human corrects into ground truth, then retire it once a local visual
detector matches it. It is not the routine detector. So this detector also reports its token
usage + an estimated cost, to track the bootstrap spend.

Known limitation (documented in the research): Gemini timestamps drift on long videos; the
production mitigation is 20–30-minute chunking plus a per-event verify pass. This demo
implementation sends a single request and relies on generous clip padding downstream.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from hoopclips.detectors import DetectorUnavailableError
from hoopclips.events import CandidateEvent, parse_timecode

_PROMPT = """\
You are analyzing a basketball game video. List EVERY made basket (field goals and free
throws, both teams). Respond with ONLY a JSON array; each element:
{"t": "<mm:ss from video start>", "team": "<jersey color or team>", "note": "<short description>"}
If unsure about an event, include it anyway (high recall preferred)."""

_DEFAULT_MODEL = "gemini-3.5-flash"
# Paid-tier per-token rates, verified 2026-05 for gemini-3.5-flash ($1.50 / $9.00 per 1M).
# Estimate only, and only shown for the model these rates apply to — rates change.
_PRICE_PER_TOKEN = {_DEFAULT_MODEL: (1.50 / 1_000_000, 9.00 / 1_000_000)}

# Files API: an uploaded video is PROCESSING until Google finishes ingesting it; calling
# generate_content before it reaches ACTIVE fails. Poll until ready (with a ceiling).
_PROCESS_TIMEOUT_S = 300.0
_PROCESS_POLL_S = 3.0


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
        model = options.get("model", _DEFAULT_MODEL)
        uploaded = client.files.upload(file=str(video))
        try:
            uploaded = self._await_active(client, uploaded)
            response = client.models.generate_content(model=model, contents=[uploaded, _PROMPT])
        finally:
            self._delete_quietly(client, getattr(uploaded, "name", None))

        self._report_usage(getattr(response, "usage_metadata", None), model)
        return self._parse(response.text or "")

    def _await_active(self, client, uploaded):
        """Poll the Files API until the upload is ACTIVE; raise on FAILED or timeout."""
        waited = 0.0
        while self._state(uploaded) == "PROCESSING":
            if waited >= _PROCESS_TIMEOUT_S:
                raise DetectorUnavailableError(
                    f"Gemini file processing exceeded {_PROCESS_TIMEOUT_S:.0f}s "
                    f"({uploaded.name}) — try a shorter or smaller video"
                )
            time.sleep(_PROCESS_POLL_S)
            waited += _PROCESS_POLL_S
            uploaded = client.files.get(name=uploaded.name)
        state = self._state(uploaded)
        if state != "ACTIVE":
            raise DetectorUnavailableError(
                f"Gemini could not process the video (file state={state})"
            )
        return uploaded

    @staticmethod
    def _state(uploaded) -> str:
        state = getattr(uploaded, "state", None)
        return getattr(state, "name", str(state))

    @staticmethod
    def _delete_quietly(client, name: str | None) -> None:
        """Remove the remote upload (privacy hygiene for youth footage). Best-effort —
        Files API uploads also auto-expire after 48h."""
        if not name:
            return
        try:
            client.files.delete(name=name)
        except Exception:  # noqa: BLE001 - cleanup must never mask the real result
            pass

    @staticmethod
    def _report_usage(usage, model: str) -> None:
        if usage is None:
            return
        prompt = getattr(usage, "prompt_token_count", 0) or 0
        total = getattr(usage, "total_token_count", 0) or 0
        output = max(0, total - prompt)  # total-prompt captures response + thinking tokens
        line = f"gemini usage: {prompt} in + {output} out = {total} token(s)"
        rates = _PRICE_PER_TOKEN.get(model)
        if rates:
            cost = prompt * rates[0] + output * rates[1]
            line += f" (~${cost:.4f} est. at {model} rates)"
        print(line)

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
