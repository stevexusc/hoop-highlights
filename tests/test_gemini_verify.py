"""Unit tests for the per-candidate Gemini verify pass (IDEA-021).

google.genai and ffmpeg are faked, so no key/network/ffmpeg is used. Covers: frames are
extracted per candidate and sent to Gemini, makes are kept (with verify confidence) while
non-makes are dropped, and the no-key path is gated.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from hoopclips.events import CandidateEvent


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = None


class _FakeModels:
    """Returns queued responses in order; records the contents of each call."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[list] = []

    def generate_content(self, model=None, contents=None):
        self.calls.append(contents)
        return _FakeResponse(self._responses.pop(0))


class _FakeClient:
    def __init__(self, models: _FakeModels) -> None:
        self.models = models


def _install_fake_genai(monkeypatch, models: _FakeModels) -> None:
    genai_mod = types.ModuleType("google.genai")
    genai_mod.Client = lambda api_key=None: _FakeClient(models)
    # minimal types.Part.from_bytes shim used by the verifier
    types_mod = types.ModuleType("google.genai.types")

    class _Part:
        @staticmethod
        def from_bytes(data=None, mime_type=None):
            return ("part", mime_type, len(data or b""))

    types_mod.Part = _Part
    genai_mod.types = types_mod
    google_mod = types.ModuleType("google")
    google_mod.genai = genai_mod
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.genai", genai_mod)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_mod)


def _stub_frames(monkeypatch):
    """Make ffmpeg.save_frame write a 1-byte stub so no real video/ffmpeg is needed."""
    from hoopclips import ffmpeg

    def fake_save_frame(video, t, width, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"\x89PNG-stub")

    monkeypatch.setattr(ffmpeg, "save_frame", fake_save_frame)


def test_keeps_makes_drops_non_makes(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    # event 1 → make (0.92), event 2 → not a make
    models = _FakeModels(['{"make": true, "confidence": 0.92}', '{"make": false, "confidence": 0.3}'])
    _install_fake_genai(monkeypatch, models)
    _stub_frames(monkeypatch)

    from hoopclips.detectors.gemini_verify import verify_events

    events = [
        CandidateEvent(t=10.0, source="manual", note="layup"),
        CandidateEvent(t=20.0, source="manual", note="airball"),
    ]
    kept = verify_events(Path("game.mp4"), events, frames=3)

    assert [e.t for e in kept] == [10.0]                  # only the make survives
    assert kept[0].confidence == pytest.approx(0.92)      # verify confidence attached
    assert "verified" in kept[0].note.lower()
    assert len(models.calls) == 2                         # one Gemini call per candidate
    assert len(models.calls[0]) == 3 + 1                  # 3 frames + the prompt


def test_no_key_raises(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from hoopclips.detectors import DetectorUnavailableError
    from hoopclips.detectors.gemini_verify import verify_events

    with pytest.raises(DetectorUnavailableError):
        verify_events(Path("game.mp4"), [CandidateEvent(t=1.0)], frames=3)


def test_empty_events_returns_empty(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _install_fake_genai(monkeypatch, _FakeModels([]))
    _stub_frames(monkeypatch)
    from hoopclips.detectors.gemini_verify import verify_events

    assert verify_events(Path("game.mp4"), [], frames=3) == []


def test_pipeline_verify_rewrites_candidates_in_place(monkeypatch, tmp_path):
    from hoopclips import pipeline
    from hoopclips.detectors import gemini_verify
    from hoopclips.events import load_events, load_video, save_events

    events = [CandidateEvent(t=10.0, source="manual", note="a"),
              CandidateEvent(t=20.0, source="manual", note="b")]
    cand = tmp_path / "candidates.json"
    save_events(events, cand, video={"name": "g.mp4", "size": 1, "mtime_ns": 2})
    video = tmp_path / "g.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(gemini_verify, "verify_events", lambda v, evs, **kw: [evs[0]])

    kept = pipeline.verify(video, tmp_path)
    assert [e.t for e in kept] == [10.0]
    assert [e.t for e in load_events(cand)] == [10.0]                       # rewritten in place
    assert load_video(cand) == {"name": "g.mp4", "size": 1, "mtime_ns": 2}  # video meta preserved


def test_pipeline_verify_zero_makes_raises_and_keeps_file(monkeypatch, tmp_path):
    from hoopclips import pipeline
    from hoopclips.detectors import gemini_verify
    from hoopclips.events import load_events, save_events

    cand = tmp_path / "candidates.json"
    save_events([CandidateEvent(t=10.0), CandidateEvent(t=20.0)], cand)
    video = tmp_path / "g.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(gemini_verify, "verify_events", lambda v, evs, **kw: [])

    with pytest.raises(pipeline.PipelineError):
        pipeline.verify(video, tmp_path)
    assert len(load_events(cand)) == 2  # left unchanged when nothing is confirmed
