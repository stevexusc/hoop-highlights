"""Unit tests for the gemini detector — google.genai is faked, so no key/network is used.

These cover the parts the BDD suite deliberately can't reach (it only checks the no-key
gating): the Files API processing wait, usage reporting, remote-file cleanup, and the
FAILED-state path. Regression guard for the bug where generate_content was called before
the uploaded video reached ACTIVE.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest


class _FakeState:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeFile:
    def __init__(self, name: str, state_name: str) -> None:
        self.name = name
        self.state = _FakeState(state_name)


class _FakeFiles:
    """Yields the given sequence of states across upload()/get() calls."""

    def __init__(self, state_sequence: list[str]) -> None:
        self._states = state_sequence
        self._idx = 0
        self.deleted: list[str] = []
        self.uploaded: list[str] = []

    def upload(self, file=None):
        self.uploaded.append(file)
        self._idx = 0
        return _FakeFile("files/test", self._states[0])

    def get(self, name=None):
        self._idx = min(self._idx + 1, len(self._states) - 1)
        return _FakeFile(name or "files/test", self._states[self._idx])

    def delete(self, name=None):
        self.deleted.append(name)


class _FakeUsage:
    prompt_token_count = 37558
    candidates_token_count = 160
    total_token_count = 39565


class _FakeResponse:
    def __init__(self, text: str, usage=None) -> None:
        self.text = text
        self.usage_metadata = usage


class _FakeModels:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.calls: list[tuple] = []

    def generate_content(self, model=None, contents=None):
        self.calls.append((model, contents))
        return self._response


class _FakeClient:
    def __init__(self, files: _FakeFiles, models: _FakeModels) -> None:
        self.files = files
        self.models = models


def _install_fake_genai(monkeypatch, files: _FakeFiles, models: _FakeModels) -> _FakeClient:
    client = _FakeClient(files, models)
    genai_mod = types.ModuleType("google.genai")
    genai_mod.Client = lambda api_key=None: client
    google_mod = types.ModuleType("google")
    google_mod.genai = genai_mod
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.genai", genai_mod)
    return client


def _no_sleep(monkeypatch):
    from hoopclips.detectors import gemini
    monkeypatch.setattr(gemini.time, "sleep", lambda *_: None)


def test_waits_for_active_then_parses_and_cleans_up(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    files = _FakeFiles(["PROCESSING", "PROCESSING", "ACTIVE"])  # not ready on upload
    models = _FakeModels(
        _FakeResponse('[{"t": "01:03", "team": "purple", "note": "jump shot"}]', _FakeUsage())
    )
    _install_fake_genai(monkeypatch, files, models)
    _no_sleep(monkeypatch)

    from hoopclips.detectors.gemini import GeminiDetector

    events = GeminiDetector().detect(Path("game.mp4"))

    # generate_content ran only after ACTIVE, and parsed the timecode
    assert len(models.calls) == 1
    assert [e.t for e in events] == [63.0]
    assert events[0].note == "purple jump shot"
    # the remote upload was deleted (privacy hygiene)
    assert files.deleted == ["files/test"]
    # token usage + cost estimate was reported
    out = capsys.readouterr().out
    assert "gemini usage" in out
    assert "37558 in" in out
    assert "$" in out


def test_failed_processing_raises_and_still_cleans_up(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    files = _FakeFiles(["PROCESSING", "FAILED"])
    models = _FakeModels(_FakeResponse("[]"))
    _install_fake_genai(monkeypatch, files, models)
    _no_sleep(monkeypatch)

    from hoopclips.detectors import DetectorUnavailableError
    from hoopclips.detectors.gemini import GeminiDetector

    with pytest.raises(DetectorUnavailableError):
        GeminiDetector().detect(Path("game.mp4"))
    assert models.calls == []            # never asked the model on a failed upload
    assert files.deleted == ["files/test"]  # finally-block cleanup still ran


def test_missing_key_raises_before_any_upload(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from hoopclips.detectors import DetectorUnavailableError
    from hoopclips.detectors.gemini import GeminiDetector

    with pytest.raises(DetectorUnavailableError):
        GeminiDetector().detect(Path("game.mp4"))
