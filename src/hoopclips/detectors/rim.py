"""Rim detector: ball-at-the-rim moments from an orange-pixel scan of a fixed rim region.

Evidence basis (IDEA-001 frame audit, WORKLOG 2026-06-12): on real fixed-camera footage
a 10 fps orange-pixel scan of the rim region located every frame-verified make (6/6)
while the audio detector found 4/6 with ±5 s jitter — including two quiet-gym makes that
produced no audio peak at all. The ball-pixel predicate is the measured ball histogram
from that audit (r 128–220, r > g > b, r − b ≥ 50), and the default spike threshold
reproduces the audit's +80 px on its 140×110 rim box (0.005 × box area, floor 8 px).

The rim region is a one-time per-camera setup supplied as --rim x,y,w,h (open one frame
in any image viewer and note the box around the rim). Pure stdlib + ffmpeg: frames are
cropped to the rim box and streamed as PPM at 10 fps; per-frame ball-pixel counts form a
timeline whose spikes above the median become candidate events. Like the audio detector,
the scan runs in segments cached per video in `<workdir>/cache/rim_scan.json`, so
interrupted or repeated runs resume instead of rescanning.

Rim events are tightly localized — the event time IS the ball-at-the-rim moment — but
they can LEAD the completed make. The cut stage therefore keeps four seconds after the
trigger as well as four seconds before it, so a slightly early proposal cannot remove
the ball's passage through the net from the review clip.
"""
from __future__ import annotations

import json
import hashlib
import statistics
import subprocess
import tempfile
from bisect import bisect_left, bisect_right, insort
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from hoopclips import ffmpeg
from hoopclips.detectors import DetectorError, DetectorUnavailableError
from hoopclips.events import CandidateEvent

SCAN_FPS = 10.0          # the audit's sampling rate — a ball is at the rim for >= ~0.2 s
PIXEL_PREDICATE_VERSION = 3  # includes the bright red-panel branch, not just orange constants
VERIFICATION_VERSION = 1  # bump when tracking/association semantics change
BALL_R_MIN, BALL_R_MAX = 128, 220  # measured ball histogram (IDEA-001 frame audit)
BALL_RG_GAP = 30                    # excludes beige walls/wood/skin (red ~= green)
BALL_RB_GAP = 50                   # r − b separation that excludes court/walls/jerseys
SPIKE_AREA_RATIO = 0.005  # broader red/orange seed now supplies enough panel pixels
MIN_SPIKE_PIXELS = 8      # ...with a floor so tiny rim boxes still need a real ball
NOISE_QUANTILE = 0.98     # trajectory stage safely filters the extra recall candidates
MIN_ADAPTIVE_SAMPLES = 1000  # quantiles are unstable on short clips/fixtures
LOCAL_NOISE_WINDOW_SECONDS = 20.0  # adapts to exposure/scene drift over a long game
TEMPORAL_SHOULDER_SECONDS = 0.5
TEMPORAL_PROMINENCE_PIXELS = 30
MIN_TEMPORAL_SHOULDER_SAMPLES = 2

_RIM_SPEC_HELP = (
    "rim region must be x,y,w,h in pixels (e.g. 820,250,140,110) — "
    "x,y is the top-left corner, w,h the box size"
)


def verification_key(signature: dict, box, events: list[CandidateEvent], config: dict) -> str:
    """Bind resumable decisions to source, geometry, all proposals and tracking options."""
    return hashlib.sha256(json.dumps({
        "version": VERIFICATION_VERSION, "source": signature, "box": box,
        "proposals": [asdict(e) for e in events], "config": config,
    }, sort_keys=True).encode()).hexdigest()


def verification_options(options: dict) -> dict:
    return {"min_below_frames": int(options.get("min_below_frames", 2)),
            "expanded_pre": float(options.get("expanded_pre", 1.0)),
            "expanded_post": float(options.get("expanded_post", 4.0)),
            "keep_uncertain": options.get("keep_uncertain", True),
            "opening": options.get("opening")}


def parse_rim_spec(spec: str) -> tuple[int, int, int, int]:
    """Parse a --rim 'x,y,w,h' spec into a validated (x, y, w, h) tuple."""
    parts = [p.strip() for p in str(spec).split(",")]
    if len(parts) != 4:
        raise DetectorError(f"{_RIM_SPEC_HELP}; got {spec!r}")
    try:
        x, y, w, h = (int(p) for p in parts)
    except ValueError:
        raise DetectorError(f"{_RIM_SPEC_HELP}; got {spec!r}") from None
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise DetectorError(f"{_RIM_SPEC_HELP}; got {spec!r}")
    return x, y, w, h


def is_ball_pixel(r: int, g: int, b: int) -> bool:
    """The IDEA-001 ball predicate: orange in the measured ball range."""
    return (BALL_R_MIN <= r <= BALL_R_MAX and r > g > b
            and r - g >= BALL_RG_GAP and r - b >= BALL_RB_GAP)


def is_ball_candidate_pixel(r: int, g: int, b: int) -> bool:
    """Recall-oriented rim candidate seed for orange and red/white game balls.

    The original audit used an orange ball.  The current footage uses a bright
    red/white panelled ball, so its useful red pixels can exceed ``BALL_R_MAX`` and
    need not have ``g > b``.  Static red scoreboards merely raise the local baseline;
    the downstream compact trajectory/VLM stages still decide whether a ball crossed.
    """
    return is_ball_pixel(r, g, b) or (
        r >= 120 and r - g >= 35 and r - b >= 35
    )


def _count_ball_pixels(raw: bytes) -> int:
    count = 0
    for i in range(0, len(raw), 3):
        r = raw[i]
        g = raw[i + 1]
        b = raw[i + 2]
        if is_ball_candidate_pixel(r, g, b):
            count += 1
    return count


def _read_ppm_frame(stream) -> tuple[int, int, bytes] | None:
    """Read one binary PPM from an ffmpeg image2pipe stream; None on clean EOF."""
    tokens: list[bytes] = []
    while len(tokens) < 4:
        ch = stream.read(1)
        while ch.isspace():
            ch = stream.read(1)
        if not ch:
            if tokens:
                raise DetectorError("truncated PPM header from ffmpeg")
            return None
        token = b""
        while ch and not ch.isspace():
            token += ch
            ch = stream.read(1)
        tokens.append(token)
    if tokens[0] != b"P6" or tokens[3] != b"255":
        raise DetectorError("unexpected frame format from ffmpeg (not 8-bit binary PPM)")
    width, height = int(tokens[1]), int(tokens[2])
    raw = stream.read(width * height * 3)
    if len(raw) < width * height * 3:
        raise DetectorError("truncated PPM frame data from ffmpeg")
    return width, height, raw


@dataclass(frozen=True)
class Sample:
    t: float
    count: int


class RimDetector:
    name = "rim"

    def __init__(self, min_gap: float = 3.0,
                 spike_ratio: float = SPIKE_AREA_RATIO,
                 min_spike: int = MIN_SPIKE_PIXELS) -> None:
        # min_gap: rim touches closer than this merge into one event. The audit's
        # multi-touch sequences (rattles, putbacks) span <= ~2 s; distinct shots are
        # possessions apart, so 3 s separates shots without splitting a rattle.
        self.min_gap = min_gap
        self.spike_ratio = spike_ratio
        self.min_spike = min_spike

    def detect(self, video: Path, **options) -> list[CandidateEvent]:
        spec = options.get("rim")
        if not spec:
            raise DetectorError(
                "rim detector requires --rim x,y,w,h — the rim region in pixels "
                "(one-time per camera: open a frame in any image viewer and note "
                "the box around the rim)"
            )
        box = spec if isinstance(spec, tuple) else parse_rim_spec(spec)
        try:
            binary = ffmpeg.ffmpeg_path()
            duration = ffmpeg.probe_duration(video)
            width, height = ffmpeg.probe_dimensions(video)
        except ffmpeg.FFmpegError as exc:
            raise DetectorUnavailableError(str(exc)) from exc
        x, y, w, h = box
        if x + w > width or y + h > height:
            raise DetectorError(
                f"rim region {x},{y},{w},{h} falls outside the video frame "
                f"({width}x{height})"
            )

        start = float(options.get("start") or 0.0)
        end = options.get("end")
        samples = self.scan_timeline(
            binary, video, box, duration,
            start=start,
            end=float(end) if end is not None else None,
            segment_seconds=float(options.get("segment_seconds") or 600.0),
            cache_dir=Path(options["cache_dir"]) if options.get("cache_dir") else None,
            progress_cb=options.get("progress_cb"),
        )
        if not samples:
            raise DetectorError(f"could not extract rim frames from {video}")
        events = self.events_from_timeline(samples, w * h)
        signature = {"name": video.name, "size": video.stat().st_size,
                     "mtime_ns": video.stat().st_mtime_ns}
        events = [replace(
            event,
            proposal_id=hashlib.sha256(json.dumps(
                [signature, list(box), event.t], sort_keys=True
            ).encode()).hexdigest()[:24],
            source_part=options.get("source_part"), hoop_id=options.get("hoop_id", 0),
            part_start=0.0, part_end=duration,
        ) for event in events]
        run_id = uuid4().hex
        diagnostics_path = options.get("diagnostics_path")
        if diagnostics_path is None and options.get("cache_dir"):
            diagnostics_path = Path(options["cache_dir"]) / "shot_detection_diagnostics.jsonl"
        config = verification_options(options)
        cache_key = verification_key(signature, box, events, config)
        cached = {}
        if diagnostics_path and options.get("reuse_verification", True):
            try:
                with Path(diagnostics_path).open() as stream:
                    for line in stream:
                        try:
                            record = json.loads(line)
                            if (record.get("verification_key") == cache_key and "event" in record
                                    and record.get("reason") not in ("extraction_failure", "no_frames")):
                                CandidateEvent(**record["event"])  # reject invalid stored contracts
                                cached[record["proposal_id"]] = record
                        except (ValueError, TypeError, KeyError):
                            continue  # an interrupted final JSONL row is not a decision
            except OSError:
                pass

        def record_diagnostic(record):
            record = {**record, "run_id": run_id, "source_signature": signature,
                      "pixel_predicate_version": PIXEL_PREDICATE_VERSION,
                      "verification_key": cache_key, "verification_config": config,
                      "verification_version": VERIFICATION_VERSION,
                      "merged_trigger_t": record["trigger_t"] + options.get("timeline_offset", 0.0)}
            if diagnostics_path:
                path = Path(diagnostics_path)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a") as stream:
                    stream.write(json.dumps(record) + "\n")
            if options.get("diagnostics_cb"):
                options["diagnostics_cb"](record)

        # Stage 1.5: refine observed crossings and retain inconclusive cases for review.
        if events and options.get("passthrough", True):
            from hoopclips.detectors import passthrough
            events = passthrough.filter_candidates(
                video, events, box, duration, (width, height),
                **config, diagnostics_cb=record_diagnostic, cached_records=cached,
                progress_cb=options.get("progress_cb"),
            )
            if cached:
                print(f"reused {len(cached)} cached trajectory decision(s)")

        # Optional stage two: a LOCAL vision model double-checks each candidate
        # ("is the ball passing through the hoop?"). Footage never leaves the
        # machine; with no runtime listening, detection proceeds unverified.
        if events and options.get("verify", True):
            try:
                from hoopclips.detectors import local_vlm
                if local_vlm.probe():
                    events = local_vlm.verify_events(video, events, box, duration,
                                                     (width, height))
                else:
                    print(f"local verify pass skipped — no VLM runtime at "
                          f"{local_vlm.base_url()} (footage never leaves this machine; "
                          f"an Ollama vision model enables the check)")
            except ImportError:
                pass  # local_vlm not yet available — detection proceeds unverified
        return events

    def scan_timeline(
        self,
        binary: str,
        video: Path,
        box: tuple[int, int, int, int],
        duration: float,
        *,
        start: float = 0.0,
        end: float | None = None,
        segment_seconds: float = 600.0,
        cache_dir: Path | None = None,
        progress_cb: Callable[[str, float], None] | None = None,
    ) -> list[Sample]:
        """Segmented + cached scan, same shape as the audio detector's timeline."""
        report = progress_cb or (lambda *_: None)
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

        # observational progress: fraction = frames scanned so far / expected total.
        # SCAN_FPS frames per scanned second; guard the empty-window divide-by-zero.
        expected_total = max(1.0, (scan_end - scan_start) * SCAN_FPS)
        # throttle: emit only after the fraction advanced by ~0.5 s of scanned video
        throttle = max(1, int(SCAN_FPS * 0.5))
        frames_done = 0
        last_emitted = -1

        def report_scan() -> None:
            nonlocal last_emitted
            if frames_done - last_emitted >= throttle:
                last_emitted = frames_done
                report("scan", min(1.0, frames_done / expected_total))

        cache, cache_path = self._load_cache(cache_dir, video, box)
        samples: list[Sample] = []
        reused = 0
        dirty = False
        for seg_start, seg_end in bounds:
            key = f"{seg_start:.3f}-{seg_end:.3f}"
            stored = cache["segments"].get(key)
            if stored is not None:
                samples.extend(Sample(t=t, count=count) for t, count in stored)
                frames_done += len(stored)  # cached segments still advance the bar
                report_scan()
                reused += 1
                continue

            def on_frame() -> None:
                nonlocal frames_done
                frames_done += 1
                report_scan()

            seg_samples = self._scan_segment(binary, video, box, seg_start,
                                             seg_end - seg_start, on_frame=on_frame)
            cache["segments"][key] = [[s.t, s.count] for s in seg_samples]
            dirty = True
            samples.extend(seg_samples)
            if len(bounds) > 1:
                print(f"scanned {seg_start:.0f}–{seg_end:.0f}s "
                      f"({len(cache['segments'])}/{len(bounds)} segment(s))")
        if cache_path and dirty:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache) + "\n")
        if reused:
            print(f"reused {reused} cached segment scan(s) from {cache_path}")
        report("scan", 1.0)  # always close the phase at 1.0 (throttle may skip the last)
        return samples

    def _load_cache(self, cache_dir: Path | None, video: Path,
                    box: tuple[int, int, int, int]) -> tuple[dict, Path | None]:
        """Per-video scan cache keyed by size+mtime AND the rim box — a moved rim
        box invalidates the timeline just like a changed file does."""
        stat = video.stat()
        signature = {
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "box": list(box), "fps": SCAN_FPS,
            # Counts depend on the colour predicate. Include it so tuning cannot
            # silently reuse an incompatible timeline from an earlier release.
            "ball_rgb": [BALL_R_MIN, BALL_R_MAX, BALL_RG_GAP, BALL_RB_GAP],
            "pixel_predicate_version": PIXEL_PREDICATE_VERSION,
        }
        empty = {"version": 2, "video": signature, "segments": {}}
        if cache_dir is None:
            return empty, None
        cache_path = cache_dir / "rim_scan.json"
        try:
            cache = json.loads(cache_path.read_text())
            if (cache.get("version") == 2 and cache.get("video") == signature
                    and isinstance(cache.get("segments"), dict)):
                return cache, cache_path
        except (OSError, ValueError):
            pass
        return empty, cache_path

    def _scan_segment(self, binary: str, video: Path, box: tuple[int, int, int, int],
                      start: float, length: float,
                      on_frame: Callable[[], None] | None = None) -> list[Sample]:
        """Crop the rim box and stream PPM frames at SCAN_FPS, counting ball pixels
        per frame. Frames are parsed straight off the pipe — nothing accumulates in
        memory beyond one cropped frame, whatever the segment length. `on_frame`, if
        given, is called once per frame read (observational progress hook)."""
        x, y, w, h = box
        stderr_file = tempfile.TemporaryFile()
        proc = subprocess.Popen(
            [
                binary,
                "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                "-i", str(video),
                # format=rgb24 forces 8-bit RGB so the PPM is P6/255 even from 10-bit
                # sources (e.g. DJI yuv420p10le) — our PPM reader only accepts 8-bit.
                "-vf", f"crop={w}:{h}:{x}:{y},fps={SCAN_FPS:g},format=rgb24",
                "-f", "image2pipe", "-c:v", "ppm",
                "-loglevel", "error", "-",
            ],
            # stderr to a temp file, not a pipe: ffmpeg can emit copious per-frame
            # warnings on variable-frame-rate footage (e.g. DJI 60fps), which would fill
            # the OS stderr pipe and DEADLOCK ffmpeg's stdout while we stream PPM frames.
            stdout=subprocess.PIPE, stderr=stderr_file,
        )
        samples: list[Sample] = []
        index = 0
        try:
            while True:
                frame = _read_ppm_frame(proc.stdout)
                if frame is None:
                    break
                _, _, raw = frame
                samples.append(Sample(t=start + index / SCAN_FPS,
                                      count=_count_ball_pixels(raw)))
                index += 1
                if on_frame is not None:
                    on_frame()
        finally:
            # close stdout first so a still-running ffmpeg gets EPIPE and exits (no hang on
            # the exception path), then drain the stderr file for any error message.
            proc.stdout.close()
            proc.wait()
            stderr_file.seek(0)
            stderr = stderr_file.read().decode(errors="replace")
            stderr_file.close()
        if proc.returncode != 0:
            raise DetectorError(
                f"rim scan failed for {video}: {stderr.strip()[-200:]}"
            )
        return samples

    def events_from_timeline(self, samples: list[Sample], box_area: int) -> list[CandidateEvent]:
        """Pure post-processing over a ball-pixel timeline — public so future tuning
        can re-score settings over one cached scan, like the audio detector."""
        median = statistics.median(s.count for s in samples)
        spike = max(float(self.min_spike), self.spike_ratio * box_area)
        global_threshold = median + spike
        # Long recordings drift as exposure, daylight and bodies behind the hoop change.
        # A single whole-game median/98th percentile missed the verified 01:31 make in the
        # 2026-08-02 game: its local 260→323 jump was real, but the later bright scene had
        # raised the global threshold to 419. Use a centred local window on long inputs.
        # The local 98th percentile still suppresses repetitive compression shimmer; a
        # ball normally occupies only two or three of the ~200 samples in the window.
        # Take the lower of local and global thresholds: local adds dark-period recall,
        # while the global rule preserves every candidate admitted by the validated
        # earlier detector during bright periods.
        if len(samples) >= MIN_ADAPTIVE_SAMPLES:
            ordered = sorted(sample.count for sample in samples)
            global_noise_floor = ordered[
                int((len(ordered) - 1) * NOISE_QUANTILE)
            ]
            global_threshold = max(
                global_threshold, float(global_noise_floor + 1)
            )
            thresholds = [
                (local_median, min(local_threshold, global_threshold))
                for local_median, local_threshold in _local_thresholds(samples, spike)
            ]
        else:
            thresholds = [(median, global_threshold)] * len(samples)

        # The percentile threshold is intentionally conservative against compression
        # shimmer, but a red/white ball may expose only a small red panel to the colour
        # mask. The verified 02:38 make rose 291→331 for one frame while the local 98th
        # percentile sat at 336. Admit a second kind of proposal: a short, isolated
        # rise above both temporal shoulders. The trajectory stage still decides
        # whether a compact object actually crossed the hoop, so this route adds recall
        # without declaring a make from colour alone.
        pulse_thresholds = _temporal_pulse_thresholds(samples)

        # group contiguous above-threshold samples into one peak each
        peaks: list[tuple[int, Sample]] = []
        group: list[tuple[int, Sample]] = []
        for index, sample in enumerate(samples):
            pulse_threshold = pulse_thresholds[index]
            threshold = min(
                thresholds[index][1],
                pulse_threshold if pulse_threshold is not None else float("inf"),
            )
            if sample.count >= threshold:
                group.append((index, sample))
            elif group:
                peaks.append(max(group, key=lambda item: item[1].count))
                group = []
        if group:
            peaks.append(max(group, key=lambda item: item[1].count))

        # cooldown: merge peaks closer than min_gap, keeping the stronger one
        merged: list[tuple[int, Sample]] = []
        for peak in peaks:
            if merged and peak[1].t - merged[-1][1].t < self.min_gap:
                if peak[1].count > merged[-1][1].count:
                    merged[-1] = peak
            else:
                merged.append(peak)

        return [
            CandidateEvent(
                t=peak.t,
                confidence=min(
                    1.0,
                    0.5 + (peak.count - _proposal_threshold(
                        index, thresholds, pulse_thresholds
                    )) / (4.0 * spike),
                ),
                source=self.name,
                note=f"ball at rim — {peak.count} orange px "
                     f"(median {thresholds[index][0]:g}, "
                     f"threshold {_proposal_threshold(index, thresholds, pulse_thresholds):g})",
            )
            for index, peak in merged
        ]


def _local_thresholds(
    samples: list[Sample], spike: float
) -> list[tuple[float, float]]:
    """Return ``(median, threshold)`` for a centred rolling time window.

    A sorted multiset keeps this O(n log window) instead of sorting ~200 values for
    every frame. Samples are already chronological because they come from the scan.
    """
    half_window = LOCAL_NOISE_WINDOW_SECONDS / 2.0
    ordered_counts: list[int] = []
    left = right = 0
    thresholds: list[tuple[float, float]] = []
    for sample in samples:
        while right < len(samples) and samples[right].t <= sample.t + half_window:
            insort(ordered_counts, samples[right].count)
            right += 1
        while left < len(samples) and samples[left].t < sample.t - half_window:
            count = samples[left].count
            ordered_counts.pop(bisect_left(ordered_counts, count))
            left += 1
        local_median = statistics.median(ordered_counts)
        noise_floor = ordered_counts[
            int((len(ordered_counts) - 1) * NOISE_QUANTILE)
        ]
        threshold = max(local_median + spike, float(noise_floor + 1))
        thresholds.append((local_median, threshold))
    return thresholds


def _temporal_pulse_thresholds(samples: list[Sample]) -> list[float | None]:
    """Return a weak proposal threshold only at short, prominent local peaks.

    Both half-second shoulders must fall at least ``TEMPORAL_PROMINENCE_PIXELS``
    below the sample. Sustained exposure changes and sawtooth compression noise do not
    qualify because at least one shoulder rises with them.
    """
    if not samples:
        return []
    times = [sample.t for sample in samples]
    out: list[float | None] = [None] * len(samples)
    for index, sample in enumerate(samples):
        left_start = bisect_left(times, sample.t - TEMPORAL_SHOULDER_SECONDS)
        right_end = bisect_right(times, sample.t + TEMPORAL_SHOULDER_SECONDS)
        left = [item.count for item in samples[left_start:index]]
        right = [item.count for item in samples[index + 1:right_end]]
        if (len(left) < MIN_TEMPORAL_SHOULDER_SAMPLES
                or len(right) < MIN_TEMPORAL_SHOULDER_SAMPLES):
            continue
        window = samples[left_start:right_end]
        if sample.count < max(item.count for item in window):
            continue
        shoulder = max(statistics.median(left), statistics.median(right))
        threshold = float(shoulder + TEMPORAL_PROMINENCE_PIXELS)
        if sample.count >= threshold:
            out[index] = threshold
    return out


def _proposal_threshold(
    index: int,
    thresholds: list[tuple[float, float]],
    pulse_thresholds: list[float | None],
) -> float:
    pulse = pulse_thresholds[index]
    return min(
        thresholds[index][1],
        pulse if pulse is not None else float("inf"),
    )
