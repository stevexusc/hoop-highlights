"""Audio-peak detector: candidate events from loudness spikes (crowd cheers, buzzer).

Research basis: audio energy spikes are the cheapest automatic detection signal — useful
as a primary detector for quiet-gym amateur footage and as a re-ranker elsewhere. This
implementation needs only ffmpeg: it extracts an RMS-loudness timeline (0.1 s windows via
astats), then flags sustained peaks well above the video's median loudness.

Expect over-generation on real footage (any loud moment triggers) — that is by design:
high recall feeds the human-confirm step, which provides the precision.
"""
from __future__ import annotations

import re
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors import DetectorError, DetectorUnavailableError
from hoopclips.events import CandidateEvent

_PTS_RE = re.compile(r"pts_time:([0-9.]+)")
_RMS_RE = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?[0-9.]+|-inf|inf)")

_WINDOW_SAMPLES = 4410  # 0.1 s at 44.1 kHz
_SILENCE_FLOOR_DB = -90.0


@dataclass(frozen=True)
class _Window:
    t: float
    rms: float


class AudioPeakDetector:
    name = "audio"

    def __init__(self, threshold_db: float = 12.0, min_gap: float = 8.0) -> None:
        self.threshold_db = threshold_db  # how far above median loudness counts as a peak
        self.min_gap = min_gap            # merge peaks closer than this (cooldown, research)

    def detect(self, video: Path, **options) -> list[CandidateEvent]:
        windows = self._loudness_timeline(video)
        if len(windows) < 10:
            raise DetectorError(f"could not extract a usable audio timeline from {video}")
        return self._events_from_peaks(windows)

    def _loudness_timeline(self, video: Path) -> list[_Window]:
        try:
            binary = ffmpeg.ffmpeg_path()
        except ffmpeg.FFmpegError as exc:
            raise DetectorUnavailableError(str(exc)) from exc
        proc = subprocess.run(
            [
                binary, "-i", str(video),
                "-af",
                f"asetnsamples={_WINDOW_SAMPLES},astats=metadata=1:reset=1,"
                "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                "-f", "null", "-", "-loglevel", "error",
            ],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise DetectorError(
                f"audio extraction failed for {video}: {proc.stderr.strip()[-200:]}"
            )
        windows: list[_Window] = []
        current_t: float | None = None
        for line in proc.stdout.splitlines():
            pts = _PTS_RE.search(line)
            if pts:
                current_t = float(pts.group(1))
                continue
            rms = _RMS_RE.search(line)
            if rms and current_t is not None:
                value = rms.group(1)
                level = _SILENCE_FLOOR_DB if value in ("-inf", "inf") else float(value)
                windows.append(_Window(t=current_t, rms=max(level, _SILENCE_FLOOR_DB)))
        return windows

    def _events_from_peaks(self, windows: list[_Window]) -> list[CandidateEvent]:
        median = statistics.median(w.rms for w in windows)
        threshold = median + self.threshold_db

        # group contiguous above-threshold windows into one peak each
        peaks: list[_Window] = []
        group: list[_Window] = []
        for window in windows:
            if window.rms >= threshold:
                group.append(window)
            elif group:
                peaks.append(max(group, key=lambda w: w.rms))
                group = []
        if group:
            peaks.append(max(group, key=lambda w: w.rms))

        # cooldown: merge peaks closer than min_gap, keeping the louder one
        merged: list[_Window] = []
        for peak in peaks:
            if merged and peak.t - merged[-1].t < self.min_gap:
                if peak.rms > merged[-1].rms:
                    merged[-1] = peak
            else:
                merged.append(peak)

        return [
            CandidateEvent(
                t=peak.t,
                confidence=min(1.0, 0.5 + (peak.rms - threshold) / 24.0),
                source=self.name,
                note=f"audio peak {peak.rms:.1f} dB (median {median:.1f} dB)",
            )
            for peak in merged
        ]
