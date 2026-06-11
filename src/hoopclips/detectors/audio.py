"""Audio-peak detector: candidate events from loudness spikes (crowd cheers, buzzer).

Research basis: audio energy spikes are the cheapest automatic detection signal — useful
as a primary detector for quiet-gym amateur footage and as a re-ranker elsewhere. This
implementation needs only ffmpeg: it extracts an RMS-loudness timeline (0.1 s windows via
astats), then flags sustained peaks well above the video's median loudness.

Expect over-generation on real footage (any loud moment triggers) — that is by design:
high recall feeds the human-confirm step, which provides the precision.

Large-video access (round 3): only the audio stream is decoded (`-vn -map 0:a:0` — 8×
faster wall-clock on a 500 MB 1080p file), the scan runs in `segment_seconds` windows via
ffmpeg input seeking, and each finished segment's timeline is cached in
`<workdir>/cache/audio_scan.json` keyed by the video's size+mtime, so an interrupted or
repeated detect resumes instead of rescanning. Peak analysis runs once over the merged
timeline — the median threshold stays global, so segment boundaries add no artifacts.
"""
from __future__ import annotations

import json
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
        start = float(options.get("start") or 0.0)
        end = options.get("end")
        windows = self._loudness_timeline(
            video,
            start=start,
            end=float(end) if end is not None else None,
            segment_seconds=float(options.get("segment_seconds") or 600.0),
            cache_dir=Path(options["cache_dir"]) if options.get("cache_dir") else None,
        )
        if len(windows) < 10:
            raise DetectorError(f"could not extract a usable audio timeline from {video}")
        return self._events_from_peaks(windows)

    def _loudness_timeline(
        self,
        video: Path,
        *,
        start: float = 0.0,
        end: float | None = None,
        segment_seconds: float = 600.0,
        cache_dir: Path | None = None,
    ) -> list[_Window]:
        try:
            binary = ffmpeg.ffmpeg_path()
            duration = ffmpeg.probe_duration(video)
        except ffmpeg.FFmpegError as exc:
            raise DetectorUnavailableError(str(exc)) from exc

        scan_start = max(0.0, start)
        scan_end = min(duration, end) if end is not None else duration
        if scan_end <= scan_start:
            raise DetectorError(
                f"empty detection window {scan_start:.1f}–{scan_end:.1f}s for {video}"
            )
        segment = max(1.0, segment_seconds)
        bounds: list[tuple[float, float]] = []
        cursor = scan_start
        while cursor < scan_end - 1e-9:
            bounds.append((cursor, min(cursor + segment, scan_end)))
            cursor += segment

        cache, cache_path = self._load_cache(cache_dir, video)
        windows: list[_Window] = []
        reused = 0
        dirty = False
        for seg_start, seg_end in bounds:
            key = f"{seg_start:.3f}-{seg_end:.3f}"
            stored = cache["segments"].get(key)
            if stored is not None:
                windows.extend(_Window(t=t, rms=rms) for t, rms in stored)
                reused += 1
                continue
            seg_windows = self._scan_segment(binary, video, seg_start, seg_end - seg_start)
            cache["segments"][key] = [[w.t, w.rms] for w in seg_windows]
            dirty = True
            windows.extend(seg_windows)
            if len(bounds) > 1:
                print(f"scanned {seg_start:.0f}–{seg_end:.0f}s "
                      f"({len(cache['segments'])}/{len(bounds)} segment(s))")
        if cache_path and dirty:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache) + "\n")
        if reused:
            print(f"reused {reused} cached segment scan(s) from {cache_path}")
        return windows

    def _load_cache(self, cache_dir: Path | None, video: Path) -> tuple[dict, Path | None]:
        """Per-video scan cache. Keyed by size+mtime so a changed file invalidates it."""
        stat = video.stat()
        signature = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                     "window_samples": _WINDOW_SAMPLES}
        empty = {"version": 1, "video": signature, "segments": {}}
        if cache_dir is None:
            return empty, None
        cache_path = cache_dir / "audio_scan.json"
        try:
            cache = json.loads(cache_path.read_text())
            if cache.get("video") == signature and isinstance(cache.get("segments"), dict):
                return cache, cache_path
        except (OSError, ValueError):
            pass
        return empty, cache_path

    def _scan_segment(self, binary: str, video: Path, start: float, length: float) -> list[_Window]:
        proc = subprocess.run(
            [
                binary,
                "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                "-i", str(video),
                "-vn", "-map", "0:a:0",  # decode the audio stream only — never the video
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
                current_t = float(pts.group(1)) + start  # segment pts restart at 0 after the seek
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
