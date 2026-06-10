"""Stub detector: deterministic events so tests stay independent of ML and network."""
from __future__ import annotations

from pathlib import Path

from hoopclips.events import CandidateEvent


class StubDetector:
    name = "stub"

    def detect(self, video: Path, **options) -> list[CandidateEvent]:
        return [
            CandidateEvent(t=2.0, confidence=0.9, source=self.name, note="stub event 1"),
            CandidateEvent(t=5.0, confidence=0.8, source=self.name, note="stub event 2"),
        ]
