"""Pure-CV ball-trajectory filter for rim candidates — no ML, ffmpeg + stdlib.

Why this exists: the rim detector finds ball-at-rim spikes at recall 1.0 but precision
~0.3 — a static orange-pixel spike cannot tell a made basket from a rim clank. A label
audit of 30 candidates (8 makes, 22 false positives, WORKLOG 2026-06-13) found the
discriminator is the ball's DOWNWARD TRAVEL THROUGH the rim: on a make the ball crosses
the rim plane and keeps descending through the net, so orange persists BELOW the rim
line (the makes averaged 5.6 below-frames); on a miss it deflects up/away (avg 2.5,
often zero). A tracked crossing increases confidence; incomplete tracking evidence
now stays uncertain and reviewable rather than being silently discarded.

The first implementation counted every moving orange pixel below the rim.  That still
accepted a foreground arm, face, or basketball crossing the same image-space region as
the hoop.  This version extracts compact ball-like connected components, links the same
component over time, and requires its centre to cross DOWN through the middle of the rim.
Colour is only the segmentation seed now; shape, scale, continuity, direction, and gate
position decide whether the candidate is marked as a tracked make.

The shape mirrors local_vlm: a separate module operating on candidate events, ffmpeg
crop → PPM, optional/gated by the caller, and degrading gracefully — ANY extraction
failure for an event KEEPS that event (never drop on error). Unlike local_vlm this is
pure pixel math (no runtime, no network).
"""
from __future__ import annotations

import dataclasses
import hashlib
import math
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors.rim import (
    _read_ppm_frame,
    is_ball_candidate_pixel,
    is_ball_pixel,
)
from hoopclips.events import CandidateEvent

# Retained public thresholds support the original count helpers and CLI option. The
# tracker requires one additional frame so it observes an object, not a two-frame flash.
DEFAULT_MIN_BELOW_FRAMES = 2
DEFAULT_BELOW_PX = 8
DEFAULT_MAX_PERSISTENCE_RATIO = 0.4
MIN_TRACK_FRAMES = 3
# The strict pass preserves the previously audited precision. A relaxed fallback handles
# compression, net overlap, and rotating red/white balls whose smaller coloured panel
# disappears for two samples (the verified 02:38 make resumes three indices later).
MAX_TRACK_GAP = 2
RELAXED_MAX_TRACK_GAP = 3
RIM_GATE_WIDTH_RATIO = 0.44
RELAXED_RIM_GATE_WIDTH_RATIO = 0.30
MIN_BALL_AREA_RATIO = 0.012
# Only the coloured panel of a multicolour ball may survive segmentation. At the 02:38
# make its two above-rim components contain 20 and 31 pixels against a 60 px rim scale.
RELAXED_MIN_BALL_AREA_RATIO = 0.003
X_PAD = 30        # widen the rim box this many px each side (off-axis net/ball travel)
NET_DOWN_EXTEND = 110  # analyze only the net region, not players/court far below it


@dataclasses.dataclass(frozen=True)
class BallBlob:
    """One compact ball-coloured connected component in an analysis frame."""

    frame: int
    area: int
    x: float
    y: float
    width: int
    height: int


@dataclasses.dataclass(frozen=True)
class BallTrajectory:
    """Evidence that one tracked blob crossed the rim plane downwards."""

    frames: int
    crossing_x: float
    confidence: float
    crossing_frame: float = 0.0
    first_frame: int = 0
    last_frame: int = 0
    track_id: str = ""


def is_ball_track_pixel(r: int, g: int, b: int) -> bool:
    """A recall-oriented colour seed for the short rim-crossing tracker.

    Candidate discovery keeps the deliberately narrow orange predicate.  Once a
    candidate is already at the rim, however, the tracker can safely admit saturated
    red pixels too: the uploaded games use a red/white panelled ball whose visible red
    panel is often brighter than the orange detector's upper bound.  Static rim lights
    and scoreboards are removed by :func:`transient_masks`; compact shape, continuity,
    direction, and the central rim gate remain the actual make decision.
    """
    return is_ball_candidate_pixel(r, g, b)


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


def transient_masks(
    width: int,
    height: int,
    frames: list[bytes],
    *,
    max_persistence_ratio: float = DEFAULT_MAX_PERSISTENCE_RATIO,
) -> list[bytearray]:
    """Return per-frame ball-colour masks with static background pixels removed."""
    if not frames:
        return []
    pixel_count = width * height
    masks = [bytearray(pixel_count) for _ in frames]
    frequency = bytearray(pixel_count)
    for frame_index, raw in enumerate(frames):
        mask = masks[frame_index]
        for pixel in range(pixel_count):
            off = pixel * 3
            if is_ball_track_pixel(raw[off], raw[off + 1], raw[off + 2]):
                mask[pixel] = 1
                # The analysis window is short (normally 23 frames), so one byte is ample.
                frequency[pixel] += 1
    max_persistent_frames = max(1, int(len(frames) * max_persistence_ratio))
    for mask in masks:
        for pixel, on in enumerate(mask):
            if on and frequency[pixel] > max_persistent_frames:
                mask[pixel] = 0
    return masks


def transient_below_counts(
    width: int,
    height: int,
    frames: list[bytes],
    rim_bottom_local: int,
    *,
    max_persistence_ratio: float = DEFAULT_MAX_PERSISTENCE_RATIO,
) -> list[int]:
    """Count only moving ball-coloured pixels below the rim in each frame.

    A pixel that is orange in more than ``max_persistence_ratio`` of the frames is
    background, not a travelling ball.  Removing it fixes the common failure where a
    misplaced/oversized rim box puts the real rim below the nominal rim line and the
    old filter therefore reported a pass-through in every frame.
    """
    first_below_row = rim_bottom_local + 1
    if first_below_row >= height:
        return [0] * len(frames)
    start_pixel = first_below_row * width
    masks = transient_masks(
        width, height, frames,
        max_persistence_ratio=max_persistence_ratio,
    )
    return [
        sum(mask[start_pixel:])
        for mask in masks
    ]


def _ball_blobs(
    mask: bytearray,
    width: int,
    height: int,
    frame_index: int,
    *,
    min_area: int,
    max_side: int,
) -> list[BallBlob]:
    """Extract compact, roughly round connected components from one binary mask."""
    seen = bytearray(width * height)
    blobs: list[BallBlob] = []
    for seed, on in enumerate(mask):
        if not on or seen[seed]:
            continue
        stack = [seed]
        seen[seed] = 1
        pixels: list[int] = []
        while stack:
            at = stack.pop()
            pixels.append(at)
            x, y = at % width, at // width
            for ny in range(max(0, y - 1), min(height, y + 2)):
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    neighbour = ny * width + nx
                    if mask[neighbour] and not seen[neighbour]:
                        seen[neighbour] = 1
                        stack.append(neighbour)
        if len(pixels) < min_area:
            continue
        xs = [pixel % width for pixel in pixels]
        ys = [pixel // width for pixel in pixels]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        blob_width = max_x - min_x + 1
        blob_height = max_y - min_y + 1
        if min(blob_width, blob_height) < 3:
            continue
        if max(blob_width, blob_height) > max_side:
            continue
        aspect = blob_width / blob_height
        fill = len(pixels) / (blob_width * blob_height)
        if not 0.45 <= aspect <= 2.2 or fill < 0.18:
            continue
        # A real crossing is fully visible near the rim. Border-clipped foreground
        # people/balls were the dominant false positives in the uploaded game.
        if min_x == 0 or min_y == 0 or max_x == width - 1 or max_y == height - 1:
            continue
        blobs.append(BallBlob(
            frame=frame_index,
            area=len(pixels),
            x=sum(xs) / len(xs),
            y=sum(ys) / len(ys),
            width=blob_width,
            height=blob_height,
        ))
    return blobs


def downward_ball_trajectory(
    width: int,
    height: int,
    frames: list[bytes],
    rim_bottom_local: int,
    rim_left_local: int,
    rim_width: int,
    rim_height: int,
    *,
    min_track_frames: int = MIN_TRACK_FRAMES,
) -> BallTrajectory | None:
    """Track a ball-like blob and require a centred downward rim-plane crossing.

    The rim gate is deliberately narrower than the user box. A miss falling beside the
    hoop can cross the same horizontal line, but not the opening in its middle. Apparent
    ball size is tied to the smaller rim-box dimension, which rejects foreground balls
    and skin while allowing the 12 px synthetic fixture and the ~25 px real ball.
    """
    if not frames or width <= 0 or height <= 0:
        return None
    masks = transient_masks(width, height, frames)
    for min_area_ratio, max_track_gap, gate_width_ratio in (
        (MIN_BALL_AREA_RATIO, MAX_TRACK_GAP, RIM_GATE_WIDTH_RATIO),
        (
            RELAXED_MIN_BALL_AREA_RATIO,
            RELAXED_MAX_TRACK_GAP,
            RELAXED_RIM_GATE_WIDTH_RATIO,
        ),
    ):
        trajectory = _trajectory_from_masks(
            width,
            height,
            masks,
            rim_bottom_local,
            rim_left_local,
            rim_width,
            rim_height,
            min_track_frames=min_track_frames,
            min_area_ratio=min_area_ratio,
            max_track_gap=max_track_gap,
            gate_width_ratio=gate_width_ratio,
        )
        if trajectory is not None:
            return trajectory
    return None


def _trajectory_from_masks(
    width: int,
    height: int,
    masks: list[bytearray],
    rim_bottom_local: int,
    rim_left_local: int,
    rim_width: int,
    rim_height: int,
    *,
    min_track_frames: int,
    min_area_ratio: float,
    max_track_gap: int,
    gate_width_ratio: float,
) -> BallTrajectory | None:
    """Run one strict or relaxed tracking pass over the same transient masks."""
    tracks = _tracks_from_masks(width, height, masks, rim_width, rim_height,
                                min_area_ratio, max_track_gap)
    crossings = _crossings_from_tracks(tracks, rim_bottom_local, rim_left_local,
                                      rim_width, rim_height, min_track_frames,
                                      gate_width_ratio)
    return crossings[0] if crossings else None


def _tracks_from_masks(width, height, masks, rim_width, rim_height,
                       min_area_ratio, max_track_gap):
    """Segment/link once per strictness, independently of the crossing plane."""
    expected_scale = max(1, min(rim_width, rim_height))
    # Ten pixels rejects a 3x3 skin/reflection fragment while allowing the small
    # coloured panel of a red/white ball.  The former 0.004 ratio jumped from 20 to
    # 26 pixels when the inferred hoop height changed 70 -> 80 px, dropping the same
    # real ball at 03:35 solely because of browser-box geometry.
    min_area = max(10, round(expected_scale ** 2 * min_area_ratio))
    max_side = max(12, round(expected_scale * 1.25))
    blobs_by_frame = [
        _ball_blobs(
            mask, width, height, index,
            min_area=min_area,
            max_side=max_side,
        )
        for index, mask in enumerate(masks)
    ]

    # Greedily link nearby, similarly-sized blobs. The crop is tiny and normally has
    # zero or one valid blob, so a full multi-object tracker would add no useful signal.
    tracks: list[list[BallBlob]] = []
    max_step = max(12.0, expected_scale * 0.9)
    for frame_blobs in blobs_by_frame:
        used_tracks: set[int] = set()
        for blob in sorted(frame_blobs, key=lambda item: item.area, reverse=True):
            best: tuple[float, int] | None = None
            for track_index, track in enumerate(tracks):
                if track_index in used_tracks:
                    continue
                previous = track[-1]
                gap = blob.frame - previous.frame
                if gap < 1 or gap > max_track_gap:
                    continue
                area_ratio = blob.area / previous.area
                if not 0.35 <= area_ratio <= 2.85:
                    continue
                dx, dy = blob.x - previous.x, blob.y - previous.y
                distance = (dx * dx + dy * dy) ** 0.5
                if distance > max_step * gap:
                    continue
                score = distance / gap
                if best is None or score < best[0]:
                    best = (score, track_index)
            if best is None:
                tracks.append([blob])
            else:
                track_index = best[1]
                tracks[track_index].append(blob)
                used_tracks.add(track_index)

    return tracks


def _crossings_from_tracks(tracks, rim_bottom_local, rim_left_local,
                           rim_width, rim_height, min_track_frames, gate_width_ratio):
    crossings = []
    gate_center = rim_left_local + rim_width / 2
    # Very wide UI boxes include approach space, not a wider physical hoop. Cap the
    # gate using box height so horizontal padding cannot turn a nearby miss into a make.
    gate_width = min(rim_width * gate_width_ratio, rim_height * 1.5)
    gate_half_width = gate_width / 2
    # Side-on layups in the current footage skim only 3–5 px above the rim plane,
    # and a red/white panel can disappear again shortly after entering the net.  The
    # earlier 8%/25% margins rejected those real makes despite a long, centred,
    # downward track.  Keep small noise margins; direction + gate + compact tracking
    # remain the discriminators.
    approach = max(1.0, rim_height * 0.025)
    depth = max(4.0, rim_height * 0.12)
    for track in tracks:
        if len(track) < min_track_frames:
            continue
        crossing = None
        for before_index, before in enumerate(track):
            if before.y > rim_bottom_local - approach:
                continue
            # Low-frame-rate sources can duplicate frames. Look a few samples ahead
            # rather than requiring one adjacent pair to span the whole depth margin.
            for after in track[before_index + 1:]:
                if after.frame - before.frame > 4:
                    break
                if after.y < rim_bottom_local + depth:
                    continue
                dy = after.y - before.y
                if dy <= 0:
                    continue
                fraction = (rim_bottom_local - before.y) / dy
                crossing_x = before.x + (after.x - before.x) * fraction
                if abs(crossing_x - gate_center) <= gate_half_width:
                    centre_score = 1.0 - abs(crossing_x - gate_center) / gate_half_width
                    track_score = min(1.0, len(track) / 8)
                    confidence = min(0.99, 0.55 + 0.25 * centre_score + 0.20 * track_score)
                    crossing = BallTrajectory(
                        frames=len(track),
                        crossing_x=crossing_x,
                        confidence=confidence,
                        crossing_frame=before.frame + (after.frame - before.frame) * fraction,
                        first_frame=track[0].frame,
                        last_frame=track[-1].frame,
                        track_id=hashlib.sha256(repr(track).encode()).hexdigest()[:16],
                    )
                    break
            if crossing is not None:
                crossings.append(crossing)
                break
    return crossings


def crossing_evidence(width, height, frames, rim_bottom_local, rim_left_local,
                      rim_width, rim_height, *, min_track_frames=MIN_TRACK_FRAMES,
                      plane_tolerance=True):
    """Return distinct crossing observations, reusing masks and tracks across planes.

    Plane tolerances are alternate explanations of the same observation, not additional
    baskets. Keep the nominal plane first and collapse nearby frame-time observations.
    """
    masks = transient_masks(width, height, frames)
    crossings = []
    track_count = 0
    offsets = (0, -2, 2, -4, 4, -6, 6, -8, 8, -10, 10, -12, 12) if plane_tolerance else (0,)
    for area, gap, gate in (
        (MIN_BALL_AREA_RATIO, MAX_TRACK_GAP, RIM_GATE_WIDTH_RATIO),
        (RELAXED_MIN_BALL_AREA_RATIO, RELAXED_MAX_TRACK_GAP, RELAXED_RIM_GATE_WIDTH_RATIO),
    ):
        tracks = _tracks_from_masks(width, height, masks, rim_width, rim_height, area, gap)
        track_count = max(track_count, len(tracks))
        for delta in offsets:
            plane = rim_bottom_local + delta
            if not 0 < plane < height:
                continue
            for crossing in _crossings_from_tracks(
                tracks, plane, rim_left_local, rim_width, rim_height, min_track_frames, gate
            ):
                if not any(crossing.track_id == other.track_id
                           or abs(crossing.crossing_frame - other.crossing_frame) <= 4
                           for other in crossings):
                    crossings.append(crossing)
    return crossings, track_count


def analysis_box(
    rim_box: tuple[int, int, int, int],
    dims: tuple[int, int],
) -> tuple[int, int, int, int]:
    """A taller sub-scan box built from the rim box: x widened by X_PAD each side, top
    kept at the rim top `y`, height extended 110 px DOWN to capture the net region.
    The extension is deliberately fixed: scaling it with a tall auto-generated rim box
    pulled players and court markings into the pass-through signal. Clamped to the frame.

    The box top sits at the rim top, so the rim-bottom line within the box is at local
    y = h (the rim box height)."""
    x, y, w, h = rim_box
    width, height = dims
    new_x = max(0, x - X_PAD)
    new_w = min(width - new_x, w + 2 * X_PAD)
    new_y = max(0, y)
    extend = NET_DOWN_EXTEND
    new_h = min(height - new_y, h + extend)
    return new_x, new_y, new_w, new_h


def _frames_for_event(
    binary: str,
    video: Path,
    t: float,
    box: tuple[int, int, int, int],
    duration: float,
    *,
    fps: float,
    pre: float,
    post: float,
) -> tuple[int, int, list[bytes]]:
    """Crop the analysis box and stream PPM at `fps` over [max(0, t-pre), t+post],
    returning ``(width, height, raw_rgb_frames)``. Raises on ffmpeg failure so the
    caller can apply the keep-on-error policy."""
    start = max(0.0, t - pre)
    end = min(duration, t + post) if duration else t + post
    length = max(0.0, end - start)
    if length <= 0.0:
        return 0, 0, []
    x, y, w, h = box
    stderr_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [
            binary,
            "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
            "-i", str(video),
            # format=rgb24 → 8-bit PPM even from 10-bit sources (see rim._scan_segment).
            "-vf", f"crop={w}:{h}:{x}:{y},setpts=PTS-STARTPTS,fps={fps:g}:start_time=0,format=rgb24",
            "-f", "image2pipe", "-c:v", "ppm",
            "-loglevel", "error", "-",
        ],
        # stderr to a temp file, not a pipe — see rim._scan_segment: a full stderr pipe
        # deadlocks ffmpeg's stdout on noisy (e.g. VFR) footage while we stream PPM.
        stdout=subprocess.PIPE, stderr=stderr_file,
    )
    frames: list[bytes] = []
    frame_width = frame_height = 0
    try:
        while True:
            frame = _read_ppm_frame(proc.stdout)
            if frame is None:
                break
            frame_width, frame_height, raw = frame
            frames.append(raw)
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
    return frame_width, frame_height, frames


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
    expanded_pre: float = 1.0,
    expanded_post: float = 4.0,
    keep_uncertain: bool = True,
    diagnostics_cb: Callable[[dict], None] | None = None,
    progress_cb: Callable[[str, float], None] | None = None,
    opening: tuple[float, float, float] | None = None,
    retry_fps: float | None = 30.0,
    cached_records: dict[str, dict] | None = None,
    geometry_at: Callable[[float], tuple[tuple[int, int, int, int], tuple[float, float, float]]] | None = None,
) -> list[CandidateEvent]:
    """Refine observed crossings; retain inconclusive evidence for human review.

    Optional opening is (left, right, plane_y) in source pixels, independent of crop.
    keep_uncertain=False is an explicit verified-only experiment, never the default.
    Optional geometry_at selects source-local geometry at each trigger, for offline
    calibration experiments. All proposals still participate in crossing ownership.
    Dynamic geometry bypasses cached classifications to avoid stale calibration reuse.
    """
    video = Path(video)
    if not all(math.isfinite(v) and v >= 0 for v in (pre, post, expanded_pre, expanded_post)) or fps <= 0 or not math.isfinite(fps):
        raise ValueError("analysis windows must be nonnegative and fps must be positive")
    if retry_fps is not None and (not math.isfinite(retry_fps) or retry_fps <= 0):
        raise ValueError("retry fps must be positive")
    box = analysis_box(rim_box, dims)
    plane, left, gate_width, scale_height = rim_box[3], rim_box[0] - box[0], rim_box[2], rim_box[3]
    if opening is not None:
        a, b, y = opening
        if not (all(math.isfinite(v) for v in opening) and box[0] <= a < b <= box[0] + box[2]
                and box[1] < y < box[1] + box[3]):
            raise ValueError("hoop opening must lie inside the analysis crop")
        plane, left, gate_width = y - box[1], a - box[0], b - a
        scale_height = gate_width / 2
    try:
        binary = ffmpeg.ffmpeg_path()
    except ffmpeg.FFmpegError:
        binary = None
    out: list[CandidateEvent] = []
    for index, event in enumerate(events):
        if geometry_at is not None:
            event_box, opening = geometry_at(event.t)
            box = analysis_box(event_box, dims)
            a, b, y = opening
            if not (all(math.isfinite(v) for v in opening) and box[0] <= a < b <= box[0]+box[2]
                    and box[1] < y < box[1]+box[3]):
                raise ValueError('hoop opening must lie inside the analysis crop')
            plane, left, gate_width = y-box[1], a-box[0], b-a
            scale_height = gate_width / 2
        cached = (cached_records or {}).get(event.proposal_id) if geometry_at is None else None
        if cached is not None:
            if cached["included"]:
                out.append(CandidateEvent(**cached["event"]))
            if diagnostics_cb:
                diagnostics_cb({**cached, "cache_hit": True})
            if progress_cb:
                progress_cb("verify", (index + 1) / len(events))
            continue
        record = {"version": 1, "proposal_id": event.proposal_id, "trigger_t": event.t,
                  "source": video.name, "hoop_id": event.hoop_id, "source_part": event.source_part,
                  "analysis_box": box, "opening": opening, "fps": fps, "attempts": []}
        trajectory = None
        crossing_t = None
        reason = "no_crossing_observed"
        windows = list(dict.fromkeys(((pre, post, fps), (max(pre, expanded_pre), max(post, expanded_post), fps))))
        if retry_fps is not None and retry_fps > fps:
            windows.append((max(pre, expanded_pre), max(post, expanded_post), retry_fps))
        for before, after, sample_fps in windows:
            start, end = max(0.0, event.t - before), min(duration, event.t + after)
            attempt = {"start": start, "end": end, "fps": sample_fps, "frame_count": 0}
            record["attempts"].append(attempt)
            try:
                if binary is None:
                    raise ffmpeg.FFmpegError("ffmpeg unavailable")
                fw, fh, frames = _frames_for_event(binary, video, event.t, box, duration,
                                                  fps=sample_fps, pre=before, post=after)
                attempt["frame_count"] = len(frames)
                if not frames:
                    reason = "no_frames"
                    break
                crossings, track_count = crossing_evidence(
                    fw, fh, frames, plane, left, gate_width, scale_height,
                    min_track_frames=max(MIN_TRACK_FRAMES, min_below_frames + 1),
                    plane_tolerance=opening is None,
                )
                attempt["tracks"] = track_count
                attempt["crossings"] = [dataclasses.asdict(c) for c in crossings]
            except Exception as exc:  # failure is evidence of uncertainty, never a miss
                reason = "extraction_failure"
                attempt["error"] = str(exc)
                break
            if len(crossings) > 1:
                reason = "competing_crossings"
                break
            if crossings:
                candidate = crossings[0]
                candidate_t = start + candidate.crossing_frame / sample_fps
                # Do not steal a later shot from a closer independent proposal.
                if any(other is not event and abs(other.t - candidate_t) + 0.1 < abs(event.t - candidate_t)
                       for other in events):
                    reason = "crossing_owned_by_nearer_proposal"
                    break
                trajectory, crossing_t = candidate, candidate_t
                reason = "verified_crossing"
                break
            reason = "no_crossing_observed" if track_count else "no_usable_ball_blobs"
        if trajectory is not None:
            prefix = f"{event.note} " if event.note else ""
            result = dataclasses.replace(
                event, crossing_t=crossing_t, verification_status="verified_make",
                confidence=trajectory.confidence,
                note=(f"{prefix}[tracked pass-through: {trajectory.frames} frames, "
                      f"rim x={trajectory.crossing_x:.1f}, crossing t={crossing_t:.3f}]"),
            )
        else:
            result = dataclasses.replace(event, crossing_t=None, verification_status="uncertain",
                                         confidence=min(event.confidence, 0.49),
                                         note=f"{event.note} [uncertain: {reason}]")
        included = trajectory is not None or keep_uncertain or reason in ("extraction_failure", "no_frames")
        if included:
            out.append(result)
        record.update(outcome=result.verification_status, reason=reason,
                      crossing_t=crossing_t, included=included, event=dataclasses.asdict(result))
        if diagnostics_cb:
            diagnostics_cb(record)
        if progress_cb:
            progress_cb("verify", (index + 1) / len(events))
    return out
