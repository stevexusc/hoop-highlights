"""Detector plugin registry.

Contract: a detector has a `name` and `detect(video, **options) -> list[CandidateEvent]`.
Detectors find candidate moments; they never touch video bytes downstream of detection.
Extension points (rim-roi CV, scorebug-ocr) are documented in docs/ARCHITECTURE.md.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from hoopclips.events import CandidateEvent


class DetectorError(ValueError):
    """Bad detector selection or bad detector input."""


class DetectorUnavailableError(DetectorError):
    """The detector exists but cannot run in this environment (missing key/dependency)."""


class Detector(Protocol):
    name: str

    def detect(self, video: Path, **options) -> list[CandidateEvent]: ...


def get_detector(name: str) -> Detector:
    from hoopclips.detectors.audio import AudioPeakDetector
    from hoopclips.detectors.gemini import GeminiDetector
    from hoopclips.detectors.manual import ManualDetector
    from hoopclips.detectors.stub import StubDetector

    registry: dict[str, type] = {
        ManualDetector.name: ManualDetector,
        StubDetector.name: StubDetector,
        GeminiDetector.name: GeminiDetector,
        AudioPeakDetector.name: AudioPeakDetector,
    }
    try:
        return registry[name]()
    except KeyError:
        available = ", ".join(sorted(registry))
        raise DetectorError(f"unknown detector {name!r} — available: {available}") from None
