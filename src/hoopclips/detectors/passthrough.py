"""Pure-CV pass-through trajectory filter for rim candidates — no ML, ffmpeg + stdlib.

Why this exists: the rim detector finds ball-at-rim spikes at recall 1.0 but precision
~0.3 — a static orange-pixel spike cannot tell a made basket from a rim clank. A label
audit of 30 candidates (8 makes, 22 false positives, WORKLOG 2026-06-13) found the
discriminator is the ball's DOWNWARD TRAVEL THROUGH the rim: on a make the ball crosses
the rim plane and keeps descending through the net, so orange persists BELOW the rim
line (the makes averaged 5.6 below-frames); on a miss it deflects up/away (avg 2.5,
often zero). So a candidate is kept only if the ball appears below the rim for a few
frames.

The shape mirrors local_vlm: a separate module operating on candidate events, ffmpeg
crop → PPM, optional/gated by the caller, and degrading gracefully — RECALL IS
PARAMOUNT, so ANY extraction failure for an event KEEPS that event (never drop on
error). Unlike local_vlm this is pure pixel math (no runtime, no network): the per-frame
below-rim count is the same IDEA-001 ball predicate the rim detector uses, restricted to
rows below the rim-bottom line.
"""
from __future__ import annotations

import dataclasses
import subprocess
import tempfile
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors.rim import _read_ppm_frame, is_ball_pixel
from hoopclips.events import CandidateEvent

# Defaults sized off the 30-candidate audit: the analyzed makes had 3–7 below-frames,
# so requiring 2 leaves margin for recall while still rejecting clanks (avg 2.5, mostly
# zero below-frames). below_px is the rim detector's own MIN_SPIKE_PIXELS floor — a real
# ball, not a stray pixel.
DEFAULT_MIN_BELOW_FRAMES = 2
DEFAULT_BELOW_PX = 8
X_PAD = 30        # widen the rim box this many px each side (off-axis net/ball travel)
MIN_DOWN_EXTEND = 110  # extend the box down at least this far to capture the net region


def below_rim_count(width: int, height: int, raw: bytes, rim_bottom_local: int) -> int:
    """Count ball-predicate pixels with local y STRICTLY below `rim_bottom_local` in a
    PPM frame's `raw` RGB bytes. Pure (no ffmpeg) — the per-frame below-rim signal."""
    count = 0
    first_below_row = rim_bottom_local + 1
    if first_below_row >= height:
        return 0
    start = first_below_row * width * 3
    for off in range(start, width * height * 3, 3):
        r = raw[off]
        g = raw[off + 1]
        b = raw[off + 2]
        if is_ball_pixel(r, g, b):
            count += 1
    return count


def passes_through(
    below_counts: list[int],
    *,
    min_below_frames: int = DEFAULT_MIN_BELOW_FRAMES,
    below_px: int = DEFAULT_BELOW_PX,
) -> bool:
    """True iff at least `min_below_frames` frames have `below_count >= below_px` —
    the ball persisted below the rim long enough to be a make, not a clank. Pure."""
    return sum(1 for c in below_counts if c >= below_px) >= min_below_frames


def analysis_box(
    rim_box: tuple[int, int, int, int],
    dims: tuple[int, int],
) -> tuple[int, int, int, int]:
    """A taller sub-scan box built from the rim box: x widened by X_PAD each side, top
    kept at the rim top `y`, height extended DOWN by max(MIN_DOWN_EXTEND, 2*h) to capture
    the net/below-rim region. Clamped to the frame `dims=(W, H)`. Pure.

    The box top sits at the rim top, so the rim-bottom line within the box is at local
    y = h (the rim box height)."""
    x, y, w, h = rim_box
    width, height = dims
    new_x = max(0, x - X_PAD)
    new_w = min(width - new_x, w + 2 * X_PAD)
    new_y = max(0, y)
    extend = max(MIN_DOWN_EXTEND, 2 * h)
    new_h = min(height - new_y, h + extend)
    return new_x, new_y, new_w, new_h


def _below_counts_for_event(
    binary: str,
    video: Path,
    t: float,
    box: tuple[int, int, int, int],
    rim_bottom_local: int,
    duration: float,
    *,
    fps: float,
    pre: float,
    post: float,
) -> list[int]:
    """Crop the analysis box and stream PPM at `fps` over [max(0, t-pre), t+post],
    returning the per-frame below-rim ball-pixel count. Raises on ffmpeg failure so the
    caller can apply the keep-on-error policy."""
    start = max(0.0, t - pre)
    end = min(duration, t + post) if duration else t + post
    length = max(0.0, end - start)
    if length <= 0.0:
        return []
    x, y, w, h = box
    stderr_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [
            binary,
            "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
            "-i", str(video),
            # format=rgb24 → 8-bit PPM even from 10-bit sources (see rim._scan_segment).
            "-vf", f"crop={w}:{h}:{x}:{y},fps={fps:g},format=rgb24",
            "-f", "image2pipe", "-c:v", "ppm",
            "-loglevel", "error", "-",
        ],
        # stderr to a temp file, not a pipe — see rim._scan_segment: a full stderr pipe
        # deadlocks ffmpeg's stdout on noisy (e.g. VFR) footage while we stream PPM.
        stdout=subprocess.PIPE, stderr=stderr_file,
    )
    counts: list[int] = []
    try:
        while True:
            frame = _read_ppm_frame(proc.stdout)
            if frame is None:
                break
            fw, fh, raw = frame
            counts.append(below_rim_count(fw, fh, raw, rim_bottom_local))
    finally:
        proc.stdout.close()
        proc.wait()
        stderr_file.seek(0)
        stderr = stderr_file.read().decode(errors="replace")
        stderr_file.close()
    if proc.returncode != 0:
        raise ffmpeg.FFmpegError(
            f"pass-through scan failed for {video} at t={t:.2f}s: {stderr.strip()[-200:]}"
        )
    return counts


def filter_candidates(
    video: Path,
    events: list[CandidateEvent],
    rim_box: tuple[int, int, int, int],
    duration: float,
    dims: tuple[int, int],
    *,
    fps: float = 15.0,
    pre: float = 0.4,
    post: float = 1.1,
    min_below_frames: int = DEFAULT_MIN_BELOW_FRAMES,
    below_px: int = DEFAULT_BELOW_PX,
) -> list[CandidateEvent]:
    """Keep each event iff its ball travels below the rim for >= `min_below_frames`
    frames (>= `below_px` below-rim ball pixels each).

    For each event the analysis box is ffmpeg-cropped and streamed as PPM at `fps` over
    a short window around the event time; the rim-bottom line sits at local y = the rim
    box height (the box top is the rim top). RECALL-SAFE: on ANY ffmpeg/extraction
    failure the event is KEPT (same defensive posture as local_vlm). Kept events gain a
    note suffix with the below-frame count; dropped events are omitted.
    """
    video = Path(video)
    try:
        binary = ffmpeg.ffmpeg_path()
    except ffmpeg.FFmpegError:
        return list(events)  # cannot run the filter at all → keep everything

    box = analysis_box(rim_box, dims)
    rim_bottom_local = rim_box[3]  # box top == rim top, so rim bottom is at local y == h
    out: list[CandidateEvent] = []
    for event in events:
        try:
            counts = _below_counts_for_event(
                binary, video, event.t, box, rim_bottom_local, duration,
                fps=fps, pre=pre, post=post,
            )
        except Exception:  # noqa: BLE001 — keep-on-error: never drop a real make on a flake
            out.append(event)
            continue
        if not counts:
            # no frames decoded (e.g. event past end-of-video, zero-length window):
            # no signal to judge on → keep, never drop on missing evidence
            out.append(event)
            continue
        below_frames = sum(1 for c in counts if c >= below_px)
        if passes_through(counts, min_below_frames=min_below_frames, below_px=below_px):
            prefix = f"{event.note} " if event.note else ""
            out.append(dataclasses.replace(
                event,
                note=f"{prefix}[pass-through: {below_frames} frames below rim]",
            ))
        # else: dropped — the ball never went through the rim
    return out
